"""Bounded synchronous WebSockets for the host's HTTP/1.1 listener.

wsproto owns RFC 6455 handshake/framing. The host owns authentication, origin,
resource admission and maintenance. Services use the public WebSocket methods
only, on the request thread; no background reader or unbounded send queue exists.
"""
from collections import deque
from contextlib import contextmanager
import base64
import binascii
import hmac
import json
import math
import select
import ssl
from threading import Lock
import time

from werkzeug.exceptions import BadRequest, Forbidden, TooManyRequests, HTTPException
from wsproto import ConnectionType
from wsproto.connection import ConnectionState
from wsproto.events import BytesMessage, CloseConnection, Ping, Pong, Request, TextMessage
from wsproto.handshake import H11Handshake
from wsproto.utilities import LocalProtocolError, RemoteProtocolError


class UpgradeRequired(HTTPException):
    code = 426
    description = 'A WebSocket upgrade is required.'

    def get_headers(self, environ=None, scope=None):
        return [('Upgrade', 'websocket'), ('Sec-WebSocket-Version', '13')]


class WebSocketClosed(Exception):
    """The connection ended; code contains the public WebSocket close code."""

    def __init__(self, code=1000):
        super().__init__('WebSocket closed')
        self.code = code


def route_options(*, max_message_bytes=65536, messages_per_second=60, idle_timeout=30, max_lifetime=3600):
    options = dict(max_message_bytes=max_message_bytes, messages_per_second=messages_per_second,
                   idle_timeout=idle_timeout, max_lifetime=max_lifetime)
    for key, maximum in (('max_message_bytes', 65536), ('messages_per_second', 120),
                         ('idle_timeout', 120), ('max_lifetime', 3600)):
        minimum = 128 if key == 'max_message_bytes' else 1
        if type(options[key]) is not int or not minimum <= options[key] <= maximum:
            raise ValueError('WebSocket limits must be positive bounded integers')
    return options


class ConnectionPool:
    """Reserve at most half the host's 64 request threads for WebSockets."""

    def __init__(self, *, total=32, per_service=16, per_account=2):
        self.total, self.per_service, self.per_account = total, per_service, per_account
        self._active = {}
        self._lock = Lock()

    @contextmanager
    def slot(self, service, account_id):
        key = (service, account_id)
        with self._lock:
            if (sum(self._active.values()) >= self.total
                    or sum(count for (name, _), count in self._active.items() if name == service) >= self.per_service
                    or self._active.get(key, 0) >= self.per_account):
                raise TooManyRequests(retry_after=1)
            self._active[key] = self._active.get(key, 0) + 1
        try:
            yield
        finally:
            with self._lock:
                self._active[key] -= 1
                if not self._active[key]:
                    del self._active[key]


def prepare_handshake(handler, expected_origin):
    """Validate the parsed request before switching protocols; no writes here."""
    if (handler.command != 'GET' or handler.request_version != 'HTTP/1.1'
            or handler.headers.get('Upgrade', '').lower() != 'websocket'):
        raise UpgradeRequired()
    for name in ('Origin', 'Sec-WebSocket-Key', 'Sec-WebSocket-Version', 'Upgrade', 'Connection'):
        if len(handler.headers.get_all(name, [])) != 1:
            raise BadRequest()
    # Origin is mandatory, including for non-browser clients. GET origin checks
    # for normal navigation deliberately do not provide this protection.
    if handler.headers['Origin'] != expected_origin:
        raise Forbidden()
    if handler.headers.get('Content-Length', '0') != '0' or handler.headers.get('Transfer-Encoding'):
        raise BadRequest()
    if handler.headers['Sec-WebSocket-Version'] != '13':
        raise UpgradeRequired()
    try:
        if len(base64.b64decode(handler.headers['Sec-WebSocket-Key'], validate=True)) != 16:
            raise BadRequest()
        handshake = H11Handshake(ConnectionType.SERVER)
        handshake.initiate_upgrade_connection(
            [(name.encode('ascii'), value.encode('latin1')) for name, value in handler.headers.items()],
            handler.path)
        if not any(isinstance(event, Request) for event in handshake.events()):
            raise BadRequest()
        return handshake
    except (ValueError, UnicodeError, binascii.Error, LocalProtocolError, RemoteProtocolError) as error:
        raise BadRequest() from error


