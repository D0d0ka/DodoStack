"""Run only in test_websocket's temporary workspace; no personal stores."""
from collections import deque
from http.cookies import SimpleCookie
from http import client as http_client
import json
import socket
import ssl
import threading
import time
import traceback

import server
from dodo.diagnostics import configure_logging
from dodo.realtime import SimulationRoom
from dodo.web import csrf_token, current_user, jsonify, require_login
from wsproto import WSConnection, ConnectionType
from wsproto.events import (AcceptConnection, CloseConnection, Ping, Pong, RejectConnection,
                            Request, TextMessage)

configure_logging(False, root=server.BASE_DIR)
app = server.service_apps['example']
users = [server.accounts.register(name, 'fixture-password', name + '@example.com',
    birth_date='2000-01-01', first_name='Test', last_name='User', dmail_local=name,
    approved=True, terms_version=server.accounts.current_terms()['id']) for name in ['first', 'second']]
clock = [0]
members = {users[0]['id']}
calls = []


def step(state, inputs, dt):
    state['players'] = {str(account): state['players'].get(str(account), 0) + controls['x'] * dt
                        for account, controls in inputs.items()}


rooms = {key: SimulationRoom({'players': {}}, step, tick_rate=10, clock=lambda: clock[0]) for key in (0, 1)}


@app.get('/api/game/token')
@require_login
def game_token():
    return jsonify(token=csrf_token())


@app.websocket('/ws/game/<int:room_id>', authorize=lambda room_id: room_id in rooms and
               (room_id == 0 or current_user.id in members), max_message_bytes=1024)
def game(ws, room_id):
    calls.append(current_user.id)
    while True:
        value = ws.receive_json(timeout=.05)
        if value is None:
            continue
        if type(value.get('x')) is not int or value['x'] not in (-1, 0, 1):
            ws.close(1008)
            return
        try:
            snapshot = rooms[room_id].exchange(current_user.id, value.get('sequence'), {'x': value['x']}, since=value.get('since'))
        except ValueError:
            ws.close(1008)
            return
        ws.send_json({'type': 'snapshot', 'account': current_user.id, **snapshot})


@app.websocket('/ws/failure')
def failure(ws):
    raise ValueError('private-fixture-message')


@app.get('/api/admin/token')
def admin_token():
    return jsonify(token=csrf_token())


@app.websocket('/ws/admin')
def admin_stream(ws):
    while True:
        ws.receive_json(.05)


app.admin_tab('Game', '/api/admin/token', endpoints={'admin_token', 'admin_stream'})
server.admin_tabs['example'] = ('Game', '/admin/example/api/admin/token')
identity = server.HOST_ROUTES['localhost'][0]
scheme = identity.scheme
client_tls = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
client_tls.check_hostname = False
client_tls.verify_mode = ssl.CERT_NONE  # Only the disposable self-signed fixture.
httpd = server.DodoServer(('127.0.0.1', 0), server.tls_context())
thread = threading.Thread(target=httpd.serve_forever, daemon=True)
thread.start()
jars = {}
sessions = {}
peers = []


def cookies(user, admin=False):
    if user is None:
        return ''
    key = (user['id'], admin)
    if key not in sessions:
        sessions[key] = server.accounts.issue(dict(sub=user['id'], name=user['username'], aud='server' if admin else 'example',
            ver=server.accounts.session_version(user['id']), exp=int(time.time()) + 600))
    session = sessions[key]
    return ((identity.main_session if admin else identity.service_session) + '=' + session + '; '
            + jars.get((user['id'], admin), '')).rstrip('; ')


