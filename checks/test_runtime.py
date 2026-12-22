"""Portable supervisor handoff and bounded startup, without personal stores."""
import base64
import json
from io import BytesIO
import os
from pathlib import Path
import socket
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from dodo import runtime


class RuntimeTests(unittest.TestCase):
    @unittest.skipUnless(sys.platform == 'win32', 'Requires native Windows socket sharing')
    def test_windows_shared_listener_survives_placeholder_replacement(self):
        with runtime.open_listener(('127.0.0.1', 0)) as source:
            payload = source.share(os.getpid())
            with socket.socket() as placeholder, socket.fromshare(payload) as received:
                server = SimpleNamespace(socket=placeholder)
                self.assertEqual(received.getsockname(), source.getsockname())
                runtime.inherited_listener(server, received)
                server.socket.settimeout(2)
                with socket.create_connection(server.server_address, timeout=2) as client:
                    accepted, _ = server.socket.accept()
                    with accepted:
                        client.sendall(b'fixture')
                        self.assertEqual(accepted.recv(7), b'fixture')

    def test_invalid_replacement_does_not_close_the_current_listener(self):
        with runtime.open_listener(('127.0.0.1', 0)) as listener:
            replacement = socket.socket()
            replacement.close()
            server = SimpleNamespace(socket=listener)
            with self.assertRaises(OSError):
                runtime.inherited_listener(server, replacement)
            self.assertIs(server.socket, listener)
            self.assertGreater(listener.getsockname()[1], 0)

    def test_listener_handoff_does_not_close_an_alias_of_the_same_handle(self):
        listener = runtime.open_listener(('127.0.0.1', 0))
        alias = socket.socket(fileno=listener.fileno())
        server = SimpleNamespace(socket=listener)
        try:
            runtime.inherited_listener(server, alias)
            self.assertEqual(server.socket.getsockname(), server.server_address)
            self.assertEqual(listener.fileno(), -1)
        finally:
            alias.close()
            listener.close()

    def test_listener_handoff_can_reuse_the_already_installed_object(self):
        with runtime.open_listener(('127.0.0.1', 0)) as listener:
            server = SimpleNamespace(socket=listener)
            runtime.inherited_listener(server, listener)
            self.assertEqual(listener.getsockname(), server.server_address)

    def test_listener_refuses_an_already_listening_port(self):
        listener = runtime.open_listener(('127.0.0.1', 0))
        try:
            with self.assertRaises(OSError):
                runtime.open_listener(listener.getsockname())
        finally:
            listener.close()

    def test_listener_duplicate_needs_neither_fd_duplication_nor_dns(self):
        with socket.socket() as listener, socket.socket() as placeholder:
            listener.bind(('127.0.0.1', 0))
            server = SimpleNamespace(socket=placeholder)
            with patch.object(socket, 'getfqdn', side_effect=AssertionError('Unexpected DNS')):
                runtime.inherited_listener(server, listener.dup())
            try:
                self.assertEqual(server.server_address, listener.getsockname())
                self.assertEqual(server.server_name, '127.0.0.1')
                self.assertNotEqual(server.socket.fileno(), listener.fileno())
            finally:
                server.socket.close()

    def test_windows_handoff_uses_shared_socket_and_inherited_pipe_handle(self):
        worker = Mock(pid=123)
        listener = Mock()
        listener.fileno.return_value = 456
        listener.share.return_value = b'shared-socket'
        startup = SimpleNamespace()
        with patch.object(sys, 'platform', 'win32'), \
             patch.dict(sys.modules, msvcrt=SimpleNamespace(get_osfhandle=lambda fd: 789)), \
             patch.object(runtime.subprocess, 'STARTUPINFO', return_value=startup, create=True), \
             patch.object(runtime.subprocess, 'Popen', return_value=worker) as popen, \
             patch('dodo.windows_process.contain_worker') as contain, \
             patch.object(os, 'set_handle_inheritable', create=True) as inherit:
            self.assertIs(runtime.spawn_worker(Path('/temporary'), listener, 99), worker)
        kwargs = popen.call_args.kwargs
        self.assertNotIn('pass_fds', kwargs)
        self.assertTrue(kwargs['close_fds'])
        self.assertEqual(startup.lpAttributeList, {'handle_list': [789]})
        self.assertEqual(kwargs['env']['_DODO_READY_HANDLE'], '789')
        self.assertEqual(kwargs['env']['PYTHONUNBUFFERED'], '1')
        listener.share.assert_called_once_with(123)
        contain.assert_called_once_with(worker)
        worker.stdin.write.assert_called_once_with(base64.b64encode(b'shared-socket') + b'\n')
        worker.stdin.close.assert_called_once()
        if sys.prefix != sys.base_prefix:
            self.assertEqual(popen.call_args.args[0][0], sys._base_executable)
            self.assertEqual(kwargs['env']['__PYVENV_LAUNCHER__'], sys.executable)
        self.assertEqual(inherit.call_args_list[0].args, (789, True))
        self.assertEqual(inherit.call_args_list[1].args, (789, False))

    def test_windows_worker_receives_listener_and_notifies_through_native_handle(self):
        stream = SimpleNamespace(buffer=BytesIO(base64.b64encode(b'shared-socket') + b'\n'))
        ready, notify = os.pipe()
        try:
            with patch.dict(os.environ, {'_DODO_SHARED_LISTENER': '1', '_DODO_READY_HANDLE': '789'}), \
                 patch.dict(sys.modules, msvcrt=SimpleNamespace(open_osfhandle=lambda handle, flags: notify)), \
                 patch.object(sys, 'stdin', stream), \
                 patch.object(socket, 'fromshare', return_value='listener', create=True) as receive:
                self.assertEqual(runtime.worker_listener(), 'listener')
                receive.assert_called_once_with(b'shared-socket')
                runtime.notify_ready()
            self.assertEqual(os.read(ready, 1), b'1')
        finally:
            os.close(ready)

    @unittest.skipUnless(sys.platform == 'win32', 'Requires native Windows process identity')
    def test_windows_worker_pid_is_the_interpreter_and_keeps_venv(self):
        with tempfile.TemporaryDirectory() as temporary, runtime.open_listener(('127.0.0.1', 0)) as listener:
            root = Path(temporary)
            (root / 'server.py').write_text('''
import json, os, sys, time
from pathlib import Path
from dodo.runtime import worker_listener, notify_ready
listener = worker_listener()
listener.getsockname()
Path('identity.json').write_text(json.dumps(dict(pid=os.getpid(), prefix=sys.prefix, executable=sys.executable)))
notify_ready()
time.sleep(.5)
listener.close()
''', encoding='utf-8')
            ready, notify = os.pipe()
            try:
                with patch.dict(os.environ, {'PYTHONPATH': str(Path(__file__).resolve().parents[1])}):
                    worker = runtime.spawn_worker(root, listener, notify)
            except BaseException:
                os.close(ready)
                raise
            finally:
                os.close(notify)
            try:
                self.assertTrue(runtime.wait_for_worker(worker, ready, timeout=10))
                self.assertEqual(worker.wait(timeout=10), 0)
                identity = json.loads((root / 'identity.json').read_text())
                self.assertEqual(identity['pid'], worker.pid)
                self.assertEqual(os.path.normcase(identity['prefix']), os.path.normcase(sys.prefix))
                self.assertEqual(os.path.normcase(identity['executable']), os.path.normcase(sys.executable))
            finally:
                if worker.poll() is None:
                    worker.kill()
                    worker.wait()

    def test_readiness_and_eof_work_without_select_on_pipes(self):
        for content, expected in ((b'1', True), (b'', False)):
            with self.subTest(content=content):
                ready, notify = os.pipe()
                os.write(notify, content)
                os.close(notify)
                self.assertEqual(runtime.wait_for_worker(Mock(poll=lambda: None), ready, timeout=1), expected)


if __name__ == '__main__':
    unittest.main()
