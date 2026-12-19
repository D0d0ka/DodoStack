"""Trusted fixture, run only in a temporary workspace; never imports ZIP code."""
import http.client
from http.cookies import SimpleCookie
import json
import threading
import time

import server
from dodo.realtime import SimulationRoom
from dodo.web import csrf_token, current_user, jsonify, request, require_login, verify_form_token

clock = [0]
def step(state, inputs, dt):
    state['players'] = {str(account): state['players'].get(str(account), 0) + control['x'] * dt
                        for account, control in inputs.items()}

rooms = {key: SimulationRoom({'players': {}}, step, tick_rate=10, clock=lambda: clock[0])
         for key in (0, 1)}
app = server.service_apps['example']
users = [server.accounts.register(name, 'fixture-password', name + '@example.com',
    birth_date='2000-01-01', first_name='Test', last_name='User', dmail_local=name,
    approved=True, terms_version=server.accounts.current_terms()['id']) for name in ['first', 'second']]


@app.get('/api/game/token')
@require_login
def token():
    return jsonify(token=csrf_token())


@app.post('/api/game/<int:room_id>/input')
@require_login
def game_input(room_id):
    verify_form_token()
    if room_id not in rooms or (room_id == 1 and current_user.id != users[0]['id']):
        return jsonify(error='Room unavailable.'), 403
    data = request.get_json(silent=True)
    if not isinstance(data, dict) or type(data.get('x')) is not int or data['x'] not in (-1, 0, 1):
        return jsonify(error='Invalid movement.'), 400
    try:
        return jsonify(rooms[room_id].exchange(current_user.id, data.get('sequence'),
                       {'x': data['x']}, since=data.get('since')))
    except ValueError:
        return jsonify(error='Invalid input.'), 400


httpd = server.DodoServer(('127.0.0.1', 0), None)
thread = threading.Thread(target=httpd.serve_forever, daemon=True)
thread.start()
identity = server.HOST_ROUTES['localhost'][0]
jars = {}


def call(path='/api/game/0/input', *, user=None, payload=None, token=None):
    cookie = ''
    if user:
        session = server.accounts.issue(dict(sub=user['id'], name=user['username'], aud='example',
            ver=server.accounts.session_version(user['id']), exp=int(time.time()) + 600))
        cookie = identity.service_session + '=' + session + '; ' + jars.get(user['id'], '')
    headers = {'Host': 'example.localhost', 'Origin': 'http://example.localhost',
               'Cookie': cookie, 'Content-Type': 'application/json'}
    if token:
        headers['X-CSRFToken'] = token
    client = http.client.HTTPConnection('127.0.0.1', httpd.server_address[1], timeout=5)
    try:
        client.request('POST' if payload is not None else 'GET', path,
                       body=json.dumps(payload) if payload is not None else None, headers=headers)
        response = client.getresponse()
        if user:
            jar = SimpleCookie(jars.get(user['id'], ''))
            for name, value in response.getheaders():
                if name.lower() == 'set-cookie':
                    jar.load(value)
            jars[user['id']] = '; '.join(f'{name}={cookie.value}' for name, cookie in jar.items())
        body = response.read()
        return response.status, body, dict(response.getheaders())
    finally:
        client.close()


try:
    controls = {'sequence': 0, 'x': 1}
    assert call(payload=controls)[0] == 401
    tokens = [json.loads(call('/api/game/token', user=user)[1])['token'] for user in users]
    assert call(user=users[0], payload=controls)[0] == 400
    assert call(user=users[0], payload=controls, token='invalid')[0] == 400
    status, body, headers = call(user=users[0], payload=controls, token=tokens[0])
    assert status == 200 and json.loads(body)['tick'] == 0
    assert headers['Cache-Control'] == 'no-store' and headers['X-Content-Type-Options'] == 'nosniff'
    assert call('/api/game/1/input', user=users[1], payload=controls, token=tokens[1])[0] == 403
    # A browser-supplied account ID cannot select another player's controls.
    assert call(user=users[1], payload={**controls, 'x': -1, 'account_id': users[0]['id']}, token=tokens[1])[0] == 200
    clock[0] = .25
    status, body, _ = call(user=users[0], payload={'sequence': 1, 'x': 0}, token=tokens[0])
    result = json.loads(body)
    assert status == 200 and result['processed_sequence'] == 0
    assert abs(result['state']['players'][str(users[0]['id'])] - .2) < 1e-8
    assert abs(result['state']['players'][str(users[1]['id'])] + .2) < 1e-8
    status, body, _ = call(user=users[0], payload={'sequence': 2, 'x': 0, 'since': result['version']}, token=tokens[0])
    assert status == 200 and json.loads(body)['state'] is None
    assert call(user=users[0], payload={'sequence': 3, 'x': 100}, token=tokens[0])[0] == 400
    assert call(user=users[0], payload={'sequence': True, 'x': 0}, token=tokens[0])[0] == 400
    print('Realtime HTTP passed: sign-in, CSRF, membership, trusted identity, snapshots and bounded input')
finally:
    httpd.shutdown()
    httpd.server_close()
    thread.join()
