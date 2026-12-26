"""Run only in the temporary workspace made by NotificationHTTPTests."""
import hashlib
import http.client
from http.cookies import SimpleCookie
import json
import re
import sys
import threading
import time
from urllib.parse import urlencode
from unittest.mock import Mock

import server
from checks.test_notifications import browser_subscription

httpd = server.DodoServer(('127.0.0.1', 0), None)
thread = threading.Thread(target=httpd.serve_forever, daemon=True)
thread.start()
identity = server.HOST_ROUTES['dodoyap.localhost'][0]
users = [server.accounts.register(name, 'fixture-password', name + '@example.com',
    birth_date='2000-01-01', first_name='Test', last_name='User', dmail_local=name,
    approved=True, terms_version=server.accounts.current_terms()['id']) for name in ('alice', 'bob')]
cookies = [{identity.service_session: server.accounts.issue(dict(sub=user['id'], name=user['username'],
    aud='dodoyap', ver=server.accounts.session_version(user['id']), exp=int(time.time()) + 600))} for user in users]


def call(path, *, user=0, form=None, value=None, csrf=None, origin='http://dodoyap.localhost:8000',
         host='dodoyap.localhost:8000'):
    connection = http.client.HTTPConnection('127.0.0.1', httpd.server_address[1], timeout=5)
    headers = {'Host': host, 'Origin': origin}
    if user is not None:
        headers['Cookie'] = '; '.join(f'{key}={value}' for key, value in cookies[user].items())
    if csrf:
        headers['X-CSRFToken'] = csrf
    body = None
    if value is not None:
        body = json.dumps(value)
        headers['Content-Type'] = 'application/json'
    elif form is not None:
        body = urlencode(form)
        headers['Content-Type'] = 'application/x-www-form-urlencoded'
    try:
        connection.request('POST' if body is not None else 'GET', path, body=body, headers=headers)
        response = connection.getresponse()
        result = response.status, response.read().decode(), dict(response.getheaders())
        if user is not None:
            for name, value in response.getheaders():
                if name.lower() == 'set-cookie':
                    cookies[user].update({name: morsel.value for name, morsel in SimpleCookie(value).items()})
        return result
    finally:
        connection.close()


try:
    assert call('/_push/status', user=None)[0] == 303
    tokens = []
    for index in range(2):
        status, page, _ = call('/profile', user=index)
        assert status == 200
        token = re.search(r"headers.set\('X-CSRFToken', \"([^\"]+)\"\)", page).group(1)
        tokens.append(token)
        assert call('/api/user/update', user=index, form={'username': users[index]['username']}, csrf=token)[0] == 200
    assert 'id="push-toggle"' in call('/')[1]
    assert server.service_apps['dodoyap'].state['notifications'] is server.notifications
    status, _, headers = call('/_push/worker.js')
    assert status == 200 and headers['Content-Type'].startswith('text/javascript')
    assert headers['Service-Worker-Allowed'] == '/' and headers['Cache-Control'] == 'no-store'
    info = browser_subscription()
    enable = {'action': 'enable', 'subscription': info}
    assert call('/_push/subscription', user=1, value=enable)[0] == 400
    assert call('/_push/subscription', user=1, value=enable, csrf=tokens[1], origin='https://evil.example.com')[0] == 403
    assert call('/_push/subscription', user=1, value=enable, csrf=tokens[1])[0] == 200
    app = server.service_apps['dodoyap']
    module = sys.modules[app.name]
    with app.app_context():
        alice, bob = [module.profiles(user).id for user in users]
        module.db.session.add(module.Friendship(requester_id=alice, addressee_id=bob, status='accepted'))
        module.db.session.commit()
    status, body, _ = call('/api/chat/message', form={'type': 'direct', 'id': bob, 'content': 'Fixture message'}, csrf=tokens[0])
    assert status == 200
    message_id = json.loads(body)['message']['id']
    sender = Mock()
    server.notifications.sender = sender
    server.notifications.deliver(*server.notifications.queue.get_nowait())
    assert sender.call_count == 1
    device = hashlib.sha256(info['endpoint'].encode()).hexdigest()
    check = f'/_push/check?device={device}&chat_type=direct&chat_id={alice}&message_id={message_id}'
    assert json.loads(call(check, user=1)[1])['allowed']
    assert not json.loads(call(check, user=0)[1])['allowed']
    assert call('/_push/status', host='unknown.localhost:8000')[0] == 404
    server.accounts.revoke_sessions(users[1]['id'])
    assert call(check, user=1)[0] == 303
    print('Push HTTP checks passed: shared host injection, identity, CSRF, Origin, MIME, message delivery and revocation')
finally:
    httpd.shutdown()
    httpd.server_close()
    thread.join()
