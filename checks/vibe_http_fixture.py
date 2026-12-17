"""Only run in a temporary workspace; never against real accounts or providers."""
import http.client
from http.cookies import SimpleCookie
import io
import json
import re
import threading
import time
from unittest.mock import patch

from PIL import Image
import server

base = '/admin/vibeyourdodostack'
httpd = server.DodoServer(('127.0.0.1', 0), None)
thread = threading.Thread(target=httpd.serve_forever, daemon=True)
thread.start()
identity = server.HOST_ROUTES['localhost'][0]
users = [server.accounts.register(name, 'fixture-password', name + '@example.com',
    birth_date='2000-01-01', first_name='Fixture', last_name='User', dmail_local=name,
    approved=True, terms_version=server.accounts.current_terms()['id']) for name in ('owner', 'developer', 'ordinary', 'otherowner')]
server.accounts.set_role(users[0]['id'], 'developer', 'admin', ['vibeyourdodostack'])
server.accounts.set_owner('otherowner')
sessions = [server.accounts.issue(dict(sub=u['id'], name=u['username'], aud='server',
    ver=server.accounts.session_version(u['id']), exp=int(time.time()) + 600)) for u in users]
jars = [SimpleCookie() for _ in users]
csrf = {}


def call(path='/studio', *, user=0, data=None, token=True, host='localhost', raw=None, content_type=None, origin=None):
    client = http.client.HTTPConnection('127.0.0.1', httpd.server_address[1], timeout=15)
    headers = {'Host': host, 'Origin': origin or 'http://' + host, 'Accept': 'application/json' if path.startswith('/api') else 'text/html'}
    if user is not None:
        headers['Cookie'] = identity.main_session + '=' + sessions[user] + '; ' + '; '.join(f'{name}={cookie.value}' for name, cookie in jars[user].items())
        if token:
            headers['X-CSRFToken'] = csrf.get(user, '')
    body = raw if raw is not None else json.dumps(data).encode() if data is not None else None
    if body is not None:
        headers['Content-Type'] = content_type or 'application/json'
    target = path if path.startswith(('/admin', '/static')) or path == '/' else base + path
    try:
        client.request('POST' if body is not None else 'GET', target, body=body, headers=headers)
        response = client.getresponse()
        body = response.read()
        response_headers = response.getheaders()
        if user is not None:
            for name, value in response_headers:
                if name.lower() == 'set-cookie': jars[user].load(value)
        return response.status, body, dict(response_headers)
    finally:
        client.close()


def api(path, **kwargs):
    status, body, _ = call(path, **kwargs)
    assert status == 200, (path, status, body[:1000])
    return json.loads(body)