def http(path, user=None, admin=False):
    connection = (http_client.HTTPSConnection(*httpd.server_address, timeout=5, context=client_tls) if server.HTTPS
                  else http_client.HTTPConnection(*httpd.server_address, timeout=5))
    try:
        host = 'localhost' if admin else 'example.localhost'
        connection.request('GET', path, headers={'Host': host, 'Origin': f'{scheme}://{host}', 'Cookie': cookies(user, admin)})
        response = connection.getresponse()
        if user:
            key = (user['id'], admin)
            jar = SimpleCookie(jars.get(key, ''))
            for name, value in response.getheaders():
                if name.lower() == 'set-cookie':
                    jar.load(value)
            jars[key] = '; '.join(f'{name}={cookie.value}' for name, cookie in jar.items())
        return response.status, response.read(), dict(response.getheaders())
    finally:
        connection.close()


class Peer:
    def __init__(self, path='/ws/game/0', user=None, origin=True, admin=False, pipelined_token=None):
        self.protocol = WSConnection(ConnectionType.CLIENT)
        self.events = deque()
        self.sock = socket.create_connection(httpd.server_address, timeout=3)
        if server.HTTPS:
            self.sock = client_tls.wrap_socket(self.sock, server_hostname='example.localhost')
        peers.append(self)
        host = 'localhost' if admin else 'example.localhost'
        headers = [(b'Cookie', cookies(user, admin).encode())]
        if origin is not False:
            headers.append((b'Origin', (f'{scheme}://{host}' if origin is True else origin).encode()))
        raw = self.protocol.send(Request(host=host, target=path, extra_headers=headers))
        if pipelined_token:
            # A legal masked frame is already buffered when HTTP parsing ends.
            from wsproto.connection import Connection
            framed = Connection(ConnectionType.CLIENT)
            raw += framed.send(TextMessage(data=json.dumps({'csrf_token': pipelined_token})))
        self.sock.sendall(raw)
        self.handshake = self.event()

    def event(self):
        while not self.events:
            data = self.sock.recv(4096)
            assert data, 'Unexpected TCP EOF'
            self.protocol.receive_data(data)
            self.events.extend(self.protocol.events())
        return self.events.popleft()

    def send(self, value):
        self.sock.sendall(self.protocol.send(TextMessage(data=json.dumps(value))))

    def text(self):
        event = self.event()
        assert isinstance(event, TextMessage), type(event).__name__
        return json.loads(event.data)

    def auth(self, token):
        assert isinstance(self.handshake, AcceptConnection), self.handshake
        self.send({'csrf_token': token})
        assert self.text() == {'type': 'ready'}

    def closed(self, code):
        event = self.event()
        assert isinstance(event, CloseConnection) and event.code == code, event
        try:
            self.sock.sendall(self.protocol.send(event.response()))
        except OSError:
            pass
        self.dispose()

    def dispose(self):
        if self.sock.fileno() >= 0:
            self.sock.close()


def rejected(peer, status):
    assert isinstance(peer.handshake, RejectConnection) and peer.handshake.status_code == status, peer.handshake
    peer.dispose()


def wait_empty():
    deadline = time.monotonic() + 3
    while httpd.websockets._active and time.monotonic() < deadline:
        time.sleep(.01)
    assert not httpd.websockets._active, 'WebSocket slots leaked'


