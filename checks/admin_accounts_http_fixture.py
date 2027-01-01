"""Run only in the temporary workspace created by test_admin_accounts."""
import http.client
import re
import threading
import time
from urllib.parse import parse_qs, urlencode, urlsplit

import server
from dodo.account_deletion import process_pending

# Simulate the supervisor's next-worker pass after requests have drained. This
# fixture has no installed apps/background writers and only temporary stores.
def restart_for_erasure():
    process_pending(server.BASE_DIR, server.accounts, server.account_deletion.inherited)
    with server.updates.requests:
        server.updates.maintenance = False
server.updates.restart = restart_for_erasure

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
    assert '<summary>Info</summary>' in body and 'owner@example.com' in body
    owner_csrf = re.search(r'name="csrf" value="([^"]+)"', body).group(1)
    status, body, _ = call(user=1)
    assert status == 200 and '/admin/terms' not in body and '/admin/delete' not in body
    assert 'Managed by owners' in body
    assert '@example.com' not in body and '<summary>Info</summary>' not in body
    admin_csrf = re.search(r'name="csrf" value="([^"]+)"', body).group(1)
    version = server.accounts.current_terms()['id']
    status, original_editor, _ = call('/admin/terms', form=dict(csrf=owner_csrf, action='original', body=''))
    assert status == 200 and 'Original terms loaded into the editor' in original_editor
    assert 'Third-Party and Unofficial Services' in original_editor
    assert 'name="action" value="original" formnovalidate' in original_editor
    assert server.accounts.current_terms()['id'] == version
    status, preview, _ = call('/admin/terms', form=dict(csrf=owner_csrf, action='preview',
        terms_version=version, body='# Unsaved preview\n\n**Bold** <script>unsafe</script>'))
    assert status == 200 and '<h1>Unsaved preview</h1>' in preview and '<strong>Bold</strong>' in preview
    assert '<script>unsafe</script>' not in preview and 'Draft preview' in preview
    assert server.accounts.current_terms()['id'] == version
    assert call('/admin/terms', user=1)[0] == 403
    assert call('/admin/terms', user=1, form=dict(csrf=admin_csrf, body='Unauthorized', terms_version=version))[0] == 403
    assert call('/admin/delete', user=1, form=dict(csrf=admin_csrf, account_id=users[2]['id']))[0] == 403
    assert server.accounts.account(users[2]['id']) and server.accounts.current_terms()['id'] == version
    assert call('/admin/delete')[0] == 405
    assert call('/admin/delete', form=dict(account_id=users[2]['id']))[0] == 403
    assert call('/admin/delete', form=dict(csrf=owner_csrf, account_id=users[0]['id']))[0] == 200
    assert server.accounts.account(users[0]['id'])
    assert 'Keep at least one approved owner.' in call('/admin/delete', form=dict(csrf=owner_csrf, account_id=users[0]['id'], confirm_delete='yes'))[1]
    status, body, _ = call('/admin?q=MEM&role=member')
    assert status == 200 and '1 account found' in body and '<h2>member' in body and '<h2>other' not in body
    assert 'q=MEM' in body and 'role=member' in body
    assert 'No matching accounts' in call('/admin?q=%25')[1]
    assert '&lt;script&gt;' in call('/admin?q=%3Cscript%3E')[1]
    # Managers can still approve members, and searches survive form submissions.
    route = '/admin/pending?q=member&role=member&page=1'
    response = call(route, user=1, form=dict(csrf=admin_csrf, account_id=users[2]['id'], reason='Review access <script>unsafe</script>'))
    assert response[0] == 303
    assert parse_qs(urlsplit(response[2]['Location']).query)['q'] == ['member']
    assert server.accounts.account(users[2]['id'])['approved']
    review = server.accounts.account_action_requests(users[0]['id'])[0]
    assert 'Requests awaiting your approval' in call('/admin')[1]
    assert 'Review access &lt;script&gt;unsafe&lt;/script&gt;' in call('/admin')[1]
    assert 'Review access' not in call('/admin', user=1)[1]
    assert review['reason'] == 'Review access <script>unsafe</script>'
    assert call('/admin/review', user=1, form=dict(csrf=admin_csrf, request_id=review['id'], decision='approve'))[0] == 403
    assert call('/admin/review', form=dict(request_id=review['id'], decision='approve'))[0] == 403
    assert call('/admin/review', form=dict(csrf=owner_csrf, request_id=review['id'], decision='approve'))[0] == 303
    assert '<h2>member' in call('/admin?status=pending')[1]
    assert call('/admin/approve', user=1, form=dict(csrf=admin_csrf, username='member'))[0] == 303
    response = call('/admin/role?q=other&role=member',
                    form=dict(csrf=owner_csrf, username='other', role='admin'))
    assert response[0] == 303
    assert parse_qs(urlsplit(response[2]['Location']).query)['role'] == ['member']
    assert call('/admin/delete', form=dict(csrf=owner_csrf, account_id=users[3]['id'], confirm_delete='yes'))[0] == 303
    assert server.accounts.account(users[3]['id']) is None
    deadline = time.monotonic() + 5
    while server.updates.maintenance and time.monotonic() < deadline:
        time.sleep(.01)
    assert not server.updates.maintenance
    # Pending users can save only their own introduction; private details are fetched separately.
    pending = server.accounts.register('pending', 'fixture-password', 'pending@example.com',
        birth_date='2000-01-01', first_name='Pending', last_name='Person', dmail_local='pending',
        approved=False, terms_version=version)
    sessions.append(server.accounts.issue(dict(sub=pending['id'], name='pending', aud='server',
        ver=server.accounts.session_version(pending['id']), exp=int(time.time()) + 600)))
    pending_index = len(sessions) - 1
    assert call('/account/pending', user=None)[2]['Location'] == '/login'
    status, body, headers = call('/account/pending', user=pending_index)
    assert status == 200 and 'name="about"' in body and headers['Referrer-Policy'] == 'strict-origin'
    pending_csrf = re.search(r'name="csrf" value="([^"]+)"', body).group(1)
    assert call('/account/pending', user=pending_index, form=dict(about='Rejected'))[0] == 403
    intro = '<script>alert(1)</script>\nPlease approve me.'
    assert call('/account/pending', user=pending_index,
        form=dict(csrf=pending_csrf, about=intro, account_id=users[0]['id']))[0] == 303
    assert server.accounts.pending_about(users[0]['id']) == ''
    assert server.accounts.pending_about(pending['id']) == intro
    assert '&lt;script&gt;' in call('/account/pending', user=pending_index)[1]
    assert call('/account/pending', user=pending_index,
        form=dict(csrf=pending_csrf, about='x' * 4001))[0] == 400
    info_path = '/admin/info?account_id=' + str(pending['id'])
    assert call(info_path, user=None)[2]['Location'] == '/login'
    sessions[2] = server.accounts.issue(dict(sub=users[2]['id'], name='member', aud='server',
        ver=server.accounts.session_version(users[2]['id']), exp=int(time.time()) + 600))
    assert call(info_path, user=2)[0] == 403
    assert call('/admin/info?account_id=999999')[0] == 404
    assert call(info_path, form={})[0] == 405
    assert call(info_path, user=1)[0] == 403
    assert "/admin/info" not in call("/admin", user=1)[1]
    for actor in (0,):
        status, body, headers = call(info_path, user=actor)
        assert status == 200 and headers['Cache-Control'] == 'no-store'
        assert 'pending@example.com' in body and 'Pending Person' in body and intro not in body
        assert '&lt;script&gt;' in body and 'Please approve me.' in body
    assert '<summary>Info</summary>' in call('/admin')[1]
    assert 'pending@example.com' in call('/admin')[1]
    admin_accounts = call('/admin', user=1)[1]
    assert 'pending@example.com' not in admin_accounts
    assert '<summary class="button">About' in admin_accounts
    assert '&lt;script&gt;alert(1)&lt;/script&gt;' in admin_accounts
    assert '<script>alert(1)</script>' not in admin_accounts
    assert 'Please approve me.' in admin_accounts
    assert '<summary>Info</summary>' not in admin_accounts
    assert 'Pending Person' not in admin_accounts
    assert '<summary class="button">About' in call('/admin')[1]
    assert call('/admin/terms', form=dict(csrf=owner_csrf, body='Updated owner terms', terms_version=version))[0] == 303
    assert server.accounts.current_terms()['body'] == 'Updated owner terms'
    print('Owner-only terms/deletion and searchable compact accounts passed through HTTP routes.')
finally:
    httpd.shutdown()
    httpd.server_close()
    thread.join()
