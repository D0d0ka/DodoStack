"""Run only in the temporary workspace created by test_admin_accounts."""
import http.client
import re
import threading
import time
from urllib.parse import parse_qs, urlencode, urlsplit

import server

httpd = server.DodoServer(('127.0.0.1', 0), None)
thread = threading.Thread(target=httpd.serve_forever, daemon=True)
thread.start()
identity = server.HOST_ROUTES['localhost'][0]
users = [server.accounts.register(name, 'fixture-password', name + '@example.com',
    birth_date='2000-01-01', first_name='Test', last_name='User', dmail_local=name,
    approved=True, terms_version=server.accounts.current_terms()['id'])
    for name in ('owner', 'manager', 'member', 'other')]
server.accounts.set_role(users[0]['id'], 'manager', 'admin', ['accounts'])
sessions = [server.accounts.issue(dict(sub=u['id'], name=u['username'], aud='server',
    ver=server.accounts.session_version(u['id']), exp=int(time.time()) + 600)) for u in users]


def call(path='/admin', *, user=0, form=None):
    client = http.client.HTTPConnection('127.0.0.1', httpd.server_address[1], timeout=5)
    try:
        client.request('POST' if form is not None else 'GET', path,
            body=urlencode(form) if form is not None else None,
            headers={'Host': 'localhost', 'Origin': 'http://localhost',
                     'Cookie': identity.main_session + '=' + sessions[user] if user is not None else '',
                     'Content-Type': 'application/x-www-form-urlencoded'})
        response = client.getresponse()
        return response.status, response.read().decode(), dict(response.getheaders())
    finally:
        client.close()


try:
    assert call(user=None)[2]['Location'] == '/login'
    assert call(user=2)[0] == 403
    status, body, headers = call()
    assert status == 200 and headers['Cache-Control'] == 'no-store'
    assert headers['Referrer-Policy'] == 'strict-origin'
    assert '/admin/terms' in body and '/admin/delete?' in body
    assert '<details class="account-manage"><summary>' in body
    assert 'name="q"' in body and 'name="status"' in body and 'name="role"' in body
    assert not re.search(r'<details[^>]*\bopen\b', body)
    assert '@example.com' not in body and '2000-01-01' not in body and 'Test User' not in body
    owner_csrf = re.search(r'name="csrf" value="([^"]+)"', body).group(1)
    status, body, _ = call(user=1)
    assert status == 200 and '/admin/terms' not in body and '/admin/delete' not in body
    assert 'Managed by owners' in body
    admin_csrf = re.search(r'name="csrf" value="([^"]+)"', body).group(1)
    version = server.accounts.current_terms()['id']
    assert call('/admin/terms', user=1)[0] == 403
    assert call('/admin/terms', user=1, form=dict(csrf=admin_csrf, body='Unauthorized', terms_version=version))[0] == 403
    assert call('/admin/delete', user=1, form=dict(csrf=admin_csrf, account_id=users[2]['id']))[0] == 403
    assert server.accounts.account(users[2]['id']) and server.accounts.current_terms()['id'] == version
    assert call('/admin/delete')[0] == 405
    assert call('/admin/delete', form=dict(account_id=users[2]['id']))[0] == 403
    assert call('/admin/delete', form=dict(csrf=owner_csrf, account_id=users[0]['id']))[0] == 200
    assert server.accounts.account(users[0]['id'])
    assert 'Keep at least one approved owner.' in call('/admin/delete', form=dict(csrf=owner_csrf, account_id=users[0]['id']))[1]
    status, body, _ = call('/admin?q=MEM&role=member')
    assert status == 200 and '1 account found' in body and '<h2>member' in body and '<h2>other' not in body
    assert 'q=MEM' in body and 'role=member' in body
    assert 'No matching accounts' in call('/admin?q=%25')[1]
    assert '&lt;script&gt;' in call('/admin?q=%3Cscript%3E')[1]
    # Managers can still approve members, and searches survive form submissions.
    route = '/admin/pending?q=member&role=member&page=1'
    response = call(route, user=1, form=dict(csrf=admin_csrf, account_id=users[2]['id']))
    assert response[0] == 303
    assert parse_qs(urlsplit(response[2]['Location']).query)['q'] == ['member']
    assert '<h2>member' in call('/admin?status=pending')[1]
    assert call('/admin/approve', user=1, form=dict(csrf=admin_csrf, username='member'))[0] == 303
    response = call('/admin/role?q=other&role=member',
                    form=dict(csrf=owner_csrf, username='other', role='admin'))
    assert response[0] == 303
    assert parse_qs(urlsplit(response[2]['Location']).query)['role'] == ['member']
    assert call('/admin/delete', form=dict(csrf=owner_csrf, account_id=users[3]['id']))[0] == 303
    assert server.accounts.account(users[3]['id']) is None
    assert call('/admin/terms', form=dict(csrf=owner_csrf, body='Updated owner terms', terms_version=version))[0] == 303
    assert server.accounts.current_terms()['body'] == 'Updated owner terms'
    print('Owner-only terms/deletion and searchable compact accounts passed through HTTP routes.')
finally:
    httpd.shutdown()
    httpd.server_close()
    thread.join()
