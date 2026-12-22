"""Run only in test_setup's disposable checkout; always stop the HTTP server."""
import http.client
from http.cookies import SimpleCookie
import re
import threading
from urllib.parse import urlencode

import server

httpd = server.DodoServer(('127.0.0.1', 0), None)
thread = threading.Thread(target=httpd.serve_forever, daemon=True)
thread.start()
cookies = SimpleCookie()


def call(path='/signup', form=None, *, host='localhost', method=None):
    client = http.client.HTTPConnection('127.0.0.1', httpd.server_address[1], timeout=5)
    try:
        client.request(method or ('GET' if form is None else 'POST'), path,
                       body=None if form is None else urlencode(form),
                       headers={'Host': host, 'Origin': 'http://' + host,
                                'Content-Type': 'application/x-www-form-urlencoded',
                                'Cookie': '; '.join(f'{key}={value.value}' for key, value in cookies.items())})
        response = client.getresponse()
        headers = response.getheaders()
        for key, value in headers:
            if key.lower() == 'set-cookie':
                cookies.load(value)
        return response.status, response.read().decode(), dict(headers)
    finally:
        client.close()


try:
    for path in ('/', '/login', '/admin', '/account/profile', '/forgot-password', '/api/anything', '/missing'):
        assert call(path)[2]['Location'] == '/signup'
    assert call('/login', method='HEAD')[2]['Location'] == '/signup'
    assert call('/login', dict(username='nobody', password='wrong'))[2]['Location'] == '/signup'
    identity = server.HOST_ROUTES['localhost'][0]
    server.HOST_ROUTES['todo.localhost'] = (identity, 'todo')
    try:
        assert call('/', host='todo.localhost')[2]['Location'] == identity.workspace_url + '/signup'
        assert call('/signup', host='todo.localhost')[2]['Location'] == identity.workspace_url + '/signup'
    finally:
        del server.HOST_ROUTES['todo.localhost']
    assert call('/static/signup.js')[0] == 200
    assert call('/terms')[0] == 200
    status, page, headers = call()
    assert status == 200 and 'name="start_code"' in page
    assert 'Already have an account?' not in page and 'href="/login' not in page
    assert headers['Cache-Control'] == 'no-store'
    csrf = re.search(r'name="csrf" value="([^"]+)"', page).group(1)
    form = dict(username='owner', password='fixture-password', password_confirmation='fixture-password',
                email='owner@example.com', birth_date='2000-01-01', first_name='Test', last_name='User',
                dmail_local='owner', accept_terms='yes', terms_version=server.accounts.current_terms()['id'], csrf=csrf)
    code = server.accounts.new_start_code()
    assert call(form=dict(form, start_code=code, csrf='wrong'))[0] == 403
    for fields in (form, dict(form, start_code='wrong')):
        status, page, _ = call(form=fields)
        assert status == 200 and 'Enter the start code' in page and code not in page
        assert server.accounts.needs_start_code()
    status, _, headers = call(form=dict(form, start_code=code))
    assert status == 303 and headers['Location'] == '/admin/setup-wizard'
    assert call('/admin')[0] == 200
    status, page, _ = call('/admin/setup-wizard')
    assert status == 200 and 'Setup wizard (0/7)' in page
    wizard_csrf = re.search(r'name="csrf" value="([^"]+)"', page).group(1)
    assert call('/admin/setup-wizard/step', dict(step='welcome', status='done'))[0] == 403
    assert call('/admin/setup-wizard/install', dict(csrf=wizard_csrf, service='todo'))[0] == 400  # No restart in fixture.
    assert call('/admin/setup-wizard/step', dict(csrf=wizard_csrf, step='welcome', status='done'))[0] == 303
    assert 'Setup wizard (1/7)' in call('/admin')[1]
    for step in ('network', 'domain', 'https', 'two-factor', 'services', 'tour'):
        assert call('/admin/setup-wizard/step', dict(csrf=wizard_csrf, step=step, status='skipped'))[0] == 303
    assert 'Setup wizard (' not in call('/admin')[1]
    assert call('/admin/setup-wizard')[2]['Location'] == '/admin'
    owner = server.accounts.account(server.accounts.list_accounts()[0]['id'])
    assert owner['is_owner'] and owner['approved']
    # A separate signed-out browser cannot inherit the owner session.
    cookies.clear()
    assert call('/admin')[2]['Location'] == '/login'
    assert call('/admin/setup-wizard')[2]['Location'] == '/login'
    status, page, _ = call()
    assert status == 200 and 'name="start_code"' not in page
    assert 'Already have an account?' in page and 'href="/login' in page
    form.update(username='member', email='member@example.com', dmail_local='member',
                csrf=re.search(r'name="csrf" value="([^"]+)"', page).group(1))
    assert call(form=form)[0] == 303
    member = next(user for user in server.accounts.list_accounts() if user['username'] == 'member')
    assert not member['is_owner'] and not member['approved']
finally:
    httpd.shutdown()
    httpd.server_close()
    thread.join(timeout=5)
    server.updates.stopped.set()
