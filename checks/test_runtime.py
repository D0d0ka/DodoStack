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
        listener.share.assert_not_called()
        contain.assert_called_once_with(worker)
        worker.stdin.write.assert_not_called()
        worker.stdin.close.assert_not_called()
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
                self.assertEqual(os.read(ready, 1), b'S')
                receive.assert_called_once_with(b'shared-socket')
                runtime.notify_ready()
            self.assertEqual(os.read(ready, 1), b'1')
        finally:
            os.close(ready)

    def test_listener_is_shared_only_after_the_worker_requests_it(self):
        ready, notify = os.pipe()
        worker = Mock(pid=123, poll=lambda: None)
        listener = Mock()
        listener.share.return_value = b'shared-socket'
        os.write(notify, b'S1')
        os.close(notify)
        self.assertTrue(runtime.wait_for_worker(worker, ready, timeout=1, listener=listener))
        listener.share.assert_called_once_with(123)
        worker.stdin.write.assert_called_once_with(base64.b64encode(b'shared-socket') + b'\n')

    def test_readiness_and_eof_work_without_select_on_pipes(self):
        for content, expected in ((b'1', True), (b'', False)):
            with self.subTest(content=content):
                ready, notify = os.pipe()
                os.write(notify, content)
                os.close(notify)
                self.assertEqual(runtime.wait_for_worker(Mock(poll=lambda: None), ready, timeout=1), expected)


if __name__ == '__main__':
    unittest.main()
