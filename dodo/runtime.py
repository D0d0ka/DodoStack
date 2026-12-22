"""Keep the listening socket and a maintenance page alive across worker restarts.

This module deliberately uses no service/framework imports: it must still work
while dependencies are being installed or the new application is starting.
"""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import errno
import base64
import json
from io import StringIO
import logging
import os
import signal
import socket
import ssl
import subprocess
import sys
from threading import BoundedSemaphore, Event, Thread
import time

from .service_startup import ServiceStartup

RESTART_EXIT = 75
log = logging.getLogger("dodo.runtime")


def workspace_environment(root, *, inherited=None, content=None):
    """Resolve .env afresh, preserving the launch environment's precedence."""
    from dotenv.parser import parse_stream
    from dotenv.variables import parse_variables
    inherited = dict(os.environ if inherited is None else inherited)
    if content is None:
        try:
            content = (root / '.env').read_text(encoding='utf-8')
        except FileNotFoundError:
            content = ''
    values = {}
    for binding in parse_stream(StringIO(content)):
        if binding.key is not None and binding.value is not None and not binding.error:
            context = {**values, **inherited}
            values[binding.key] = ''.join(atom.resolve(context) for atom in parse_variables(binding.value))
    return {**values, **inherited}


def listener_settings(root, env):
    address = (env.get('DODO_HOST', '127.0.0.1'), int(env.get('DODO_PORT', '8000')))
    if not address[0].strip() or not 1 <= address[1] <= 65535:
        raise ValueError('Invalid listener address')
    tls = None
    if env.get('DODO_HTTPS', 'false').strip().lower() in {'true', '1', 'yes', 'on'}:
        certificate = env.get('DODO_TLS_CERT_FILE', '').strip()
        key = env.get('DODO_TLS_KEY_FILE', '').strip()
        if not certificate or not key:
            raise ValueError('Direct HTTPS requires a certificate and private key')
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.minimum_version = ssl.TLSVersion.TLSv1_2
        tls.set_alpn_protocols(['http/1.1'])
        tls.load_cert_chain(root / certificate, root / key, password='')
    return address, tls


def open_listener(address):
    listener = socket.socket()
    try:
        # Windows SO_REUSEADDR can steal an occupied port instead of failing.
        listener.setsockopt(socket.SOL_SOCKET, getattr(socket, 'SO_EXCLUSIVEADDRUSE', socket.SO_REUSEADDR), 1)
        listener.bind(address)
        listener.listen(64)
        return listener
    except BaseException:
        listener.close()
        raise


def maintenance_content(api=False):
    headers = {"Cache-Control": "no-store", "Retry-After": "10"}
    if api:
        headers["Content-Type"] = "application/json"
        return json.dumps({"error": "DodoStack is undergoing maintenance. Please try again shortly.",
                           "status": 503}).encode(), headers
    headers["Content-Type"] = "text/html; charset=utf-8"
    return b'''<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Maintenance break - DodoStack</title>
<style>body{margin:0;min-height:100vh;display:grid;place-items:center;
background:#f7f6ee;color:#26372b;font:18px/1.6 system-ui,sans-serif}
main{max-width:34rem;margin:2rem;padding:2.5rem;background:white;
border:1px solid #dfe5d6;border-radius:20px}h1{line-height:1.2}
a{color:#365d39}.brand{font-weight:700;color:#537247}</style></head>
<body><main><p class="brand">DodoStack</p><h1>Maintenance break</h1>
<p>We are preparing DodoStack and it's services. Please try again shortly.</p>
<p>This page checks again automatically. <a href="">Try again</a></p>
</main></body></html>''', headers


def inherited_listener(server, descriptor):
    replacement = descriptor if isinstance(descriptor, socket.socket) else socket.socket(fileno=descriptor)
    address = replacement.getsockname()
    previous = server.socket
    if previous is not replacement:
        if previous.fileno() == replacement.fileno():
            previous.detach()
        else:
            previous.close()
    server.socket = replacement
    server.server_address = address
    host, server.server_port = server.server_address[:2]
    # Reverse DNS can block startup, especially on Windows/offline networks.
    server.server_name = host


def worker_listener():
    """Receive the parent's listener without treating Windows sockets as FDs."""
    if os.environ.get('_DODO_SHARED_LISTENER') == '1':
        descriptor = _ready_descriptor()
        if descriptor is None:
            raise RuntimeError('Windows worker readiness pipe is unavailable')
        # WSADuplicateSocket must not run while the target interpreter is still
        # initializing Winsock/its handle table. Request it from the live worker.
        os.write(descriptor, b'S')
        payload = sys.stdin.buffer.readline(16384)
        return socket.fromshare(base64.b64decode(payload.strip(), validate=True))
    return int(os.environ['_DODO_WORKER_FD'])


