"""Portable supervisor handoff and bounded startup, without personal stores."""
import base64
from io import BytesIO
import os
from pathlib import Path
import socket
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from dodo import runtime


class RuntimeTests(unittest.TestCase):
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
        self.assertEqual(inherit.call_args_list[0].args, (789, True))
        self.assertEqual(inherit.call_args_list[1].args, (789, False))

    def test_windows_worker_receives_listener_and_notifies_through_native_handle(self):
        stream = SimpleNamespace(buffer=BytesIO(base64.b64encode(b'shared-socket') + b'\n'))
        with patch.dict(os.environ, {'_DODO_SHARED_LISTENER': '1'}), \
             patch.object(sys, 'stdin', stream), \
             patch.object(socket, 'fromshare', return_value='listener', create=True) as receive:
            self.assertEqual(runtime.worker_listener(), 'listener')
        receive.assert_called_once_with(b'shared-socket')
        ready, notify = os.pipe()
        try:
            with patch.dict(os.environ, {'_DODO_READY_HANDLE': '789'}), \
                 patch.dict(sys.modules, msvcrt=SimpleNamespace(open_osfhandle=lambda handle, flags: notify)):
                runtime.notify_ready()
            self.assertEqual(os.read(ready, 1), b'1')
        finally:
            os.close(ready)

    def test_readiness_and_eof_work_without_select_on_pipes(self):
        for content, expected in ((b'1', True), (b'', False)):
            with self.subTest(content=content):
                ready, notify = os.pipe()
                os.write(notify, content)
                os.close(notify)
                self.assertEqual(runtime.wait_for_worker(Mock(poll=lambda: None), ready, timeout=1), expected)


if __name__ == '__main__':
    unittest.main()
