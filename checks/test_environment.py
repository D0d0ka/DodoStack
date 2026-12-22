"""Configuration editing uses temporary files, accounts and loopback servers only."""
import http.client
import json
import os
from pathlib import Path
import re
import socket
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from urllib.parse import urlencode
from unittest.mock import patch
from types import SimpleNamespace

from dodo.environment import EnvironmentError, EnvironmentManager, parse_environment, read_file, revision, MAX_ENV_BYTES
from dodo.runtime import workspace_environment
from dodo.updates import UpdateManager


class EnvironmentTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='dodo-environment-')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        (self.root / 'instance').mkdir()
        self.updates = UpdateManager(self.root)
        self.calls = []
        self.updates.restart = lambda: self.calls.append(self.updates.maintenance)
        self.manager = EnvironmentManager(self.root, self.updates, inherited={})

    def apply(self, target, content, expected):
        self.updates.operation.acquire()
        self.updates.maintenance = True
        self.manager.save(target, content, expected)

    def test_editor_and_save_without_posix_open_flags(self):
        path = self.root / '.env'
        original = 'DODO_PORT=8000\r\nLABEL=Õun\r\n'
        path.write_bytes(original.encode('utf-8'))
        (self.root / '.env.example').write_bytes(b'DODO_PORT=8000\r\n')
        with patch.dict(os.__dict__):
            for name in ('O_NOFOLLOW', 'O_NONBLOCK'):
                os.__dict__.pop(name, None)
            editor = self.manager.editor('stack')
            self.assertEqual(editor['content'], original)
            self.assertEqual(editor['example'], 'DODO_PORT=8000\r\n')
            self.assertEqual(editor['revision'], revision(original))
            self.apply('stack', 'DODO_PORT=8000\nLABEL=Uus\n', editor['revision'])
            self.assertEqual(read_file(path), 'DODO_PORT=8000\nLABEL=Uus\n')
            self.assertIsNone(read_file(self.root / 'missing'))
        self.assertEqual(self.calls, [True])

    def test_portable_reader_rejects_links_special_files_and_reparse_points(self):
        path = self.root / '.env'
        outside = self.root / 'outside'
        outside.write_text('SECRET=private')
        with patch.dict(os.__dict__):
            for name in ('O_NOFOLLOW', 'O_NONBLOCK'):
                os.__dict__.pop(name, None)
            path.symlink_to(outside)
            with patch('dodo.environment.os.open', side_effect=AssertionError('Must not open links')):
                with self.assertRaises(EnvironmentError):
                    read_file(path)
            path.unlink()
            os.link(outside, path)
            with self.assertRaises(EnvironmentError):
                read_file(path)
            path.unlink()
            path.mkdir()
            with self.assertRaises(EnvironmentError):
                read_file(path)
            reparse = SimpleNamespace(st_mode=stat.S_IFREG, st_nlink=1, st_file_attributes=0x400)
            with patch('dodo.environment.os.lstat', return_value=reparse):
                with self.assertRaises(EnvironmentError):
                    read_file(path)
        self.assertEqual(outside.read_text(), 'SECRET=private')

    def test_portable_reader_rejects_file_replaced_during_open(self):
        path = self.root / '.env'
        path.write_text('KEY=original')
        replacement = self.root / 'replacement'
        replacement.write_text('SECRET=private')
        original_open = os.open
        def replace_before_open(filename, flags):
            path.rename(self.root / 'previous')
            replacement.rename(path)
            return original_open(filename, flags)
        with patch.dict(os.__dict__):
            for name in ('O_NOFOLLOW', 'O_NONBLOCK'):
                os.__dict__.pop(name, None)
            with patch('dodo.environment.os.open', side_effect=replace_before_open):
                with self.assertRaisesRegex(EnvironmentError, 'changed while opening'):
                    read_file(path)

    def test_portable_reader_retains_size_and_encoding_limits(self):
        path = self.root / '.env'
        with patch.dict(os.__dict__):
            for name in ('O_NOFOLLOW', 'O_NONBLOCK'):
                os.__dict__.pop(name, None)
            for data, message in ((b'X' * (MAX_ENV_BYTES + 1), '256 KiB'), (b'\xff', 'UTF-8')):
                with self.subTest(message=message):
                    path.write_bytes(data)
                    with self.assertRaisesRegex(EnvironmentError, message):
                        read_file(path)

    def test_parser_accepts_dotenv_and_rejects_bad_input_without_secrets(self):
        self.assertEqual(parse_environment('# comment\nexport KEY="two\nlines"\nEMPTY=\n'),
                         {'KEY': 'two\nlines', 'EMPTY': ''})
        for content in ('BAD', 'KEY="private-unclosed', 'KEY=one\nKEY=two',
                        '_DODO_WORKER_FD=2', 'KEY=secret\x00', 'KEY=' + 'x'*262144):
            with self.subTest(content=content[:20]), self.assertRaises(EnvironmentError) as caught:
                parse_environment(content)
            self.assertNotIn('private-unclosed', str(caught.exception))

    def test_save_is_private_and_drains_before_write_and_restart(self):
        original = 'SECRET=old\n'
        path = self.root / '.env'
        path.write_text(original)
        with patch.object(self.updates, 'drain', side_effect=lambda: self.assertEqual(path.read_text(), original)) as drain:
            self.apply('stack', 'SECRET=new\n', revision(original))
        drain.assert_called_once()
        self.assertEqual(path.read_text(), 'SECRET=new\n')
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.calls, [True])
        self.assertNotIn('SECRET', self.manager.status_file.read_text())
        self.assertFalse(list(self.root.glob('.env.edit-*')))
        self.assertTrue(self.updates.operation.acquire(blocking=False))
        self.updates.operation.release()

    def test_noop_conflict_lock_and_unavailable_restart_do_not_write(self):
        path = self.root / '.env'
        path.write_text('KEY=old\n')
        current = self.manager.editor('stack')
        self.assertFalse(self.manager.start_save('stack', current['content'], current['revision']))
        with self.assertRaisesRegex(EnvironmentError, 'changed'):
            self.manager.start_save('stack', 'KEY=new', 'stale')
        self.updates.operation.acquire()
        with self.assertRaisesRegex(EnvironmentError, 'in progress'):
            self.manager.start_save('stack', 'KEY=new', current['revision'])
        self.updates.operation.release()
        self.updates.restart = None
        with self.assertRaisesRegex(EnvironmentError, 'server.py'):
            self.manager.start_save('stack', 'KEY=new', current['revision'])
        self.assertEqual(path.read_text(), current['content'])
        self.assertFalse(self.calls)
        self.assertFalse(self.updates.maintenance)

    def test_invalid_workspace_settings_and_thread_failure_release_lock(self):
        for content in ('DODO_PORT=0', 'DODO_PORT=invalid', 'DODO_HTTPS=true',
                        'DODO_LOCALHOST_ENABLED=invalid', 'DODO_FEDERATION_LOCAL_TEST=invalid', 'DODO_MIN_PASSWORD_LENGTH=bad'):
            with self.assertRaises(EnvironmentError):
                self.manager.start_save('stack', content, revision(None))
            self.assertFalse((self.root / '.env').exists())
            self.assertFalse(self.updates.maintenance)
        with patch('dodo.environment.Thread') as thread:
            thread.return_value.start.side_effect = RuntimeError('private failure')
            with self.assertRaises(EnvironmentError):
                self.manager.start_save('stack', 'KEY=value', revision(None))
        self.assertFalse(self.updates.maintenance)
        self.assertTrue(self.updates.operation.acquire(blocking=False))
        self.updates.operation.release()

    def test_change_during_drain_and_failed_write_keep_original(self):
        path = self.root / '.env'
        path.write_text('KEY=external')
        self.apply('stack', 'KEY=new', revision('KEY=old'))
        self.assertEqual(path.read_text(), 'KEY=external')
        self.assertIn('changed while saving', self.manager.message())
        with patch('dodo.environment.os.replace', side_effect=OSError('private failure')):
            self.apply('stack', 'KEY=new', revision('KEY=external'))
        self.assertEqual(path.read_text(), 'KEY=external')
        self.assertFalse(self.updates.maintenance)
        self.assertFalse(self.calls)

    def test_restart_failure_rolls_back_existing_and_new_file(self):
        path = self.root / '.env'
        self.updates.restart = lambda: (_ for _ in ()).throw(RuntimeError('private failure'))
        for old in (None, 'KEY=original'):
            if old is not None:
                path.write_text(old)
            self.apply('stack', 'KEY=new', revision(old))
            self.assertEqual(path.read_text() if path.exists() else None, old)
            self.assertFalse(self.updates.maintenance)
            self.assertIn('previous file was restored', self.manager.message())

    def test_drain_timeout_and_rollback_failure(self):
        path = self.root / '.env'
        path.write_text('KEY=original')
        with patch.object(self.updates, 'drain', side_effect=RuntimeError('timeout')):
            self.apply('stack', 'KEY=new', revision('KEY=original'))
        self.assertEqual(path.read_text(), 'KEY=original')
        self.assertFalse(self.calls)
        self.assertFalse(self.updates.maintenance)
        from dodo.environment import write_file
        def write(destination, content):
            if destination.resolve() == path.resolve() and content == 'KEY=original':
                raise OSError('private rollback failure')
            write_file(destination, content)
        self.updates.restart = lambda: (_ for _ in ()).throw(RuntimeError('restart failed'))
        with patch('dodo.environment.write_file', side_effect=write):
            self.apply('stack', 'KEY=new', revision('KEY=original'))
        self.assertTrue(self.updates.maintenance)
        self.assertEqual(path.read_text(), 'KEY=new')
        self.assertIn('rollback failed', self.manager.message())

    def test_editor_escapes_values_and_examples(self):
        from dodo.pages import admin_environment
        content = 'KEY="</textarea><script>alert(1)</script>"\n'
        (self.root / '.env').write_text(content)
        (self.root / '.env.example').write_text(content)
        html = admin_environment(self.manager.editor('stack'), {}, 'token', username='owner', can_save=True)
        self.assertNotIn('<script>', html)
        self.assertIn('&lt;/textarea&gt;&lt;script&gt;', html)

    def test_disabled_services_missing_env_and_path_protection(self):
        folder = self.root / 'services' / 'renamed_package'
        folder.mkdir(parents=True)
        (folder / 'app.py').write_text('raise RuntimeError("must not import")')
        (folder / 'logo.png').write_bytes(b'fixture')
        (folder / 'service.json').write_text(json.dumps(dict(id='sample', name='Sample',
            description='fixture', entrypoint='app:app', logo='logo.png')))
        (self.root / 'instance' / 'service-settings.json').write_text('{"disabled":["sample"]}')
        self.assertFalse(self.manager.editor('sample')['exists'])
        for target in ('../outside', '/tmp', 'unknown'):
            with self.assertRaises(EnvironmentError):
                self.manager.editor(target)
        outside = self.root / 'outside'
        outside.write_text('SECRET=private')
        (folder / '.env').symlink_to(outside)
        with self.assertRaises(EnvironmentError):
            self.manager.editor('sample')
        (folder / '.env').unlink()
        self.apply('sample', 'KEY=local', revision(None))
        self.assertEqual((folder / '.env').read_text(), 'KEY=local')
        self.assertEqual(outside.read_text(), 'SECRET=private')

    def test_environment_is_resolved_fresh_with_shell_precedence(self):
        path = self.root / '.env'
        path.write_text('BASE=old\nDERIVED=${BASE}\nREMOVED=yes\n')
        self.assertEqual(workspace_environment(self.root, inherited={})['DERIVED'], 'old')
        path.write_text('BASE=new\nDERIVED=${BASE}\n')
        result = workspace_environment(self.root, inherited={'BASE': 'shell'})
        self.assertEqual(result['BASE'], 'shell')
        self.assertEqual(result['DERIVED'], 'shell')
        self.assertNotIn('REMOVED', result)


