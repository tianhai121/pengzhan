"""服务器发布入口：默认只预览；执行不提交代码、不构建镜像、不创建数据库。"""
import argparse
import contextlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

LOG_FILE = None


def command(*args, cwd=None):
    """以参数数组执行固定命令，保存输出后检查退出码，不通过 shell 拼接输入。"""
    result = subprocess.run(args, cwd=cwd, text=True, capture_output=True)
    if LOG_FILE is not None:
        with LOG_FILE.open('a', encoding='utf-8') as log:
            log.write(result.stdout + result.stderr)
    result.check_returncode()
    return result.stdout.strip()


def read_env(path):
    """读取仅含非敏感部署参数的 env 文件；不输出或读取凭据文件。"""
    values = {}
    for line in path.read_text(encoding='utf-8').splitlines():
        if line.strip() and not line.lstrip().startswith('#'):
            key, value = line.split('=', 1)
            values[key.strip()] = value.strip()
    return values


def validate_image_reference(reference):
    """只接受仓库 digest 或离线导入的完整镜像 ID，拒绝会漂移的标签。"""
    if not re.fullmatch(r'(?:[A-Za-z0-9._:/-]+@)?sha256:[0-9a-f]{64}', reference):
        raise ValueError('Pin an immutable image digest or full image ID')


def check_clean(root):
    """拒绝已有修改及未跟踪文件，不自动清理用户工作区。"""
    if command('git', 'status', '--porcelain', '--untracked-files=all', cwd=root):
        raise ValueError('Checkout is dirty; operator inspection is required')


def validate_release(root, target):
    """只允许快进且不含部署文件变化的日常发布；基础设施单独审核更新。"""
    check_clean(root)
    command('git', 'merge-base', '--is-ancestor', 'HEAD', target, cwd=root)
    changed = command('git', 'diff', '--name-only', 'HEAD', target, cwd=root).splitlines()
    if any(name.startswith('deploy/') for name in changed):
        raise ValueError('Deployment files changed; use a separately reviewed infrastructure release')


def check_approval(receipt, target, image, modules):
    """正式环境只能发布测试人工验收的提交、镜像和模块升级范围。"""
    if (receipt.get('commit'), receipt.get('image'), receipt.get('modules')) != (target, image, modules):
        raise ValueError('Production release does not match the accepted test release')


@contextlib.contextmanager
def release_lock(path):
    """利用 Linux 文件锁阻止同一环境并发发布；异常退出自动释放。"""
    import fcntl
    with path.open('a') as stream:
        fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def wait_healthy(compose, image):
    """等待应用容器登录页健康检查成功；失败时不声称完成或自动回退数据库。"""
    container = command(*compose, 'ps', '-q', 'odoo')
    if not container:
        raise ValueError('Odoo container is not running')
    if command('docker', 'inspect', '--format', '{{.Config.Image}}', container) != image:
        raise ValueError('Running container image does not match the pinned runtime')
    for _ in range(48):
        state = command('docker', 'inspect', '--format', '{{.State.Health.Status}}', container)
        if state == 'healthy':
            return
        time.sleep(5)
    raise ValueError('Odoo health check timed out; inspect container logs')


def write_receipt(path, data):
    """原子写入发布证据，只记录提交、镜像和模块，不包含凭据。"""
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(data, indent=2) + '\n', encoding='utf-8')
    os.replace(temporary, path)


