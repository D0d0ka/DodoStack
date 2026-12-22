"""Portable operations plus native Windows branches, using temporary source only."""
import ctypes
import hashlib
from io import BytesIO
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from dodo import file_access
from dodo.windows_process import contain_worker
from dodo.servicestore import source_files
from builtin.vibeyourdodostack.filesystem import SourceTree, parts
from builtin.vibeyourdodostack.models import Problem
from builtin.vibeyourdodostack.sandbox import Sandbox


class WindowsCompatibilityTests(unittest.TestCase):
    def test_service_source_exclusions_ignore_windows_filename_case(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            (root / 'app.py').write_text('# source')
            for name in ('.ENV', '.DS_STORE', 'ApIs.TxT'):
                (root / name).write_text('private')
            for name in ('InStAnCe', 'MEDIA'):
                (root / name).mkdir()
                (root / name / 'data.py').write_text('private')
            service = SimpleNamespace(directory=root, backup={'paths': [{'path': 'media'}]})
            self.assertEqual([path.name for path in source_files(service)], ['app.py'])

    def test_windows_cleanup_interrupt_does_not_send_unsupported_sigint(self):
        from dodo import data_cleanup
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary)
            (path / 'cleanup.py').write_text('# fixture')
            service = SimpleNamespace(name='Fixture', directory=path)
            with patch.object(data_cleanup, 'discover_services', return_value={'fixture': service}), \
                 patch.object(data_cleanup, 'Progress'), patch('builtins.print'), \
                 patch.object(data_cleanup.subprocess, 'Popen') as popen, \
                 patch.object(sys, 'platform', 'win32'):
                process = popen.return_value.__enter__.return_value
                process.poll.return_value = None
                process.wait.side_effect = [KeyboardInterrupt(), subprocess.TimeoutExpired('fixture', 10), 0]
                self.assertEqual(data_cleanup.run_services(SimpleNamespace(apply=False)), 130)
            process.send_signal.assert_not_called()
            process.terminate.assert_called_once()

    def test_windows_worker_job_terminates_descendants_when_parent_exits(self):
        kernel = SimpleNamespace(CreateJobObjectW=Mock(return_value=123),
            OpenProcess=Mock(return_value=456), AssignProcessToJobObject=Mock(return_value=True),
            CloseHandle=Mock(return_value=True))
        def limits(job, kind, pointer, size):
            self.assertEqual(kind, 9)
            self.assertEqual(pointer._obj.basic.flags, 0x2000)
            return True
        kernel.SetInformationJobObject = Mock(side_effect=limits)
        with patch.object(ctypes, 'WinDLL', return_value=kernel, create=True), \
             patch('dodo.windows_process.weakref.finalize') as finalizer:
            worker = Mock(pid=789)
            contain_worker(worker)
        kernel.AssignProcessToJobObject.assert_called_once_with(123, 456)
        kernel.CloseHandle.assert_called_once_with(456)
        finalizer.assert_called_once_with(worker, kernel.CloseHandle, 123)

    def test_readonly_cleanup_retries_only_regular_files(self):
        real_os = os
        class WindowsOS:
            name = 'nt'
            def __getattr__(self, name):
                return getattr(real_os, name)
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary).resolve() / 'object'
            path.write_bytes(b'local-git-object')
            def remove(path, *, onexc):
                onexc(real_os.unlink, path, PermissionError('fixture'))
            with patch.object(file_access, 'os', WindowsOS()), \
                 patch.object(file_access.shutil, 'rmtree', side_effect=remove):
                file_access.remove_tree(path)
            self.assertFalse(path.exists())

    def test_removal_preserves_python_311_support(self):
        with patch.object(file_access, 'sys', SimpleNamespace(version_info=(3, 11))), \
             patch.object(file_access.shutil, 'rmtree') as remove:
            file_access.remove_tree('fixture')
        self.assertIn('onerror', remove.call_args.kwargs)
        self.assertNotIn('onexc', remove.call_args.kwargs)

    def test_source_operations_including_windows_handle_backend(self):
        for emulated in (False, True):
            if emulated and os.name == 'nt':
                continue  # The first iteration already exercises native Windows.
            with self.subTest(emulated=emulated), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary).resolve()
                # The adapter emulates handle conversion only. Native CreateFile
                # flags and reparse/link rejection have separate tests below.
                real_os = os
                class WindowsOS:
                    name = 'nt'
                    O_BINARY = O_NOINHERIT = 0
                    def __getattr__(self, name):
                        if name in {'O_DIRECTORY', 'O_NOFOLLOW', 'O_NONBLOCK'}:
                            raise AttributeError(name)
                        return getattr(real_os, name)
                def handle(path, *, folder=False, flags=0):
                    if folder:
                        flags = real_os.O_RDONLY | real_os.O_DIRECTORY
                    descriptor = real_os.open(path, flags, 0o600)
                    return descriptor, real_os.close
                from contextlib import ExitStack
                with ExitStack() as stack:
                    if emulated:
                        stack.enter_context(patch.object(file_access, 'os', WindowsOS()))
                        stack.enter_context(patch.object(file_access, '_windows_handle', side_effect=handle))
                        stack.enter_context(patch.dict(sys.modules, msvcrt=SimpleNamespace(open_osfhandle=lambda h, f: h)))
                    tree = SourceTree(root / 'project')
                    tree.write('folder/a.txt', b'first\r\n', 'new')
                    self.assertEqual(tree.read('folder/a.txt'), b'first\r\n')
                    revision = hashlib.sha256(b'first\r\n').hexdigest()
                    with self.assertRaises(Problem):
                        tree.write('folder/a.txt', b'bad', 'stale')
                    tree.transfer('folder/a.txt', 'copy.txt', revision)
                    tree.transfer('copy.txt', 'moved.txt', revision, move=True)
                    self.assertIsNone(tree.existing('copy.txt'))
                    tree.write('folder/a.txt', b'updated', revision)
                    tree.delete('moved.txt', revision)
                    self.assertEqual(tree.files(), ['folder/a.txt'])

    def test_windows_native_open_rejects_reparse_hardlinks_and_special_handles(self):
        for attributes, links, kind, rejected in ((0, 1, 1, False), (0x400, 1, 1, True),
                                                 (0, 2, 1, True), (0, 1, 3, True)):
            with self.subTest(attributes=attributes, links=links, kind=kind):
                kernel = SimpleNamespace(CreateFileW=Mock(return_value=123),
                    GetFileType=Mock(return_value=kind), CloseHandle=Mock(return_value=True))
                def query(handle, pointer):
                    pointer._obj.attributes = attributes
                    pointer._obj.links = links
                    return True
                kernel.GetFileInformationByHandle = Mock(side_effect=query)
                with patch.object(ctypes, 'WinDLL', return_value=kernel, create=True):
                    if rejected:
                        with self.assertRaises(OSError):
                            file_access._windows_handle('source.txt')
                        kernel.CloseHandle.assert_called_once_with(123)
                    else:
                        handle, close = file_access._windows_handle('source.txt')
                        close(handle)
                args = kernel.CreateFileW.call_args.args
                self.assertEqual(args[2], 1)  # Share read only: no write/delete substitution.
                self.assertTrue(args[5] & 0x00200000)  # OPEN_REPARSE_POINT, never follow.

    def test_windows_svg_worker_enforces_cpu_limit_before_rasterization(self):
        kernel = SimpleNamespace(CreateJobObjectW=Mock(return_value=123),
            SetInformationJobObject=Mock(return_value=True), AssignProcessToJobObject=Mock(return_value=True))
        output = BytesIO()
        def limits(job, kind, pointer, size):
            self.assertEqual(pointer._obj.process_time, 50_000_000)
            self.assertEqual(pointer._obj.flags, 2)
            self.assertEqual(kind, 2)
            return True
        kernel.SetInformationJobObject.side_effect = limits
        worker = Path(__file__).resolve().parents[1] / 'builtin/vibeyourdodostack/svg_worker.py'
        renderer = Mock(return_value=b'png')
        with patch.object(sys, 'platform', 'win32'), \
             patch.object(ctypes, 'WinDLL', return_value=kernel, create=True), \
             patch.object(sys, 'stdin', SimpleNamespace(buffer=BytesIO(b'<svg/>'))), \
             patch.object(sys, 'stdout', SimpleNamespace(buffer=output)), \
             patch.object(sys, 'argv', [str(worker), '32', '32']), \
             patch.dict(sys.modules, resvg_py=SimpleNamespace(svg_to_bytes=renderer)):
            runpy.run_path(str(worker), run_name='__main__')
        kernel.AssignProcessToJobObject.assert_called_once()
        self.assertEqual(output.getvalue(), b'png')

    def test_nonportable_source_names_are_rejected_on_every_platform(self):
        for path in ('NUL.txt', 'CON.py', 'COM1.js', 'CON .py', 'CONIN$.txt', 'file:stream.py', 'folder./a.py',
                     'folder /a.py', 'INSTANCE/data.py', 'CREDEN~1/key.py', 'file?.py'):
            with self.subTest(path=path), self.assertRaises(Problem):
                parts(path)

    def test_container_client_keeps_windows_paths_without_forwarding_credentials(self):
        with patch.dict(os.environ, {'SystemRoot': 'C:\\Windows', 'USERPROFILE': 'C:\\Users\\test',
                                    'APPDATA': 'profile', 'PRIVATE_FIXTURE_KEY': 'secret'}):
            environment = Sandbox.environment()
        self.assertEqual({key.upper(): value for key, value in environment.items()}['SYSTEMROOT'], 'C:\\Windows')
        self.assertEqual(environment['APPDATA'], 'profile')
        self.assertNotIn('PRIVATE_FIXTURE_KEY', environment)

    @unittest.skipUnless(os.name == 'nt', 'Requires real Windows directory junctions')
    def test_native_windows_rejects_junction_ancestors(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            outside = root / 'outside'
            outside.mkdir()
            junction = root / 'junction'
            subprocess.run(['cmd', '/c', 'mklink', '/J', str(junction), str(outside)],
                           check=True, capture_output=True)
            try:
                with self.assertRaises(Problem):
                    SourceTree(junction).write('a.txt', b'forbidden', 'new')
                self.assertFalse((outside / 'a.txt').exists())
            finally:
                junction.rmdir()


if __name__ == '__main__':
    unittest.main()