def _ready_descriptor():
    handle = os.environ.pop('_DODO_READY_HANDLE', None)
    if handle is not None:
        import msvcrt
        descriptor = msvcrt.open_osfhandle(int(handle), os.O_WRONLY)
        os.environ['_DODO_READY_FD'] = str(descriptor)
    value = os.environ.get('_DODO_READY_FD')
    return int(value) if value is not None else None


def notify_ready():
    descriptor = _ready_descriptor()
    if descriptor is None:
        return
    os.environ.pop('_DODO_READY_FD', None)
    try:
        os.write(descriptor, b'1')
    finally:
        os.close(descriptor)


def spawn_worker(root, listener, notify):
    env = {**os.environ, '_DODO_WORKER_FD': str(listener.fileno()), 'PYTHONUNBUFFERED': '1'}
    command = [sys.executable, '-u', str(root / 'server.py')]
    if sys.platform != 'win32':
        env['_DODO_READY_FD'] = str(notify)
        return subprocess.Popen(command, cwd=root, env=env, pass_fds=(listener.fileno(), notify))
    import msvcrt
    handle = msvcrt.get_osfhandle(notify)
    startup = subprocess.STARTUPINFO()
    startup.lpAttributeList = {'handle_list': [handle]}
    env.update(_DODO_READY_HANDLE=str(handle), _DODO_SHARED_LISTENER='1')
    os.set_handle_inheritable(handle, True)
    try:
        worker = subprocess.Popen(command, cwd=root, env=env, stdin=subprocess.PIPE,
                                  startupinfo=startup, close_fds=True)
    finally:
        os.set_handle_inheritable(handle, False)
    try:
        from .windows_process import contain_worker
        contain_worker(worker)
    except BaseException:
        try:
            worker.stdin.close()
        finally:
            worker.terminate()
            worker.wait()
        raise
    return worker


def wait_for_worker(worker, ready, timeout=180, *, listener=None):
    # Windows select() accepts sockets only, not the readiness pipe.
    finished = Event()
    result = []
    def read_ready():
        try:
            message = os.read(ready, 1)
            if message == b'S' and listener is not None and worker.stdin is not None:
                # The worker now owns a live Winsock context. Only duplicate
                # for its PID after this explicit request, not after Popen.
                worker.stdin.write(base64.b64encode(listener.share(worker.pid)) + b'\n')
                worker.stdin.close()
                message = os.read(ready, 1)
            result.append(message == b'1')
        except (OSError, ValueError):
            log.exception('Could not complete application listener handoff')
            result.append(False)
        finally:
            os.close(ready)
            if listener is not None and worker.stdin is not None:
                try:
                    worker.stdin.close()
                except (OSError, ValueError):
                    pass
            finished.set()
    Thread(target=read_ready, daemon=True).start()
    deadline = time.monotonic() + timeout
    next_report = time.monotonic() + 10
    while worker.poll() is None and time.monotonic() < deadline:
        if finished.wait(.2):
            return bool(result and result[0])
        if time.monotonic() >= next_report:
            log.info('Waiting for application startup')
            next_report = time.monotonic() + 10
    return bool(finished.is_set() and result and result[0])


class MaintenanceHandler(BaseHTTPRequestHandler):
    server_version = "DodoStack"
    sys_version = ""

    def handle_one_request(self):
        self.connection.settimeout(15)
        super().handle_one_request()

    def respond(self):
        api = (self.path.split("?", 1)[0].startswith("/api")
               or "application/json" in self.headers.get("Accept", "").lower()
               or self.headers.get("X-Requested-With", "").lower() == "xmlhttprequest")
        body, headers = maintenance_content(api)
        self.send_response(503)
        for key, value in headers.items():
            self.send_header(key, value)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "strict-origin")
        if self.command in {"GET", "HEAD"} and not api:
            self.send_header("Refresh", "5")
        self.end_headers()
        self.close_connection = True
        if self.command != "HEAD":
            self.wfile.write(body)

    do_GET = do_HEAD = do_POST = do_PUT = do_PATCH = do_DELETE = do_OPTIONS = respond

    def log_message(self, *args):
        pass


