"""离线验证队列通知等待，不连接数据库或启动任务。"""
import ast
import socket
import selectors
import threading
import time
from pathlib import Path
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, MagicMock


class NotificationWaitTests(unittest.TestCase):
    def run_wait(self, platform='posix', notifications=None, wakeup=None, events=True):
        """执行真实等待方法，用替身捕获选择器和睡眠行为。"""
        source = Path(__file__).parents[1] / 'jobrunner/runner.py'
        tree = ast.parse(source.read_text(encoding='utf-8'))
        methods = [n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == 'wait_notification']
        self.assertEqual(len(methods), 1, '等待方法不能被后续临时定义覆盖')
        clock = NS(sleep=Mock())
        conn = NS(notifies=notifications or [], poll=Mock())
        selector = MagicMock()
        selector.__enter__.return_value = selector
        selector.select.return_value = [(NS(fileobj=conn), 1)] if events else []
        factory = Mock(return_value=selector)
        scope = {'os': NS(name=platform), 'time': clock, 'select': factory,
                 'selectors': NS(EVENT_READ=1), 'SELECT_TIMEOUT': 60,
                 '_odoo_now': lambda: 100, '_logger': NS(debug=Mock())}
        exec(compile(ast.Module(body=methods, type_ignores=[]), str(source), 'exec'), scope)
        runner = NS(db_by_name={'mdc': NS(conn=conn)}, _stop_pipe=[7], _stop=False,
                    channel_manager=NS(get_wakeup_time=lambda: wakeup))
        scope['wait_notification'](runner)
        return clock, conn, factory, selector

    def test_linux_notification_wakes_without_fixed_sleep(self):
        """Linux 使用数据库连接与停止管道等待，通知到达即处理。"""
        clock, conn, factory, selector = self.run_wait()
        clock.sleep.assert_not_called()
        selector.select.assert_called_once_with(timeout=60)
        self.assertEqual(selector.register.call_count, 2)
        conn.poll.assert_called_once()

    def test_pending_notifications_do_not_wait(self):
        """已有通知时立即进入下一轮，不额外等待。"""
        clock, conn, factory, selector = self.run_wait(notifications=['changed'])
        clock.sleep.assert_not_called()
        factory.assert_not_called()

    def test_due_job_does_not_wait(self):
        """到期任务不能被等待逻辑延迟。"""
        clock, conn, factory, selector = self.run_wait(wakeup=99)
        clock.sleep.assert_not_called()
        factory.assert_not_called()

    def test_scheduled_job_waits_until_eta(self):
        """未来任务按唤醒时间等待，保持延迟任务语义。"""
        clock, conn, factory, selector = self.run_wait(wakeup=102)
        selector.select.assert_called_once_with(timeout=2)

    def test_windows_has_no_fixed_polling_delay(self):
        """Windows 同样不能退回固定睡眠；真实选择器兼容性需单独运行验证。"""
        clock, conn, factory, selector = self.run_wait(platform='nt')
        clock.sleep.assert_not_called()
        selector.select.assert_called_once_with(timeout=60)
        conn.poll.assert_called_once()


    def test_real_platform_selector_wakes_on_database_socket_and_stop(self):
        """使用本机真实套接字和选择器验证通知及停止唤醒，不依赖模拟平台标签。"""
        source = Path(__file__).parents[1] / 'jobrunner/runner.py'
        tree = ast.parse(source.read_text(encoding='utf-8'))
        cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == 'QueueJobRunner')
        methods = [n for n in cls.body if isinstance(n, ast.FunctionDef)
                   and n.name in ('__init__', 'wait_notification', 'stop')]
        scope = dict(socket=socket, selectors=selectors, select=selectors.DefaultSelector,
                     SELECT_TIMEOUT=10, _odoo_now=time.time, _logger=Mock(),
                     ChannelManager=lambda: NS(simple_configure=Mock(), get_wakeup_time=lambda: None))
        exec(compile(ast.fix_missing_locations(ast.Module(body=[ast.ClassDef(name='Runner', bases=[], keywords=[],
                    body=methods, decorator_list=[])], type_ignores=[])), '<runner>', 'exec'), scope)
        for stop_signal in (False, True):
            runner = scope['Runner'](channel_config_string='root:5,root.agt:5')
            reader, writer = socket.socketpair()
            errors = []
            class Connection:
                """模拟数据库连接的可选择套接字接口。"""
                notifies = []
                def fileno(self):
                    """提供实际连接句柄供操作系统选择器等待。"""
                    return reader.fileno()
                def poll(self):
                    """消费唤醒通知，避免后续重复就绪。"""
                    reader.recv(1)
            runner.db_by_name = {'test': NS(conn=Connection())}
            finished = threading.Event()
            def wait():
                """捕获真实线程中的选择器异常并通知主测试。"""
                try:
                    runner.wait_notification()
                except Exception as error:
                    errors.append(error)
                finally:
                    finished.set()
            worker = threading.Thread(target=wait, daemon=True)
            worker.start()
            try:
                if stop_signal:
                    runner.stop()
                else:
                    writer.send(b'.')
                self.assertTrue(finished.wait(1.5), '通知到达后不应继续固定睡眠')
                self.assertEqual(errors, [])
            finally:
                if worker.is_alive():
                    runner.stop()
                worker.join(2)
                reader.close()
                writer.close()
                for sock in runner._stop_pipe:
                    sock.close()


    def test_five_slots_prioritize_ready_jobs_without_ignoring_eta(self):
        """运行真实通道调度器，验证五槽位上限、首次上传优先及未来重试不提前。"""
        root = Path(__file__).parents[1]
        channels = ast.parse((root / 'jobrunner/channels.py').read_text(encoding='utf-8'))
        channels.body = [n for n in channels.body if not (isinstance(n, ast.ImportFrom) and n.level)]
        job = ast.parse((root / 'job.py').read_text(encoding='utf-8'))
        scope = {'ChannelNotFound': type('ChannelNotFound', (Exception,), {})}
        names = {'CANCELLED', 'DONE', 'ENQUEUED', 'FAILED', 'PENDING', 'STARTED', 'WAIT_DEPENDENCIES'}
        for node in job.body:
            if isinstance(node, ast.Assign):
                for target in node.targets:
                    if isinstance(target, ast.Name) and target.id in names:
                        scope[target.id] = ast.literal_eval(node.value)
        exec(compile(channels, '<real channels>', 'exec'), scope)
        manager = scope['ChannelManager']()
        manager.simple_configure('root:5,root.agt:5')
        for seq in range(8):
            manager.notify('test', 'root.agt', str(seq), seq, seq, 10, None, scope['PENDING'])
        manager.notify('test', 'root.agt', 'ready', 9, 9, 5, None, scope['PENDING'])
        manager.notify('test', 'root.agt', 'future', 10, 10, 1, 200, scope['PENDING'])
        running = list(manager.get_jobs_to_run(100))
        self.assertEqual(len(running), 5)
        self.assertEqual(running[0].uuid, 'ready')
        self.assertNotIn('future', [job.uuid for job in running])
        self.assertEqual(list(manager.get_jobs_to_run(100)), [])
        first = running[0]
        manager.notify('test', 'root.agt', first.uuid, 9, 9, 5, None, scope['DONE'])
        self.assertEqual(len(list(manager.get_jobs_to_run(100))), 1)


if __name__ == '__main__':
    unittest.main(verbosity=2)
