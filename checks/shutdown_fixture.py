"""Run only in the temporary workspace created by test_shutdown."""
from pathlib import Path
import signal
from unittest.mock import Mock, patch

import server
from dodo import runtime


def repeated_interrupt():
    # raise_signal is portable and exercises Python's installed signal handler.
    signal.raise_signal(signal.SIGINT)


previous_interrupt = signal.getsignal(signal.SIGINT)
previous_term = signal.getsignal(signal.SIGTERM)
httpd = Mock()
httpd.serve_forever.side_effect = KeyboardInterrupt
notifications = Mock()
notifications.stop.side_effect = repeated_interrupt
with patch.object(server, 'DodoServer', return_value=httpd), \
     patch.object(server, 'tls_context'), \
     patch.object(server, 'notifications', notifications), \
     patch.object(server, 'updates'), \
     patch.object(server, 'servicestore'), \
     patch.object(server, 'HOST_ROUTES', {}), \
     patch.object(server, 'notify_ready'), \
     patch('dodo.certificates.CertificateRenewal'), \
     patch('sys.argv', ['server.py']):
    assert server.main() == 0
notifications.stop.assert_called_once()
httpd.server_close.assert_called_once()
assert signal.getsignal(signal.SIGINT) == previous_interrupt

worker = Mock()
worker.poll.side_effect = [None, 0]


def wait_for_exit(*args, **kwargs):
    if worker.wait.call_count == 1:
        raise KeyboardInterrupt
    repeated_interrupt()
    return 0


worker.wait.side_effect = wait_for_exit
listener = Mock()
listener.close.side_effect = repeated_interrupt
maintenance = Mock()
with patch.object(runtime, 'workspace_environment', return_value={}), \
     patch('dodo.diagnostics.configure_logging'), \
     patch.object(runtime, 'listener_settings', return_value=(('127.0.0.1', 0), None)), \
     patch.object(runtime, 'open_listener', return_value=listener), \
     patch.object(runtime, 'MaintenanceServer', return_value=maintenance), \
     patch.object(runtime, 'inherited_listener'), \
     patch.object(runtime, 'Thread'), \
     patch.object(runtime, 'ServiceStartup'), \
     patch.object(runtime, 'spawn_worker', return_value=worker), \
     patch.object(runtime, 'wait_for_worker', side_effect=lambda worker, fd: runtime.os.close(fd) or True):
    assert runtime.supervise(Path.cwd()) == 0
listener.close.assert_called_once()
assert worker.wait.call_count == 2
assert signal.getsignal(signal.SIGINT) == previous_interrupt
assert signal.getsignal(signal.SIGTERM) == previous_term