try:
    tokens = [json.loads(http('/api/game/token', user)[1])['token'] for user in users]
    rejected(Peer(user=None), 401)
    rejected(Peer(user=users[0], origin='http://foreign.test'), 403)
    rejected(Peer(user=users[0], origin='null'), 403)
    rejected(Peer(user=users[0], origin=False), 400)
    rejected(Peer('/ws/game/1', users[1]), 403)
    rejected(Peer('/api/game/token', users[0]), 400)
    assert http('/ws/game/0', users[0])[0] == 426
    before = len(calls)
    bad = Peer(user=users[0])
    bad.send({'csrf_token': 'wrong'})
    bad.closed(1008)
    assert len(calls) == before, 'Handler ran before CSRF authentication'
    other_token = Peer(user=users[1])
    other_token.send({'csrf_token': tokens[0]})
    other_token.closed(1008)
    assert len(calls) == before, 'Another account token authenticated the handler'
    wait_empty()

    first = Peer(user=users[0], pipelined_token=tokens[0])
    assert isinstance(first.handshake, AcceptConnection)
    assert first.text() == {'type': 'ready'}
    headers = dict(first.handshake.extra_headers)
    assert headers[b'cache-control'] == b'no-store' and headers[b'x-content-type-options'] == b'nosniff'
    first.send({'sequence': 0, 'x': 1})
    assert first.text()['accepted_sequence'] == 0
    second = Peer(user=users[1])
    second.auth(tokens[1])
    second.send({'sequence': 0, 'x': -1, 'account_id': users[0]['id']})
    assert second.text()['account'] == users[1]['id']
    clock[0] = .25
    first.send({'sequence': 1, 'x': 0})
    snapshot = first.text()
    assert abs(snapshot['state']['players'][str(users[0]['id'])] - .2) < 1e-8
    assert abs(snapshot['state']['players'][str(users[1]['id'])] + .2) < 1e-8
    first.send({'sequence': 0, 'x': -1, 'since': snapshot['version']})
    reply = first.text()
    assert reply['accepted_sequence'] == 1 and reply['state'] is None
    first.sock.sendall(first.protocol.send(Ping(payload=b'fixture')))
    event = first.event()
    assert isinstance(event, Pong) and event.payload == b'fixture'

    # Idle/active sockets must release counted requests during source updates.
    server.updates.drain(timeout=3)
    first.closed(1012)
    second.closed(1012)
    assert server.updates.active_requests == 0
    rejected(Peer(user=users[0]), 503)
    with server.updates.requests:
        server.updates.maintenance = False
    wait_empty()

    one = Peer(user=users[0]); one.auth(tokens[0])
    two = Peer(user=users[0]); two.auth(tokens[0])
    rejected(Peer(user=users[0]), 429)
    # HTTP remains available while the account's WebSocket limit is exhausted.
    assert http('/api/game/token', users[0])[0] == 200
    one.dispose(); two.dispose(); wait_empty()

    oversized = Peer(user=users[0]); oversized.auth(tokens[0])
    oversized.send({'message': 'x' * 1100})
    oversized.closed(1009)
    wait_empty()
    private = Peer('/ws/game/1', users[0]); private.auth(tokens[0])
    members.clear()
    private.closed(1008)
    wait_empty()

    # Existing shared-admin mount and audience boundaries also apply to WS.
    rejected(Peer('/ws/admin', users[0]), 404)
    rejected(Peer('/admin/example/ws/admin', users[1], admin=True), 403)
    rejected(Peer('/admin/example/ws/admin', None, admin=True), 401)
    admin_csrf = json.loads(http('/admin/example/api/admin/token', users[0], True)[1])['token']
    admin = Peer('/admin/example/ws/admin', users[0], admin=True); admin.auth(admin_csrf)
    server.accounts.set_owner(users[1]['username'])
    server.accounts.set_role(users[1]['id'], users[0]['username'], 'member', [])
    admin.closed(1008)
    wait_empty()

    failing = Peer('/ws/failure', users[0]); failing.auth(tokens[0]); failing.closed(1011)
    wait_empty()
    revoked = Peer(user=users[1]); revoked.auth(tokens[1])
    server.accounts.revoke_sessions(users[1]['id'])
    revoked.closed(1008)
    wait_empty()
    terms = Peer(user=users[0]); terms.auth(tokens[0])
    server.accounts.publish_terms(users[1]['id'], 'Updated isolated fixture terms.', server.accounts.current_terms()['id'])
    terms.closed(1008)
    wait_empty()
    assert 'private-fixture-message' not in (server.BASE_DIR / 'error_logs/server.log').read_text()
    print('WebSocket host fixture passed: TLS=' + str(server.HTTPS))
except BaseException:
    traceback.print_exc()
    raise
finally:
    for peer in peers:
        peer.dispose()
    httpd.shutdown()
    httpd.server_close()
    thread.join(timeout=3)
