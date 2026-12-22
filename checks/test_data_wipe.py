"""Offline wipe regressions; never touch installation or personal data."""
from contextlib import redirect_stdout, redirect_stderr
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from dodo import data_wipe


class WipeBackupTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.root = self.base / 'workspace'
        self.root.mkdir()
        self.saved = self.base / 'saved'
        environment = patch.dict(os.environ, {}, clear=True)
        environment.start()
        self.addCleanup(environment.stop)

    def file(self, relative, content=b'data'):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        return path

    def wipe(self, **kwargs):
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            data_wipe.wipe(self.root, **kwargs)

    def saved_contents(self):
        return sorted(path.read_bytes() for path in self.saved.rglob('*') if path.is_file())

    def test_default_keeps_root_backup_without_prompt(self):
        backup = self.file('backup.bak', b'backup')
        self.file('instance/account.db')
        with patch('builtins.input', side_effect=AssertionError('unexpected prompt')):
            self.wipe()
        self.assertEqual(backup.read_bytes(), b'backup')
        self.assertFalse((self.root / 'instance').exists())

    def test_nested_backups_prompt_and_preserve_duplicate_names_and_case(self):
        self.file('instance/a/copy.bak', b'first')
        self.file('instance/b/copy.bak', b'second')
        self.file('instance/COPY.BAK', b'upper')
        self.file('instance/account.db')
        with patch('builtins.input', return_value=str(self.saved)) as prompt:
            self.wipe()
        prompt.assert_called_once()
        self.assertEqual(self.saved_contents(), [b'first', b'second', b'upper'])
        self.assertFalse((self.root / 'instance').exists())
        self.assertEqual(next(self.saved.iterdir()).stat().st_mode & 0o777, 0o700)

    def test_full_wipe_moves_root_and_nested_backups_without_overwrites(self):
        self.file('backup.bak', b'root backup')
        self.file('source/old.bak', b'source backup')
        self.saved.mkdir()
        existing = self.saved / 'backup.bak'
        existing.write_bytes(b'existing')
        self.wipe(dodostack=True, backup_dir=self.saved)
        self.assertFalse(self.root.exists())
        self.assertEqual(self.saved_contents(), [b'existing', b'root backup', b'source backup'])

    def test_cancel_or_eof_prevents_all_deletion(self):
        backup = self.file('instance/copy.bak')
        config = self.file('.env', b'EXAMPLE=value\n')
        for response in ('', EOFError()):
            with self.subTest(response=response):
                options = {'side_effect': response} if isinstance(response, Exception) else {'return_value': response}
                with patch('builtins.input', **options), self.assertRaises(ValueError):
                    self.wipe()
                self.assertTrue(backup.exists())
                self.assertTrue(config.exists())

    def test_destination_inside_any_deletion_path_rejected(self):
        backup = self.file('instance/copy.bak')
        for full, target in ((False, self.root / 'instance/saved'), (True, self.root / 'saved')):
            with self.subTest(full=full), self.assertRaises(ValueError):
                self.wipe(dodostack=full, backup_dir=target)
            self.assertTrue(backup.exists())
            self.assertFalse(target.exists())

    def test_move_failure_prevents_all_deletion(self):
        backup = self.file('instance/copy.bak')
        config = self.file('.env', b'EXAMPLE=value\n')
        with patch.object(data_wipe.shutil, 'move', side_effect=OSError('failure')):
            with self.assertRaises(OSError):
                self.wipe(backup_dir=self.saved)
        self.assertTrue(backup.exists())
        self.assertTrue(config.exists())

    def test_dry_run_never_prompts_moves_or_creates_destination(self):
        backup = self.file('instance/copy.bak')
        with patch('builtins.input', side_effect=AssertionError('unexpected prompt')):
            self.wipe(dry_run=True, dodostack=True, backup_dir=self.saved)
        self.assertTrue(backup.exists())
        self.assertFalse(self.saved.exists())

    def test_backup_symlink_aborts_before_deletion(self):
        target = self.base / 'outside.bak'
        target.write_bytes(b'outside')
        self.file('instance/account.db')
        (self.root / 'instance/link.bak').symlink_to(target)
        with self.assertRaises(ValueError):
            self.wipe(backup_dir=self.saved)
        self.assertTrue((self.root / 'instance/account.db').exists())
        self.assertEqual(target.read_bytes(), b'outside')

    def test_service_wipe_preserves_shared_data_and_standalone_backup(self):
        directory = self.root / 'services/example'
        directory.mkdir(parents=True)
        (directory / 'app.py').write_text('raise RuntimeError("must not import")\n')
        (directory / 'logo.png').write_bytes(b'fixture')
        (directory / 'service.json').write_text(json.dumps({
            'id': 'example', 'name': 'Example', 'description': 'Test service',
            'entrypoint': 'app:app', 'logo': 'logo.png',
            'backup': {'description': 'Test data', 'paths': [
                {'path': 'instance', 'kind': 'directory'},
                {'path': 'standalone.bak', 'kind': 'file'},
                {'path': 'uploads', 'kind': 'directory', 'env': 'EXAMPLE_UPLOADS'},
            ]},
        }))
        shared = self.file('instance/shared.db')
        standalone = self.file('services/example/standalone.bak')
        self.file('services/example/instance/snapshot.bak', b'service backup')
        self.file('services/example/instance/data.db')
        external = self.base / 'external'
        external.mkdir()
        (external / 'snapshot.bak').write_bytes(b'external backup')
        (external / 'data.bin').write_bytes(b'data')
        with patch.dict(os.environ, {'EXAMPLE_UPLOADS': str(external)}):
            self.wipe(service='example', backup_dir=self.saved)
        self.assertFalse(external.exists())
        self.assertTrue(shared.exists())
        self.assertTrue(standalone.exists())
        self.assertTrue((directory / 'service.json').exists())
        self.assertFalse((directory / 'instance').exists())
        self.assertEqual(self.saved_contents(), [b'external backup', b'service backup'])


if __name__ == '__main__':
    unittest.main()
