"""Executed only inside a temporary source copy by test_updates.py."""
import http.client
import json
from pathlib import Path
import shutil
from http.cookies import SimpleCookie
import re
import threading
import time
from urllib.parse import urlencode
from unittest.mock import patch
import server

httpd = server.DodoServer(("127.0.0.1", 0), None)
thread = threading.Thread(target=httpd.serve_forever, daemon=True)
thread.start()
port = httpd.server_address[1]
identity = server.HOST_ROUTES["localhost"][0]
sessions = {}
jars = {}


def call(path, *, user=None, method="GET", form=None, host="localhost", headers=None):
    cookies = ""
    if user:
        if user['id'] not in sessions:
            sessions[user['id']] = server.accounts.issue(dict(sub=user["id"], name=user["username"], aud="server",
                                          ver=server.accounts.session_version(user["id"]), exp=int(time.time()) + 600))
        cookies = identity.main_session + "=" + sessions[user['id']] + '; ' + jars.get(user['id'], '')
    body = urlencode(form) if form is not None else None
    client = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        client.request(method, path, body=body,
                       headers={"Host": host, "Cookie": cookies, "Content-Type": "application/x-www-form-urlencoded",
                                "Origin": "http://" + host, **(headers or {})})
        response = client.getresponse()
        result_headers = response.getheaders()
        if user:
            jar = SimpleCookie(jars.get(user['id'], ''))
            for name, value in result_headers:
                if name.lower() == 'set-cookie':
                    jar.load(value)
            jars[user['id']] = '; '.join(f'{name}={cookie.value}' for name, cookie in jar.items() if cookie.value)
        return response.status, response.read(), dict(result_headers)
    finally:
        client.close()


