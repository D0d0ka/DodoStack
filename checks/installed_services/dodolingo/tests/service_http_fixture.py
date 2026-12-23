"""Run only in a temporary DodoStack copy with Dodolingo installed as language_lab."""
from contextlib import closing
import http.client
from http.cookies import SimpleCookie
import json
from pathlib import Path
import re
import sqlite3
import threading
import time
from urllib.parse import parse_qs, urlencode, urlsplit

import server

httpd = server.DodoServer(('127.0.0.1', 0), None)
thread = threading.Thread(target=httpd.serve_forever, daemon=True)
thread.start()
identity = server.HOST_ROUTES['localhost'][0]
jars = {'localhost': SimpleCookie(), 'dodolingo.localhost': SimpleCookie()}


def call(path='/', *, host='dodolingo.localhost', form=None, payload=None, csrf=None):
    jar = jars[host]
    headers = {'Host': host, 'Origin': 'http://' + host,
               'Cookie': '; '.join(f'{name}={cookie.value}' for name, cookie in jar.items())}
    body = None
    if form is not None:
        body = urlencode(form)
        headers['Content-Type'] = 'application/x-www-form-urlencoded'
    if payload is not None:
        body = json.dumps(payload)
        headers['Content-Type'] = 'application/json'
    if csrf:
        headers['X-CSRFToken'] = csrf
    connection = http.client.HTTPConnection('127.0.0.1', httpd.server_address[1], timeout=15)
    try:
        connection.request('POST' if body is not None else 'GET', path, body=body, headers=headers)
        response = connection.getresponse()
        for name, value in response.getheaders():
            if name.lower() == 'set-cookie':
                jar.load(value)
        return response.status, response.read(), dict(response.getheaders())
    finally:
        connection.close()


def follow_service_signin():
    status, _, headers = call('/dashboard')
    assert status == 303
    authorize = urlsplit(headers['Location'])
    assert authorize.hostname == 'localhost' and authorize.path == '/auth/authorize'
    status, body, _ = call(authorize.path + '?' + authorize.query, host='localhost')
    assert status == 200 and b'Sign in' in body
    csrf = re.search(rb'name="csrf" value="([^"]+)"', body).group(1).decode()
    state = parse_qs(authorize.query)['state'][0]
    status, _, headers = call('/login', host='localhost', form=dict(
        csrf=csrf, username='first', password='fixture-password', service='dodolingo',
        path='/dashboard', state=state))
    assert status == 303, (status, headers)
    callback = urlsplit(headers['Location'])
    assert callback.hostname == 'dodolingo.localhost'
    status, _, headers = call(callback.path + '?' + callback.query)
    assert status == 303
    status, _, headers = call(headers['Location'])
    assert status == 303
    status, body, _ = call(headers['Location'])
    assert status == 200, body[:200]
    return re.search(rb'name="csrf-token" content="([^"]+)"', body).group(1).decode()


try:
    assert set(server.SERVICES) == {'dodolingo'}
    assert server.SERVICES['dodolingo'].directory.name == 'language_lab'
    database = Path('services/language_lab/instance/dodolingo.db')
    assert not database.exists(), 'Import must not create/open the service database'
    users = [server.accounts.register(name, 'fixture-password', name + '@example.com',
        birth_date='2000-01-01', first_name='Test', last_name='User', dmail_local=name,
        approved=True, terms_version=server.accounts.current_terms()['id']) for name in ['first', 'second']]
    assert call('/api/practice/queue')[0] == 401
    assert call('/login')[0] == 303
    assert not database.exists()
    csrf = follow_service_signin()
    status, body, _ = call('/courses')
    assert status == 200 and b'14' in body and b'Spanish' in body
    assert b'action="/_auth/logout"' in body and b'/static/account-menu.css' in body
    assert call('/static/account-menu.css')[0] == 200
    assert call('/static/images/logo.png')[0] == 200
    assert call('/static/js/practice.js')[2]['Content-Type'].startswith('text/javascript')
    assert call('/api/lessons/1/start', payload={})[0] == 400
    status, payload, _ = call('/api/lessons/1/start', payload={}, csrf=csrf)
    assert status == 201, payload
    attempt = json.loads(payload)
    assert all('correct_answer' not in exercise for exercise in attempt['exercises'])
    # All six exercises are scored through the real HTTP service routes.
    with closing(sqlite3.connect(database)) as db:
        db.row_factory = sqlite3.Row
        for exercise in attempt['exercises']:
            row = db.execute('SELECT * FROM exercises WHERE id=?', (exercise['id'],)).fetchone()
            options = db.execute('SELECT * FROM exercise_options WHERE exercise_id=? ORDER BY position', (row['id'],)).fetchall()
            if row['type'] == 'multiple_choice':
                answer = next(option['id'] for option in options if option['is_correct'])
            elif row['type'] == 'word_order':
                available = list(options)
                answer = []
                for token in row['correct_answer'].split():
                    option = next(option for option in available if option['label'] == token)
                    available.remove(option)
                    answer.append(option['id'])
            elif row['type'] == 'matching':
                answer = [[option['id'], next(right['id'] for right in options if right['side'] == 'right' and right['pair_key'] == option['pair_key'])]
                          for option in options if option['side'] == 'left']
            else:
                answer = row['correct_answer']
            result = call(f'/api/attempts/{attempt["attempt_id"]}/answer', payload=dict(exercise_id=row['id'], answer=answer), csrf=csrf)
            assert result[0] == 200, result
    result = call(f'/api/attempts/{attempt["attempt_id"]}/complete', payload={}, csrf=csrf)
    assert result[0] == 200 and json.loads(result[1])['summary']['xp_earned'] == 50
    queue = json.loads(call('/api/practice/queue')[1])['cards']
    assert len(queue) == 4
    assert call(f'/api/practice/{queue[0]["id"]}/answer', payload={'answer': 'hola'}, csrf=csrf)[0] == 200
    first_jar = jars['dodolingo.localhost']
    user = users[1]
    token = server.accounts.issue(dict(sub=user['id'], name=user['username'], aud='dodolingo',
        ver=server.accounts.session_version(user['id']), exp=int(time.time()) + 600))
    jars['dodolingo.localhost'] = SimpleCookie(identity.service_session + '=' + token)
    status, body, _ = call('/practice')
    assert status == 200 and b'data-speak="hola"' not in body
    other_csrf = re.search(rb'name="csrf-token" content="([^"]+)"', body).group(1).decode()
    assert call(f'/api/practice/{queue[0]["id"]}/answer', payload={'answer': 'hola'}, csrf=other_csrf)[0] == 404
    assert call(f'/api/attempts/{attempt["attempt_id"]}/complete', payload={}, csrf=other_csrf)[0] == 403
    jars['dodolingo.localhost'] = first_jar
    status, body, _ = call('/dashboard')
    assert status == 200 and b'50' in body
    assert call('/learn/en-es/guide')[0] == 200
    print('Dodolingo HTTP passed: renamed package, lazy startup, shared login ticket/callback, all six exercises, CSRF, isolation, reviews and local assets.')
finally:
    httpd.shutdown()
    httpd.server_close()
    thread.join()
