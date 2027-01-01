"""Service installs use temporary source trees, local Git and stubbed pip."""
import http.client
from html import unescape
from contextlib import redirect_stderr
import io
import json
import os
import re
import shutil
from pathlib import Path
import socket
import stat
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
import zipfile
from unittest.mock import patch
from urllib.parse import urlencode, urlsplit
from werkzeug.datastructures import FileStorage

from dodo.servicestore import ServiceStore, StoreError, UntrustedService
from dodo.services import discover_services, active_services
from dodo.updates import UpdateManager
from checks.workspace_fixture import copy_workspace


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='dodo-store-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.updates = UpdateManager(self.root)
        self.restarts = []
        self.updates.restart = lambda: self.restarts.append(self.updates.maintenance)
        self.store = ServiceStore(self.root, self.updates)

    def service(self, parent='builtin', name='example', **changes):
        package = self.root / parent / name
        package.mkdir(parents=True)
        (package / 'app.py').write_text('raise RuntimeError("Installer must never import apps")\n')
        (package / 'logo.png').write_bytes(b'png')
        data = dict(id='example', name='Example', description='A fixture service',
                    entrypoint='app:app', logo='logo.png')
        data.update(changes)
        (package / 'service.json').write_text(json.dumps(data))
        return package

    def install(self, kind='builtin', value='example'):
        self.assertTrue(self.updates.operation.acquire(False))
        self.store.install(kind, value)

    def test_subservice_installs_and_removes_with_package(self):
        self.service(subservices=[dict(id='chat', name='Chat', description='Chat only', logo='logo.png')])
        self.install()
        self.assertEqual(set(active_services(self.root)), {'example', 'chat'})
        self.assertEqual(set(self.store.catalog()[0]), {'example'})
        self.assertEqual(set(self.store.installations()), {'example'})
        self.assertFalse((self.root / 'services/chat').exists())
        self.updates.operation.acquire()
        self.store.activate('example', False)
        self.assertEqual(active_services(self.root), {})
        self.updates.operation.acquire()
        self.store.activate('example', True)
        self.assertEqual(set(active_services(self.root)), {'example', 'chat'})
        with patch.object(self.store, 'launch', side_effect=lambda target, args, **kw: target(*args)):
            self.store.start_remove('example', confirmed=True)
        self.assertEqual(active_services(self.root), {})
        self.assertEqual(self.store.installations(), {})

    def test_install_and_update_reject_subservice_id_conflicts(self):
        self.service('services', name='existing', id='existing', subservices=[
            dict(id='chat', name='Chat', description='Existing chat', logo='logo.png')])
        package = self.service('stage', id='chat')
        with self.assertRaisesRegex(StoreError, 'ID is already installed'):
            self.store.validate(package.parent)
        manifest = json.loads((package / 'service.json').read_text())
        manifest.update(id='example', subservices=[
            dict(id='existing', name='Duplicate', description='Conflict', logo='logo.png')])
        (package / 'service.json').write_text(json.dumps(manifest))
        with self.assertRaisesRegex(StoreError, 'ID is already installed'):
            self.store.validate(package.parent)
        manifest.update(id='existing', subservices=[
            dict(id='chat', name='Chat', description='Replacement chat', logo='logo.png')])
        (package / 'service.json').write_text(json.dumps(manifest))
        self.assertEqual(self.store.validate(package.parent, replacing='existing').id, 'existing')

    def test_readme_uses_catalog_and_installed_version_without_importing(self):
        bundled = self.service()
        (bundled / 'README.md').write_text('# Bundled guide')
        self.assertEqual(self.store.readme('example')[1:], ('# Bundled guide', '', False))
        installed = self.service('services')
        (installed / 'README.md').write_text('# Installed guide')
        self.assertEqual(self.store.readme('example')[1:], ('# Installed guide', '', True))
        (installed / 'README.md').unlink()
        self.assertIn('does not include', self.store.readme('example')[2])
        for value in ('../example', '/etc/passwd', 'unknown'):
            with self.assertRaises(StoreError):
                self.store.readme(value)

    def test_readme_rejects_links_special_files_encoding_and_oversize(self):
        package = self.service()
        readme = package / 'README.md'
        secret = self.root / 'private.txt'
        secret.write_text('private fixture')
        readme.symlink_to(secret)
        self.assertEqual(self.store.readme('example')[1], '')
        readme.unlink()
        os.link(secret, readme)
        self.assertEqual(self.store.readme('example')[1], '')
        readme.unlink()
        for body in (b'\xff', b'x' * (256 * 1024 + 1)):
            readme.write_bytes(body)
            self.assertEqual(self.store.readme('example')[1], '')
            self.assertIn('could not be displayed', self.store.readme('example')[2])
        readme.unlink()
        readme.mkdir()
        self.assertEqual(self.store.readme('example')[1], '')

    def test_readme_markdown_escapes_html_and_does_not_load_media(self):
        from dodo.pages import admin_service_readme
        service = discover_services(self.service().parent)['example']
        html = admin_service_readme(service,
            '# Guide\n\n<script>alert(1)</script>\n\n![Tracker](https://tracker.example/pixel)\n\n'
            '[Unsafe](javascript:alert%281%29) [Relative](../../secret) '
            '[Website](https://example.com)\n\n| A | B |\n|---|---|\n| 1 | 2 |',
            '', False, {}, 'fixture-token', username='owner')
        self.assertNotIn('<script>', html)
        self.assertNotIn('https://tracker.example', html)
        self.assertNotIn('href="../../secret"', html)
        self.assertNotIn('href="javascript:', html)
        self.assertIn('href="https://example.com"', html)
        self.assertIn('<table>', html)
        self.assertIn('Built-in version', html)

    def zip_upload(self, prefix=''):
        package = self.service()
        (package / '.env').write_text('PRIVATE=fixture')
        (package / 'instance').mkdir()
        (package / 'instance/private.txt').write_text('private')
        data = io.BytesIO()
        with zipfile.ZipFile(data, 'w') as archive:
            for path in package.rglob('*'):
                if path.is_file():
                    archive.write(path, prefix + path.relative_to(package).as_posix())
        data.seek(0)
        return FileStorage(stream=data, filename='service.zip')

    def test_zip_installs_root_and_wrapped_source_without_private_data(self):
        for prefix in ['', 'download-main/']:
            with self.subTest(prefix=prefix):
                upload = self.zip_upload(prefix)
                with patch.object(self.store, 'launch', side_effect=lambda target, args, **kw: target(*args)):
                    self.store.start_upload(upload, confirmed=True)
                target = self.root / 'services/example'
                self.assertEqual(sorted(p.name for p in target.iterdir()), ['app.py', 'logo.png', 'service.json'])
                self.assertEqual(self.store.installations()['example']['kind'], 'zip')
                self.assertEqual(self.store.check_service(discover_services(self.root / 'services')['example'],
                    self.store.installations()['example'], {})['status'], 'unknown')
                self.assertFalse(list(self.root.glob('.service-install-*')))
                self.assertFalse(self.updates.operation.locked())
                self.assertEqual(self.restarts[-1], True)
                shutil.rmtree(self.root / 'builtin')
                shutil.rmtree(self.root / 'services')

    def test_zip_rejects_unsafe_entries_and_cleans_failed_uploads(self):
        for name, mode in [('../escape', 0), ('/escape', 0), ('C:/escape', 0),
                           ('folder\\escape', 0), ('link', stat.S_IFLNK | 0o777),
                           ('pipe', stat.S_IFIFO | 0o600)]:
            with self.subTest(name=name):
                data = io.BytesIO()
                with zipfile.ZipFile(data, 'w') as archive:
                    entry = zipfile.ZipInfo(name)
                    entry.external_attr = mode << 16
                    archive.writestr(entry, 'payload')
                data.seek(0)
                with patch.object(self.store, 'launch', side_effect=lambda target, args, **kw: target(*args)):
                    self.store.start_upload(FileStorage(stream=data, filename='service.zip'), confirmed=True)
                self.assertIn('unsafe', self.store.snapshot()['message'])
                self.assertFalse(list(self.root.glob('.service-install-*')))
                self.assertFalse(self.updates.maintenance)
                self.assertFalse(self.updates.operation.locked())
        self.assertEqual(self.restarts, [])
        self.assertFalse((self.root / 'escape').exists())

    def test_zip_requires_acknowledgement_and_cleans_launch_failures(self):
        upload = self.zip_upload()
        with self.assertRaisesRegex(StoreError, 'trust'):
            self.store.start_upload(upload)
        with patch.object(self.store, 'launch', side_effect=RuntimeError('fixture')):
            with self.assertRaisesRegex(StoreError, 'could not start'):
                self.store.start_upload(upload, confirmed=True)
        self.assertFalse(list(self.root.glob('.service-install-*')))
        self.assertFalse(self.updates.operation.locked())
        self.assertFalse(self.updates.maintenance)

    def test_zip_limits_corruption_duplicate_and_conflicting_service(self):
        upload = self.zip_upload()
        for setting, limit in [('MAX_ARCHIVE_BYTES', 5), ('MAX_EXPANDED_BYTES', 5), ('MAX_ARCHIVE_ENTRIES', 1)]:
            upload.stream.seek(0)
            with patch('dodo.servicestore.' + setting, limit):
                with patch.object(self.store, 'launch', side_effect=lambda target, args, **kw: target(*args)):
                    try:
                        self.store.start_upload(upload, confirmed=True)
                    except StoreError:
                        self.assertEqual(setting, 'MAX_ARCHIVE_BYTES')
            self.assertFalse(list(self.root.glob('.service-install-*')))
            self.assertFalse(self.updates.operation.locked())
        for content in [b'not a zip', None]:
            if content is None:
                data = io.BytesIO()
                with zipfile.ZipFile(data, 'w') as archive:
                    archive.writestr('App.py', 'first')
                    archive.writestr('app.py', 'second')
                content = data.getvalue()
            with patch.object(self.store, 'launch', side_effect=lambda target, args, **kw: target(*args)):
                self.store.start_upload(FileStorage(stream=io.BytesIO(content), filename='bad.zip'), confirmed=True)
            self.assertFalse(self.updates.maintenance)
            self.assertFalse(list(self.root.glob('.service-install-*')))
        self.service('services')
        upload.stream.seek(0)
        with patch.object(self.store, 'launch', side_effect=lambda target, args, **kw: target(*args)):
            self.store.start_upload(upload, confirmed=True)
        self.assertIn('already installed', self.store.snapshot()['message'])
        self.assertEqual(self.restarts, [])

    def test_empty_workspace_and_builtin_copy_excludes_personal_data(self):
        self.assertEqual(self.store.catalog(), ({}, {}))
        package = self.service(backup={'description': 'Data', 'paths': [{'path': '/custom-data', 'kind': 'directory'}]})
        for name in ['instance/private.db', 'uploads/media.mp4', '.env', 'settings.json',
                     '.env.local', 'custom-data/value.txt', '__pycache__/compiled.pyc']:
            path = package / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text('private fixture')
        self.install()
        target = self.root / 'services/example'
        self.assertEqual(sorted(p.name for p in target.iterdir()), ['app.py', 'logo.png', 'service.json'])
        self.assertTrue((package / '.env').exists())
        self.assertEqual(self.restarts, [True])
        self.assertEqual(set(discover_services(self.root / 'services')), {'example'})
        self.assertIn('Installed Example', ServiceStore(self.root, self.updates).snapshot()['message'])
        self.assertFalse(list(self.root.glob('.service-install-*')))

    def test_requirements_run_in_shared_python_after_draining(self):
        package = self.service()
        (package / 'requirements.txt').write_text('-r ../../requirements.txt\n')
        (self.root / 'requirements.txt').write_text('# fixture\n')
        calls = []
        def run(args, *, cwd, timeout):
            calls.append(args)
            self.assertTrue(self.updates.maintenance)
            self.assertEqual(self.updates.active_requests, 0)
            self.assertEqual(Path(cwd).joinpath('../../requirements.txt').resolve(), self.root / 'requirements.txt')
            self.assertTrue(Path(args[-1]).is_file())
            self.assertFalse((self.root / 'services/example').exists())
        with patch.object(self.store, 'run', side_effect=run):
            self.install()
        self.assertEqual(calls[0][:4], [sys.executable, '-m', 'pip', 'install'])
        self.assertEqual(self.restarts, [True])

    def test_pip_preflight_failure_leaves_maintenance_and_does_not_publish(self):
        (self.service() / 'requirements.txt').write_text('fixture\n')
        with patch.object(self.store, 'run', side_effect=StoreError('Dependency installation failed.')):
            self.install()
        self.assertFalse((self.root / 'services/example').exists())
        self.assertEqual(self.restarts, [])
        self.assertFalse(self.updates.maintenance)
        self.assertIn('Dependency installation failed', self.store.snapshot()['message'])
        self.assertFalse(self.updates.operation.locked())

    def test_partial_pip_failure_restarts_previous_installation(self):
        (self.service() / 'requirements.txt').write_text('fixture\n')
        with patch.object(self.store, 'run', side_effect=[None, StoreError('Dependency install failed.')]):
            self.install()
        self.assertFalse((self.root / 'services/example').exists())
        self.assertEqual(self.restarts, [True])
        self.assertFalse(self.updates.operation.locked())
        fresh = ServiceStore(self.root, UpdateManager(self.root))
        self.assertIn('Dependency install failed', fresh.snapshot()['message'])
        self.assertFalse(fresh.updates.maintenance)

    def test_invalid_source_links_duplicates_and_commands_leave_existing_services(self):
        package = self.service()
        (package / 'bad.py').write_text('invalid python syntax\n')
        self.install()
        self.assertFalse(self.updates.maintenance)
        self.assertFalse((self.root / 'services/example').exists())
        (package / 'bad.py').unlink()
        (package / 'linked.py').symlink_to(package / 'app.py')
        self.install()
        self.assertIn('symbolic link', self.store.snapshot()['message'])
        (package / 'linked.py').unlink()
        self.service('services')
        self.install()
        self.assertIn('already installed', self.store.snapshot()['message'])
        self.assertEqual((self.root / 'services/example/app.py').read_text(), (package / 'app.py').read_text())
        data = json.loads((package / 'service.json').read_text())
        data.update(id='another', commands={'same': {'handler': 'app:command', 'help': 'Example'}})
        (package / 'service.json').write_text(json.dumps(data))
        active = self.root / 'services/example/service.json'
        installed = json.loads(active.read_text())
        installed['commands'] = data['commands']
        active.write_text(json.dumps(installed))
        self.install(value='another')
        self.assertIn('conflicts', self.store.snapshot()['message'])
        self.assertEqual(self.restarts, [])

    def test_input_validation_and_mutual_exclusion(self):
        self.service()
        for value in ['file:///tmp/repo', '/tmp/repo', 'git@github.com:org/repo',
                      'https://user:secret@example.com/repo', 'https://example.com/repo?q=secret',
                      'https://example.com/repo#main', '--upload-pack=bad']:
            with self.subTest(value=value), self.assertRaises(StoreError):
                self.store.start_install('git', value)
        with self.assertRaises(StoreError):
            self.store.start_install('builtin', '../example')
        self.updates.operation.acquire()
        try:
            with self.assertRaisesRegex(StoreError, 'already in progress'):
                self.store.start_install('builtin', 'example')
        finally:
            self.updates.operation.release()
        self.updates.restart = None
        with self.assertRaisesRegex(StoreError, 'server.py'):
            self.store.start_install('builtin', 'example')

    def test_catalog_exact_trusted_account_and_explicit_warning(self):
        (self.root / 'builtin').mkdir()
        (self.root / 'builtin/servicestore.json').write_text(json.dumps({
            'repositories': ['https://github.com/Trusted/notes.git', 'https://codeberg.org/other/notes.git'],
            'trusted_github_accounts': ['Trusted']}))
        for value in ['https://github.com/trusted/notes.git', 'https://GITHUB.COM/TRUSTED/notes']:
            self.assertTrue(self.store.trusted_repository(value))
        for value in ['https://github.com/trusted-evil/notes.git', 'https://github.com.evil.test/trusted/notes',
                      'https://gitlab.com/trusted/notes', 'https://github.com:444/trusted/notes',
                      'https://github.com/%74rusted/notes', 'https://github.com/trusted/notes/tree/main']:
            with self.subTest(value=value):
                self.assertFalse(self.store.trusted_repository(value))
                with patch('dodo.servicestore.Thread') as thread, self.assertRaises(UntrustedService):
                    self.store.start_install('git', value)
                thread.assert_not_called()
                self.assertFalse(self.updates.maintenance)
        with patch('dodo.servicestore.Thread') as thread:
            self.store.start_install('git', 'https://github.com/trusted/notes')
            self.assertTrue(self.updates.maintenance)
            thread.assert_called_once()
            self.assertEqual(thread.call_args.kwargs['args'], ('git', 'https://github.com/trusted/notes.git'))
        self.updates.operation.release()

    def test_disable_enable_preserves_files_and_backup_state(self):
        from dodo.data_backup import create_backup
        from dodo.data_restore import restore_backup
        package = self.service('services', backup={'description': 'Data', 'paths': [{'path': '/data', 'kind': 'directory'}]})
        (package / 'data').mkdir()
        data = package / 'data/value.txt'
        data.write_text('private data')
        self.updates.operation.acquire()
        self.store.activate('example', False)
        self.assertEqual(active_services(self.root), {})
        self.assertEqual(set(discover_services(self.root / 'services')), {'example'})
        archive = self.root / 'backup.bak'
        with redirect_stderr(io.StringIO()):
            create_backup(self.root, archive, config={})
        # A renamed package with the same ID must still accept its v2 data backup.
        package.rename(self.root / 'services/renamed')
        self.updates.operation.acquire()
        self.store.activate('example', True)
        self.assertEqual(set(active_services(self.root)), {'example'})
        data = self.root / 'services/renamed/data/value.txt'
        data.write_text('changed')
        with redirect_stderr(io.StringIO()):
            restore_backup(self.root, archive, config={})
        self.assertEqual(active_services(self.root), {})
        self.assertEqual(data.read_text(), 'private data')

    def test_remove_deletes_disabled_service_but_preserves_shared_and_external_data(self):
        package = self.service('services')
        (package / 'instance').mkdir()
        (package / 'instance/private.txt').write_text('service-local data')
        external = self.root / 'external.txt'
        external.write_text('external data')
        (package / 'external-link').symlink_to(external)
        shared = self.root / 'instance'
        shared.mkdir()
        (shared / 'accounts.sqlite3').write_text('shared account fixture')
        self.store.write_json(shared / 'service-settings.json', {'disabled': ['example', 'another']})
        self.store.record_installation('example', 'builtin', 'example', 'a' * 64)
        self.store.write_checks({'example': {'status': 'current'}, 'another': {'status': 'unknown'}}, 'fixture')
        self.updates.offline = True
        self.store.start_remove('example', confirmed=True)
        self.assertFalse(package.exists())
        self.assertEqual(external.read_text(), 'external data')
        self.assertEqual((shared / 'accounts.sqlite3').read_text(), 'shared account fixture')
        self.assertNotIn('example', self.store.installations())
        self.assertEqual(self.store.disabled(), {'another'})
        self.assertEqual(set(self.store.snapshot()['checks']), {'another'})
        self.assertEqual(self.restarts, [True])
        self.assertFalse(list(self.root.glob('.service-install-remove-*')))
        self.assertFalse(self.updates.operation.locked())

    def test_remove_requires_confirmation_and_installed_identity(self):
        package = self.service('services')
        self.updates.offline = True
        with self.assertRaises(StoreError):
            self.store.start_remove('example')
        with self.assertRaises(StoreError):
            self.store.start_remove('../example', confirmed=True)
        self.assertTrue(package.exists())
        self.assertEqual(self.restarts, [])
        self.assertFalse(self.updates.operation.locked())

    def test_remove_metadata_failure_restores_service_and_metadata(self):
        package = self.service('services')
        self.store.record_installation('example', 'builtin', 'example', 'a' * 64)
        previous = self.store.installations_file.read_bytes()
        self.updates.offline = True
        with patch.object(self.store, 'write_checks', side_effect=OSError('fixture')):
            self.store.start_remove('example', confirmed=True)
        self.assertTrue((package / 'app.py').is_file())
        self.assertEqual(self.store.installations_file.read_bytes(), previous)
        self.assertEqual(self.restarts, [])
        self.assertFalse(self.updates.maintenance)
        self.assertFalse(self.updates.operation.locked())
        self.assertFalse(list(self.root.glob('.service-install-remove-*')))

    def test_legacy_subsites_archive_restores_into_services(self):
        from dodo.data_backup import INDEX, FORMAT
        from dodo.data_restore import restore_backup
        package = self.service('services', backup={'description': 'Data', 'paths': [{'path': '/data', 'kind': 'directory'}]})
        (package / 'data').mkdir()
        data = package / 'data/value.txt'
        data.write_text('current')
        archive = self.root / 'legacy.bak'
        with zipfile.ZipFile(archive, 'w') as target:
            target.writestr(INDEX, json.dumps({'format': FORMAT, 'version': 1,
                'roots': [{'path': 'subsites/example/data', 'kind': 'directory', 'present': True}]}))
            target.writestr('subsites/example/data/', '')
            target.writestr('subsites/example/data/value.txt', 'legacy value')
        with redirect_stderr(io.StringIO()):
            restore_backup(self.root, archive, config={})
        self.assertEqual(data.read_text(), 'legacy value')
        self.assertFalse((self.root / 'subsites').exists())

    def test_restore_failure_rolls_back_existing_data(self):
        from dodo.data_backup import create_backup
        from dodo.data_restore import restore_backup
        package = self.service('services', backup={'description': 'Data', 'paths': [{'path': '/data', 'kind': 'directory'}]})
        (package / 'data').mkdir()
        data = package / 'data/value.txt'
        data.write_text('archived')
        shared = self.root / 'instance/marker.txt'
        shared.parent.mkdir()
        shared.write_text('archived shared state')
        archive = self.root / 'backup.bak'
        with redirect_stderr(io.StringIO()):
            create_backup(self.root, archive, config={})
        data.write_text('preserve on failure')
        shared.write_text('preserve shared state on failure')
        replace = os.replace
        def fail_install(source, target):
            if Path(source).name == 'data' and Path(target) == package / 'data':
                raise OSError('fixture installation failure')
            return replace(source, target)
        with patch('dodo.data_restore.os.replace', side_effect=fail_install), redirect_stderr(io.StringIO()):
            with self.assertRaises(OSError):
                restore_backup(self.root, archive, config={})
        self.assertEqual(data.read_text(), 'preserve on failure')
        self.assertEqual(shared.read_text(), 'preserve shared state on failure')

    def test_backup_captures_committed_wal_and_restore_removes_stale_sidecars(self):
        from dodo.data_backup import create_backup
        from dodo.data_restore import restore_backup
        package = self.service('services', backup={'description': 'Database', 'paths': [
            {'path': '/data.sqlite3', 'kind': 'sqlite'}]})
        database = package / 'data.sqlite3'
        archive = self.root / 'wal.bak'
        db = sqlite3.connect(database)
        try:
            db.execute('PRAGMA journal_mode=WAL')
            db.execute('CREATE TABLE records (body TEXT)')
            db.execute("INSERT INTO records VALUES ('committed WAL value')")
            db.commit()
            self.assertTrue(database.with_name('data.sqlite3-wal').exists())
            with redirect_stderr(io.StringIO()):
                create_backup(self.root, archive, config={})
        finally:
            db.close()
        with zipfile.ZipFile(archive) as source:
            self.assertFalse(any(name.endswith(('-wal', '-shm')) for name in source.namelist()))
        stale = database.with_name('data.sqlite3-wal')
        stale.write_bytes(b'stale sidecar fixture')
        with redirect_stderr(io.StringIO()):
            restore_backup(self.root, archive, config={})
        self.assertFalse(stale.exists())
        from contextlib import closing
        with closing(sqlite3.connect(database)) as restored:
            self.assertEqual(restored.execute('SELECT body FROM records').fetchall(), [('committed WAL value',)])

    def test_backup_restore_uses_installed_services_only(self):
        from dodo.data_backup import create_backup, INDEX
        from dodo.data_restore import restore_backup
        backup = {'description': 'Data', 'paths': [{'path': '/data', 'kind': 'directory'}]}
        package = self.service('services', backup=backup)
        self.service('builtin', name='not_installed', id='not-installed', backup=backup)
        (package / 'data').mkdir()
        data = package / 'data/value.txt'
        data.write_text('saved value')
        archive = self.root / 'backup.bak'
        with redirect_stderr(io.StringIO()):
            create_backup(self.root, archive, config={})
        with zipfile.ZipFile(archive) as source:
            index = json.loads(source.read(INDEX))
            self.assertEqual(set(index['services']), {'example'})
            self.assertIn('services/example/data/value.txt', source.namelist())
        data.write_text('changed')
        with redirect_stderr(io.StringIO()):
            restore_backup(self.root, archive, config={})
        self.assertEqual(data.read_text(), 'saved value')

    def test_real_git_checkout_canonical_package_and_duplicate_refusal(self):
        remote = self.service('remote', 'repo', id='9-git-example')
        def git(*args):
            subprocess.run(['git', *args], cwd=remote, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        git('init')
        git('add', '.')
        git('-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.invalid', 'commit', '-m', 'initial')
        run = self.store.run
        def local_clone(args, **kwargs):
            # Production permits HTTPS only. This isolated fixture explicitly enables local transport.
            args = list(args)
            args[1:1] = ['-c', 'protocol.file.allow=always']
            return run(args, **kwargs)
        with patch.object(self.store, 'run', side_effect=local_clone):
            self.install('git', str(remote))
            self.assertTrue((self.root / 'services/service_9_git_example/service.json').is_file())
            self.assertFalse((self.root / 'services/service_9_git_example/.git').exists())
            self.install('git', str(remote))
        self.assertIn('already installed', self.store.snapshot()['message'])
        self.assertEqual(self.restarts, [True])


class StoreHTTPTests(unittest.TestCase):
    def test_real_builtin_install_and_supervised_restart_from_empty_workspace(self):
        repo = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory(prefix='dodo-store-http-') as directory:
            root = Path(directory)
            copy_workspace(repo, root, activate=False)
            with socket.socket() as reservation:
                reservation.bind(('127.0.0.1', 0))
                port = reservation.getsockname()[1]
            env = {k: v for k, v in os.environ.items() if not k.startswith(('DODO_', '_DODO_'))
                   and k not in {'SOURCE', 'PYTHONPATH', 'DATABASE_URL', 'UPLOAD_FOLDER'}}
            env.update(DODO_HOST='127.0.0.1', DODO_PORT=str(port), DODO_SECRET_KEY='store-http-fixture')
            setup = subprocess.run([sys.executable, '-c', '''
import json, time, server
assert server.service_apps == {}
user = server.accounts.register('owner', 'strongfixturepassword', 'owner@example.com', birth_date='2000-01-01',
    first_name='Test', last_name='Fixture', dmail_local='owner', approved=True,
    terms_version=server.accounts.current_terms()['id'])
assert server.accounts.account(user['id'])['is_owner']
identity = server.HOST_ROUTES['localhost'][0]
value = server.accounts.issue(dict(sub=user['id'], name='owner', aud='server',
    ver=server.accounts.session_version(user['id']), exp=int(time.time())+600))
member = server.accounts.register('member', 'strongfixturepassword', 'member@example.com', birth_date='2000-01-01',
    first_name='Member', last_name='Fixture', dmail_local='member', approved=True,
    terms_version=server.accounts.current_terms()['id'])
member_value = server.accounts.issue(dict(sub=member['id'], name='member', aud='server',
    ver=server.accounts.session_version(member['id']), exp=int(time.time())+600))
print(json.dumps(dict(cookie=identity.main_session+'='+value, csrf=identity.csrf_token(value, 'workspace'),
    member_cookie=identity.main_session+'='+member_value, member_csrf=identity.csrf_token(member_value, 'workspace'))))
'''], cwd=root, env=env, capture_output=True, text=True, timeout=30)
            self.assertEqual(setup.returncode, 0, setup.stderr)
            credentials = json.loads(setup.stdout)
            def call(path, form=None, host='localhost', authenticated=True):
                client = http.client.HTTPConnection('127.0.0.1', port, timeout=3)
                try:
                    client.request('POST' if form else 'GET', path, body=urlencode(form) if form else None,
                                   headers={'Host': f'{host}:{port}', 'Cookie': credentials['cookie'] if authenticated else '',
                                            'Origin': f'http://{host}:{port}', 'Content-Type': 'application/x-www-form-urlencoded'})
                    response = client.getresponse()
                    return response.status, response.read(), dict(response.getheaders())
                finally:
                    client.close()
            with tempfile.TemporaryFile() as logs:
                process = subprocess.Popen([sys.executable, 'server.py'], cwd=root, env=env, stdout=logs, stderr=logs)
                def wait_for(predicate):
                    deadline = time.monotonic() + 30
                    while time.monotonic() < deadline and process.poll() is None:
                        try:
                            result = predicate()
                            if result:
                                return result
                        except OSError:
                            pass
                        time.sleep(.05)
                    logs.seek(0)
                    self.fail('Service installation timed out:\n' + logs.read().decode()[-4000:])
                try:
                    wait_for(lambda: b'Install DodoKey</button>' in call('/admin/servicestore')[1])
                    result = call('/admin/servicestore/install', {'csrf': credentials['csrf'],
                                     'source': 'builtin', 'service': 'dodokey'})
                    self.assertEqual(result[0], 303)
                    self.assertEqual(result[2]['Location'], '/admin/servicestore/maintenance')
                    self.assertEqual(call('/admin/servicestore/maintenance')[0], 503)
                    observed = []
                    def activated():
                        status, body, _ = call('/admin/servicestore')
                        observed.append(status)
                        return status == 200 and b'Installed DodoKey.' in body
                    wait_for(activated)
                    self.assertIn(503, observed)
                    self.assertTrue((root / 'services/dodokey/app.py').is_file())
                    self.assertFalse((root / 'builtin/dodokey/instance').exists())
                    self.assertEqual(call('/static/branding/dodokey.png')[0], 200)
                    wait_for(lambda: b'Up to date.' in call('/admin/servicestore')[1])
                    builtin = root / 'builtin/dodokey/app.py'
                    builtin.write_text(builtin.read_text() + '\n# Fixture upstream update\n')
                    result = call('/admin/servicestore/check', {'csrf': credentials['csrf']})
                    self.assertEqual(result[2]['Location'], '/admin/servicestore')
                    wait_for(lambda: b'A built-in update is available.' in call('/admin/servicestore')[1])
                    self.assertNotIn('Fixture upstream update', (root / 'services/dodokey/app.py').read_text())
                    body = call('/admin/servicestore')[1]
                    self.assertIn(b'aria-label="Update DodoKey"', body)
                    expected = json.loads((root / 'instance/service-updates.json').read_text())['services']['dodokey']['latest']
                    result = call('/admin/servicestore/update', {'csrf': credentials['csrf'], 'service': 'dodokey', 'version': expected})
                    self.assertEqual(result[2]['Location'], '/admin/servicestore/maintenance')
                    wait_for(lambda: b'Updated DodoKey.' in call('/admin/servicestore')[1])
                    wait_for(lambda: b'Up to date.' in call('/admin/servicestore')[1])
                    self.assertIn('Fixture upstream update', (root / 'services/dodokey/app.py').read_text())
                    result = call('/admin/servicestore/install', {'csrf': credentials['csrf'], 'source': 'builtin', 'service': 'dodomail'})
                    self.assertEqual(result[2]['Location'], '/admin/servicestore/maintenance')
                    wait_for(lambda: b'Installed DodoMail.' in call('/admin/servicestore')[1])
                    wait_for(lambda: b'type="submit">Check for updates</button>' in call('/admin/servicestore')[1])
                    for service in ('dodokey', 'dodomail'):
                        upstream = root / 'builtin' / service / 'app.py'
                        upstream.write_text(upstream.read_text() + '\n# Batch update fixture\n')
                    call('/admin/servicestore/check', {'csrf': credentials['csrf']})
                    body = wait_for(lambda: (lambda result: result[1] if b'Updates (2)' in result[1]
                        and b'type="submit">Update all</button>' in result[1] else None)(call('/admin/servicestore')))
                    versions = unescape(re.search(rb'name="versions" value="([^"]+)"', body).group(1).decode())
                    plan = re.search(rb'name="plan" value="([^"]+)"', body).group(1).decode()
                    result = call('/admin/servicestore/update-all', {'csrf': credentials['csrf'], 'versions': versions, 'plan': plan})
                    self.assertEqual(result[2]['Location'], '/admin/servicestore/maintenance')
                    body = wait_for(lambda: (lambda result: result[1] if result[0] == 200 and b'Updated 2 service(s).' in result[1]
                        else None)(call('/admin/servicestore')))
                    self.assertIn(b'Updates (0)', body)
                    self.assertNotIn(b'Update available', body)
                    for service in ('dodokey', 'dodomail'):
                        self.assertIn('Batch update fixture', (root / 'services' / service / 'app.py').read_text())
                    for action in ('toggle', 'update'):
                        self.assertEqual(call('/admin/servicestore/' + action)[2]['Location'], '/admin/servicestore')
                    status, _, headers = call('/', host='dodokey.localhost', authenticated=False)
                    self.assertEqual(status, 303)
                    authorize = urlsplit(headers['Location'])
                    self.assertEqual(authorize.path, '/auth/authorize')
                    self.assertIn('service=dodokey', authorize.query)
                    self.assertEqual(call('/login', authenticated=False)[0], 200)
                    vault = root / 'services/dodokey/instance/preserved.txt'
                    vault.parent.mkdir(exist_ok=True)
                    vault.write_text('keep this data')
                    for enabled, expected in [('no', 404), ('yes', 303)]:
                        result = call('/admin/servicestore/toggle', {'csrf': credentials['csrf'],
                                     'service': 'dodokey', 'enabled': enabled})
                        self.assertEqual(result[2]['Location'], '/admin/servicestore/maintenance')
                        wait_for(lambda: call('/admin/servicestore/maintenance')[0] == 303)
                        self.assertEqual(call('/', host='dodokey.localhost', authenticated=False)[0], expected)
                        home = call('/')[1]
                        self.assertEqual(b'dodokey.localhost' in home, enabled == 'yes')
                        self.assertEqual(vault.read_text(), 'keep this data')
                    body = call('/admin/servicestore')[1]
                    self.assertIn(b'action="/admin/servicestore/remove"', body)
                    self.assertIn(b'name="confirm_delete" value="yes" required', body)
                    result = call('/admin/servicestore/remove', {'csrf': 'invalid',
                                  'service': 'dodokey', 'confirm_delete': 'yes'})
                    self.assertEqual(result[0], 403)
                    self.assertTrue(vault.exists())
                    result = call('/admin/servicestore/remove', {'csrf': credentials['csrf'],
                                  'service': 'dodokey'})
                    self.assertEqual(result[2]['Location'], '/admin/servicestore')
                    self.assertTrue(vault.exists())
                    result = call('/admin/servicestore/remove', {'csrf': credentials['csrf'],
                                  'service': 'dodokey', 'confirm_delete': 'yes'})
                    self.assertEqual(result[2]['Location'], '/admin/servicestore/maintenance')
                    wait_for(lambda: b'Removed DodoKey' in call('/admin/servicestore')[1])
                    self.assertFalse((root / 'services/dodokey').exists())
                    self.assertTrue((root / 'builtin/dodokey/app.py').exists())
                    self.assertTrue((root / 'services/dodomail/app.py').exists())
                    page = call('/admin/servicestore')[1]
                    self.assertIn(b'Install from ZIP', page)
                    self.assertIn(b'enctype="multipart/form-data"', page)
                    archive_data = io.BytesIO()
                    with zipfile.ZipFile(archive_data, 'w') as archive:
                        archive.writestr('upload-main/service.json', json.dumps(dict(id='zip-example', name='ZIP Example',
                            description='Uploaded fixture', entrypoint='app:app', logo='logo.png',
                            backup={'description': 'Data', 'paths': [{'path': '/instance', 'kind': 'directory'}]})))
                        archive.writestr('upload-main/app.py', 'from dodo.framework import Application\napp = Application("zip-example")\n')
                        archive.writestr('upload-main/logo.png', b'png')
                        # Exercise the route-specific body allowance above the normal 1 MB cap.
                        archive.writestr('upload-main/asset.bin', b'x' * 1_100_000)
                        archive.writestr('upload-main/.env', 'PRIVATE=fixture\n')
                    def post_zip(cookie, csrf, confirm=True, service=None):
                        boundary = 'dodo-zip-fixture-boundary'
                        fields = dict(csrf=csrf, source='zip')
                        if service:
                            fields['service'] = service
                        if confirm:
                            fields['confirm_code'] = 'yes'
                        body = b''.join((f'--{boundary}\r\nContent-Disposition: form-data; name="{key}"\r\n\r\n{value}\r\n').encode()
                                        for key, value in fields.items())
                        body += (f'--{boundary}\r\nContent-Disposition: form-data; name="archive"; filename="service.zip"\r\n'
                                 'Content-Type: application/zip\r\n\r\n').encode() + archive_data.getvalue()
                        body += f'\r\n--{boundary}--\r\n'.encode()
                        client = http.client.HTTPConnection('127.0.0.1', port, timeout=5)
                        try:
                            client.request('POST', '/admin/servicestore/install', body=body,
                                headers={'Host': f'localhost:{port}', 'Cookie': cookie,
                                         'Origin': f'http://localhost:{port}',
                                         'Content-Type': f'multipart/form-data; boundary={boundary}'})
                            response = client.getresponse()
                            return response.status, response.read(), dict(response.getheaders())
                        finally:
                            client.close()
                    self.assertEqual(post_zip('', credentials['csrf'])[0], 303)
                    self.assertEqual(post_zip(credentials['member_cookie'], credentials['member_csrf'])[0], 403)
                    self.assertEqual(post_zip(credentials['cookie'], 'invalid')[0], 403)
                    result = post_zip(credentials['cookie'], credentials['csrf'], confirm=False)
                    self.assertEqual(result[2]['Location'], '/admin/servicestore')
                    self.assertFalse((root / 'services/zip_example').exists())
                    result = post_zip(credentials['cookie'], credentials['csrf'])
                    self.assertEqual(result[2]['Location'], '/admin/servicestore/maintenance')
                    wait_for(lambda: b'Installed ZIP Example.' in call('/admin/servicestore')[1])
                    self.assertTrue((root / 'services/zip_example/app.py').exists())
                    self.assertFalse((root / 'services/zip_example/.env').exists())
                    self.assertFalse(list(root.glob('.service-install-upload-*')))
                    self.assertEqual(json.loads((root / 'instance/service-installations.json').read_text())['zip-example']['kind'], 'zip')
                    self.assertIn(b'Update from ZIP', call('/admin/servicestore')[1])
                    data_file = root / 'services/zip_example/instance/preserved.txt'
                    data_file.parent.mkdir()
                    data_file.write_text('keep ZIP service data')
                    archive_data = io.BytesIO()
                    with zipfile.ZipFile(archive_data, 'w') as archive:
                        archive.writestr('service.json', (root / 'services/zip_example/service.json').read_bytes())
                        archive.writestr('app.py', 'from dodo.framework import Application\napp = Application("zip-example")\nUPDATED = True\n')
                        archive.writestr('logo.png', b'png')
                        archive.writestr('instance/preserved.txt', 'overwrite')
                    for cookie, csrf, status in [('', credentials['csrf'], 303),
                            (credentials['member_cookie'], credentials['member_csrf'], 403),
                            (credentials['cookie'], 'invalid', 403)]:
                        self.assertEqual(post_zip(cookie, csrf, service='zip-example')[0], status)
                    result = post_zip(credentials['cookie'], credentials['csrf'], service='zip-example')
                    self.assertEqual(result[2]['Location'], '/admin/servicestore/maintenance')
                    wait_for(lambda: b'Updated ZIP Example.' in call('/admin/servicestore')[1])
                    self.assertIn('UPDATED = True', (root / 'services/zip_example/app.py').read_text())
                    self.assertFalse((root / 'services/zip_example/asset.bin').exists())
                    self.assertEqual(data_file.read_text(), 'keep ZIP service data')
                    self.assertFalse(list(root.glob('.service-install-*')))
                    result = call('/admin/servicestore/toggle', {'csrf': credentials['csrf'],
                                  'service': 'zip-example', 'enabled': 'no'})
                    self.assertEqual(result[2]['Location'], '/admin/servicestore/maintenance')
                    wait_for(lambda: b'Disabled zip-example.' in call('/admin/servicestore')[1])
                    broken = root / 'builtin/crashing'
                    broken.mkdir()
                    (broken / 'service.json').write_text(json.dumps(dict(id='crashing', name='Crashing fixture',
                        description='Startup failure fixture', entrypoint='app:app', logo='logo.png')))
                    (broken / 'logo.png').write_bytes(b'png')
                    (broken / 'app.py').write_text("raise RuntimeError('startup-private-secret')\n")
                    result = call('/admin/servicestore/install', {'csrf': credentials['csrf'],
                                  'source': 'builtin', 'service': 'crashing'})
                    self.assertEqual(result[2]['Location'], '/admin/servicestore/maintenance')
                    error_message = b'Crashing fixture (crashing) failed to start and was automatically disabled'
                    wait_for(lambda: error_message in call('/admin/servicestore')[1])
                    failed = root / 'services/crashing'
                    personal = failed / 'instance/preserved.txt'
                    personal.parent.mkdir()
                    personal.write_text('keep this data')
                    good_source = 'from dodo.framework import Application\napp = Application("crashing")\n'
                    for code in ["import os\nos._exit(9)\n",
                                 good_source + 'def bind_host(**host):\n    raise SystemExit("startup-private-secret")\napp.bind_host = bind_host\n']:
                        (failed / 'app.py').write_text(code)
                        result = call('/admin/servicestore/toggle', {'csrf': credentials['csrf'],
                                      'service': 'crashing', 'enabled': 'yes'})
                        self.assertEqual(result[2]['Location'], '/admin/servicestore/maintenance')
                        body = wait_for(lambda: (lambda response: response[1] if response[0] == 200 and error_message in response[1]
                                                else None)(call('/admin/servicestore')))
                        self.assertNotIn(b'startup-private-secret', body)
                        self.assertEqual(set(json.loads((root / 'instance/service-settings.json').read_text())['disabled']),
                                         {'crashing', 'zip-example'})
                        self.assertEqual(call('/', host='crashing.localhost')[0], 404)
                        self.assertEqual(call('/')[0], 200)
                        self.assertEqual(personal.read_text(), 'keep this data')
                        self.assertIsNone(process.poll())
                        self.assertFalse((root / 'instance/service-startup.json').exists())
                    logs_text = (root / 'error_logs/server.log').read_text()
                    self.assertIn('Service startup failed service=crashing', logs_text)
                    self.assertNotIn('startup-private-secret', logs_text)
                    (failed / 'app.py').write_text(good_source)
                    call('/admin/servicestore/toggle', {'csrf': credentials['csrf'], 'service': 'crashing', 'enabled': 'yes'})
                    wait_for(lambda: b'Enabled crashing.' in call('/admin/servicestore')[1])
                    self.assertEqual(call('/', host='crashing.localhost', authenticated=False)[0], 303)
                    self.assertEqual(json.loads((root / 'instance/service-settings.json').read_text())['disabled'], ['zip-example'])
                    self.assertEqual(personal.read_text(), 'keep this data')
                finally:
                    process.terminate()
                    process.wait(timeout=20)


if __name__ == '__main__':
    unittest.main()
