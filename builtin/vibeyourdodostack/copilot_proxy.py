"""Per-helper authenticated HTTPS CONNECT broker, restricted to Copilot services."""
import base64
from contextlib import contextmanager
import hmac
import ipaddress
import re
import secrets
import select
import socket
import socketserver
from threading import BoundedSemaphore, Event, Thread
import time

HOSTS = {'github.com', 'api.github.com', 'api.githubcopilot.com',
    'api.individual.githubcopilot.com', 'api.business.githubcopilot.com', 'api.enterprise.githubcopilot.com',
    'copilot-proxy.githubusercontent.com', 'origin-tracker.githubusercontent.com'}


def allowed(host):
    return host in HOSTS or (bool(re.fullmatch(r'[a-z0-9-]+(?:\.[a-z0-9-]+)*\.githubcopilot\.com', host)))


def connect_public(host):
    addresses = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    if not addresses or any(not ipaddress.ip_address(item[4][0]).is_global for item in addresses):
        raise OSError('blocked')
    # Connect to the checked address, not a second potentially changed DNS answer.
    for family, kind, proto, _, address in addresses:
        peer = socket.socket(family, kind, proto); peer.settimeout(15)
        try:
            peer.connect(address); return peer
        except OSError:
            peer.close()
    raise OSError('unavailable')


class Broker(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True
    block_on_close = False
    def __init__(self):
        self.password = secrets.token_urlsafe(32)
        self.auth = 'Basic ' + base64.b64encode(('copilot:' + self.password).encode()).decode()
        self.stopped = Event()
        self.failure = ''
        self.opened = 0
        self.challenges = 0
        self.slots = BoundedSemaphore(8)
        super().__init__(('127.0.0.1', 0), Handler)
    def handle_error(self, *args):
        pass


class Handler(socketserver.StreamRequestHandler):
    def handle(self):
        if not self.server.slots.acquire(blocking=False): return
        self.connection.settimeout(15)
        peer = None
        try:
            line = self.rfile.readline(4097).decode('ascii').strip().split()
            if len(line) != 3 or line[0] != 'CONNECT' or line[2] not in {'HTTP/1.0', 'HTTP/1.1'}: return
            target = line[1]
            if target.count(':') != 1: return
            host, port = target.split(':')
            if port != '443' or not allowed(host):
                self.server.failure = 'blocked_destination'; return
            auth = ''; size = 0
            while True:
                header = self.rfile.readline(4097); size += len(header)
                if size > 16384 or len(header) > 4096: return
                if header in {b'\r\n', b'\n'}: break
                if not header: return
                name, separator, value = header.decode('ascii').partition(':')
                if not separator: return
                if name.lower() == 'proxy-authorization': auth = value.strip()
            if not hmac.compare_digest(auth, self.server.auth):
                self.server.challenges += 1
                self.wfile.write(b'HTTP/1.1 407 Proxy Authentication Required\r\nProxy-Authenticate: Basic realm="copilot"\r\nContent-Length: 0\r\n\r\n')
                return
            peer = connect_public(host)
            self.server.opened += 1
            self.wfile.write(b'HTTP/1.1 200 Connection Established\r\n\r\n'); self.wfile.flush()
            deadline = time.monotonic() + 140; total = 0
            while time.monotonic() < deadline and not self.server.stopped.is_set():
                ready, _, _ = select.select([self.connection, peer], [], [], .25)
                for source in ready:
                    chunk = source.recv(65536)
                    if not chunk: return
                    total += len(chunk)
                    if total > 64 * 1024 * 1024: return
                    (peer if source is self.connection else self.connection).sendall(chunk)
        except (OSError, ValueError, UnicodeError):
            self.server.failure = 'connection_failed'
        finally:
            if peer: peer.close()
            self.server.slots.release()


@contextmanager
def broker():
    server = Broker(); thread = Thread(target=server.serve_forever, daemon=True); thread.start()
    try:
        yield server
    finally:
        server.stopped.set(); server.shutdown(); server.server_close(); thread.join(2)
