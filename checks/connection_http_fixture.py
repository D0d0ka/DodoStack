"""Run only in the temporary workspace created by test_http_connections."""
from contextlib import redirect_stderr
import http.client
from io import StringIO
import logging
import socket
import threading
from unittest.mock import Mock, patch

import server
from dodo.diagnostics import DiagnosticFormatter


httpd = server.DodoServer(('127.0.0.1', 0), None)
try:
    # A real handler reads from the socket, but its request-line reader fails
    # deterministically as it would when the client resets the connection.
    for kind in (ConnectionResetError, BrokenPipeError, TimeoutError, ValueError):
        logs, stderr = StringIO(), StringIO()
        handler = logging.StreamHandler(logs)
        handler.setFormatter(DiagnosticFormatter(debug=True))
        logger = logging.Logger('connection-test', level=logging.DEBUG)
        logger.addHandler(handler)
        accepted, client = socket.socketpair()
        try:
            with patch.object(server, 'log', logger), redirect_stderr(stderr):
                with patch.object(server.DodoHandler, 'setup', autospec=True) as setup:
                    def prepare(request):
                        server.BaseHTTPRequestHandler.setup(request)
                        request.rfile = Mock(wraps=request.rfile)
                        request.rfile.readline.side_effect = kind('private-marker')
                    setup.side_effect = prepare
                    # process_request_thread handles the error and releases its
                    # concurrency slot, just as it does in the running server.
                    httpd.slots.acquire()
                    httpd.process_request_thread(accepted, ('127.0.0.1', 12345))
            assert stderr.getvalue() == '', stderr.getvalue()
            output = logs.getvalue()
            assert 'private-marker' not in output, output
            if kind is TimeoutError:
                # BaseHTTPRequestHandler handles read timeouts itself.
                assert 'ERROR' not in output, output
            elif kind is ValueError:
                assert 'ERROR' in output and 'Unhandled HTTP connection error' in output, output
                assert 'ValueError' in output, output
            else:
                assert 'DEBUG' in output and 'ERROR' not in output, output
                assert kind.__name__ in output, output
            for _ in range(64):
                assert httpd.slots.acquire(blocking=False), 'Connection slot was not released'
            for _ in range(64):
                httpd.slots.release()
        finally:
            accepted.close()
            client.close()
except BaseException:
    httpd.server_close()
    raise

# Normal workspace routes must still respond after a reset on the same server.
thread = threading.Thread(target=httpd.serve_forever, daemon=True)
thread.start()
try:
    connection = http.client.HTTPConnection(*httpd.server_address, timeout=5)
    try:
        connection.request('GET', '/', headers={'Host': 'localhost'})
        response = connection.getresponse()
        assert response.status == 200, response.status
        response.read()
    finally:
        connection.close()
finally:
    httpd.shutdown()
    httpd.server_close()
    thread.join(timeout=5)
