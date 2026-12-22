"""Only run in a temporary workspace; never against real accounts or providers."""
import http.client
from http.cookies import SimpleCookie
import io
import json
import os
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
        assert all(label in content for label in (b'OpenRouter', b'GroqCloud', b'OpenCode Zen'))
        csrf[account] = re.search(rb'name="csrf-token" content="([^"]+)"', content).group(1).decode()
        assert headers['Cache-Control'] == 'no-store'
    assert b'service-card' in call('/')[1]
    assert b'service-card' not in call('/', user=2)[1]
    assert b'service-card' not in call('/', user=None)[1]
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
    # Review and publish must both reject a leftover starter with a nested app,
    # even if a client tries to bypass the review screen.
    owner_project = api('/api/projects', user=0, data={'name': 'Packaging fixture', 'service_id': 'packaging-fixture'})['id']
    root_guide = api(f'/api/projects/{owner_project}/file?path=AGENTS.md', user=0)
    assert 'already' in root_guide['content'] or 'IS the service package' in root_guide['content']
    api(f'/api/projects/{owner_project}/file', user=0, data={'path': 'services/nested/service.json', 'content': '{}', 'expected': 'new'})
    assert call(f'/api/projects/{owner_project}/review', user=0)[0] == 400
    assert call(f'/api/projects/{owner_project}/publish', user=0, data={'reviewed': True, 'revision': 'a' * 64})[0] == 400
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
    for provider in ('openrouter', 'groq', 'opencode'):
        saved = api('/api/connections', user=1, data={'name': provider, 'provider': provider, 'key': 'fixture-gateway-key-abcdef'})['id']
        assert call(f'/api/connections/{saved}/test', user=0, data={})[0] == 400
        with patch('services.vibeyourdodostack.providers.request_data', return_value={'data': [
             {'id': 'fixture-model', 'type': 'chat', 'supported_parameters': ['tools'],
              'architecture': {'input_modalities': ['text', 'image']},
              'capabilities': {'tools': {'supported': True}}, 'modalities': {'input': ['text', 'image/png']},
              'api': {'chat-completions': {'base_url': 'https://untrusted.invalid'}}}]}):
            listed = api(f'/api/connections/{saved}/test', user=1, data={})['models']
            assert listed[0]['id'] == 'fixture-model'
            caps = api(f'/api/connections/{saved}/capabilities', user=1, data={'model': 'fixture-model'})
            if provider != 'groq': assert caps['tools'] is True
        assert call('/api/connections', user=1, data={'name': 'Bad endpoint', 'provider': provider,
            'key': 'fixture-gateway-key-abcdef', 'endpoint': 'https://untrusted.invalid/api'})[0] == 400
    assert b'fixture-gateway-key' not in call('/api/state', user=1)[1]
    state = api('/api/state', user=1)
    assert len(state['templates']) == 9 and len(state['connections']) == 4
    assert {row['provider'] for row in state['connections']} == {'openai', 'openrouter', 'groq', 'opencode'}
    assert call('/api/copilot/login', user=1, data={'name': 'GitHub'}, token=False)[0] == 400
    details = {'device_code': 'private-device-code-http-fixture', 'user_code': 'TEST-CODE',
               'verification_uri': 'https://github.com/login/device', 'expires_in': 900, 'interval': 5}
    with patch('services.vibeyourdodostack.copilot_auth.post_github', return_value=details):
        flow = api('/api/copilot/login', user=1, data={'name': 'GitHub OAuth', 'client_id': 'Iv1.fixture-client'})
    assert flow['verification_uri'] == 'https://github.com/login/device' and 'device_code' not in flow
    assert call(f'/api/copilot/login/{flow["id"]}/poll', user=0, data={})[0] == 400
    assert call(f'/api/copilot/login/{flow["id"]}/cancel', user=3, data={})[0] == 400
    repository = server.service_apps['vibeyourdodostack'].state['engine'].repo
    from services.vibeyourdodostack.filesystem import SourceTree
    import hashlib
    tree = SourceTree(repository.project_dir(project))
    svg = b'<svg xmlns="http://www.w3.org/2000/svg" width="64" height="64"><rect width="64" height="64" fill="blue"/></svg>'
    tree.write('static/preview.svg', svg, 'new')
    preview_url = f'/api/projects/{project}/preview?path=static/preview.svg&revision=' + hashlib.sha256(svg).hexdigest()
    status, png, headers = call(preview_url, user=1)
    assert status == 200 and png.startswith(b'\x89PNG\r\n\x1a\n'), (status,png[:1000])
    assert headers['Cache-Control'] == 'no-store' and headers['Content-Type'].startswith('image/png')
    assert call(preview_url, user=0)[0] == 404
    assert call(preview_url, user=None)[0] != 200
    assert call(preview_url.replace('revision=', 'revision=wrong'), user=1)[0] == 409
    tree.write('static/preview.png', png, 'new')
    assert call(f'/api/projects/{project}/preview?path=static/preview.png', user=1)[0] == 200
    tree.write('static/unsafe.svg', b'<svg><script>alert(1)</script></svg>', 'new')
    assert call(f'/api/projects/{project}/preview?path=static/unsafe.svg', user=1)[0] == 400
    assert call(f'/api/projects/{project}/preview?path=../private.png', user=1)[0] == 400
    assert call(f'/api/projects/{project}/preview?path=app.py', user=1)[0] == 400

    with repository.store.transaction() as db: db.execute('UPDATE copilot_logins SET next_poll=0 WHERE id=?', (flow['id'],))
    with patch('services.vibeyourdodostack.copilot_auth.post_github', return_value={
            'access_token': 'gho_http-fixture-secret-token', 'token_type': 'bearer', 'expires_in': 3600}):
        completed = api(f'/api/copilot/login/{flow["id"]}/poll', user=1, data={})
    assert completed['state'] == 'connected' and b'gho_http-fixture-secret-token' not in call('/api/state', user=1)[1]
    assert len(api('/api/state', user=1)['connections']) == 5
    removed = completed['connection_id']
    removal = f'/api/connections/{removed}/remove'
    assert call(removal, user=1, data={'confirmed': True}, token=False)[0] == 400
    assert call(removal, user=1, data={})[0] == 400
    assert call(removal, user=3, data={'confirmed': True})[0] == 400
    assert call(removal, user=2, data={'confirmed': True})[0] == 403
    api(removal, user=1, data={'confirmed': True})
    assert len(api('/api/state', user=1)['connections']) == 4
    assert call(f'/api/connections/{removed}/test', user=1, data={})[0] == 400
    assert call('/api/connections', user=1, data={'id': removed, 'name': 'Resurrect', 'provider': 'openai'})[0] == 400
    with patch('services.vibeyourdodostack.providers.models', return_value=[{'id': 'gpt-4.1'}, {'id': 'fixture-second-model'}]):
        listed = api(f'/api/connections/{connection}/test', user=1, data={})
    assert [row['id'] for row in listed['models']] == ['gpt-4.1', 'fixture-second-model']
    assert len(next(c for c in api('/api/state', user=1)['connections'] if c['id'] == connection)['models']) == 2

    image = Image.new('RGB', (32, 32), 'green')
    output = io.BytesIO(); image.save(output, format='PNG')
    boundary = 'vibe-fixture-upload'
    multipart = (f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="sketch.png"\r\nContent-Type: image/png\r\n\r\n'.encode() + output.getvalue() + f'\r\n--{boundary}--\r\n'.encode())
    attachment = api(f'/api/chats/{chat}/attachments', user=1, raw=multipart, content_type='multipart/form-data; boundary=' + boundary)
    assert call(f'/api/chats/{chat}/attachments/{attachment["id"]}', user=0)[0] == 404
    assert call(f'/api/chats/{second_chat}/attachments/{attachment["id"]}', user=1)[0] == 400
    assert call(f'/api/chats/{chat}/attachments/{attachment["id"]}', user=1)[0] == 200

    app = server.service_apps['vibeyourdodostack']
    # Exercise configured boundaries through normal authenticated multipart routes.
    def upload_text(size):
        payload = (f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="large.txt"\r\n\r\n'.encode()
                   + b'x' * size + f'\r\n--{boundary}--\r\n'.encode())
        return call(f'/api/chats/{chat}/attachments', user=1, raw=payload,
                    content_type='multipart/form-data; boundary=' + boundary)

    from services.vibeyourdodostack import limits
    original_request_limit = app.config['MAX_CONTENT_LENGTH']
    try:
        with patch.dict(os.environ, {'VIBE_MAX_UPLOAD_MB': '1', 'VIBE_MAX_ATTACHMENT_KB': '1024', 'VIBE_MAX_ATTACHMENTS': '0'}):
            app.config['MAX_CONTENT_LENGTH'] = limits.request_bytes()
            status, body, _ = upload_text(1024 * 1024)
            assert status == 200, (status, body[:1000])
            large = json.loads(body)
            status, content, _ = call(f'/api/chats/{chat}/attachments/{large["id"]}', user=1)
            assert status == 200 and content == b'x' * (1024 * 1024)
            assert upload_text(1024 * 1024 + 1)[0] == 400
            # Oversized requests are rejected before reading the body; sending it
            # anyway races the server closing the connection (BrokenPipe on macOS).
            client = http.client.HTTPConnection('127.0.0.1', httpd.server_address[1], timeout=10)
            try:
                client.request('POST', base + f'/api/chats/{chat}/attachments', headers={
                    'Host': 'localhost', 'Origin': 'http://localhost',
                    'Cookie': identity.main_session + '=' + sessions[1] + '; ' + '; '.join(f'{name}={cookie.value}' for name, cookie in jars[1].items()),
                    'X-CSRFToken': csrf[1], 'Content-Length': str(3 * 1024 * 1024),
                    'Content-Type': 'multipart/form-data; boundary=' + boundary})
                response = client.getresponse()
                assert response.status == 413, (response.status, response.read()[:1000])
            finally:
                client.close()
        with patch.dict(os.environ, {'VIBE_MAX_ATTACHMENT_KB': '1'}):
            assert upload_text(1025)[0] == 400
        with patch.dict(os.environ, {'VIBE_MAX_ATTACHMENTS': '1'}):
            assert upload_text(1)[0] == 400
        with patch.dict(os.environ, {'VIBE_MAX_UPLOAD_MB': '0', 'VIBE_MAX_ATTACHMENT_KB': '0', 'VIBE_MAX_ATTACHMENTS': '0'}):
            app.config['MAX_CONTENT_LENGTH'] = limits.request_bytes()
            status, body, _ = upload_text(6 * 1024 * 1024)
            assert status == 200, (status, body[:1000])
            large = json.loads(body)
            status, content, _ = call(f'/api/chats/{chat}/attachments/{large["id"]}', user=1)
            assert status == 200 and len(content) == 6 * 1024 * 1024
    finally:
        app.config['MAX_CONTENT_LENGTH'] = original_request_limit
    engine = app.state['engine']
    response = {'role': 'assistant', 'text': 'Need confirmation', 'calls': [
        {'id': 'question', 'name': 'ask_user', 'args': {'question': 'Which layout?'}},
        {'id': 'write', 'name': 'write_file', 'args': {'path': 'bulk.py', 'content': 'FIXTURE=1\n', 'expected': 'new'}}]}
    with patch('services.vibeyourdodostack.engine.providers.complete', return_value=response):
        run = api(f'/api/chats/{chat}/runs', user=1, data={'connection_id': connection, 'model': 'gpt-4.1', 'prompt': 'Build this', 'attachments': [attachment['id']]})['id']
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            current = api(f'/api/runs/{run}', user=1)
            if current['run']['state'] == 'waiting': break
            time.sleep(.05)
        assert current['run']['state'] == 'waiting', current
        assert repository.run(users[1]['id'], run)['approval'] == 'mutations'
        ids = [c['id'] for c in current['pending'] if c['name'] != 'ask_user']
        bulk = f'/api/runs/{run}/approve-pending'
        assert call(bulk, user=1, data={'call_ids': ids}, token=False)[0] == 400
        assert call(bulk, user=3, data={'call_ids': ids})[0] == 503
        assert call(bulk, user=1, data={'call_ids': [c['id'] for c in current['pending']]})[0] == 400
        api(bulk, user=1, data={'call_ids': ids})
        assert any(c['name'] == 'ask_user' for c in api(f'/api/runs/{run}', user=1)['pending'])
        assert call(f'/api/connections/{connection}/remove', user=1, data={'confirmed': True})[0] == 400
        assert call(f'/api/projects/{project}/remove', user=1, data={'confirmed': True})[0] == 400
        assert call(f'/api/chats/{chat}/remove', user=1, data={'confirmed': True})[0] == 400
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
    api(f'/api/connections/{connection}/remove', user=1, data={'confirmed': True})
    assert api(f'/api/runs/{run}', user=1)['run']['state'] == 'cancelled'
    assert api(f'/api/chats/{chat}', user=1)['messages']
    # Removal stays account scoped, requires CSRF and explicit confirmation,
    # and removes dependent history/files without touching siblings or services.
    project_path = repository.project_dir(project).parent
    attachment_path = repository.instance / 'context' / attachment['id']
    assert project_path.is_dir() and attachment_path.is_file()
    for path in (f'/api/chats/{chat}/remove', f'/api/projects/{project}/remove'):
        assert call(path, user=None, data={'confirmed': True})[0] == 303
        assert call(path, user=2, data={'confirmed': True})[0] == 403
        assert call(path, user=3, data={'confirmed': True})[0] == 404
        assert call(path, user=1, data={'confirmed': True}, token=False)[0] == 400
        assert call(path, user=1, data={})[0] == 400
    # Paused jobs must also block deletion even though maintenance has ended.
    with repository.store.transaction() as db:
        db.execute("UPDATE runs SET state='paused' WHERE id=?", (run,))
    assert call(f'/api/chats/{chat}/remove', user=1, data={'confirmed': True})[0] == 400
    assert call(f'/api/projects/{project}/remove', user=1, data={'confirmed': True})[0] == 400
    assert attachment_path.is_file() and project_path.is_dir()
    with repository.store.transaction() as db:
        db.execute("UPDATE runs SET state='cancelled' WHERE id=?", (run,))
    # A failed SQL deletion restores staged private files and all rows.
    import sqlite3
    with repository.store.transaction() as db:
        db.execute("CREATE TRIGGER reject_project_delete BEFORE DELETE ON projects BEGIN SELECT RAISE(ABORT, 'fixture'); END")
    try:
        with engine.lock:
            repository.remove_workspace_item(users[1]['id'], project_id=project)
        raise AssertionError('Expected rollback')
    except sqlite3.IntegrityError:
        pass
    finally:
        with repository.store.transaction() as db:
            db.execute('DROP TRIGGER reject_project_delete')
    assert attachment_path.is_file() and project_path.is_dir()
    assert api(f'/api/chats/{chat}', user=1)['messages']
    assert not list(repository.instance.glob('.deleting-*'))
    api(f'/api/chats/{chat}/remove', user=1, data={'confirmed': True})
    assert not attachment_path.exists() and project_path.is_dir()
    assert call(f'/api/chats/{chat}', user=1)[0] == 404
    assert call(f'/api/runs/{run}', user=1)[0] == 404
    assert api(f'/api/chats/{second_chat}', user=1)['chat']['id'] == second_chat
    with repository.store.transaction() as db:
        for table in ('messages', 'runs', 'calls', 'events', 'attachments'):
            assert db.execute(f'SELECT count(*) FROM {table}').fetchone()[0] == 0
    api(f'/api/projects/{project}/remove', user=1, data={'confirmed': True})
    assert not project_path.exists()
    assert call(f'/api/chats/{second_chat}', user=1)[0] == 404
    assert call(f'/api/projects/{project}', user=1)[0] == 404
    assert api(f'/api/projects/{fallback}', user=1)['project']['id'] == fallback
    assert api(f'/api/projects/{owner_project}', user=0)['project']['id'] == owner_project
    assert (server.BASE_DIR / 'services/vibeyourdodostack/service.json').is_file()
    print('Vibe HTTP: admin-only access, CSRF/origin, account isolation, projects/chats, source revisions, attachments and maintenance controller passed')
finally:
    if 'engine' in locals() and engine.worker and engine.worker.is_alive():
        engine.stop.set(); engine.worker.join(5)
    httpd.shutdown(); httpd.server_close(); thread.join()
