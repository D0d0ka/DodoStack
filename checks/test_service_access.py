"""Service visibility settings and real HTTP gates, using temporary source/accounts."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from checks.workspace_fixture import copy_workspace
from dodo.services import active_services, service_access_settings, ServiceConfigError
from checks import test_servicestore as store_tests


class AccessSettingsTests(unittest.TestCase):
    setUp = store_tests.StoreTests.setUp
    service = store_tests.StoreTests.service

    def test_visibility_preserves_source_activation_and_survives_source_changes(self):
        package = self.service('services')
        original = (package / 'service.json').read_bytes()
        with patch.object(self.store, 'launch', side_effect=lambda target, args, **kw: target(*args)):
            self.store.start_activation('example', True, setting='admin_only')
        self.assertTrue(active_services(self.root)['example'].admin_only)
        self.assertEqual(active_services(self.root)['example'].admin_label, 'Example')
        self.assertEqual((package / 'service.json').read_bytes(), original)
        self.assertEqual(self.restarts, [True])
        self.assertFalse(self.updates.operation.locked())
        self.updates.operation.acquire()
        self.store.activate('example', False)
        self.assertEqual(active_services(self.root), {})
        self.assertTrue(self.store.catalog()[0]['example'].admin_only)
        self.updates.operation.acquire()
        self.store.activate('example', True)
        self.assertTrue(active_services(self.root)['example'].admin_only)
        data = json.loads(original)
        data.update(admin_only=True, admin_label='Manage Example')
        (package / 'service.json').write_text(json.dumps(data))
        self.updates.operation.acquire()
        self.store.activate('example', False, setting='admin_only')
        self.assertFalse(active_services(self.root)['example'].admin_only)
        with patch.object(self.store, 'launch', side_effect=lambda target, args, **kw: target(*args)):
            self.store.start_remove('example', confirmed=True)
        self.assertEqual(service_access_settings(self.root), {})

    def test_invalid_access_settings_fail_closed(self):
        path = self.root / 'instance/service-access.json'
        path.parent.mkdir()
        for data in ([], {'example': 'true'}, {'../example': True}, {'example': 1}):
            path.write_text(json.dumps(data))
            with self.assertRaises(ServiceConfigError):
                active_services(self.root)


class AccessHTTPTests(unittest.TestCase):
    def test_visibility_and_authorization_on_real_routes(self):
        repo = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory(prefix='dodo-access-http-') as directory:
            root = Path(directory)
            copy_workspace(repo, root, activate=False)
            for name, web in [('example', True), ('plain', False)]:
                folder = root / 'services' / name
                folder.mkdir(parents=True)
                (folder / 'logo.png').write_bytes(b'fixture')
                (folder / 'README.md').write_text('# Fixture guide\n\nSigned-in owner documentation.')
                (folder / 'service.json').write_text(json.dumps(dict(
                    id=name, name=name.title(), description='Restricted fixture',
                    entrypoint='app:app', logo='logo.png',
                    subservices=[dict(id='example-chat', name='Example Chat',
                                      description='Bundled chat', logo='logo.png')] if web else [])))
                (folder / 'app.py').write_text(
                    'from dodo.web import WebApplication\napp = WebApplication(__name__)\n'
                    "@app.get('/')\ndef home(): return 'private fixture'\n" if web else
                    "from dodo.framework import Application, Response\napp = Application('plain')\n"
                    "@app.route('/')\ndef home(request): return Response.text('private fixture')\n")
            (root / 'instance').mkdir(exist_ok=True)
            (root / 'instance/service-access.json').write_text('{"example":true,"plain":true}')
            env = {key: value for key, value in os.environ.items()
                   if not key.startswith(('DODO_', '_DODO_'))
                   and key not in {'PYTHONPATH', 'DATABASE_URL', 'UPLOAD_FOLDER'}}
            env['DODO_SECRET_KEY'] = 'isolated-service-access-fixture'
            result = subprocess.run([sys.executable, '-c', HTTP_CHECK], cwd=root, env=env,
                                    capture_output=True, text=True, timeout=60)
            self.assertEqual(result.returncode, 0, result.stderr)


HTTP_CHECK = r'''
import http.client, threading, time
from urllib.parse import urlencode
from unittest.mock import patch
import server
identity = server.HOST_ROUTES['localhost'][0]
users = [server.accounts.register(name, 'fixture-password', name+'@example.com',
    birth_date='2000-01-01', first_name='Fixture', last_name='User', dmail_local=name,
    approved=True, terms_version=server.accounts.current_terms()['id'])
    for name in ('owner', 'scoped', 'otheradmin', 'member')]
server.accounts.set_role(users[0]['id'], 'scoped', 'admin', ['example'])
server.accounts.set_role(users[0]['id'], 'otheradmin', 'admin', ['accounts'])
def session(index, audience):
    user = users[index]
    return server.accounts.issue(dict(sub=user['id'], name=user['username'], aud=audience,
        ver=server.accounts.session_version(user['id']), exp=int(time.time())+600))
httpd = server.DodoServer(('127.0.0.1', 0), None)
thread = threading.Thread(target=httpd.serve_forever, daemon=True)
thread.start()
def call(path='/', index=None, service=None, form=None, cookie=None):
    host = service+'.localhost' if service else 'localhost'
    audience = service or 'server'
    cookie_name = identity.service_session if service else identity.main_session
    headers = {'Host': host, 'Origin': 'http://'+host}
    if index is not None:
        headers['Cookie'] = cookie_name+'='+session(index, audience)
    if cookie is not None:
        headers['Cookie'] = cookie
    if form is not None:
        headers['Content-Type'] = 'application/x-www-form-urlencoded'
    client = http.client.HTTPConnection('127.0.0.1', httpd.server_address[1], timeout=5)
    try:
        client.request('POST' if form is not None else 'GET', path,
                       body=urlencode(form) if form is not None else None, headers=headers)
        response = client.getresponse()
        return response.status, response.read(), dict(response.getheaders())
    finally:
        client.close()
try:
    for index in (None, 2, 3):
        assert b'service-card' not in call(index=index)[1]
    assert b'Example</h3>' in call(index=0)[1]
    assert b'Plain</h3>' in call(index=0)[1]
    assert b'Example</h3>' in call(index=1)[1]
    assert b'Plain</h3>' not in call(index=1)[1]
    for service in ('example', 'example-chat', 'plain'):
        assert call(service=service)[0] == 303
        assert call(service=service, index=0)[0] == 200
        for index in (2, 3):
            assert call(service=service, index=index)[0] == 403
            assert call('/api/private', service=service, index=index, form={})[0] == 403
            assert call('/auth/authorize?service='+service+'&state='+'a'*64, index=index)[0] == 403
        # A previously issued ticket must also obey the current restriction.
        state = 'a'*64
        ticket = server.accounts.issue(dict(sub=users[3]['id'], name='member',
            aud='ticket:'+identity.services[service], ver=server.accounts.session_version(users[3]['id']),
            exp=int(time.time())+120, nonce='fixture-'+service, path='/',
            state=identity.csrf_token(state, 'signin:'+identity.services[service])))
        response = call('/_auth/callback?ticket='+ticket, service=service,
                        cookie=identity.service_flow+'='+state)
        assert response[0] == 403
        assert 'Set-Cookie' not in response[2]
    assert call(service='example', index=1)[0] == 200
    assert call(service='example-chat', index=1)[0] == 200
    assert call(service='plain', index=1)[0] == 403
    owner_session = session(0, 'server')
    owner_cookie = identity.main_session+'='+owner_session
    csrf = identity.csrf_token(owner_session, 'workspace')
    path = '/admin/servicestore/access'
    assert call(path, index=3, form={'csrf':csrf,'service':'example','admin_only':'no'})[0] == 403
    assert call(path, index=2, form={'csrf':csrf,'service':'example','admin_only':'no'})[0] == 403
    assert call(path, cookie=owner_cookie, form={'service':'example','admin_only':'no'})[0] == 403
    with patch.object(server.servicestore, 'start_activation') as change:
        assert call(path, cookie=owner_cookie, form={'csrf':csrf,'service':'example','admin_only':'no'})[0] == 303
        change.assert_called_once_with('example', False, setting='admin_only')
    assert b'Save visibility' in call('/admin/servicestore', index=0)[1]
    guide = '/admin/servicestore/readme?service=example'
    assert call(guide)[0] == 303
    for index in (1, 2, 3):
        assert call(guide, index=index)[0] == 403
    status, body, headers = call(guide, index=0)
    assert status == 200 and b'<h1>Fixture guide</h1>' in body
    assert headers['Cache-Control'] == 'no-store'
    assert call(guide, index=0, form={})[0] == 405
    assert call('/admin/servicestore/readme?service=../private', index=0)[0] == 404
    # Permission changes apply to existing service sessions immediately.
    server.accounts.set_role(users[0]['id'], 'scoped', 'admin', ['accounts'])
    assert call(service='example', index=1)[0] == 403
    assert call(service='example-chat', index=1)[0] == 403
finally:
    httpd.shutdown()
    httpd.server_close()
    thread.join(5)
'''
