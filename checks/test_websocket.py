"""Protocol and real-host WebSocket regressions; only temporary fixture data."""
from email.message import Message
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from werkzeug.exceptions import BadRequest, Forbidden, TooManyRequests
from wsproto.connection import Connection, ConnectionType
from wsproto.events import BytesMessage, CloseConnection, Ping, Pong, TextMessage

from checks.workspace_fixture import copy_workspace
from dodo.websocket import (ConnectionPool, WebSocket, WebSocketClosed, UpgradeRequired,
                            authenticate, prepare_handshake, route_options)


class Wire:
    def __init__(self):
        self.sent = bytearray()

    def settimeout(self, value):
        pass

    def sendall(self, value):
        self.sent.extend(value)


class ProtocolTests(unittest.TestCase):
    def connection(self, *events, **options):
        self.client = Connection(ConnectionType.CLIENT)
        prefix = b''.join(self.client.send(event) for event in events)
        self.wire = Wire()
        return WebSocket(self.wire, Connection(ConnectionType.SERVER), checkpoint=lambda: None,
                         prefix=prefix, **options)

    def reply_events(self):
        self.client.receive_data(bytes(self.wire.sent))
        return list(self.client.events())

    def test_fragmented_text_ping_binary_and_send(self):
        ws = self.connection(TextMessage(data='hel', message_finished=False), Ping(payload=b'probe'),
                             TextMessage(data='lo'), BytesMessage(data=b'bytes'))
        self.assertEqual(ws.receive(0), 'hello')
        self.assertEqual(ws.receive(0), b'bytes')
        self.assertIsNone(ws.receive(0))
        ws.send_json({'ok': True})
        events = self.reply_events()
        self.assertTrue(any(isinstance(event, Pong) and event.payload == b'probe' for event in events))
        self.assertTrue(any(isinstance(event, TextMessage) and json.loads(event.data)['ok'] for event in events))

    def test_bad_mask_utf8_and_close_are_handled_by_protocol_library(self):
        for raw, expected in ((b'\x81\x01x', 1002),):
            ws = self.connection()
            ws._prefix = raw
            with self.assertRaises(WebSocketClosed) as error:
                ws.receive(0)
            self.assertEqual(error.exception.code, expected)
        ws = self.connection(BytesMessage(data=b'\xff'))
        ws._prefix = bytes([ws._prefix[0] ^ 3]) + ws._prefix[1:]  # binary opcode -> text
        with self.assertRaises(WebSocketClosed) as error:
            ws.receive(0)
        self.assertEqual(error.exception.code, 1007)
        ws = self.connection(CloseConnection(code=1000))
        with self.assertRaises(WebSocketClosed) as error:
            ws.receive(0)
        self.assertEqual(error.exception.code, 1000)
        self.assertTrue(any(isinstance(event, CloseConnection) for event in self.reply_events()))

    def test_message_queue_rate_and_fragment_limits(self):
        for events, options, expected in (
            ([TextMessage(data='x' * 33)], {'max_message_bytes': 32}, 1009),
            ([TextMessage(data='x' * 20, message_finished=False), TextMessage(data='y' * 20)], {'max_message_bytes': 32}, 1009),
            ([TextMessage(data='x')] * 17, {}, 1008),
            ([TextMessage(data='x')] * 3, {'messages_per_second': 2}, 1008),
            ([Ping()] * 257, {}, 1008),
        ):
            with self.subTest(expected=expected, options=options):
                ws = self.connection(*events, **options)
                with self.assertRaises(WebSocketClosed) as error:
                    ws.receive(0)
                self.assertEqual(error.exception.code, expected)

    def test_json_and_initial_csrf_authentication(self):
        for text, code in (('[]', 1007), ('{"n":NaN}', 1007), ('{"n":1e999}', 1007), ('bad JSON', 1007)):
            ws = self.connection(TextMessage(data=text))
            with self.assertRaises(WebSocketClosed) as error:
                ws.receive_json(0)
            self.assertEqual(error.exception.code, code)
        ws = self.connection(TextMessage(data='{"csrf_token":"fixture"}'))
        authenticate(ws, 'fixture')
        self.assertFalse(ws.closed)
        for text in ('{"csrf_token":"wrong"}', '{"csrf_token":"fixture","x":1}'):
            ws = self.connection(TextMessage(data=text))
            with self.assertRaises(WebSocketClosed) as error:
                authenticate(ws, 'fixture')
            self.assertEqual(error.exception.code, 1008)

    def test_authentication_cannot_bypass_smaller_route_limit_with_queued_frame(self):
        ws = self.connection(TextMessage(data='{"csrf_token":"fixture"}'), TextMessage(data='x' * 256),
                             max_message_bytes=128)
        authenticate(ws, 'fixture')
        with self.assertRaises(WebSocketClosed) as error:
            ws.receive(0)
        self.assertEqual(error.exception.code, 1009)
        ws = self.connection(TextMessage(data='{"csrf_token":"fixture"}'), messages_per_second=1)
        authenticate(ws, 'fixture')
        ws._prefix = self.client.send(TextMessage(data='{"x":0}'))
        self.assertEqual(ws.receive_json(0), {'x': 0})

    def test_maintenance_checkpoint_and_outgoing_size(self):
        ws = self.connection()
        ws._checkpoint = lambda: 1012
        with self.assertRaises(WebSocketClosed) as error:
            ws.receive(0)
        self.assertEqual(error.exception.code, 1012)
        ws = self.connection(max_message_bytes=2)
        with self.assertRaises(WebSocketClosed) as error:
            ws.send('long')
        self.assertEqual(error.exception.code, 1009)

    def test_idle_lifetime_and_slow_writes_are_bounded(self):
        for options, advance in (({'idle_timeout': 1}, 2), ({'max_lifetime': 1}, 2)):
            ws = self.connection(**options)
            with patch('dodo.websocket.time.monotonic', return_value=ws._started + advance):
                with self.assertRaises(WebSocketClosed) as error:
                    ws.receive(0)
            self.assertEqual(error.exception.code, 1001)
        ws = self.connection()
        with patch.object(self.wire, 'sendall', side_effect=TimeoutError):
            with self.assertRaises(WebSocketClosed) as error:
                ws.send('fixture')
        self.assertEqual(error.exception.code, 1006)

    def test_handshake_requires_origin_single_headers_key_version_and_no_body(self):
        def handler(**changes):
            values = {'Host': 'example.localhost', 'Upgrade': 'websocket', 'Connection': 'keep-alive, Upgrade',
                      'Origin': 'http://example.localhost', 'Sec-WebSocket-Version': '13',
                      'Sec-WebSocket-Key': 'dGhlIHNhbXBsZSBub25jZQ=='}
            values.update(changes)
            headers = Message()
            for key, value in values.items():
                if value is not None:
                    headers[key] = value
            return SimpleNamespace(command='GET', request_version='HTTP/1.1', headers=headers, path='/ws')
        self.assertIsNotNone(prepare_handshake(handler(), 'http://example.localhost'))
        for changes, error in (({'Origin': None}, BadRequest), ({'Origin': 'null'}, Forbidden),
                               ({'Origin': 'http://evil.test'}, Forbidden),
                               ({'Sec-WebSocket-Key': 'bad'}, BadRequest),
                               ({'Sec-WebSocket-Version': '12'}, UpgradeRequired),
                               ({'Content-Length': '1'}, BadRequest), ({'Connection': 'close'}, BadRequest)):
            with self.subTest(changes=changes), self.assertRaises(error):
                prepare_handshake(handler(**changes), 'http://example.localhost')
        duplicate = handler()
        duplicate.headers['Origin'] = 'http://example.localhost'
        with self.assertRaises(BadRequest):
            prepare_handshake(duplicate, 'http://example.localhost')

    def test_connection_admission_releases_slots_and_validates_route_limits(self):
        pool = ConnectionPool(total=2, per_service=2, per_account=1)
        with pool.slot('game', 1):
            with self.assertRaises(TooManyRequests), pool.slot('game', 1):
                pass
            with pool.slot('game', 2):
                with self.assertRaises(TooManyRequests), pool.slot('other', 3):
                    pass
        self.assertEqual(pool._active, {})
        with self.assertRaises(RuntimeError), pool.slot('game', 1):
            raise RuntimeError('fixture')
        self.assertEqual(pool._active, {})
        for options in ({'max_message_bytes': 0}, {'messages_per_second': True},
                        {'idle_timeout': 121}, {'max_lifetime': 3601}):
            with self.subTest(options=options), self.assertRaises(ValueError):
                route_options(**options)


