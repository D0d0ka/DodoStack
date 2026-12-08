import re
from urllib.parse import urlencode
import http.client
import threading
import time
import server
from services.doodle import database

httpd = server.DodoServer(('127.0.0.1', 0), None)
thread = threading.Thread(target=httpd.serve_forever, daemon=True)
thread.start()
port = httpd.server_address[1]
identity = server.HOST_ROUTES['localhost'][0]

def call(host, path, *, cookie='', method='GET', body=None, headers=None):
    client = http.client.HTTPConnection('127.0.0.1', port, timeout=10)
    try:
        client.request(method, path, body=body, headers={'Host': host, 'Cookie': cookie, **(headers or {})})
        response = client.getresponse()
        return response.status, response.read(), dict(response.getheaders())
    finally:
        client.close()

def session(user, audience):
    name = identity.main_session if audience == 'server' else identity.service_session
    value = server.accounts.issue({'sub': user['id'], 'name': user['username'], 'aud': audience,
                                  'ver': server.accounts.session_version(user['id']), 'exp': int(time.time()) + 600})
    return name + '=' + value
try:
    server.accounts.register('bootstrap', 'strongfixturepassword', 'bootstrap@example.com', birth_date='2000-01-01',
        first_name='Test', last_name='Owner', dmail_local='bootstrap', approved=True,
        terms_version=server.accounts.current_terms()['id'])
    assert call('localhost', '/')[0] == 200
    assert call('doodle.localhost', '/api/search?q=dodo')[0] == 401
    assert call('doodle.localhost', '/search')[0] == 303
    users = []
    for name in ['first', 'second']:
        users.append(server.accounts.register(name, 'strongfixturepassword', name + '@example.com', birth_date='2000-01-01',
                     first_name='Test', last_name='Fixture', dmail_local=name, approved=True))
    for user in users:
        cookie = session(user, 'server')
        assert call('localhost', '/', cookie=cookie)[2]['Location'] == '/terms/accept'
        assert call('doodle.localhost', '/api/search?q=dodo', cookie=session(user, 'doodle'))[0] == 401
        status, body, _ = call('localhost', '/terms/accept', cookie=cookie)
        assert status == 200
        csrf = re.search(rb'name="csrf" value="([^"]+)"', body).group(1).decode()
        version = server.accounts.current_terms()['id']
        status, _, headers = call('localhost', '/terms/accept', cookie=cookie, method='POST',
            body=urlencode(dict(csrf=csrf, terms_version=version, accept_terms='yes')),
            headers={'Content-Type': 'application/x-www-form-urlencoded', 'Origin': 'http://localhost'})
        assert status == 303 and headers['Location'] == '/', (status, headers)
    database.upsert_page('https://visible.example/dodo', 'dodo', 'dodo public unique')
    database.upsert_page('https://sub.hidden.example/dodo', 'dodo', 'dodo hidden unique')
    database.add_hidden_domain('hidden.example')
    for user in users:
        status, body, _ = call('doodle.localhost', '/api/search?q=dodo', cookie=session(user, 'doodle'))
        assert status == 200 and b'visible.example' in body and b'hidden.example' not in body, (status, body)
        assert call('localhost', '/admin/doodle/api/search?q=dodo', cookie=session(user, 'server'))[0] == 403
    status, _, _ = call('doodle.localhost', '/api/search?q=' + 'x' * 513, cookie=session(users[0], 'doodle'))
    assert status == 400
    status, _, _ = call('localhost', '/admin/doodle/api/queue', method='DELETE', body='{}', cookie=session(users[0], 'server'), headers={'Content-Type': 'application/json'})
    assert status == 403
    server.accounts.set_owner('first')
    owner_cookie = session(users[0], 'server')
    status, body, _ = call('localhost', '/admin/doodle/api/search?q=dodo', cookie=owner_cookie)
    assert status == 200 and b'hidden.example' in body
    status, _, _ = call('localhost', '/admin/doodle/api/queue', method='DELETE', body='{}', cookie=owner_cookie, headers={'Content-Type': 'application/json'})
    assert status == 400, status
    assert call('localhost', '/admin/terms', cookie=session(users[1], 'server'))[0] == 403
    status, body, _ = call('localhost', '/admin/terms', cookie=owner_cookie)
    assert status == 200 and b'Publish terms' in body
    csrf = re.search(rb'name="csrf" value="([^"]+)"', body).group(1).decode()
    payload = urlencode(dict(csrf=csrf, terms_version=server.accounts.current_terms()['id'], body='Updated terms <script>alert(1)</script>'))
    assert call('localhost', '/admin/terms', cookie=owner_cookie, method='POST', body=payload,
                headers={'Content-Type': 'application/x-www-form-urlencoded'})[0] == 303
    for user in users:
        assert call('localhost', '/', cookie=session(user, 'server'))[2]['Location'] == '/terms/accept'
        assert call('doodle.localhost', '/api/search?q=dodo', cookie=session(user, 'doodle'))[0] == 401
    assert b'<script>alert(1)</script>' not in call('localhost', '/terms')[1]
    print('Normal HTTP routes passed: workspace, signed-out access, two accounts, hidden domains, owner permissions, CSRF, query limit')
finally:
    httpd.shutdown()
    httpd.server_close()
    thread.join()