try:
    assert call(user=None)[0] == 303
    assert call(user=2)[0] == 403
    for account in (0, 1, 3):
        status, content, headers = call(user=account)
        assert status == 200 and b'VibeYourDodoStack' in content
        csrf[account] = re.search(rb'name="csrf-token" content="([^"]+)"', content).group(1).decode()
        assert headers['Cache-Control'] == 'no-store'
    assert b'service-card' not in call('/')[1]  # admin-only service has no public card
    assert call('/api/state', user=2)[0] == 403
    assert call('/api/projects', data={'name': 'bad'}, token=False)[0] == 400
    assert call('/api/projects', data={'name': 'bad'}, origin='https://wrong.invalid')[0] == 403
    status, source, headers = call('/static/studio.js')
    # Service asset URL is mounted below the admin service; root static/studio.js is unrelated.
    status, source, headers = call(base + '/static/studio.js')
    assert status == 200 and headers['Content-Type'].startswith('text/javascript')
    assert call(base + '/static/studio.js', user=2)[0] == 403
    assert call('/studio', host='vibeyourdodostack.localhost')[0] in {303, 404}

    project = api('/api/projects', user=1, data={'name': 'Fixture <script>', 'service_id': 'fixture-service', 'instructions': 'Keep docs current'})['id']
    assert api('/api/state', user=1)['projects'][0]['id'] == project
    assert api('/api/state', user=0)['projects'] == []
    assert call('/api/projects/' + project, user=0)[0] == 404
    chat = api(f'/api/projects/{project}/chats', user=1, data={'name': 'Build'})['id']
    second_chat = api(f'/api/projects/{project}/chats', user=1, data={'name': 'Refine'})['id']
    assert len(api(f'/api/projects/{project}', user=1)['chats']) == 2
    assert call(f'/api/chats/{chat}', user=3)[0] == 404
    for path in ('../server.py', '/etc/passwd', '.env', 'instance/private.json'):
        from urllib.parse import quote
        assert call(f'/api/projects/{project}/file?path={quote(path)}', user=1)[0] == 400
    assert call(f'/api/projects/{project}/file', user=1, data={'path': 'README.md', 'content': 'stale', 'expected': 'new'})[0] == 400
    content = api(f'/api/projects/{project}/file?path=README.md', user=1)
    api(f'/api/projects/{project}/file', user=1, data={'path': 'README.md', 'content': 'preserve trailing newline\n', 'expected': content['revision']})
    assert api(f'/api/projects/{project}/file?path=README.md', user=1)['content'].endswith('\n')
    assert call(f'/api/projects/{project}/review', user=1)[0] == 403
    assert call(f'/api/projects/{project}/export', user=0)[0] == 404
    # A host without the optional template submodule still creates real source.
    import shutil
    shutil.rmtree(server.BASE_DIR / 'DodoStack-service-template')
    fallback = api('/api/projects', user=1, data={'name': 'Bundled starter', 'service_id': 'fallback-service'})['id']
    assert 'app.py' in api(f'/api/projects/{fallback}', user=1)['files']

    connection = api('/api/connections', user=1, data={'name': 'Test provider', 'provider': 'openai', 'key': 'fixture-private-key-abcdef'})['id']
    assert b'fixture-private-key' not in call('/api/state', user=1)[1]
    with server.service_apps['vibeyourdodostack'].state['engine'].repo.store.transaction() as db:
        db.execute('UPDATE projects SET name=? WHERE id=?', ('Old input fixture-private-key-abcdef', project))
    assert b'fixture-private-key' not in call('/api/state', user=1)[1]
    assert api('/api/state', user=0)['connections'] == []
    assert call(f'/api/connections/{connection}/test', user=0, data={})[0] == 400
    assert call('/api/connections', user=1, data={'name': 'No SSRF', 'provider': 'ollama', 'endpoint': 'http://169.254.169.254/api'})[0] == 400

    image = Image.new('RGB', (32, 32), 'green')
    output = io.BytesIO(); image.save(output, format='PNG')
    boundary = 'vibe-fixture-upload'
    multipart = (f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="sketch.png"\r\nContent-Type: image/png\r\n\r\n'.encode() + output.getvalue() + f'\r\n--{boundary}--\r\n'.encode())
    attachment = api(f'/api/chats/{chat}/attachments', user=1, raw=multipart, content_type='multipart/form-data; boundary=' + boundary)
    assert call(f'/api/chats/{chat}/attachments/{attachment["id"]}', user=0)[0] == 404
    assert call(f'/api/chats/{second_chat}/attachments/{attachment["id"]}', user=1)[0] == 400
    assert call(f'/api/chats/{chat}/attachments/{attachment["id"]}', user=1)[0] == 200

    app = server.service_apps['vibeyourdodostack']
    engine = app.state['engine']
    response = {'role': 'assistant', 'text': 'Need confirmation', 'calls': [{'id': 'question', 'name': 'ask_user', 'args': {'question': 'Which layout?'}}]}
    with patch('services.vibeyourdodostack.engine.providers.complete', return_value=response):
        run = api(f'/api/chats/{chat}/runs', user=1, data={'connection_id': connection, 'model': 'gpt-4.1', 'prompt': 'Build this', 'attachments': [attachment['id']]})['id']
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            current = api(f'/api/runs/{run}', user=1)
            if current['run']['state'] == 'waiting': break
            time.sleep(.05)
        assert current['run']['state'] == 'waiting', current
        assert call('/api/state', user=0)[0] == 503
        assert call('/api/state', user=3)[0] == 503
        assert call('/', user=1)[0] == 503
        assert call(base + '/static/studio.js', user=1)[0] == 200
        assert call('/static/account-menu.css', user=1)[0] == 200
        assert call('/api/state', user=None)[0] == 503
        assert api(f'/api/runs/{run}', user=1)['pending']
        api(f'/api/runs/{run}/heartbeat', user=1, data={})
        assert call(f'/api/runs/{run}/control', user=1, data={'action': 'cancel'}, token=False)[0] == 400
        api(f'/api/runs/{run}/control', user=1, data={'action': 'cancel'})
        engine.worker.join(8)
        assert not server.updates.maintenance
        assert api(f'/api/runs/{run}', user=1)['run']['state'] == 'cancelled'
    assert call('/api/state', user=0)[0] == 200
    assert call(f'/api/runs/{run}', user=3)[0] == 404
    assert call(f'/api/runs/{run}/control', user=3, data={'action': 'resume'})[0] == 404
    print('Vibe HTTP: admin-only access, CSRF/origin, account isolation, projects/chats, source revisions, attachments and maintenance controller passed')
finally:
    if 'engine' in locals() and engine.worker and engine.worker.is_alive():
        engine.stop.set(); engine.worker.join(5)
    httpd.shutdown(); httpd.server_close(); thread.join()