class EnvironmentHTTPTests(unittest.TestCase):
    portable_io = False

    def test_owner_routes_csrf_real_save_restart_and_listener_change(self):
        repo = Path(__file__).resolve().parents[1]
        from checks.workspace_fixture import copy_workspace
        with tempfile.TemporaryDirectory(prefix='dodo-environment-http-') as temp:
            root = Path(temp)
            copy_workspace(repo, root, activate=False)
            folder = root / 'services' / 'sample'
            folder.mkdir(parents=True)
            (folder / 'logo.png').write_bytes((root / 'assets' / 'server-icon.png').read_bytes())
            (folder / 'service.json').write_text(json.dumps(dict(id='sample', name='Sample',
                description='fixture', entrypoint='app:app', logo='logo.png', admin_label='Sample')))
            (folder / '.env').write_text('SERVICE_VALUE=old-service\nENV_MARKER=service-override\n')
            (folder / 'app.py').write_text('''
import os, time
from dodo.web import WebApplication, admin_only
snapshot = '|'.join(os.getenv(key, 'missing') for key in ('ENV_MARKER', 'ENV_REMOVED', 'SERVICE_VALUE'))
time.sleep(.8)
app = WebApplication(__name__)
@app.get('/config')
@admin_only
def config(): return snapshot
app.admin_tab('Sample', '/config', endpoints=('config',))
''')
            def unused_port():
                with socket.socket() as reservation:
                    reservation.bind(('127.0.0.1', 0))
                    return reservation.getsockname()[1]
            port = unused_port()
            new_port = unused_port()
            original = f'DODO_HOST=127.0.0.1\nDODO_PORT={port}\nDODO_SECRET_KEY=isolated-env-key\nSOURCE=\nENV_MARKER=old\nENV_REMOVED=yes\n'
            (root / '.env').write_bytes(original.encode('utf-8'))
            env = {k: v for k, v in os.environ.items() if not k.startswith(('DODO_', '_DODO_', 'ENV_'))
                   and k not in {'SOURCE', 'PYTHONPATH', 'DATABASE_URL', 'UPLOAD_FOLDER', 'SERVICE_VALUE'}}
            if self.portable_io:
                # Apply the Windows-like API restrictions in every subprocess,
                # including workers spawned after configuration saves.
                (root / 'sitecustomize.py').write_text('''
import os
for name in ('O_NOFOLLOW', 'O_NONBLOCK', 'fchmod'):
    if hasattr(os, name):
        delattr(os, name)
''')
                env['PYTHONPATH'] = str(root)
            setup = subprocess.run([sys.executable, '-c', '''
import json, time, server
users=[]
for name in ('owner', 'admin', 'member'):
    user=server.accounts.register(name, 'strongfixturepassword', name+'@example.com', birth_date='2000-01-01',
        first_name='Test', last_name='Fixture', dmail_local=name, approved=True,
        terms_version=server.accounts.current_terms()['id'])
    users.append(user)
server.accounts.set_role(users[0]['id'], 'admin', 'admin', ['accounts'])
identity=server.HOST_ROUTES['localhost'][0]
result={}
for user in users:
    session=server.accounts.issue(dict(sub=user['id'], name=user['username'], aud='server',
        ver=server.accounts.session_version(user['id']), exp=int(time.time())+600))
    result[user['username']]=dict(cookie=identity.main_session+'='+session, csrf=identity.csrf_token(session, 'workspace'))
print(json.dumps(result))
'''], cwd=root, env=env, capture_output=True, text=True, timeout=30)
            self.assertEqual(setup.returncode, 0, setup.stderr)
            credentials = json.loads(setup.stdout)
            def call(path, *, user='owner', form=None, method=None, origin=None):
                client = http.client.HTTPConnection('127.0.0.1', port, timeout=3)
                try:
                    client.request(method or ('POST' if form is not None else 'GET'), path,
                        body=urlencode(form) if form is not None else None,
                        headers={'Host': f'localhost:{port}', 'Cookie': credentials[user]['cookie'] if user else '',
                                 'Origin': origin or f'http://localhost:{port}',
                                 'Content-Type': 'application/x-www-form-urlencoded'})
                    response = client.getresponse()
                    return response.status, response.read(), dict(response.getheaders())
                finally:
                    client.close()
            with tempfile.TemporaryFile() as logs:
                process = subprocess.Popen([sys.executable, 'server.py'], cwd=root, env=env, stdout=logs, stderr=logs)
                def wait_for(expected):
                    deadline = time.monotonic() + 20
                    while time.monotonic() < deadline and process.poll() is None:
                        try:
                            result = call('/admin/sample/config')
                            if result[:2] == (200, expected):
                                return
                        except OSError:
                            pass
                        time.sleep(.05)
                    logs.seek(0)
                    self.fail('Worker did not become ready: ' + logs.read().decode())
                try:
                    wait_for(b'old|yes|old-service')
                    self.assertEqual(call('/admin/environment', user=None)[2]['Location'], '/login')
                    for user in ('admin', 'member'):
                        for path in ('/admin/environment', '/admin/environment/save', '/admin/environment/maintenance'):
                            self.assertEqual(call(path, user=user)[0], 403)
                        self.assertEqual(call('/admin/environment/save', user=user, form={})[0], 403)
                        self.assertNotIn(b'/admin/environment', call('/admin', user=user)[1])
                    status, body, headers = call('/admin/environment')
                    self.assertEqual(status, 200)
                    self.assertEqual(headers['Cache-Control'], 'no-store')
                    self.assertEqual(headers['Referrer-Policy'], 'strict-origin')
                    self.assertIn(b'isolated-env-key', body)
                    self.assertIn(b'Sample', body)
                    self.assertEqual(call('/admin/environment', method='POST', form={})[0], 405)
                    self.assertEqual(call('/admin/environment/save')[2]['Location'], '/admin/environment?target=stack')
                    self.assertEqual(call('/admin/environment/save', form={})[0], 403)
                    csrf = credentials['owner']['csrf']
                    rev = re.search(rb'name="revision" value="([^"]+)"', body).group(1).decode()
                    form = dict(csrf=csrf, target='stack', revision=rev, content=original)
                    self.assertEqual(call('/admin/environment/save', form={'csrf': csrf, 'target': 'stack', 'revision': rev})[0], 400)
                    self.assertEqual(call('/admin/environment/save', form=form, origin='http://elsewhere.invalid')[0], 403)
                    self.assertEqual(call('/admin/environment/save', form=form)[2]['Location'], '/admin/environment?target=stack')
                    changed = original.replace('ENV_MARKER=old', 'ENV_MARKER=new').replace('ENV_REMOVED=yes\n', '')
                    result = call('/admin/environment/save', form={**form, 'content': changed})
                    self.assertEqual(result[2]['Location'], '/admin/environment/maintenance?target=stack')
                    self.assertEqual(call('/admin/environment/maintenance')[0], 503)
                    self.assertEqual(call('/api/example', user=None)[0], 503)
                    wait_for(b'new|missing|old-service')
                    self.assertEqual(call('/admin/environment/maintenance')[2]['Location'], '/admin/environment?target=stack')
                    self.assertIn(b'Configuration saved', call('/admin/environment')[1])
                    self.assertEqual(call('/admin/environment/save', form={**form, 'content': original})[0], 400)
                    body = call('/admin/environment?target=sample')[1]
                    service_revision = re.search(rb'name="revision" value="([^"]+)"', body).group(1).decode()
                    self.assertEqual(call('/admin/environment/save', form=dict(csrf=csrf, target='sample',
                        revision=service_revision, content='SERVICE_VALUE=new-service\n'))[0], 303)
                    wait_for(b'new|missing|new-service')
                    body = call('/admin/environment')[1]
                    rev = re.search(rb'name="revision" value="([^"]+)"', body).group(1).decode()
                    self.assertEqual(call('/admin/environment/save', form=dict(csrf=csrf, target='stack',
                        revision=rev, content=changed.replace(f'DODO_PORT={port}', f'DODO_PORT={new_port}')))[0], 303)
                    port = new_port
                    wait_for(b'new|missing|new-service')
                    # The replacement binding overlaps the old listener on the
                    # same port; the supervisor must release and rebind it.
                    body = call('/admin/environment')[1]
                    rev = re.search(rb'name="revision" value="([^"]+)"', body).group(1).decode()
                    latest = (root / '.env').read_text()
                    self.assertEqual(call('/admin/environment/save', form=dict(csrf=csrf, target='stack',
                        revision=rev, content=latest.replace('DODO_HOST=127.0.0.1', 'DODO_HOST=0.0.0.0')))[0], 303)
                    wait_for(b'new|missing|new-service')
                    if os.name != 'nt':
                        self.assertEqual((root / '.env').stat().st_mode & 0o777, 0o600)
                        self.assertEqual((folder / '.env').stat().st_mode & 0o777, 0o600)
                finally:
                    process.terminate()
                    process.wait(timeout=15)
                logs.seek(0)
                self.assertNotIn('isolated-env-key', logs.read().decode())


class EnvironmentPortableHTTPTests(EnvironmentHTTPTests):
    portable_io = True


if __name__ == '__main__':
    unittest.main()
