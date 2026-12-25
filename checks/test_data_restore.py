"""Missing-service restore uses synthetic archives and temporary data only."""
from contextlib import redirect_stderr
import io
import json
from pathlib import Path
import stat
import tempfile
import unittest
import zipfile

from dodo.data_backup import FORMAT, INDEX
from dodo.data_restore import restore_backup


class MissingServiceRestoreTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='dodo-restore-missing-')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.archive = self.root / 'archive.bak'
        self.shared = self.root / 'instance/marker.txt'
        self.shared.parent.mkdir()
        self.shared.write_text('current shared state')

    def installed_service(self):
        package = self.root / 'services/renamed'
        package.mkdir(parents=True)
        (package / 'app.py').write_text('raise RuntimeError("Restore must not import apps")\n')
        (package / 'logo.png').write_bytes(b'png')
        (package / 'service.json').write_text(json.dumps(dict(id='kept', name='Kept', description='Fixture',
            entrypoint='app:app', logo='logo.png', backup=dict(description='Fixture data',
            paths=[dict(path='/data', kind='directory')]))))
        (package / 'data').mkdir()
        data = package / 'data/value.txt'
        data.write_text('current service state')
        return data

    def metadata(self):
        return dict(format=FORMAT, version=2,
            roots=[dict(path='instance', kind='directory', present=True)],
            services={'missing': {'/data': dict(kind='directory', present=True),
                                  '/.env': dict(kind='file', present=True),
                                  '/absent.sqlite3': dict(kind='sqlite', present=False)}})

    def write_archive(self, metadata, extra=()):
        with zipfile.ZipFile(self.archive, 'w') as archive:
            archive.writestr(INDEX, json.dumps(metadata))
            archive.writestr('instance/', '')
            archive.writestr('instance/marker.txt', 'archived shared state')
            archive.writestr('services/missing/data/', '')
            archive.writestr('services/missing/data/value.txt', 'unavailable service state')
            archive.writestr('services/missing/.env', b'\xff')
            for name, content in extra:
                archive.writestr(name, content)

    def test_v2_restores_shared_and_installed_data_skips_missing_service(self):
        data = self.installed_service()
        metadata = self.metadata()
        metadata['services']['kept'] = {'/data': dict(kind='directory', present=True)}
        self.write_archive(metadata, [('services/kept/data/', ''), ('services/kept/data/value.txt', 'archived service state')])
        original_archive = self.archive.read_bytes()
        output = io.StringIO()
        with redirect_stderr(output):
            self.assertEqual(restore_backup(self.root, self.archive, config={}), 2)
        self.assertEqual(data.read_text(), 'archived service state')
        self.assertEqual(self.shared.read_text(), 'archived shared state')
        self.assertFalse((self.root / 'services/missing').exists())
        self.assertEqual(self.archive.read_bytes(), original_archive)
        self.assertEqual(output.getvalue().count('Skipping unavailable service data: missing'), 1)

    def test_v2_with_no_installed_services_restores_shared_data(self):
        self.write_archive(self.metadata())
        with redirect_stderr(io.StringIO()):
            self.assertEqual(restore_backup(self.root, self.archive), 1)
        self.assertEqual(self.shared.read_text(), 'archived shared state')
        self.assertFalse((self.root / 'services').exists())

    def test_legacy_service_paths_are_skipped_when_package_is_missing(self):
        for prefix in ('services', 'subsites'):
            with self.subTest(prefix=prefix):
                metadata = dict(format=FORMAT, version=1, roots=[
                    dict(path='instance', kind='directory', present=True),
                    dict(path=f'{prefix}/missing/data', kind='directory', present=True)])
                with zipfile.ZipFile(self.archive, 'w') as archive:
                    archive.writestr(INDEX, json.dumps(metadata))
                    archive.writestr('instance/', '')
                    archive.writestr('instance/marker.txt', prefix + ' restored')
                    archive.writestr(f'{prefix}/missing/data/', '')
                    archive.writestr(f'{prefix}/missing/data/value.txt', 'skipped')
                with redirect_stderr(io.StringIO()):
                    self.assertEqual(restore_backup(self.root, self.archive, config={}), 1)
                self.assertEqual(self.shared.read_text(), prefix + ' restored')
                self.assertFalse((self.root / prefix).exists())

    def test_invalid_missing_service_metadata_still_rejects_archive(self):
        cases = []
        for relative in ('/../data', '//data', '/data/../other', '/data\\file', '/C:/file'):
            metadata = self.metadata()
            metadata['services']['missing'] = {relative: dict(kind='directory', present=False)}
            cases.append(metadata)
        for settings in (dict(kind='unknown', present=False), dict(kind=[], present=False),
                         dict(kind='directory', present='yes')):
            metadata = self.metadata()
            metadata['services']['missing']['/data'] = settings
            cases.append(metadata)
        metadata = self.metadata()
        metadata['services']['../missing'] = metadata['services'].pop('missing')
        cases.append(metadata)
        metadata = self.metadata()
        metadata['services']['missing']['/data/nested'] = dict(kind='directory', present=False)
        cases.append(metadata)
        for metadata in cases:
            with self.subTest(metadata=metadata), redirect_stderr(io.StringIO()):
                self.write_archive(metadata)
                with self.assertRaises(ValueError):
                    restore_backup(self.root, self.archive, config={})
                self.assertEqual(self.shared.read_text(), 'current shared state')

    def test_unsafe_or_undeclared_members_are_not_hidden_by_skipping_service(self):
        link = zipfile.ZipInfo('services/missing/data/link')
        link.external_attr = (stat.S_IFLNK | 0o777) << 16
        for name in ('services/missing/data/../escape', 'services/missing/undeclared.txt', link):
            with self.subTest(name=name), redirect_stderr(io.StringIO()):
                self.write_archive(self.metadata(), [(name, 'unsafe')])
                with self.assertRaises(ValueError):
                    restore_backup(self.root, self.archive, config={})
                self.assertEqual(self.shared.read_text(), 'current shared state')
                self.assertFalse((self.root / 'services').exists())

    def test_installed_service_with_undeclared_path_is_not_skipped(self):
        data = self.installed_service()
        metadata = self.metadata()
        metadata['services']['kept'] = {'/other': dict(kind='directory', present=False)}
        self.write_archive(metadata)
        with redirect_stderr(io.StringIO()), self.assertRaises(ValueError):
            restore_backup(self.root, self.archive, config={})
        self.assertEqual(self.shared.read_text(), 'current shared state')
        self.assertEqual(data.read_text(), 'current service state')

    def test_legacy_undeclared_data_for_installed_package_is_rejected(self):
        data = self.installed_service()
        metadata = dict(format=FORMAT, version=1, roots=[
            dict(path='services/renamed/other', kind='directory', present=False)])
        with zipfile.ZipFile(self.archive, 'w') as archive:
            archive.writestr(INDEX, json.dumps(metadata))
        with redirect_stderr(io.StringIO()), self.assertRaises(ValueError):
            restore_backup(self.root, self.archive, config={})
        self.assertEqual(data.read_text(), 'current service state')

    def test_installed_service_with_empty_backup_schema_is_not_missing(self):
        data = self.installed_service()
        manifest = data.parent.parent / 'service.json'
        settings = json.loads(manifest.read_text())
        settings['backup']['paths'] = []
        manifest.write_text(json.dumps(settings))
        metadata = self.metadata()
        metadata['services']['kept'] = {'/data': dict(kind='directory', present=False)}
        self.write_archive(metadata)
        with redirect_stderr(io.StringIO()), self.assertRaises(ValueError):
            restore_backup(self.root, self.archive, config={})
        self.assertEqual(self.shared.read_text(), 'current shared state')
        self.assertEqual(data.read_text(), 'current service state')
