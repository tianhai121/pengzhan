"""只测试发布边界与配置，不连接服务器或创建数据库。"""
import importlib.util
import contextlib
from pathlib import Path, PurePosixPath
import subprocess
import sys
import unittest
from unittest.mock import mock_open, patch

SPEC = importlib.util.spec_from_file_location('deployment', Path(__file__).resolve().parents[1] / 'manage.py')
deployment = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(deployment)
ENTRY_SPEC = importlib.util.spec_from_file_location('runtime_entry', Path(__file__).resolve().parents[1] / 'runtime/entrypoint.py')
runtime_entry = importlib.util.module_from_spec(ENTRY_SPEC)
ENTRY_SPEC.loader.exec_module(runtime_entry)


class DeploymentTests(unittest.TestCase):
    """覆盖会导致错误发布的拒绝场景以及正常模块发布。"""

    def test_only_immutable_image_references_allowed(self):
        """支持离线镜像 ID，同时继续拒绝标签、短 ID 及空值。"""
        for reference in ['sha256:' + 'a' * 64, 'private.example/runtime@sha256:' + 'b' * 64]:
            deployment.validate_image_reference(reference)
        for reference in ['odoo:19.0', 'runtime:latest', 'sha256:123', '', 'sha256:' + 'g' * 64]:
            with self.subTest(reference=reference), self.assertRaises(ValueError):
                deployment.validate_image_reference(reference)

    def test_dirty_checkout_rejected_before_diff(self):
        """有用户修改时立即停止，不执行后续版本比较或清理。"""
        with patch.object(deployment, 'command', return_value=' M sale/models.py') as run:
            with self.assertRaisesRegex(ValueError, 'dirty'):
                deployment.validate_release(Path('/repo'), 'a' * 40)
            self.assertEqual(run.call_count, 1)

    def test_infrastructure_changes_rejected(self):
        """日常模块发布不能夹带 Compose 或发布入口变化。"""
        with patch.object(deployment, 'command', side_effect=['', '', 'deploy/compose.yaml']):
            with self.assertRaisesRegex(ValueError, 'Deployment files'):
                deployment.validate_release(Path('/repo'), 'a' * 40)

    def test_module_changes_allowed(self):
        """干净且可快进的自定义模块变更可进入发布流程。"""
        with patch.object(deployment, 'command', side_effect=['', '', 'sale/models/order.py']):
            deployment.validate_release(Path('/repo'), 'a' * 40)

    def test_diverged_history_rejected(self):
        """禁止通过强制重置绕过分支分叉。"""
        failure = subprocess.CalledProcessError(1, ['git', 'merge-base'])
        with patch.object(deployment, 'command', side_effect=['', failure]):
            with self.assertRaises(subprocess.CalledProcessError):
                deployment.validate_release(Path('/repo'), 'a' * 40)

    def test_production_requires_exact_test_evidence(self):
        """提交、镜像或模块范围任一不匹配均拒绝正式发布。"""
        receipt = {'commit': 'a' * 40, 'image': 'runtime@sha256:abc', 'modules': ['sale']}
        deployment.check_approval(receipt, receipt['commit'], receipt['image'], ['sale'])
        for target, image, modules in [('b' * 40, receipt['image'], ['sale']),
                                      (receipt['commit'], 'other-image', ['sale']),
                                      (receipt['commit'], receipt['image'], [])]:
            with self.subTest(target=target, image=image, modules=modules):
                with self.assertRaises(ValueError):
                    deployment.check_approval(receipt, target, image, modules)

    def test_preview_does_not_fetch_stop_or_write(self):
        """默认预览只校验配置和本地工作区，不发起远程更新或业务写入。"""
        env = {'CODE_DIR': '/opt/pengzhan/test', 'ENVIRONMENT': 'test',
               'RUNTIME_IMAGE': 'example/runtime@sha256:' + 'a' * 64,
               'POSTGRES_IMAGE': 'postgres@sha256:' + 'b' * 64}
        with patch.object(deployment, '__file__', '/opt/pengzhan/test/deploy/manage.py'), \
                patch.object(deployment, 'read_env', return_value=env), \
                patch.object(deployment, 'command', return_value='') as run, \
                patch.object(sys, 'argv', ['manage.py', 'test', 'release', '--commit', 'a' * 40, '--branch', 'master']):
            # Windows 的 Path 格式不同；路径只读校验测试在 Linux 风格路径下进行。
            with patch.object(deployment, 'Path', __import__('pathlib').PurePosixPath):
                with patch('pathlib.PurePosixPath.resolve', create=True, side_effect=lambda: __import__('pathlib').PurePosixPath('/opt/pengzhan/test/deploy/manage.py')):
                    deployment.main()
            self.assertEqual([call.args[:2] for call in run.call_args_list], [('git', 'check-ref-format'), ('git', 'status')])

    def test_health_rejects_wrong_running_image(self):
        """即使容器健康，也不能将不同镜像标记为当前环境验收版本。"""
        with patch.object(deployment, 'command', side_effect=['container-id', 'wrong-image']):
            with self.assertRaisesRegex(ValueError, 'image'):
                deployment.wait_healthy(['docker', 'compose'], 'expected-image')

    def test_secrets_not_passed_in_process_arguments(self):
        """凭据只写入私有配置，子进程参数中不能出现密码。"""
        with patch('builtins.open', mock_open(read_data='[options]\ndb_host = db\n')), \
                patch.object(runtime_entry.Path, 'read_text', side_effect=['fake-db-secret', 'fake-admin-secret']), \
                patch.object(runtime_entry.os, 'umask') as umask, \
                patch.object(runtime_entry.os, 'execvp') as execute, \
                patch.object(sys, 'argv', ['entrypoint.py', 'odoo', '--stop-after-init']):
            runtime_entry.main()
            umask.assert_called_once_with(0o077)
            arguments = str(execute.call_args)
            self.assertNotIn('fake-db-secret', arguments)
            self.assertNotIn('fake-admin-secret', arguments)
            self.assertIn('/tmp/pengzhan-odoo.conf', arguments)

    def test_multiline_secret_rejected(self):
        """拒绝可注入额外配置键的多行凭据。"""
        with patch('builtins.open', mock_open(read_data='[options]\n')), \
                patch.object(runtime_entry.Path, 'read_text', return_value='secret\nworkers=99'):
            with self.assertRaisesRegex(ValueError, 'secret file'):
                runtime_entry.main()

    def run_mock_release(self, installed=True, upgrade_fails=False):
        """模拟整段模块发布，不创建目录、连接服务器或操作数据库。"""
        digest = 'example/runtime@sha256:' + 'a' * 64
        env = {'CODE_DIR': '/opt/pengzhan/test', 'ENVIRONMENT': 'test',
               'RUNTIME_IMAGE': digest, 'POSTGRES_IMAGE': 'postgres@sha256:' + 'b' * 64}

        def response(*args, **kwargs):
            """提供真实命令边界的模拟响应，升级失败时返回非零退出语义。"""
            if args[:2] == ('git', 'rev-parse'):
                return 'a' * 40
            if '-tAc' in args:
                return '1' if installed else '0'
            if '-u' in args and upgrade_fails:
                raise subprocess.CalledProcessError(1, ['odoo'])
            return ''

        with contextlib.ExitStack() as stack:
            stack.enter_context(patch.object(deployment, '__file__', '/opt/pengzhan/test/deploy/manage.py'))
            stack.enter_context(patch.object(deployment, 'Path', PurePosixPath))
            stack.enter_context(patch.object(PurePosixPath, 'resolve', create=True, return_value=PurePosixPath('/opt/pengzhan/test/deploy/manage.py')))
            stack.enter_context(patch.object(PurePosixPath, 'mkdir', create=True))
            stack.enter_context(patch.object(PurePosixPath, 'unlink', create=True))
            stack.enter_context(patch.object(deployment, 'read_env', return_value=env))
            stack.enter_context(patch.object(deployment, 'release_lock', return_value=contextlib.nullcontext()))
            stack.enter_context(patch.object(deployment, 'wait_healthy'))
            stack.enter_context(patch.object(deployment, 'write_receipt'))
            stack.enter_context(patch.object(deployment, 'LOG_FILE', None))
            stack.enter_context(patch.object(deployment.os, 'umask'))
            run = stack.enter_context(patch.object(deployment, 'command', side_effect=response))
            stack.enter_context(patch.object(sys, 'argv', ['manage.py', 'test', 'release', '--commit', 'a' * 40,
                                                         '--branch', 'master', '--modules', 'sale', '--apply']))
            try:
                deployment.main()
            except (ValueError, subprocess.CalledProcessError):
                pass
            return [call.args for call in run.call_args_list]

    def test_upgrade_failure_keeps_service_stopped(self):
        """模块升级失败后绝不继续启动，保留维护状态。"""
        calls = self.run_mock_release(upgrade_fails=True)
        self.assertTrue(any('stop' in args for args in calls))
        self.assertTrue(any('-u' in args for args in calls))
        self.assertFalse(any('up' in args for args in calls))

    def test_uninstalled_module_rejected_before_stop(self):
        """新模块不能被当作升级成功，必须在停服务前拒绝。"""
        calls = self.run_mock_release(installed=False)
        self.assertTrue(any('-tAc' in args for args in calls))
        self.assertFalse(any('stop' in args for args in calls))

    def test_successful_release_never_builds_or_pulls_image(self):
        """正常发布以固定镜像启动，只有明确分支的 Git 快进。"""
        calls = self.run_mock_release()
        self.assertIn(('git', 'pull', '--ff-only', 'origin', 'master'), calls)
        starts = [args for args in calls if 'up' in args]
        self.assertEqual(len(starts), 1)
        self.assertIn('--no-build', starts[0])
        self.assertEqual(starts[0][starts[0].index('--pull') + 1], 'never')


if __name__ == '__main__':
    unittest.main()
