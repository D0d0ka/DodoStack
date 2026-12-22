"""Private error logs with isolated storage; no personal databases or providers."""
from contextlib import redirect_stderr
from io import StringIO
import logging
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from dodo.diagnostics import DiagnosticFormatter, ErrorFileHandler


class DiagnosticTests(unittest.TestCase):
    def test_os_errors_include_numeric_codes_without_values_or_paths(self):
        try:
            error = OSError(13, 'private-password-marker', 'private-path-marker')
            error.winerror = 10038
            raise error
        except OSError:
            record = logging.LogRecord('dodo.test', logging.ERROR, __file__, 1,
                'Request failed', (), sys.exc_info())
        for debug in (False, True):
            output = DiagnosticFormatter(debug).format(record)
            self.assertIn('errno=13 winerror=10038', output)
            self.assertNotIn('private-password-marker', output)
            self.assertNotIn('private-path-marker', output)

    def test_logging_without_posix_file_flags_and_permissions(self):
        with tempfile.TemporaryDirectory() as temporary:
            result = subprocess.run([sys.executable, '-c', '''
import logging, os, sys
from dodo.diagnostics import configure_logging
for name in ('O_NOFOLLOW', 'fchmod'):
    if hasattr(os, name):
        delattr(os, name)
for supervisor in (True, False):
    configure_logging(False, root=sys.argv[1], supervisor=supervisor)
    handler = logging.getLogger().handlers[-1]
    handler.maxBytes = 100
    for _ in range(10):
        logging.getLogger('dodo.test').error('Fixed startup failure')
    handler.close()
''', temporary], capture_output=True, text=True, timeout=10)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertNotIn('Error log unavailable', result.stderr)
            directory = Path(temporary) / 'error_logs'
            for name in ('supervisor.log', 'server.log'):
                self.assertIn('Fixed startup failure', (directory / name).read_text())
                self.assertTrue((directory / (name + '.1')).is_file())

    def test_portable_open_rejects_links_and_replaced_files(self):
        with tempfile.TemporaryDirectory() as temporary, patch.dict(os.__dict__):
            os.__dict__.pop('O_NOFOLLOW', None)
            root = Path(temporary)
            target = root / 'target'
            target.write_text('original')
            path = root / 'server.log'
            path.symlink_to(target)
            with self.assertRaises(OSError):
                ErrorFileHandler(path)
            path.unlink()
            os.link(target, path)
            with self.assertRaises(OSError):
                ErrorFileHandler(path)
            path.unlink()
            path.write_text('log')
            original_open = os.open

            def replace_before_open(filename, flags, *args):
                path.rename(root / 'previous.log')
                target.rename(path)
                return original_open(filename, flags, *args)

            with patch('dodo.diagnostics.os.open', side_effect=replace_before_open):
                with self.assertRaises(OSError):
                    ErrorFileHandler(path)
            self.assertEqual(path.read_text(), 'original')
            self.assertEqual((root / 'previous.log').read_text(), 'log')

    def test_handler_formats_traces_independently_and_omits_exception_values(self):
        try:
            raise ValueError('private-password-marker')
        except ValueError:
            record = logging.LogRecord('dodo.test', logging.ERROR, __file__, 1,
                'Request failed', (), sys.exc_info())
        short = DiagnosticFormatter(False).format(record)
        detailed = DiagnosticFormatter(True).format(record)
        self.assertNotIn('private-password-marker', short + detailed)
        self.assertNotIn('in test_handler', short)
        self.assertIn('in test_handler', detailed)
        self.assertIn('builtins.ValueError', detailed)
        self.assertIsNone(record.exc_text)

    def test_private_bounded_rotation_and_safe_write_failure(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            handler = ErrorFileHandler(root / 'server.log', maxBytes=150, backupCount=3)
            handler.setFormatter(DiagnosticFormatter(True))
            record = logging.LogRecord('dodo.test', logging.ERROR, __file__, 1, 'Fixed failure', (), None)
            try:
                for _ in range(20):
                    handler.handle(record)
                self.assertEqual(len(list(root.iterdir())), 4)
                for path in root.iterdir():
                    self.assertEqual(path.stat().st_mode & 0o777, 0o600)
                output = StringIO()
                with patch.object(handler, 'shouldRollover', side_effect=OSError('private-marker')), redirect_stderr(output):
                    handler.handle(record)
                self.assertIn('could not write', output.getvalue())
                self.assertNotIn('private-marker', output.getvalue())
            finally:
                handler.close()

    def test_configuration_records_errors_and_uncaught_exceptions_without_debug(self):
        with tempfile.TemporaryDirectory() as temporary:
            result = subprocess.run([sys.executable, '-c', '''
import logging, sys, threading
from dodo.diagnostics import configure_logging, request_id
configure_logging(False, root=sys.argv[1])
request_id.set('fixture-request-id')
logging.getLogger('dodo.test').warning('Ordinary warning')
try:
    raise ValueError('private-marker')
except ValueError:
    logging.getLogger('dodo.test').exception('Request failed')
    sys.excepthook(*sys.exc_info())
def background():
    raise RuntimeError('private-thread-marker')
thread = threading.Thread(target=background)
thread.start()
thread.join()
''', temporary], capture_output=True, text=True, timeout=10)
            self.assertEqual(result.returncode, 0, result.stderr)
            directory = Path(temporary) / 'error_logs'
            contents = (directory / 'server.log').read_text()
            self.assertIn('Request failed', contents)
            self.assertIn('Unhandled server error', contents)
            self.assertIn('Unhandled background worker error', contents)
            self.assertIn('fixture-request-id', contents)
            self.assertIn('in background', contents)
            self.assertNotIn('in background', result.stderr)
            self.assertNotIn('Ordinary warning', contents)
            self.assertNotIn('private-marker', contents + result.stderr)
            self.assertNotIn('private-thread-marker', contents + result.stderr)
            self.assertEqual(directory.stat().st_mode & 0o777, 0o700)
            self.assertEqual((directory / 'server.log').stat().st_mode & 0o777, 0o600)

    def test_symlink_storage_is_rejected_without_stopping_server(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            destination = root / 'outside'
            destination.mkdir()
            (root / 'error_logs').symlink_to(destination, target_is_directory=True)
            result = subprocess.run([sys.executable, '-c', '''
import logging, sys
from dodo.diagnostics import configure_logging
configure_logging(False, root=sys.argv[1])
logging.getLogger('dodo.test').error('Fixed server failure')
''', temporary], capture_output=True, text=True, timeout=10)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn('Error log unavailable', result.stderr)
            self.assertIn('Fixed server failure', result.stderr)
            self.assertEqual(list(destination.iterdir()), [])
            (root / 'error_logs').unlink()
            (root / 'error_logs').mkdir()
            target = destination / 'untouched'
            target.write_text('original')
            (root / 'error_logs/server.log').symlink_to(target)
            with self.assertRaises(OSError):
                ErrorFileHandler(root / 'error_logs/server.log', maxBytes=100, backupCount=3)
            self.assertEqual(target.read_text(), 'original')


if __name__ == '__main__':
    unittest.main()
