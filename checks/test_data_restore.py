"""Missing-service restore uses synthetic archives and temporary data only."""
from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import stat
import tempfile
import unittest
import zipfile
from unittest.mock import patch

from dotenv import dotenv_values

from dodo.data_backup import FORMAT, INDEX
from dodo.data_restore import main, restore_backup


class TLSRestoreTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='dodo-restore-tls-')
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name).resolve()
        self.root = self.folder / 'workspace'
        self.root.mkdir()
        self.archive = self.folder / 'archive.bak'
        self.addCleanup(patch.stopall)
        patch.dict(os.environ, {}, clear=True).start()

    def write_archive(self, *, embedded=False, missing_service=False, env=None):
        roots = [dict(path='.env', kind='file', present=True),
                 dict(path='instance', kind='directory', present=True),
                 dict(path='__tls__/certificate.pem', kind='file', present=not embedded),
                 dict(path='__tls__/private-key.pem', kind='file', present=not embedded)]
        prefix = 'instance/lego/certificates/dodo.duckdns.org' if embedded else '/old/installation/tls'
        env = env or (f"# Restored configuration\r\nDODO_HTTPS=true\r\nDODO_PORT=8000\r\n"
                      f"export DODO_TLS_CERT_FILE='{prefix}.crt'\r\nDODO_TLS_KEY_FILE='{prefix}.key'\r\n")
        metadata = dict(format=FORMAT, version=2, roots=roots, services={})
        if missing_service:
            metadata['services']['minecraft'] = {'/.env': dict(kind='file', present=True)}
        with zipfile.ZipFile(self.archive, 'w') as archive:
            archive.writestr(INDEX, json.dumps(metadata))
            archive.writestr('.env', env)
            archive.writestr('instance/marker.txt', 'restored state')
            archive.writestr('instance/setup-duckdns-token', 'fixture-secret')
            if embedded:
                archive.writestr(prefix + '.crt', 'fixture-certificate')
                archive.writestr(prefix + '.key', 'fixture-private-key')
            else:
                archive.writestr('__tls__/certificate.pem', 'fixture-certificate')
                archive.writestr('__tls__/private-key.pem', 'fixture-private-key')
            if missing_service:
                archive.writestr('services/minecraft/.env', b'\xff')

    def test_unconfigured_restore_recovers_external_tls_and_skips_unavailable_service(self):
        self.write_archive(missing_service=True)
        original = self.archive.read_bytes()
        with redirect_stderr(io.StringIO()) as output:
            self.assertEqual(restore_backup(self.root, self.archive), 4)
        values = dotenv_values(self.root / '.env')
        self.assertEqual(values['DODO_TLS_CERT_FILE'], '.setup-tls/certificate.pem')
        self.assertEqual(values['DODO_TLS_KEY_FILE'], '.setup-tls/private-key.pem')
        self.assertEqual(values['DODO_PORT'], '8000')
        self.assertEqual((self.root / values['DODO_TLS_CERT_FILE']).read_text(), 'fixture-certificate')
        key = self.root / values['DODO_TLS_KEY_FILE']
        self.assertEqual(key.read_text(), 'fixture-private-key')
        self.assertEqual((self.root / 'instance/setup-duckdns-token').read_text(), 'fixture-secret')
        self.assertIn('Skipping unavailable service data: minecraft', output.getvalue())
        self.assertFalse((self.root / 'services/minecraft').exists())
        self.assertEqual(self.archive.read_bytes(), original)
        self.assertIn(b'# Restored configuration\r\n', (self.root / '.env').read_bytes())
        if os.name != 'nt':
            self.assertEqual(key.stat().st_mode & 0o777, 0o600)

    def test_deduplicated_tls_keeps_managed_lego_paths_after_cross_machine_restore(self):
        for prefix in ('/old/checkout/', 'C:\\old\\checkout\\'):
            with self.subTest(prefix=prefix):
                archived_path = prefix + 'instance/lego/certificates/dodo.duckdns.org'
                self.write_archive(embedded=True, env=f"DODO_HTTPS=true\nDODO_TLS_CERT_FILE='{archived_path}.crt'\nDODO_TLS_KEY_FILE='{archived_path}.key'\n")
                (self.root / '.env').unlink(missing_ok=True)
                with redirect_stderr(io.StringIO()):
                    self.assertEqual(restore_backup(self.root, self.archive), 2)
                values = dotenv_values(self.root / '.env')
                self.assertEqual(values['DODO_TLS_CERT_FILE'], 'instance/lego/certificates/dodo.duckdns.org.crt')
                self.assertEqual((self.root / values['DODO_TLS_KEY_FILE']).read_text(), 'fixture-private-key')

    def test_existing_missing_tls_settings_are_replaced_without_losing_other_settings(self):
        self.write_archive()
        (self.root / '.env').write_text('DODO_HTTPS=false\nDODO_TLS_CERT_FILE=\nDODO_TLS_KEY_FILE=\n')
        with redirect_stderr(io.StringIO()):
            restore_backup(self.root, self.archive)
        self.assertEqual(dotenv_values(self.root / '.env')['DODO_HTTPS'], 'true')

    def test_cli_restores_https_backup_without_preconfigured_tls(self):
        self.write_archive()
        with patch('dodo.data_restore.ROOT', self.root), redirect_stderr(io.StringIO()), \
                redirect_stdout(io.StringIO()) as output:
            self.assertEqual(main([str(self.archive)]), 0)
        self.assertIn('Restored 4 data locations', output.getvalue())
        self.assertTrue((self.root / '.setup-tls/private-key.pem').is_file())

    def test_missing_service_members_cannot_supply_a_relocated_tls_file(self):
        self.write_archive(embedded=True, missing_service=True,
                           env="DODO_TLS_CERT_FILE='/old/services/minecraft/.env'\n")
        with redirect_stderr(io.StringIO()), self.assertRaisesRegex(ValueError, 'Cannot locate a backed-up TLS file'):
            restore_backup(self.root, self.archive)
        self.assertFalse((self.root / '.env').exists())
        self.assertFalse((self.root / 'services').exists())

    def test_explicit_destinations_retain_archived_configuration_guard(self):
        self.write_archive()
        local = f"DODO_TLS_CERT_FILE='{self.folder / 'local.crt'}'\nDODO_TLS_KEY_FILE='{self.folder / 'local.key'}'\n"
        (self.root / '.env').write_text(local)
        with redirect_stderr(io.StringIO()), self.assertRaisesRegex(ValueError, 'Archived settings change'):
            restore_backup(self.root, self.archive)
        self.assertEqual((self.root / '.env').read_text(), local)
        self.assertFalse((self.folder / 'local.crt').exists())
        self.assertFalse((self.root / '.setup-tls').exists())

    def test_relocated_tls_and_dotenv_roll_back_together_on_install_failure(self):
        self.write_archive()
        original = 'DODO_PORT=9000\n'
        (self.root / '.env').write_text(original)
        (self.root / 'instance').mkdir()
        (self.root / 'instance/marker.txt').write_text('current state')
        replace = os.replace
        def fail_key(source, target):
            if Path(target) == self.root / '.setup-tls/private-key.pem':
                raise OSError('fixture install failure')
            return replace(source, target)
        with patch('dodo.data_restore.os.replace', side_effect=fail_key), redirect_stderr(io.StringIO()):
            with self.assertRaisesRegex(OSError, 'fixture install failure'):
                restore_backup(self.root, self.archive)
        self.assertEqual((self.root / '.env').read_text(), original)
        self.assertEqual((self.root / 'instance/marker.txt').read_text(), 'current state')
        self.assertFalse((self.root / '.setup-tls/certificate.pem').exists())

    @unittest.skipIf(os.name == 'nt', 'POSIX symlink fixture')
    def test_symlinked_tls_destination_is_rejected_before_replacing_data(self):
        self.write_archive()
        outside = self.folder / 'outside'
        outside.mkdir()
        (self.root / '.setup-tls').symlink_to(outside, target_is_directory=True)
        with redirect_stderr(io.StringIO()), self.assertRaisesRegex(ValueError, 'Symbolic links'):
            restore_backup(self.root, self.archive)
        self.assertFalse((self.root / '.env').exists())
        self.assertEqual(list(outside.iterdir()), [])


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
