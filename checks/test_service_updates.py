"""Read-only service checks use temporary sources and local Git, never a network."""
import json
import io
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
import zipfile
from unittest.mock import patch
from werkzeug.datastructures import FileStorage

from dodo.servicestore import ServiceStore, StoreError, UntrustedService, UntrustedUpdates, source_revision
from dodo.services import discover_services, active_services
from dodo.updates import UpdateManager


class ServiceUpdateTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='dodo-service-updates-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.updates = UpdateManager(self.root)
        self.updates.restart = lambda: None
        self.store = ServiceStore(self.root, self.updates)

    def service(self, parent='builtin', name='example', **changes):
        package = self.root / parent / name
        package.mkdir(parents=True)
        (package / 'app.py').write_text('raise RuntimeError("Checks must not import service apps")\n')
        (package / 'logo.png').write_bytes(b'png')
        data = dict(id=name, name=name.title(), description='Fixture service', entrypoint='app:app', logo='logo.png',
                    backup={'description': 'Data', 'paths': [{'path': '/custom-data', 'kind': 'directory'}]})
        data.update(changes)
        (package / 'service.json').write_text(json.dumps(data))
        return package

    def install_builtin(self, name='example'):
        self.updates.operation.acquire()
        self.store.install('builtin', name)
        self.assertTrue((self.root / 'services' / name).is_dir())
        # Model the fresh worker that the production install restarts into.
        self.updates.stopped.clear()
        self.updates.maintenance = False

    def zip_upload(self, package, prefix='download-main/'):
        data = io.BytesIO()
        with zipfile.ZipFile(data, 'w') as archive:
            for path in package.rglob('*'):
                if path.is_file():
                    archive.write(path, prefix + path.relative_to(package).as_posix())
        data.seek(0)
        return FileStorage(stream=data, filename='service.zip')

    def install_zip(self):
        source = self.service()
        (source / 'removed.py').write_text('OLD = True\n')
        with patch.object(self.store, 'launch', side_effect=lambda target, args, **kw: target(*args)):
            self.store.start_upload(self.zip_upload(source), confirmed=True)
        self.updates.stopped.clear()
        self.updates.maintenance = False
        return source

    def test_zip_update_preserves_data_settings_and_cleans_before_restart(self):
        source = self.install_zip()
        installed = self.root / 'services/example'
        (installed / 'custom-data').mkdir()
        (installed / 'custom-data/value.txt').write_text('keep')
        (installed / '.env').write_text('PRIVATE=keep\n')
        settings = self.root / 'instance/service-settings.json'
        settings.write_text(json.dumps({'disabled': ['example']}))
        (source / 'removed.py').unlink()
        (source / 'app.py').write_text('UPDATED = True\n')
        (source / '.env').write_text('PRIVATE=overwrite\n')
        def restart():
            self.assertFalse(list(self.root.glob('.service-install-*')))
            self.assertEqual((installed / 'app.py').read_text(), 'UPDATED = True\n')
        self.updates.restart = restart
        with patch.object(self.store, 'launch', side_effect=lambda target, args, **kw: target(*args)):
            self.store.start_upload(self.zip_upload(source, ''), confirmed=True, service_id='example')
        self.assertIn('Updated Example.', json.loads(self.store.status_file.read_text())['message'])
        self.assertFalse((installed / 'removed.py').exists())
        self.assertEqual((installed / 'custom-data/value.txt').read_text(), 'keep')
        self.assertEqual((installed / '.env').read_text(), 'PRIVATE=keep\n')
        self.assertEqual(json.loads(settings.read_text()), {'disabled': ['example']})
        metadata = self.store.installations()['example']
        self.assertEqual(metadata['kind'], 'zip')
        self.assertEqual(metadata['revision'], source_revision(discover_services(installed.parent)['example']))
        self.assertFalse(self.updates.operation.locked())

    def test_zip_update_rejects_wrong_identity_data_changes_and_rolls_back(self):
        source = self.install_zip()
        original = (source / 'service.json').read_text()
        installed = self.root / 'services/example'
        before = source_revision(discover_services(installed.parent)['example'])
        metadata = self.store.installations()
        for change in ({'id': 'another'}, {'backup': {'description': 'Changed', 'paths': [
                {'path': '/different-data', 'kind': 'directory'}]}}, {}):
            with self.subTest(change=change):
                manifest = json.loads(original)
                manifest.update(change)
                (source / 'service.json').write_text(json.dumps(manifest))
                (source / 'app.py').write_text('UPDATED = True\n')
                with patch.object(self.store, 'launch', side_effect=lambda target, args, **kw: target(*args)):
                    if change:
                        self.store.start_upload(self.zip_upload(source), confirmed=True, service_id='example')
                    else:
                        with patch.object(self.store, 'save_result', side_effect=[OSError(), None]):
                            self.store.start_upload(self.zip_upload(source), confirmed=True, service_id='example')
                self.assertEqual(source_revision(discover_services(installed.parent)['example']), before)
                self.assertEqual(self.store.installations(), metadata)
                self.assertFalse(list(self.root.glob('.service-install-*')))
                self.assertFalse(self.updates.maintenance)
                self.assertFalse(self.updates.operation.locked())

    def test_zip_update_requires_confirmation_and_installed_zip_target(self):
        source = self.install_zip()
        for service_id, confirmed in [('example', False), ('missing', True)]:
            with self.assertRaises(StoreError):
                self.store.start_upload(self.zip_upload(source), confirmed=confirmed, service_id=service_id)
        self.store.record_installation('example', 'builtin', 'example', '')
        with self.assertRaises(StoreError):
            self.store.start_upload(self.zip_upload(source), confirmed=True, service_id='example')
        self.assertFalse(self.updates.operation.locked())

    def test_builtin_versions_persist_and_ignore_private_data(self):
        source = self.service()
        self.install_builtin()
        original = self.store.installations()['example']['revision']
        self.assertEqual(len(original), 64)
        installed = self.root / 'services/example'
        for package in [source, installed]:
            for name in ['instance/private.db', 'custom-data/value.txt', 'uploads/media.mp4', '.env', '__pycache__/bad.pyc']:
                path = package / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b'private fixture')
        with patch.object(self.store, 'run', side_effect=AssertionError('No subprocess for built-in checks')):
            self.assertTrue(self.store.check())
        self.assertEqual(self.store.snapshot()['checks']['example']['status'], 'current')
        # Source hashes use the same exclusions as installation, even on legacy installs.
        self.assertEqual(source_revision(discover_services(self.root / 'services')['example']), original)
        (source / 'app.py').write_text('raise RuntimeError("new source version")\n')
        self.store.check()
        status = self.store.snapshot()['checks']['example']
        self.assertEqual(status['status'], 'available')
        self.assertEqual(status['current'], original)
        self.assertNotEqual(status['latest'], original)
        self.assertIn('Checks must not import', (installed / 'app.py').read_text())
        self.assertEqual((installed / 'custom-data/value.txt').read_bytes(), b'private fixture')
        self.assertFalse(self.updates.maintenance)
        restored = ServiceStore(self.root, self.updates).snapshot()
        self.assertEqual(restored['checks'], self.store.snapshot()['checks'])
        self.assertNotEqual(restored['checked'], 'Never')

    def test_parent_update_adds_and_removes_bundled_subservice(self):
        source = self.service()
        self.install_builtin()
        for children in ([dict(id='chat', name='Chat', description='Bundled chat', logo='logo.png')], []):
            manifest = json.loads((source / 'service.json').read_text())
            manifest['subservices'] = children
            (source / 'service.json').write_text(json.dumps(manifest))
            self.store.check()
            version = self.store.snapshot()['checks']['example']['latest']
            with patch.object(self.store, 'launch', side_effect=lambda target, args, **kw: target(*args)):
                self.store.start_update('example', version)
            self.assertEqual('chat' in active_services(self.root), bool(children))
            self.assertEqual(set(self.store.snapshot()['checks']), {'example'})
            self.assertEqual(set(self.store.installations()), {'example'})
            self.updates.stopped.clear()
            self.updates.maintenance = False

    def test_legacy_builtin_and_unknown_sources_including_disabled_services(self):
        source = self.service()
        shutil.copytree(source, self.root / 'services/example')
        self.service('services', name='unknown')
        (self.root / 'instance').mkdir()
        (self.root / 'instance/service-settings.json').write_text(json.dumps({'disabled': ['example']}))
        self.store.check()
        checks = self.store.snapshot()['checks']
        self.assertEqual(checks['example']['status'], 'current')
        self.assertEqual(checks['unknown']['status'], 'unknown')
        (source / 'app.py').write_text('raise RuntimeError("changed source")\n')
        self.store.check()
        self.assertEqual(self.store.snapshot()['checks']['example']['status'], 'available')
        self.assertIn('original version was not recorded', self.store.snapshot()['checks']['example']['message'])

    def git(self, root, *args):
        return subprocess.check_output(['git', *args], cwd=root, text=True, stderr=subprocess.PIPE).strip()

    def remote(self):
        remote = self.service('remote')
        self.git(remote, 'init', '-b', 'main')
        self.git(remote, 'config', 'user.name', 'Fixture')
        self.git(remote, 'config', 'user.email', 'fixture@example.invalid')
        self.git(remote, 'add', '.')
        self.git(remote, 'commit', '-m', 'initial')
        return remote

    def local_git(self, remote):
        run = self.store.run
        def substitute(args, **kwargs):
            args = [str(remote) if item == 'https://git.example.invalid/owner/service.git' else item for item in args]
            args[1:1] = ['-c', 'protocol.file.allow=always']
            return run(args, **kwargs)
        return patch.object(self.store, 'run', side_effect=substitute)

    def test_git_install_records_commit_and_remote_checks_do_not_change_source(self):
        remote = self.remote()
        url = 'https://git.example.invalid/owner/service.git'
        old = self.git(remote, 'rev-parse', 'HEAD')
        with self.local_git(remote):
            self.updates.operation.acquire()
            self.store.install('git', url)
            self.updates.stopped.clear()
            self.updates.maintenance = False
            recorded = self.store.installations()['example']
            self.assertEqual({key: recorded[key] for key in ('kind', 'source', 'revision')}, dict(kind='git', source=url, revision=old))
            self.store.check()
            self.assertEqual(self.store.snapshot()['checks']['example']['status'], 'current')
            (remote / 'app.py').write_text('raise RuntimeError("new Git source")\n')
            self.git(remote, 'add', '.')
            self.git(remote, 'commit', '-m', 'update')
            latest = self.git(remote, 'rev-parse', 'HEAD')
            self.store.check()
        check = self.store.snapshot()['checks']['example']
        self.assertEqual((check['status'], check['current'], check['latest']), ('available', old, latest))
        self.assertIn('Checks must not import', (self.root / 'services/example/app.py').read_text())
        self.assertFalse((self.root / 'services/example/.git').exists())
        self.assertFalse(self.updates.maintenance)

    def test_legacy_git_source_association_compares_content_and_verifies_identity(self):
        remote = self.remote()
        installed = self.root / 'services/example'
        shutil.copytree(remote, installed, ignore=shutil.ignore_patterns('.git'))
        url = 'https://git.example.invalid/owner/service.git'
        with self.local_git(remote), patch.object(self.store, 'start_check'):
            self.store.set_source('example', 'git', url)
            self.assertEqual(self.store.installations()['example']['revision'], '')
            self.store.check()
            self.assertEqual(self.store.snapshot()['checks']['example']['status'], 'current')
            self.assertEqual(self.store.installations()['example']['revision'], self.git(remote, 'rev-parse', 'HEAD'))
            # Unknown installed versions cannot be labelled current simply by linking a repo.
            (installed / 'app.py').write_text('raise RuntimeError("older or locally edited")\n')
            self.store.record_installation('example', 'git', url, '')
            self.store.check()
            self.assertEqual(self.store.snapshot()['checks']['example']['status'], 'available')
            self.assertEqual(self.store.installations()['example']['revision'], '')
            data = json.loads((remote / 'service.json').read_text())
            data['id'] = 'another-service'
            (remote / 'service.json').write_text(json.dumps(data))
            self.git(remote, 'add', '.')
            self.git(remote, 'commit', '-m', 'wrong service')
            self.store.check()
            self.assertEqual(self.store.snapshot()['checks']['example']['status'], 'error')
        self.assertFalse(list(self.root.glob('.service-install-check-*')))

    def test_failure_is_isolated_safe_and_clears_previous_update(self):
        self.service('services')
        self.store.record_installation('example', 'git', 'https://git.example.invalid/owner/service.git', 'a' * 40)
        source = self.service(name='second')
        shutil.copytree(source, self.root / 'services/second')
        with patch.object(self.store, 'run', side_effect=OSError('private command output')):
            with self.assertLogs('dodo.servicestore', level='WARNING') as logs:
                self.store.check()
        checks = self.store.snapshot()['checks']
        self.assertEqual(checks['example']['status'], 'error')
        self.assertEqual(checks['second']['status'], 'current')
        self.assertNotIn('private command output', ' '.join(logs.output))
        self.assertFalse(self.updates.operation.locked())
        self.assertFalse(self.store.snapshot()['checking'])
        self.assertFalse(self.updates.maintenance)

    def test_periodic_startup_check_and_operation_lock(self):
        self.updates.operation.acquire()
        try:
            self.assertFalse(self.store.check())
            with self.assertRaises(StoreError):
                self.store.start_check()
            with self.assertRaises(StoreError):
                self.store.set_source('missing', 'git', 'https://example.invalid/repo.git')
        finally:
            self.updates.operation.release()
        with patch.object(self.store, 'check', return_value=True) as check, patch.object(
                self.updates.stopped, 'wait', side_effect=[False, True]) as wait:
            self.store.start()
            self.store.check_thread.join(timeout=2)
            self.assertFalse(self.store.check_thread.is_alive())
            self.assertEqual(check.call_count, 2)
            wait.assert_called_with(self.store.interval)

    def test_failed_installation_does_not_leave_false_version_metadata(self):
        self.service()
        self.updates.operation.acquire()
        with patch.object(self.store, 'save_result', side_effect=[OSError('private fixture detail'), None]):
            self.store.install('builtin', 'example')
        self.assertEqual(self.store.installations(), {})
        self.assertFalse((self.root / 'services/example').exists())
        self.assertFalse(self.updates.maintenance)
        self.assertNotIn('private fixture detail', self.store.snapshot()['message'])

    def apply_service_update(self, service_id='example'):
        service = discover_services(self.root / 'services')[service_id]
        source = self.store.installations().get(service_id, dict(kind='builtin', source=service_id, revision=''))
        check = self.store.snapshot()['checks'][service_id]
        self.assertTrue(self.updates.operation.acquire(False))
        self.store.apply_update(service, source, check['latest'], check['installed_fingerprint'])

    def test_update_staging_is_removed_before_process_restart(self):
        source = self.service()
        self.install_builtin()
        (source / 'app.py').write_text('UPDATED = True\n')
        self.store.check()
        def restart():
            self.assertEqual(list(self.root.glob('.service-install-update-*')), [])
            self.assertEqual((self.root / 'services/example/app.py').read_text(), 'UPDATED = True\n')
            raise SystemExit(75)  # Simulate the worker exiting at restart.
        self.updates.restart = restart
        with self.assertRaises(SystemExit):
            self.apply_service_update()
        self.assertEqual(list(self.root.glob('.service-install-update-*')), [])

    def test_restart_failure_keeps_committed_source_without_lost_rollback(self):
        source = self.service()
        self.install_builtin()
        (source / 'app.py').write_text('UPDATED = True\n')
        self.store.check()
        with patch.object(self.updates, 'restart', side_effect=RuntimeError('private failure')):
            self.apply_service_update()
        self.assertEqual((self.root / 'services/example/app.py').read_text(), 'UPDATED = True\n')
        self.assertEqual(list(self.root.glob('.service-install-update-*')), [])
        self.assertTrue(self.updates.maintenance)
        self.assertNotIn('private failure', self.store.snapshot()['message'])

    def test_incomplete_rollback_retains_recovery_source(self):
        source = self.service()
        self.install_builtin()
        (source / 'app.py').write_text('UPDATED = True\n')
        self.store.check()
        replace = os.replace
        def fail_restore(origin, target):
            if '/rollback/' in str(origin):
                raise OSError('fixture restore failure')
            return replace(origin, target)
        with patch.object(self.store, 'mark_updated', side_effect=OSError('fixture commit failure')), \
                patch('dodo.servicestore.os.replace', side_effect=fail_restore):
            self.apply_service_update()
        recovery = list(self.root.glob('.service-install-update-*'))
        self.assertEqual(len(recovery), 1)
        self.assertTrue((recovery[0] / 'rollback/app.py').is_file())
        self.assertTrue(self.updates.maintenance)

    def test_builtin_update_preserves_data_disabled_state_and_removes_managed_obsolete_files(self):
        source = self.service()
        (source / 'obsolete.py').write_text('OLD = True\n')
        self.install_builtin()
        installed = self.root / 'services/example'
        for name in ['custom-data/value.txt', 'instance/private.db', 'uploads/media.mp4', '.env']:
            path = installed / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text('private fixture')
        (self.root / 'instance/service-settings.json').write_text(json.dumps({'disabled': ['example']}))
        (source / 'obsolete.py').unlink()
        (source / 'app.py').write_text('raise RuntimeError("updated source must not be imported")\n')
        (source / 'nested').mkdir()
        (source / 'nested/new.py').write_text('NEW = True\n')
        self.store.check()
        expected = self.store.snapshot()['checks']['example']['latest']
        restarted = []
        self.updates.restart = lambda: restarted.append(self.updates.maintenance)
        self.apply_service_update()
        self.assertEqual(restarted, [True])
        self.assertIn('updated source', (installed / 'app.py').read_text())
        self.assertFalse((installed / 'obsolete.py').exists())
        self.assertTrue((installed / 'nested/new.py').exists())
        for name in ['custom-data/value.txt', 'instance/private.db', 'uploads/media.mp4', '.env']:
            self.assertEqual((installed / name).read_text(), 'private fixture')
        self.assertEqual(self.store.disabled(), {'example'})
        self.assertEqual(self.store.installations()['example']['revision'], expected)
        self.updates.stopped.clear()
        self.updates.maintenance = False
        self.store.check()
        self.assertEqual(self.store.snapshot()['checks']['example']['status'], 'current')
        self.assertNotIn('blocked', self.store.snapshot()['checks']['example'])

    def test_legacy_update_preserves_untracked_extra_files(self):
        source = self.service()
        installed = self.root / 'services/example'
        shutil.copytree(source, installed)
        (installed / 'keep.txt').write_text('unknown local file')
        (source / 'app.py').write_text('UPDATED = True\n')
        self.store.check()
        self.apply_service_update()
        self.assertEqual((installed / 'keep.txt').read_text(), 'unknown local file')
        self.assertNotIn('keep.txt', self.store.installations()['example']['files'])

    def test_update_refuses_stale_versions_and_changed_local_source(self):
        source = self.service()
        self.install_builtin()
        (source / 'app.py').write_text('NEW = True\n')
        self.store.check()
        (source / 'app.py').write_text('NEW = 2\n')
        self.apply_service_update()
        self.assertIn('available version changed', self.store.snapshot()['message'])
        self.assertFalse(self.updates.maintenance)
        self.store.check()
        installed = self.root / 'services/example/app.py'
        installed.write_text('LOCAL = True\n')
        self.apply_service_update()
        self.assertEqual(installed.read_text(), 'LOCAL = True\n')
        self.assertIn('source changed', self.store.snapshot()['message'])
        self.store.check()
        self.assertNotIn('blocked', self.store.snapshot()['checks']['example'])
        with patch.object(self.store, 'launch', side_effect=lambda target, args, **kw: target(*args)):
            self.store.start_update('example', self.store.snapshot()['checks']['example']['latest'])
        self.assertEqual(installed.read_text(), 'NEW = 2\n')

    def test_update_refuses_data_root_changes(self):
        source = self.service()
        self.install_builtin()
        previous = self.store.installations()['example']
        manifest = json.loads((source / 'service.json').read_text())
        manifest['backup']['paths'] = [{'path': '/different-data', 'kind': 'directory'}]
        (source / 'service.json').write_text(json.dumps(manifest))
        self.store.check()
        self.apply_service_update()
        self.assertIn('changes existing data locations', self.store.snapshot()['message'])
        self.assertEqual(self.store.installations()['example'], previous)
        self.assertFalse(self.updates.maintenance)

    def test_partial_source_failure_rolls_back_files_and_metadata(self):
        source = self.service()
        self.install_builtin()
        installed = self.root / 'services/example'
        original = {path.relative_to(installed): path.read_bytes() for path in installed.rglob('*') if path.is_file()}
        metadata = self.store.installations()
        (source / 'app.py').write_text('NEW = True\n')
        (source / 'nested').mkdir()
        (source / 'nested/new.py').write_text('ADDED = True\n')
        self.store.check()
        replace = os.replace
        def fail_manifest(source, target):
            if Path(source).name == 'service.json' and '.service-install-update-' in str(source) and '/rollback/' not in str(source):
                raise OSError('private fixture failure')
            return replace(source, target)
        with patch('dodo.servicestore.os.replace', side_effect=fail_manifest):
            self.apply_service_update()
        self.assertEqual({path.relative_to(installed): path.read_bytes() for path in installed.rglob('*') if path.is_file()}, original)
        self.assertEqual(self.store.installations(), metadata)
        self.assertFalse((installed / 'nested').exists())
        self.assertFalse(self.updates.maintenance)
        self.assertNotIn('private fixture failure', self.store.snapshot()['message'])

    def test_updated_requirements_run_in_maintenance_and_failure_preserves_source(self):
        source = self.service()
        (source / 'requirements.txt').write_text('# old\n')
        with patch.object(self.store, 'run'):
            self.install_builtin()
        installed = self.root / 'services/example'
        original = (installed / 'app.py').read_text()
        (source / 'app.py').write_text('NEW = True\n')
        (source / 'requirements.txt').write_text('# new\n')
        self.store.check()
        def fail_pip(args, **kwargs):
            self.assertTrue(self.updates.maintenance)
            self.assertEqual(args[1:4], ['-m', 'pip', 'install'])
            self.assertEqual((installed / 'app.py').read_text(), original)
            raise StoreError('Dependency fixture failure.')
        with patch.object(self.store, 'run', side_effect=fail_pip):
            self.apply_service_update()
        self.assertEqual((installed / 'app.py').read_text(), original)
        self.assertFalse(self.updates.maintenance)
        self.assertIn('Dependency fixture failure', self.store.snapshot()['message'])
        self.assertIn('Dependency fixture failure', ServiceStore(self.root, self.updates).snapshot()['message'])

    def test_requirements_success_publishes_the_reviewed_update(self):
        source = self.service()
        self.install_builtin()
        (source / 'requirements.txt').write_text('# updated dependencies fixture\n')
        (source / 'app.py').write_text('UPDATED = True\n')
        self.store.check()
        with patch.object(self.store, 'run') as pip:
            self.apply_service_update()
        self.assertEqual(pip.call_count, 2)
        self.assertIn('--dry-run', pip.call_args_list[0].args[0])
        self.assertNotIn('--dry-run', pip.call_args_list[1].args[0])
        self.assertEqual(pip.call_args.args[0][1:4], ['-m', 'pip', 'install'])
        self.assertEqual((self.root / 'services/example/app.py').read_text(), 'UPDATED = True\n')
        self.assertTrue(self.updates.stopped.is_set())

    def test_partial_pip_failure_restarts_restored_source_and_persists_error(self):
        source = self.service()
        self.install_builtin()
        installed = self.root / 'services/example/app.py'
        original = installed.read_bytes()
        (source / 'requirements.txt').write_text('# changed\n')
        (source / 'app.py').write_text('UPDATED = True\n')
        self.store.check()
        calls = []
        def restart():
            self.assertTrue(self.updates.maintenance)
            self.assertEqual(installed.read_bytes(), original)
            self.assertEqual(list(self.root.glob('.service-install-update-*')), [])
            calls.append(True)
        self.updates.restart = restart
        with patch.object(self.store, 'run', side_effect=[None, StoreError('Dependency install failed.')]):
            self.apply_service_update()
        self.assertEqual(calls, [True])
        self.assertFalse(self.updates.operation.locked())
        restored = ServiceStore(self.root, UpdateManager(self.root))
        self.assertIn('Dependency install failed', restored.snapshot()['message'])
        self.assertFalse(restored.updates.maintenance)

    def test_status_write_failure_restores_source_and_version_metadata(self):
        source = self.service()
        self.install_builtin()
        original = (self.root / 'services/example/app.py').read_text()
        metadata = self.store.installations()
        (source / 'app.py').write_text('UPDATED = True\n')
        self.store.check()
        with patch.object(self.store, 'save_result', side_effect=[OSError('private fixture detail'), None]):
            self.apply_service_update()
        self.assertEqual((self.root / 'services/example/app.py').read_text(), original)
        self.assertEqual(self.store.installations(), metadata)
        self.assertFalse(self.updates.maintenance)

    def test_git_update_pins_commit_and_requires_publisher_acknowledgment(self):
        remote = self.remote()
        url = 'https://git.example.invalid/owner/service.git'
        with self.local_git(remote):
            self.updates.operation.acquire()
            self.store.install('git', url)
            self.updates.stopped.clear()
            self.updates.maintenance = False
            (remote / 'app.py').write_text('GIT_UPDATE = True\n')
            self.git(remote, 'add', '.')
            self.git(remote, 'commit', '-m', 'update')
            expected = self.git(remote, 'rev-parse', 'HEAD')
            self.store.check()
            with self.assertRaises(UntrustedService) as warning:
                self.store.start_update('example', expected)
            self.assertEqual(warning.exception.repository, url)
            self.assertEqual(warning.exception.service, 'example')
            self.assertFalse(self.updates.maintenance)
            self.assertFalse(self.updates.operation.locked())
            self.apply_service_update()
        self.assertEqual((self.root / 'services/example/app.py').read_text(), 'GIT_UPDATE = True\n')
        self.assertEqual(self.store.installations()['example']['revision'], expected)
        self.assertFalse((self.root / 'services/example/.git').exists())

    def test_updater_thread_start_failure_releases_maintenance_and_lock(self):
        source = self.service()
        self.install_builtin()
        (source / 'app.py').write_text('NEW = True\n')
        self.store.check()
        expected = self.store.snapshot()['checks']['example']['latest']
        with patch('dodo.servicestore.Thread') as thread:
            thread.return_value.start.side_effect = RuntimeError('private fixture detail')
            with self.assertRaises(StoreError) as error:
                self.store.start_update('example', expected)
        self.assertNotIn('private fixture detail', str(error.exception))
        self.assertFalse(self.updates.operation.locked())
        self.assertFalse(self.updates.maintenance)

    def test_new_source_file_overwrites_conflicting_untracked_legacy_extra(self):
        source = self.service()
        installed = self.root / 'services/example'
        shutil.copytree(source, installed)
        (installed / 'keep.txt').write_text('preserve local extra')
        (source / 'app.py').write_text('FIRST = True\n')
        self.store.check()
        self.apply_service_update()
        self.updates.stopped.clear()
        self.updates.maintenance = False
        (source / 'keep.txt').write_text('conflicting upstream file')
        self.store.check()
        self.apply_service_update()
        self.assertEqual((installed / 'keep.txt').read_text(), 'conflicting upstream file')
        self.assertEqual(self.store.snapshot()['checks']['example']['status'], 'current')
        self.assertTrue(self.updates.maintenance)
        self.assertTrue(self.updates.stopped.is_set())

    def prepare_builtin_batch(self, names=('first', 'second')):
        sources = {}
        for name in names:
            sources[name] = self.service(name=name)
            self.install_builtin(name)
        for name, source in sources.items():
            (source / 'app.py').write_text(f'UPDATED = {name!r}\n')
        self.store.check()
        return sources, self.store.update_all_plan()

    def test_batch_updates_all_ready_services_with_one_restart_and_immediate_status(self):
        _, plan = self.prepare_builtin_batch()
        (self.root / 'instance/service-settings.json').write_text(json.dumps({'disabled': ['second']}))
        data = self.root / 'services/second/custom-data/value.txt'
        data.parent.mkdir()
        data.write_text('private fixture')
        restarted = []
        self.updates.restart = lambda: restarted.append((self.updates.maintenance, self.store.snapshot()['checks']))
        self.updates.operation.acquire()
        self.updates.maintenance = True
        self.store.apply_updates(plan['operations'])
        self.assertEqual(len(restarted), 1)
        self.assertTrue(restarted[0][0])
        self.assertTrue(all(check['status'] == 'current' for check in restarted[0][1].values()))
        self.assertEqual(data.read_text(), 'private fixture')
        self.assertEqual(self.store.disabled(), {'second'})
        self.assertEqual(self.store.update_all_plan()['versions'], {})
        fresh = ServiceStore(self.root, self.updates)
        self.assertTrue(all(check['status'] == 'current' for check in fresh.snapshot()['checks'].values()))
        self.assertFalse(self.updates.operation.locked())
        self.assertIn('Updated 2 service(s)', fresh.snapshot()['message'])

    def test_successful_single_update_clears_filter_before_background_checks(self):
        _, _ = self.prepare_builtin_batch(names=('example',))
        stale = self.store.snapshot()
        self.apply_service_update()
        self.assertEqual(self.store.snapshot()['checks']['example']['status'], 'current')
        self.assertEqual(ServiceStore(self.root, self.updates).snapshot()['checks']['example']['status'], 'current')
        # Reproduce stale on-disk results produced by the previous updater.
        self.store.checks_file.write_text(json.dumps(dict(checked=stale['checked'], services=stale['checks'])))
        with patch('dodo.servicestore.subprocess.run', side_effect=AssertionError('No network during reconciliation')):
            repaired = ServiceStore(self.root, self.updates)
        self.assertEqual(repaired.snapshot()['checks']['example']['status'], 'current')
        self.assertEqual(json.loads(repaired.checks_file.read_text())['services']['example']['status'], 'current')

    def test_nonfatal_batch_failure_keeps_successes_and_continues(self):
        sources, plan = self.prepare_builtin_batch(names=('first', 'second', 'third'))
        (sources['second'] / 'app.py').write_text('CHANGED_AFTER_REVIEW = True\n')
        restarted = []
        self.updates.restart = lambda: restarted.append(True)
        self.updates.operation.acquire()
        self.store.apply_updates(plan['operations'])
        checks = self.store.snapshot()['checks']
        self.assertEqual([checks[name]['status'] for name in ('first', 'second', 'third')], ['current', 'available', 'current'])
        self.assertIn('Checks must not import', (self.root / 'services/second/app.py').read_text())
        self.assertEqual(restarted, [True])
        self.assertIn('Failed: Second', self.store.snapshot()['message'])
        self.assertEqual(ServiceStore(self.root, self.updates).snapshot()['checks']['second']['status'], 'available')

    def test_partial_dependency_failure_stops_batch_and_restarts_restored_services(self):
        sources, _ = self.prepare_builtin_batch(names=('first', 'second', 'third'))
        (sources['second'] / 'requirements.txt').write_text('# fixture new dependency\n')
        self.store.check()
        plan = self.store.update_all_plan()
        restarted = []
        self.updates.restart = lambda: restarted.append(True)
        self.updates.operation.acquire()
        with patch.object(self.store, 'run', side_effect=[None, StoreError('Dependency fixture failure.')]):
            self.store.apply_updates(plan['operations'])
        self.assertTrue(self.updates.maintenance)
        self.assertEqual(restarted, [True])
        checks = self.store.snapshot()['checks']
        self.assertEqual([checks[name]['status'] for name in ('first', 'second', 'third')], ['current', 'available', 'available'])
        self.assertIn('Not attempted: 1', self.store.snapshot()['message'])
        self.assertFalse(self.updates.operation.locked())

    def test_dependency_preflight_failure_continues_other_service_updates(self):
        sources, _ = self.prepare_builtin_batch(names=('first', 'second', 'third'))
        (sources['second'] / 'requirements.txt').write_text('# new dependency\n')
        self.store.check()
        plan = self.store.update_all_plan()
        restarted = []
        self.updates.restart = lambda: restarted.append(True)
        self.updates.operation.acquire()
        with patch.object(self.store, 'run', side_effect=StoreError('Dependency preflight failed.')):
            self.store.apply_updates(plan['operations'])
        self.assertEqual(restarted, [True])
        checks = self.store.snapshot()['checks']
        self.assertEqual([checks[name]['status'] for name in ('first', 'second', 'third')],
                         ['current', 'available', 'current'])
        self.assertIn('Dependency preflight failed', self.store.snapshot()['message'])
        self.assertFalse(self.updates.operation.locked())

    def test_empty_or_stale_batch_is_rejected_and_legacy_blocks_are_ignored(self):
        _, plan = self.prepare_builtin_batch()
        with self.assertRaises(StoreError):
            self.store.start_update_all({'first': '0'*64}, plan['digest'])
        self.assertFalse(self.updates.maintenance)
        self.assertFalse(self.updates.operation.locked())
        self.store.checks['first']['blocked'] = 'Local edits need review.'
        changed = self.store.update_all_plan()
        self.assertEqual(set(changed['versions']), {'first', 'second'})
        self.assertEqual(changed['digest'], plan['digest'])
        self.store.checks['first']['latest'] = '0' * 64
        with self.assertRaises(StoreError):
            self.store.start_update_all(plan['versions'], plan['digest'], confirmed=True)
        self.store.checks.clear()
        with self.assertRaisesRegex(StoreError, 'No services are ready'):
            self.store.start_update_all({}, '')

    def test_locally_changed_services_are_ready_for_bulk_updates(self):
        from dodo.pages import admin_servicestore

        self.prepare_builtin_batch()
        (self.root / 'services/first/app.py').write_text('LOCAL_EDIT = True\n')
        self.store.check()
        plan = self.store.update_all_plan()
        self.assertEqual(set(plan['versions']), {'first', 'second'})
        self.assertNotIn('blocked', self.store.snapshot()['checks']['first'])
        installed, builtins = self.store.catalog()
        html = admin_servicestore(self.store.snapshot(), installed, builtins, {}, 'fixture-token',
                                 username='owner', update_all=plan)
        self.assertIn('2 ready to update', html)
        self.assertNotIn('Update blocked.', html)
        self.updates.operation.acquire()
        self.store.apply_updates(plan['operations'])
        self.assertEqual((self.root / 'services/first/app.py').read_text(), "UPDATED = 'first'\n")
        self.assertTrue(all(check['status'] == 'current' for check in self.store.snapshot()['checks'].values()))

    def test_saved_local_change_blocks_are_removed_on_startup(self):
        self.prepare_builtin_batch()
        checks = self.store.snapshot()['checks']
        checks['first']['blocked'] = 'Local service source has changed.'
        self.store.write_checks(checks, self.store.checked)
        fresh = ServiceStore(self.root, self.updates)
        self.assertNotIn('blocked', fresh.snapshot()['checks']['first'])
        self.assertEqual(set(fresh.update_all_plan()['versions']), {'first', 'second'})

    def test_bulk_publisher_confirmation_is_bound_to_exact_sources_and_versions(self):
        remote = self.remote()
        url = 'https://git.example.invalid/owner/service.git'
        with self.local_git(remote):
            self.updates.operation.acquire()
            self.store.install('git', url)
            self.updates.stopped.clear()
            self.updates.maintenance = False
            (remote / 'app.py').write_text('GIT_UPDATE = True\n')
            self.git(remote, 'add', '.')
            self.git(remote, 'commit', '-m', 'update')
            self.store.check()
        plan = self.store.update_all_plan()
        with self.assertRaises(UntrustedUpdates) as warning:
            self.store.start_update_all(plan['versions'], plan['digest'])
        self.assertEqual(warning.exception.plan, plan['digest'])
        self.assertFalse(self.updates.maintenance)
        with patch('dodo.servicestore.Thread') as thread:
            self.store.start_update_all(plan['versions'], plan['digest'], confirmed=True)
            thread.return_value.start.assert_called_once()
            self.assertTrue(self.updates.maintenance)
        self.updates.operation.release()
        self.updates.maintenance = False
        new_url = 'https://other.example.invalid/owner/service.git'
        self.store.record_installation('example', 'git', new_url, self.store.installations()['example']['revision'])
        self.store.checks['example']['source'] = new_url
        self.assertEqual(self.store.update_all_plan()['versions'], plan['versions'])
        with self.assertRaises(StoreError):
            self.store.start_update_all(plan['versions'], plan['digest'], confirmed=True)

    def test_batch_can_mix_git_and_builtin_services(self):
        remote = self.remote()
        url = 'https://git.example.invalid/owner/service.git'
        with self.local_git(remote):
            self.updates.operation.acquire()
            self.store.install('git', url)
            self.updates.stopped.clear()
            self.updates.maintenance = False
            builtin = self.service(name='second')
            self.install_builtin('second')
            (remote / 'app.py').write_text('GIT_UPDATED = True\n')
            self.git(remote, 'add', '.')
            self.git(remote, 'commit', '-m', 'update')
            (builtin / 'app.py').write_text('BUILTIN_UPDATED = True\n')
            self.store.check()
            plan = self.store.update_all_plan()
            restarted = []
            self.updates.restart = lambda: restarted.append(True)
            self.updates.operation.acquire()
            self.store.apply_updates(plan['operations'])
        self.assertEqual(restarted, [True])
        self.assertEqual((self.root / 'services/example/app.py').read_text(), 'GIT_UPDATED = True\n')
        self.assertEqual((self.root / 'services/second/app.py').read_text(), 'BUILTIN_UPDATED = True\n')
        self.assertTrue(all(check['status'] == 'current' for check in self.store.snapshot()['checks'].values()))

    def test_new_data_root_is_preserved_when_former_source_becomes_data(self):
        builtin = self.service()
        (builtin / 'seed').mkdir()
        (builtin / 'seed/value.json').write_text('{"preserve": true}')
        self.install_builtin()
        (builtin / 'seed/value.json').unlink()
        manifest = json.loads((builtin / 'service.json').read_text())
        manifest['backup']['paths'].append({'path': '/seed', 'kind': 'directory'})
        (builtin / 'service.json').write_text(json.dumps(manifest))
        self.store.check()
        self.apply_service_update()
        self.assertEqual((self.root / 'services/example/seed/value.json').read_text(), '{"preserve": true}')
        self.assertEqual(self.store.snapshot()['checks']['example']['status'], 'current')

    def test_status_cache_failure_rolls_back_update_and_keeps_it_available(self):
        _, _ = self.prepare_builtin_batch(names=('example',))
        original = (self.root / 'services/example/app.py').read_text()
        metadata = self.store.installations()
        with patch.object(self.store, 'write_checks', side_effect=OSError('private cache fixture')):
            self.apply_service_update()
        self.assertEqual((self.root / 'services/example/app.py').read_text(), original)
        self.assertEqual(self.store.installations(), metadata)
        self.assertEqual(self.store.snapshot()['checks']['example']['status'], 'available')


if __name__ == '__main__':
    unittest.main()