class WebSocket:
    """One request-thread connection, with bounded messages and blocking writes.

    receive()/receive_json() return None on timeout and raise WebSocketClosed on
    closure. JSON messages must be objects. send() accepts text or bytes. Calls
    are not thread-safe; don't share connections across room threads. Publish
    the latest room snapshot from each connection's own bounded receive loop.
    """

    def __init__(self, sock, protocol, *, checkpoint, prefix=b'', max_message_bytes=65536,
                 messages_per_second=60, idle_timeout=30, max_lifetime=3600):
        self._socket, self._protocol = sock, protocol
        self._checkpoint = checkpoint
        self._limit = max_message_bytes
        self._rate = messages_per_second
        self._idle, self._lifetime = idle_timeout, max_lifetime
        self._started = self._seen = self._window = self._ping = time.monotonic()
        self._messages = self._events = self._bytes = 0
        self._pending = deque()
        self._parts = bytearray()
        self._prefix = prefix
        self.closed = False
        self.code = None

    def _fail(self, code):
        self.close(code)
        raise WebSocketClosed(code)

    def _check(self):
        if self.closed:
            raise WebSocketClosed(self.code)
        code = self._checkpoint()
        if code:
            self._fail(code)
        now = time.monotonic()
        if now - self._seen >= self._idle or now - self._started >= self._lifetime:
            self._fail(1001)
        if now - self._window >= 1:
            self._window = now
            self._messages = self._events = self._bytes = 0
        if now - self._ping >= 15:
            self._write(Ping(payload=b'dodo'))
            self._ping = now

    def _write(self, event):
        try:
            self._socket.settimeout(1)
            self._socket.sendall(self._protocol.send(event))
        except (OSError, LocalProtocolError, RemoteProtocolError):
            self.closed, self.code = True, 1006
            raise WebSocketClosed(1006) from None

    def close(self, code=1000):
        if self.closed:
            return
        if code not in {1000, 1001, 1002, 1003, 1007, 1008, 1009, 1011, 1012, 1013} and not 3000 <= code <= 4999:
            raise ValueError('Invalid WebSocket close code')
        try:
            self._write(CloseConnection(code=code))
        except WebSocketClosed:
            pass
        finally:
            self.closed, self.code = True, code

    def _finish_close(self):
        """Briefly await the peer's close acknowledgement before TCP teardown."""
        if self.code == 1006:
            return
        deadline = time.monotonic() + .25
        try:
            # Bound both time and bytes even when a closing peer sends junk.
            for _ in range(4):
                if self._protocol.state != ConnectionState.LOCAL_CLOSING:
                    return
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return
                ready = isinstance(self._socket, ssl.SSLSocket) and self._socket.pending()
                if not ready and not select.select([self._socket], [], [], remaining)[0]:
                    return
                self._socket.settimeout(remaining)
                data = self._socket.recv(4096)
                if not data:
                    return
                self._protocol.receive_data(data)
                if any(isinstance(event, CloseConnection) for event in self._protocol.events()):
                    return
        except (OSError, LocalProtocolError, RemoteProtocolError):
            return

    def send(self, data):
        self._check()
        if not isinstance(data, (str, bytes)):
            raise ValueError('WebSocket send requires text or bytes')
        if len(data.encode('utf-8') if isinstance(data, str) else data) > self._limit:
            self._fail(1009)
        self._write(TextMessage(data=data) if isinstance(data, str) else BytesMessage(data=data))

    def send_json(self, value):
        if not isinstance(value, dict):
            raise ValueError('WebSocket JSON must be an object')
        self.send(json.dumps(value, allow_nan=False, separators=(',', ':')))

    def _feed(self, data):
        self._bytes += len(data)
        if self._bytes > 262144:
            self._fail(1008)
        self._protocol.receive_data(data)
        for event in self._protocol.events():
            self._events += 1
            if self._events > 256:
                self._fail(1008)
            self._seen = time.monotonic()
            if isinstance(event, Ping):
                self._write(event.response())
            elif isinstance(event, Pong):
                pass
            elif isinstance(event, CloseConnection):
                # wsproto also reports invalid framing/UTF-8 as close events.
                if self._protocol.state != ConnectionState.CLOSED:
                    try:
                        self._write(event.response())
                    except WebSocketClosed:
                        pass
                self.closed, self.code = True, event.code
                raise WebSocketClosed(event.code)
            elif isinstance(event, (TextMessage, BytesMessage)):
                chunk = event.data.encode('utf-8') if isinstance(event, TextMessage) else event.data
                if len(self._parts) + len(chunk) > self._limit:
                    self._fail(1009)
                self._parts.extend(chunk)
                if event.message_finished:
                    self._messages += 1
                    if self._messages > self._rate or len(self._pending) >= 16:
                        self._fail(1008)
                    message = bytes(self._parts)
                    self._pending.append(message.decode('utf-8') if isinstance(event, TextMessage) else message)
                    self._parts.clear()

    def receive(self, timeout=1):
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not math.isfinite(timeout) or not 0 <= timeout <= 10:
            raise ValueError('WebSocket timeout must be between 0 and 10 seconds')
        deadline = time.monotonic() + timeout
        while True:
            self._check()
            if self._prefix:
                prefix, self._prefix = self._prefix, b''
                self._feed(prefix)
            if self._pending:
                message = self._pending.popleft()
                # The first authentication frame has a separate 4 KiB limit.
                # Recheck coalesced queued messages after restoring route limits.
                if len(message.encode('utf-8') if isinstance(message, str) else message) > self._limit:
                    self._fail(1009)
                return message
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return None
            try:
                ready = isinstance(self._socket, ssl.SSLSocket) and self._socket.pending()
                if not ready and not select.select([self._socket], [], [], min(.25, remaining))[0]:
                    continue
                data = self._socket.recv(4096)
                if not data:
                    self.closed, self.code = True, 1006
                    raise WebSocketClosed(1006)
                self._feed(data)
            except (OSError, LocalProtocolError, RemoteProtocolError):
                self.closed, self.code = True, 1006
                raise WebSocketClosed(1006) from None

    def receive_json(self, timeout=1):
        message = self.receive(timeout)
        if message is None:
            return None
        try:
            if not isinstance(message, str):
                self._fail(1003)
            def number(text):
                result = float(text)
                if not math.isfinite(result):
                    raise ValueError('Nonfinite JSON number')
                return result
            def constant(text):
                raise ValueError('Nonfinite JSON constant')
            value = json.loads(message, parse_float=number, parse_constant=constant)
            if not isinstance(value, dict):
                self._fail(1007)
            return value
        except (ValueError, RecursionError):
            self._fail(1007)


def authenticate(connection, expected):
    """First bounded message proves possession of the existing UI CSRF token."""
    limit = connection._limit
    connection._limit = 4096
    try:
        hello = connection.receive_json(timeout=5)
    finally:
        connection._limit = limit
    token = hello.get('csrf_token') if hello else None
    if (not isinstance(expected, str) or not isinstance(token, str) or not token.isascii()
            or not hmac.compare_digest(token, expected) or set(hello) != {'csrf_token'}):
        connection._fail(1008)
    # Authentication is not an application input sample; preserve the charge
    # for any other frames already parsed from the same bounded network read.
    connection._messages = max(0, connection._messages - 1)