def main():
    """执行状态查询、预览、人工验收标记或明确指定的版本发布。"""
    global LOG_FILE
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('environment', choices=['test', 'prod'])
    parser.add_argument('action', choices=['status', 'release', 'accept-test'])
    parser.add_argument('--commit', default='')
    parser.add_argument('--branch', default='')
    parser.add_argument('--modules', default='')
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    root = Path(__file__).resolve().parent.parent
    if root != Path('/opt/pengzhan') / args.environment:
        raise ValueError('Run the script from the matching server checkout')
    state_dir = Path('/srv/pengzhan') / args.environment
    env_file = state_dir / 'deployment.env'
    env = read_env(env_file)
    if env.get('CODE_DIR') != str(root) or env.get('ENVIRONMENT') != args.environment:
        raise ValueError('Environment and checkout paths do not match')
    image = env['RUNTIME_IMAGE']
    for name in ['RUNTIME_IMAGE', 'POSTGRES_IMAGE']:
        validate_image_reference(env[name])
    compose = ['docker', 'compose', '--env-file', str(env_file), '-f', str(root / 'deploy/compose.yaml')]
    if args.action == 'status':
        print('Commit:', command('git', 'rev-parse', 'HEAD', cwd=root))
        print('Runtime:', image)
        print(command(*compose, 'ps'))
        return
    if args.action == 'accept-test':
        if args.environment != 'test' or not args.apply:
            raise ValueError('Human acceptance requires test accept-test --apply')
        with release_lock(state_dir / 'release.lock'):
            check_clean(root)
            wait_healthy(compose, image)
            receipt = json.loads((state_dir / 'last-release.json').read_text(encoding='utf-8'))
            if receipt['commit'] != command('git', 'rev-parse', 'HEAD', cwd=root) or receipt['image'] != image:
                raise ValueError('Test release changed after deployment')
            write_receipt(state_dir / 'accepted.json', receipt)
        print('Human acceptance recorded; production may deploy this exact release')
        return
    if not re.fullmatch(r'[0-9a-f]{40}', args.commit):
        raise ValueError('Provide the full 40-character commit hash')
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_./-]*', args.branch):
        raise ValueError('Provide an explicit branch name')
    command('git', 'check-ref-format', '--branch', args.branch, cwd=root)
    modules = sorted(set(args.modules.split(','))) if args.modules else []
    if any(not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*', module) or module == 'all' for module in modules):
        raise ValueError('Provide explicit module names; all is not allowed')
    print(json.dumps({'environment': args.environment, 'commit': args.commit, 'modules': modules, 'apply': args.apply}))
    check_clean(root)
    if not args.apply:
        return
    with release_lock(state_dir / 'release.lock'):
        # 升级容器退出即删除，必须在删除前保留输出，且仅允许运维读取日志。
        os.umask(0o077)
        logs = state_dir / 'logs'
        logs.mkdir(exist_ok=True)
        LOG_FILE = logs / (time.strftime('%Y%m%d-%H%M%S') + '-release.log')
        print('Server log:', LOG_FILE)
        # 先验证两个环境的发布证据，再停止应用；不会接触另一环境数据库。
        if args.environment == 'prod':
            accepted = Path('/srv/pengzhan/test/accepted.json')
            check_approval(json.loads(accepted.read_text(encoding='utf-8')), args.commit, image, modules)
        command('git', 'fetch', 'origin', args.branch, cwd=root)
        if command('git', 'rev-parse', 'FETCH_HEAD', cwd=root) != args.commit:
            raise ValueError('Remote branch tip is not the requested tested commit')
        validate_release(root, args.commit)
        for module in modules:
            # 仅允许本仓库已有目标模块，不顺带升级标准或其他项目模块。
            command('git', 'cat-file', '-e', f'{args.commit}:{module}/__manifest__.py', cwd=root)
        command(*compose, 'config', '--quiet')
        command('docker', 'image', 'inspect', '--format', '{{.Id}}', image)
        if modules:
            # 模块名已经过严格标识符校验；只读核实安装状态，避免 -u 跳过新模块却报告成功。
            names = ','.join("'" + module + "'" for module in modules)
            count = command(*compose, 'exec', '-T', 'db', 'psql', '-U', 'postgres', '-d', 'pengzhan',
                            '-tAc', "SELECT count(*) FROM ir_module_module WHERE state='installed' AND name IN (" + names + ')')
            if count != str(len(modules)):
                raise ValueError('Some modules are not installed; arrange an explicit first installation with -i')
        command(*compose, 'stop', 'odoo')
        command('git', 'pull', '--ff-only', 'origin', args.branch, cwd=root)
        if command('git', 'rev-parse', 'HEAD', cwd=root) != args.commit:
            raise ValueError('Branch moved during release; service remains stopped')
        if modules:
            command(*compose, 'run', '--rm', '--no-deps', 'odoo', 'odoo', '-d', 'pengzhan',
                    '-u', ','.join(modules), '--stop-after-init', '--no-http', '--max-cron-threads=0')
        command(*compose, 'up', '-d', '--no-deps', '--no-build', '--pull', 'never', 'odoo')
        wait_healthy(compose, image)
        write_receipt(state_dir / 'last-release.json', {'commit': args.commit, 'image': image, 'modules': modules})
        if args.environment == 'test':
            (state_dir / 'accepted.json').unlink(missing_ok=True)
        print('Release healthy; complete business acceptance before promoting')


if __name__ == '__main__':
    try:
        main()
    except (ValueError, OSError, subprocess.CalledProcessError, KeyError) as exc:
        # 不输出子进程参数和原始日志，避免意外泄露连接信息；详细日志由运维现场查看。
        print('Release stopped:', str(exc) if not isinstance(exc, subprocess.CalledProcessError)
              else 'A required command failed; inspect Git/Compose logs on the server', file=sys.stderr)
        sys.exit(1)