class HostTests(unittest.TestCase):
    def run_fixture(self, tls):
        repo = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory(prefix='dodo-websocket-http-') as directory:
            root = Path(directory)
            copy_workspace(repo, root, activate=False)
            shutil.copytree(repo / 'DodoStack-service-template', root / 'services/example',
                            ignore=shutil.ignore_patterns('.git', '.env', '.env.*', 'instance', '__pycache__', '*.pyc'))
            env = {key: value for key, value in os.environ.items()
                   if not key.startswith(('DODO_', '_DODO_'))
                   and key not in {'SOURCE', 'PYTHONPATH', 'DATABASE_URL', 'UPLOAD_FOLDER'}}
            env.update(DODO_SECRET_KEY='isolated-websocket-fixture', SOURCE='')
            if tls:
                openssl = shutil.which('openssl')
                if not openssl:
                    self.skipTest('TLS fixture needs openssl to generate a disposable certificate')
                subprocess.run([openssl, 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '1',
                                '-keyout', str(root / 'fixture.key'), '-out', str(root / 'fixture.crt'),
                                '-subj', '/CN=example.localhost'], check=True, capture_output=True, timeout=15)
                env.update(DODO_HTTPS='true', DODO_TLS_CERT_FILE='fixture.crt', DODO_TLS_KEY_FILE='fixture.key')
            result = subprocess.run([sys.executable, '-m', 'checks.websocket_http_fixture'], cwd=root, env=env,
                                    capture_output=True, text=True, timeout=40)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_websocket_through_normal_http_listener(self):
        self.run_fixture(False)

    def test_secure_websocket_through_tls_listener(self):
        self.run_fixture(True)