class MaintenanceServer(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 64

    def __init__(self, *args, **kwargs):
        self.slots = BoundedSemaphore(64)
        super().__init__(*args, **kwargs)

    def process_request(self, connection, address):
        if not self.slots.acquire(blocking=False):
            self.shutdown_request(connection)
            return
        try:
            super().process_request(connection, address)
        except BaseException:
            self.slots.release()
            raise

    def process_request_thread(self, connection, address):
        try:
            connection.settimeout(15)
            if self.tls:
                connection = self.tls.wrap_socket(connection, server_side=True)
            super().process_request_thread(connection, address)
        except OSError:
            self.shutdown_request(connection)
        finally:
            self.slots.release()

    def handle_error(self, *args):
        log.debug("Maintenance connection closed")


def supervise(root):
    """The stable parent owns the port across updates and service installations."""
    from .diagnostics import configure_logging
    # Do not load .env into this long-lived parent's environment: deleted or
    # changed values must not be inherited by the next worker as shell overrides.
    effective = workspace_environment(root)
    configure_logging(effective.get("DODO_DEBUG", "false").strip().lower() in {"true", "1", "yes", "on"},
                      root=root, supervisor=True)
    log.info('Starting DodoStack supervisor')
    address, tls = listener_settings(root, effective)
    listener = open_listener(address)
    log.info('Listener ready; preparing application worker')
    worker = None
    maintenance = None
    restarting = False
    service_startup = ServiceStartup(root)
    def terminate(signum, frame):
        raise KeyboardInterrupt
    previous_term = signal.signal(signal.SIGTERM, terminate)
    try:
        while True:
            maintenance = MaintenanceServer(address, MaintenanceHandler, bind_and_activate=False)
            inherited_listener(maintenance, listener.dup())
            maintenance.tls = tls
            thread = Thread(target=maintenance.serve_forever, daemon=True)
            thread.start()
            if restarting:
                try:
                    new_address, new_tls = listener_settings(root, workspace_environment(root))
                    if new_address != address:
                        try:
                            replacement = open_listener(new_address)
                        except OSError as error:
                            if error.errno != errno.EADDRINUSE or new_address[1] != address[1]:
                                raise
                            # A wider/narrower binding on the same port may overlap
                            # our own listener. Release it and restore it on failure.
                            maintenance.shutdown()
                            maintenance.server_close()
                            thread.join()
                            maintenance = None
                            listener.close()
                            try:
                                replacement = open_listener(new_address)
                            except OSError:
                                listener = open_listener(address)
                                maintenance = MaintenanceServer(address, MaintenanceHandler, bind_and_activate=False)
                                inherited_listener(maintenance, listener.dup())
                                maintenance.tls = tls
                                thread = Thread(target=maintenance.serve_forever, daemon=True)
                                thread.start()
                                raise
                        if maintenance is not None:
                            maintenance.shutdown()
                            maintenance.server_close()
                            thread.join()
                            listener.close()
                        listener = replacement
                        address = new_address
                        maintenance = MaintenanceServer(address, MaintenanceHandler, bind_and_activate=False)
                        inherited_listener(maintenance, listener.dup())
                        maintenance.tls = new_tls
                        thread = Thread(target=maintenance.serve_forever, daemon=True)
                        thread.start()
                    else:
                        maintenance.tls = new_tls
                    tls = new_tls
                except (OSError, ValueError):
                    log.error('Could not apply listener configuration; maintenance remains active. Repair .env and restart DodoStack.')
                    while True:
                        time.sleep(1)
            ready, notify = os.pipe()
            try:
                service_startup.clear()
                log.info('Starting application worker')
                worker = spawn_worker(root, listener, notify)
            except BaseException:
                os.close(ready)
                raise
            finally:
                os.close(notify)
            booted = wait_for_worker(worker, ready, listener=listener)
            if not booted:
                log.error('Application worker did not report readiness; stopping failed worker')
                if worker.poll() is None:
                    worker.terminate()
                try:
                    worker.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    worker.kill()
                    worker.wait()
                try:
                    failed_service = service_startup.recover()
                except (OSError, ValueError):
                    failed_service = None
                    log.error('Could not save failed service activation state; automatic recovery stopped')
                if failed_service:
                    log.error('Automatically disabled service=%s after startup failure; restarting workspace', failed_service)
                    maintenance.shutdown()
                    maintenance.server_close()
                    maintenance = None
                    thread.join()
                    restarting = True
                    continue
                if restarting:
                    log.error("Application could not start after installation; maintenance remains active. Repair the installation and restart DodoStack.")
                    while True:
                        time.sleep(1)
                return worker.returncode or 1
            log.info('Application worker ready')
            maintenance.shutdown()
            maintenance.server_close()
            maintenance = None
            thread.join()
            result = worker.wait()
            if result != RESTART_EXIT:
                return result
            restarting = True
            log.info("Restarting DodoStack after installation; maintenance remains available")
    except KeyboardInterrupt:
        if worker and worker.poll() is None:
            try:
                if sys.platform == 'win32':
                    worker.terminate()
                else:
                    worker.send_signal(signal.SIGINT)
            except ProcessLookupError:
                pass
            try:
                worker.wait(timeout=20)
            except subprocess.TimeoutExpired:
                worker.kill()
                worker.wait()
        return 0
    finally:
        if maintenance:
            maintenance.shutdown()
            maintenance.server_close()
        if worker and worker.poll() is None:
            worker.terminate()
            worker.wait()
        listener.close()
        signal.signal(signal.SIGTERM, previous_term)
