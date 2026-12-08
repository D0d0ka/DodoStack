"""Run only inside a temporary workspace with the service template installed as example."""
import http.client
from http.cookies import SimpleCookie
import re
import threading
import time
from urllib.parse import urlencode
import server

httpd = server.DodoServer(('127.0.0.1', 0), None)
thread = threading.Thread(target=httpd.serve_forever, daemon=True)
thread.start()
identity = server.HOST_ROUTES['localhost'][0]
jars = {}


def call(path='/', *, user=None, form=None):
    cookies = ''
    if user:
        session = server.accounts.issue(dict(sub=user['id'], name=user['username'], aud='example',
            ver=server.accounts.session_version(user['id']), exp=int(time.time()) + 600))
        cookies = identity.service_session + '=' + session
        cookies += '; ' + jars.get(user['id'], '')
    client = http.client.HTTPConnection('127.0.0.1', httpd.server_address[1], timeout=5)
    try:
        client.request('POST' if form is not None else 'GET', path,
            body=urlencode(form) if form is not None else None,
            headers={'Host': 'example.localhost', 'Origin': 'http://example.localhost', 'Cookie': cookies,
                     'Content-Type': 'application/x-www-form-urlencoded'})
        response = client.getresponse()
        headers = response.getheaders()
        if user:
            jar = SimpleCookie(jars.get(user['id'], ''))
            for name, value in headers:
                if name.lower() == 'set-cookie':
                    jar.load(value)
            jars[user['id']] = '; '.join(f'{name}={cookie.value}' for name, cookie in jar.items())
        return response.status, response.read(), dict(headers)
    finally:
        client.close()


try:
    assert call()[0] == 303
    users = [server.accounts.register(name, 'fixture-password', name + '@example.com',
        birth_date='2000-01-01', first_name='Test', last_name='User', dmail_local=name,
        approved=True, terms_version=server.accounts.current_terms()['id']) for name in ['first', 'second']]
    status, body, _ = call(user=users[0])
    assert status == 200 and b'Example Notes' in body
    csrf = re.search(rb'name="csrf_token" value="([^"]+)"', body).group(1).decode()
    assert call(user=users[0], form={'note': 'blocked without CSRF'})[0] == 400
    assert call(user=users[0], form={'csrf_token': csrf, 'note': 'first-account-secret <script>alert(1)</script>'})[0] == 303
    status, body, _ = call(user=users[0])
    assert b'first-account-secret &lt;script&gt;' in body and b'<script>alert(1)</script>' not in body
    assert b'first-account-secret' not in call(user=users[1])[1]
    assert call(user=users[0], form={'csrf_token': csrf, 'note': 'x' * 10001})[0] == 400
    assert call('/static/logo.png', user=users[0])[0] == 200
    print('Template HTTP routes passed: shared sign-in, CSRF, account isolation, escaping and local assets')
finally:
    httpd.shutdown()
    httpd.server_close()
    thread.join()
