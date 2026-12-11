"""Run only in the temporary workspace created by test_profile_settings."""
import http.client
import re
import threading
import time
from urllib.parse import urlencode

import server

httpd = server.DodoServer(('127.0.0.1', 0), None)
thread = threading.Thread(target=httpd.serve_forever, daemon=True)
thread.start()
identity = server.HOST_ROUTES['localhost'][0]
users = [server.accounts.register(name, 'fixture-password', name + '@example.com',
    birth_date='2000-01-01', first_name='Test', last_name='User', dmail_local=name,
    approved=True, terms_version=server.accounts.current_terms()['id']) for name in ('first', 'second')]
sessions = [server.accounts.issue(dict(sub=u['id'], name=u['username'], aud='server',
    ver=server.accounts.session_version(u['id']), exp=int(time.time()) + 600)) for u in users]


def call(path='/account/profile', *, user=0, form=None):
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
    status, body, headers = call()
    assert status == 200 and headers['Cache-Control'] == 'no-store'
    assert headers['Referrer-Policy'] == 'strict-origin'
    assert 'Profile settings' in body and 'Back to DodoStack' in body
    assert 'first@example.com' in body and 'second@example.com' not in body
    csrf = re.search(r'name="csrf" value="([^"]+)"', body).group(1)
    details = dict(real_name='New Full Name', birth_date='1995-03-02', account_id=users[1]['id'])
    assert call(form=details)[0] == 403
    assert call(form=dict(details, csrf=csrf))[0] == 303
    assert server.accounts.profile(users[0]['id'])['real_name'] == 'New Full Name'
    assert server.accounts.profile(users[1]['id'])['real_name'] == 'Test User'
    assert 'New Full Name' in call()[1]
    for invalid in ('2999-01-01', '2000-02-30', ''):
        assert 'Enter a valid date of birth.' in call(form=dict(details, csrf=csrf, birth_date=invalid))[1]
        assert server.accounts.profile(users[0]['id'])['birth_date'] == '1995-03-02'
    assert call('/account/email', form=dict(csrf=csrf, email='updated@example.com'))[0] == 303
    assert 'updated@example.com' in call()[1]
    assert 'second@example.com' in call(user=1)[1]
    assert call('/account/email')[2]['Location'] == '/account/profile'
    assert call('/account/password')[2]['Location'] == '/account/profile'
    assert 'current password is incorrect' in call('/account/password', form=dict(csrf=csrf, current='wrong', password='new-password'))[1]
    assert call('/account/password', form=dict(csrf=csrf, current='fixture-password', password='new-password'))[2]['Location'] == '/login'
    assert call()[2]['Location'] == '/login'
    assert server.accounts.authenticate('first', 'new-password')
    assert call(user=1)[0] == 200
    print('Profile HTTP checks passed: access, CSRF, isolation, validation, email and password sessions')
finally:
    httpd.shutdown()
    httpd.server_close()
    thread.join()