try:
    assert call("/admin/updates")[2]["Location"] == "/signup"
    assert call("/admin/servicestore")[2]["Location"] == "/signup"
    users = []
    for name in ("owner", "admin", "member"):
        users.append(server.accounts.register(name, "strongfixturepassword", name + "@example.com",
                     birth_date="2000-01-01", first_name="Test", last_name="Fixture", dmail_local=name,
                     approved=True, terms_version=server.accounts.current_terms()["id"]))
    owner, admin, member = users
    assert call('/admin/updates')[2]['Location'] == '/login'
    assert call('/admin/servicestore')[2]['Location'] == '/login'
    server.accounts.set_owner("owner")
    server.accounts.set_role(owner["id"], "admin", "admin", ["accounts"])
    for user in (admin, member):
        assert call("/admin/servicestore", user=user)[0] == 403
        assert call("/admin/servicestore/install", user=user, method="POST")[0] == 403
        assert call('/admin/servicestore/toggle', user=user, method='POST')[0] == 403
        for action in ('check', 'source', 'update', 'update-all'):
            assert call('/admin/servicestore/' + action, user=user, method='POST')[0] == 403
        assert b'/admin/servicestore' not in call("/admin", user=user)[1]
        assert call("/admin/updates", user=user)[0] == 403
        for action in ("check", "install"):
            assert call("/admin/updates/" + action, user=user, method="POST")[0] == 403
        assert b'/admin/updates' not in call("/admin", user=user)[1]
    assert b'/admin/updates' in call("/admin", user=owner)[1]
    assert b'/admin/servicestore' in call("/admin", user=owner)[1]
    status, body, headers = call("/admin/servicestore", user=owner)
    assert status == 200 and b"Built-in services" in body and b"Install from Git" in body
    assert headers['Cache-Control'] == 'no-store'
    csrf = re.search(rb'name="csrf" value="([^"]+)"', body).group(1).decode()
    assert call('/admin/servicestore/install', user=owner)[2]['Location'] == '/admin/servicestore'
    assert call('/admin/servicestore', user=owner, method='POST')[0] == 405
    for action, operation, form, args in [
        ('check', 'start_check', {}, ()),
        ('source', 'set_source', {'service': 'todo', 'source': 'git', 'repository': 'https://codeberg.org/owner/repo.git'},
         ('todo', 'git', 'https://codeberg.org/owner/repo.git'))]:
        path = '/admin/servicestore/' + action
        assert call(path, user=owner)[2]['Location'] == '/admin/servicestore'
        with patch.object(server.servicestore, operation) as check:
            assert call(path, user=owner, method='POST', form=form)[0] == 403
            check.assert_not_called()
            result = call(path, user=owner, method='POST', form={'csrf': csrf, **form})
            assert result[0] == 303 and result[2]['Location'] == '/admin/servicestore'
            check.assert_called_once_with(*args)
            assert not server.updates.maintenance
    server.servicestore.checks['todo'] = dict(status='available', kind='builtin', source='todo', current='a'*64,
                                             latest='b'*64, message='A built-in update is available.')
    body = call('/admin/servicestore', user=owner)[1]
    assert b'Update available' in body and b'Check for updates' in body and b'Update source' in body
    assert b'action="/admin/servicestore/update"' in body and b'aria-label="Update DodoTodo"' in body
    server.servicestore.checks.clear()
    with patch.object(server.servicestore, 'start_install') as install:
        assert call('/admin/servicestore/install', user=owner, method='POST')[0] == 403
        assert call('/admin/servicestore/install', user=owner, method='POST',
                    form={'csrf': csrf, 'source': 'builtin', 'service': 'todo'},
                    headers={'Origin': 'http://other.invalid'})[0] == 403
        install.assert_not_called()
        for form, args in [({'source': 'builtin', 'service': 'todo'}, ('builtin', 'todo')),
                           ({'source': 'git', 'repository': 'https://codeberg.org/owner/repo.git'},
                            ('git', 'https://codeberg.org/owner/repo.git'))]:
            result = call('/admin/servicestore/install', user=owner, method='POST', form={'csrf': csrf, **form})
            assert result[0] == 303 and result[2]['Location'] == '/admin/servicestore/maintenance'
            install.assert_called_with(*args, confirmed=False)
    # Untrusted repositories are blocked server-side until their warning is acknowledged.
    server.updates.restart = lambda: None
    with patch('dodo.servicestore.Thread') as thread:
        status, body, _ = call('/admin/servicestore/install', user=owner, method='POST',
            form={'csrf': csrf, 'source': 'git', 'repository': 'https://codeberg.org/owner/repo.git'})
        assert status == 303
        status, body, _ = call('/admin/servicestore', user=owner)
        assert status == 200 and b'This service may be unsafe' in body and b'confirm_untrusted' in body
        thread.assert_not_called()
        result = call('/admin/servicestore/install', user=owner, method='POST',
            form={'csrf': csrf, 'source': 'git', 'repository': 'https://codeberg.org/owner/repo.git', 'confirm_untrusted': 'yes'})
        assert result[0] == 303 and result[2]['Location'] == '/admin/servicestore/maintenance'
        assert server.updates.maintenance
        assert call('/admin/servicestore/maintenance', user=owner)[0] == 503
        thread.return_value.start.assert_called_once()
    server.updates.operation.release()
    server.updates.maintenance = False
    server.servicestore.set_state(busy=False)
    assert call('/admin/servicestore/maintenance', user=owner)[2]['Location'] == '/admin/servicestore'
    with patch.object(server.servicestore, 'start_activation') as activate:
        assert call('/admin/servicestore/toggle', user=owner)[2]['Location'] == '/admin/servicestore'
        assert call('/admin/servicestore/toggle', user=owner, method='POST')[0] == 403
        assert call('/admin/servicestore/toggle', user=owner, method='POST',
            form={'csrf': csrf, 'service': 'todo', 'enabled': 'no'})[2]['Location'] == '/admin/servicestore/maintenance'
        activate.assert_called_once_with('todo', False)
    # Failed actions use POST/redirect/GET, preserving a private, signed one-use notice.
    from dodo.servicestore import StoreError
    with patch.object(server.servicestore, 'start_activation', side_effect=StoreError('Fixture busy operation')):
        result = call('/admin/servicestore/toggle', user=owner, method='POST',
            form={'csrf': csrf, 'service': 'todo', 'enabled': 'no'})
        assert result[0] == 303 and result[2]['Location'] == '/admin/servicestore'
    assert b'Fixture busy operation' in call('/admin/servicestore', user=owner)[1]
    assert b'Fixture busy operation' not in call('/admin/servicestore', user=owner)[1]
    for action in ('toggle', 'install', 'check', 'source', 'update', 'update-all'):
        assert call('/admin/servicestore/' + action, user=owner)[2]['Location'] == '/admin/servicestore'
        assert call('/admin/servicestore/' + action, user=owner, method='HEAD')[2]['Location'] == '/admin/servicestore'
    with patch.object(server.servicestore, 'start_update') as update:
        assert call('/admin/servicestore/update', user=owner, method='POST')[0] == 403
        result = call('/admin/servicestore/update', user=owner, method='POST',
            form={'csrf': csrf, 'service': 'todo', 'version': 'b'*64})
        assert result[2]['Location'] == '/admin/servicestore/maintenance'
        update.assert_called_once_with('todo', 'b'*64, confirmed=False)
    from dodo.servicestore import UntrustedService
    with patch.object(server.servicestore, 'start_update', side_effect=UntrustedService(
            'Publisher review', repository='https://codeberg.org/owner/repo.git', service='todo', revision='b'*64)):
        result = call('/admin/servicestore/update', user=owner, method='POST',
            form={'csrf': csrf, 'service': 'todo', 'version': 'b'*64})
        assert result[2]['Location'] == '/admin/servicestore'
    body = call('/admin/servicestore', user=owner)[1]
    assert b'Update anyway' in body and b'action="/admin/servicestore/update"' in body
    with patch.object(server.servicestore, 'start_update') as update:
        call('/admin/servicestore/update', user=owner, method='POST',
             form={'csrf': csrf, 'service': 'todo', 'version': 'b'*64, 'confirm_untrusted': 'yes'})
        update.assert_called_once_with('todo', 'b'*64, confirmed=True)
    with patch.object(server.servicestore, 'start_update_all') as update_all:
        assert call('/admin/servicestore/update-all', user=owner, method='POST')[0] == 403
        result = call('/admin/servicestore/update-all', user=owner, method='POST', form={'csrf': csrf,
            'versions': json.dumps({'todo': 'b'*64}), 'plan': 'c'*64})
        assert result[2]['Location'] == '/admin/servicestore/maintenance'
        update_all.assert_called_once_with({'todo': 'b'*64}, 'c'*64, confirmed=False)
    from dodo.servicestore import UntrustedUpdates
    batch = dict(operations=[], versions={'todo': 'b'*64}, digest='c'*64,
                 untrusted=[dict(service='DodoTodo', repository='https://codeberg.org/owner/repo.git')])
    with patch.object(server.servicestore, 'start_update_all', side_effect=UntrustedUpdates(batch['digest'])):
        assert call('/admin/servicestore/update-all', user=owner, method='POST', form={'csrf': csrf,
            'versions': json.dumps(batch['versions']), 'plan': batch['digest']})[2]['Location'] == '/admin/servicestore'
    with patch.object(server.servicestore, 'update_all_plan', return_value=batch):
        body = call('/admin/servicestore', user=owner)[1]
        assert b'Update all anyway' in body and b'Some services may be unsafe' in body
        assert b'https://codeberg.org/owner/repo.git' in body
    with patch.object(server.servicestore, 'start_update_all') as update_all:
        call('/admin/servicestore/update-all', user=owner, method='POST', form={'csrf': csrf,
            'versions': json.dumps(batch['versions']), 'plan': batch['digest'], 'confirm_untrusted': 'yes'})
        update_all.assert_called_once_with(batch['versions'], batch['digest'], confirmed=True)
    server.updates.set_state(current="a" * 40, latest="b" * 40, available=True)
    status, body, _ = call("/admin/updates", user=owner)
    assert status == 200 and b"Install update and restart" in body
    assert b"a" * 40 in body and b"b" * 40 in body
    csrf = re.search(rb'name="csrf" value="([^"]+)"', body).group(1).decode()
    for action in ("check", "install"):
        assert call("/admin/updates/" + action, user=owner)[0] == 405
        with patch.object(server.updates, "start_check") as check, patch.object(server.updates, "start_update") as install:
            assert call("/admin/updates/" + action, user=owner, method="POST")[0] == 403
            check.assert_not_called()
            install.assert_not_called()
            assert call("/admin/updates/" + action, user=owner, method="POST",
                        form={"csrf": csrf, "version": "b" * 40})[0] == 303
            (check if action == "check" else install).assert_called_once()
    assert call("/admin/updates", user=owner, method="DELETE")[0] == 405
    server.updates.maintenance = True
    for host in ("localhost", "todo.localhost", "dodotv.localhost", "dodokey.localhost"):
        status, body, headers = call("/", host=host)
        assert status == 503 and b"Maintenance break" in body
        assert headers["Retry-After"] == "10" and headers["Cache-Control"] == "no-store"
        status, body, headers = call("/api/example", host=host, headers={"Accept": "application/json"})
        assert status == 503 and headers["Content-Type"] == "application/json"
        assert b'"status": 503' in body
    assert call("/", method="HEAD")[1] == b""
    server.updates.maintenance = False
    assert call("/")[0] == 200
    # A missing dependency must return real HTTP traffic to the old installation.
    from dodo.servicestore import StoreError, source_revision
    from dodo.services import discover_services
    package = Path('builtin/recoveryfixture')
    package.mkdir()
    (package / 'app.py').write_text('app = None\n')
    (package / 'logo.png').write_bytes(b'fixture')
    (package / 'service.json').write_text(json.dumps(dict(
        id='recoveryfixture', name='Recovery fixture', description='Recovery regression',
        entrypoint='app:app', logo='logo.png',
        backup=dict(description='Fixture data', paths=[dict(path='/data', kind='directory')]))))
    shutil.copytree(package, Path('services/recoveryfixture'))
    previous = discover_services(Path('services'))['recoveryfixture']
    fingerprint = source_revision(previous)
    (package / 'requirements.txt').write_text('fixture-unavailable==0\n')
    expected = source_revision(discover_services(Path('builtin'))['recoveryfixture'])
    server.updates.operation.acquire()
    server.updates.maintenance = True
    assert call('/')[0] == 503
    with patch.object(server.servicestore, 'run', side_effect=StoreError('Dependency preflight failed.')):
        server.servicestore.apply_update(previous, dict(kind='builtin', source='recoveryfixture'), expected, fingerprint)
    assert call('/')[0] == 200
    status, body, _ = call('/admin/servicestore', user=owner)
    assert status == 200 and b'Dependency preflight failed.' in body
    assert not server.updates.operation.locked()
    print("Update HTTP routes passed: owner access, CSRF, pinned version and all-service maintenance")
finally:
    server.updates.maintenance = False
    httpd.shutdown()
    httpd.server_close()
    thread.join()
