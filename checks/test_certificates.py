"""Automatic certificate renewal uses disposable files and mocked ACME only."""
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import shutil
import ssl
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from dodo.certificates import CertificateRenewal, DAY
from dodo.updates import UpdateManager, UpdateError

REPO = Path(__file__).resolve().parents[1]


class CertificateTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='dodo-certificate-')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.domain = 'fixture.duckdns.org'
        self.arguments = ['--path', 'instance/lego', '--email', 'owner@example.com',
                          '--domains', self.domain, '--domains', '*.' + self.domain,
                          '--dns', 'duckdns', '--accept-tos']
        self.certificate = self.root / f'instance/lego/certificates/{self.domain}.crt'
        self.key = self.certificate.with_suffix('.key')
        self.certificate.parent.mkdir(parents=True)
        self.private_key = ec.generate_private_key(ec.SECP256R1())
        self.key_text = self.private_key.private_bytes(serialization.Encoding.PEM,
                            serialization.PrivateFormat.PKCS8, serialization.NoEncryption()).decode()
        self.key.write_text(self.key_text)
        self.old = self.make_certificate(10)
        self.new = self.make_certificate(90)
        self.certificate.write_text(self.old)
        (self.root / 'instance/setup-https.json').write_text(json.dumps(self.arguments))
        (self.root / 'instance/setup-duckdns-token').write_text('fixture-secret-token')
        self.environment = dict(DODO_HTTPS='true', DODO_TLS_CERT_FILE=str(self.certificate.relative_to(self.root)),
                                DODO_TLS_KEY_FILE=str(self.key.relative_to(self.root)))
        self.updates = UpdateManager(self.root)
        self.updates.restart = Mock()
        self.manager = CertificateRenewal(self.root, self.updates, self.environment)
        self.renewed = {'.crt': self.new, '.key': self.key_text, '.json': '{"renewed":true}', '.issuer.crt': None}

    def make_certificate(self, days, domain=None):
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, self.domain)])
        return (x509.CertificateBuilder().subject_name(name).issuer_name(name)
                .public_key(self.private_key.public_key()).serial_number(x509.random_serial_number())
                .not_valid_before(datetime.now(timezone.utc) - timedelta(days=1))
                .not_valid_after(datetime.now(timezone.utc) + timedelta(days=days))
                .add_extension(x509.SubjectAlternativeName([x509.DNSName(domain or self.domain),
                                                          x509.DNSName('*.' + (domain or self.domain))]), False)
                .sign(self.private_key, hashes.SHA256()).public_bytes(serialization.Encoding.PEM).decode())

    def assert_unlocked(self):
        self.assertTrue(self.updates.operation.acquire(blocking=False))
        self.updates.operation.release()

    def test_due_certificate_installs_after_drain_and_restarts_with_valid_tls(self):
        def restart():
            self.assertTrue(self.updates.maintenance)
            ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER).load_cert_chain(self.certificate, self.key)
            self.assertEqual(self.certificate.read_text(), self.new)
        self.updates.restart.side_effect = restart
        with patch.object(self.manager, 'stage', return_value=self.renewed) as stage:
            self.manager.check()
        stage.assert_called_once_with(self.arguments, self.domain)
        self.updates.restart.assert_called_once()
        self.assertTrue(self.updates.maintenance)
        self.assert_unlocked()
        if os.name != 'nt':
            self.assertEqual(self.key.stat().st_mode & 0o777, 0o600)

    def test_not_due_manual_http_disabled_and_external_certificates_never_contact_provider(self):
        cases = [('not due', self.arguments, self.environment),
                 ('manual', [*self.arguments[:-2], 'manual', '--accept-tos'], self.environment),
                 ('http', ['--path', 'instance/lego', '--http', '--http.port', ':80'], self.environment),
                 ('disabled', self.arguments, {**self.environment, 'DODO_HTTPS': 'false'}),
                 ('external', self.arguments, {**self.environment, 'DODO_TLS_CERT_FILE': 'external.crt'})]
        for label, arguments, environment in cases:
            with self.subTest(label=label), patch.object(self.manager, 'stage') as stage:
                self.certificate.write_text(self.new if label == 'not due' else self.old)
                (self.root / 'instance/setup-https.json').write_text(json.dumps(arguments))
                self.manager.environment = environment
                self.manager.check()
                stage.assert_not_called()
                self.updates.restart.assert_not_called()

    def test_failed_attempt_is_private_and_throttled_across_worker_restarts(self):
        with patch.object(self.manager, 'stage', side_effect=RuntimeError('fixture-secret-token')), \
                self.assertLogs('dodo.certificates', level='ERROR') as logs:
            self.manager.check()
        self.assertNotIn('fixture-secret-token', repr(logs.output))
        self.assertEqual(self.certificate.read_text(), self.old)
        second = CertificateRenewal(self.root, self.updates, self.environment)
        with patch.object(second, 'stage') as stage:
            second.check()
            stage.assert_not_called()
        with patch('dodo.certificates.time.time', return_value=time.time() + DAY + 1), \
                patch.object(second, 'stage', return_value=self.renewed) as stage:
            second.check()
            stage.assert_called_once()
        self.updates.restart.assert_called_once()
        self.assert_unlocked()

    def test_busy_or_stopped_server_defers_without_recording_attempt(self):
        self.updates.operation.acquire()
        with patch.object(self.manager, 'stage') as stage:
            self.manager.check()
            self.updates.operation.release()
            self.updates.stopped.set()
            self.manager.check()
            stage.assert_not_called()
        self.assertFalse(self.manager.state.exists())

    def test_lego_noop_does_not_interrupt_requests_or_restart(self):
        with patch.object(self.manager, 'stage', return_value={**self.renewed, '.crt': self.old}), \
                patch.object(self.updates, 'drain') as drain:
            self.manager.check()
        drain.assert_not_called()
        self.updates.restart.assert_not_called()
        self.assertFalse(self.updates.maintenance)

    def test_drain_or_install_failure_preserves_working_certificate(self):
        for failure in ('drain', 'restart'):
            with self.subTest(failure=failure):
                self.manager.state.unlink(missing_ok=True)
                self.updates.restart.reset_mock(side_effect=True)
                self.updates.restart.side_effect = RuntimeError('private') if failure == 'restart' else None
                drain = patch.object(self.updates, 'drain', side_effect=UpdateError('busy')) if failure == 'drain' else patch.object(self.updates, 'drain', wraps=self.updates.drain)
                with drain, patch.object(self.manager, 'stage', return_value=self.renewed), \
                        self.assertLogs('dodo.certificates', level='ERROR'):
                    self.manager.check()
                self.assertEqual(self.certificate.read_text(), self.old)
                self.assertEqual(self.key.read_text(), self.key_text)
                self.assertFalse(self.updates.maintenance)
                self.assert_unlocked()

    def test_invalid_or_wrong_domain_replacement_is_never_installed(self):
        for certificate in (self.make_certificate(5), self.make_certificate(90, 'other.example')):
            self.manager.state.unlink(missing_ok=True)
            with patch.object(self.manager, 'stage', return_value={**self.renewed, '.crt': certificate}), \
                    self.assertLogs('dodo.certificates', level='ERROR'):
                self.manager.check()
            self.assertEqual(self.certificate.read_text(), self.old)
            self.updates.restart.assert_not_called()

    def test_restart_that_exits_keeps_committed_certificate_and_maintenance(self):
        self.updates.restart.side_effect = SystemExit(75)
        with patch.object(self.manager, 'stage', return_value=self.renewed):
            with self.assertRaises(SystemExit):
                self.manager.check()
        self.assertEqual(self.certificate.read_text(), self.new)
        self.assertTrue(self.updates.maintenance)
        self.assert_unlocked()

    def test_staged_renewal_uses_saved_token_without_touching_live_files(self):
        (self.root / 'setup').mkdir()
        shutil.copyfile(REPO / 'setup/configure.py', self.root / 'setup/configure.py')
        self.addCleanup(lambda: sys.path.remove(str(self.root)) if str(self.root) in sys.path else None)
        staged_paths = []
        def run(*arguments, env):
            self.assertNotIn('fixture-secret-token', repr(arguments))
            self.assertEqual(env['DUCKDNS_TOKEN_FILE'], str(self.root / 'instance/setup-duckdns-token'))
            self.assertEqual(arguments[-3:], ('renew', '--days', '30'))
            staged = Path(arguments[arguments.index('--path') + 1])
            staged_paths.append(staged)
            self.assertNotEqual(staged, self.root / 'instance/lego')
            self.assertEqual(self.certificate.read_text(), self.old)
            (staged / 'certificates' / (self.domain + '.crt')).write_text(self.new)
        setup = self.manager.load_setup()
        with patch.object(self.manager, 'load_setup', return_value=setup), \
                patch.object(setup, 'lego_binary', return_value=Path('fixture-lego')), \
                patch.object(self.manager, 'run', side_effect=run):
            renewed = self.manager.stage(self.arguments, self.domain)
        self.assertEqual(renewed['.crt'], self.new)
        self.assertEqual(self.certificate.read_text(), self.old)
        self.assertFalse(staged_paths[0].exists())
        self.assertEqual(list((self.root / '.setup-tools').iterdir()), [])
        def invalid_key(*arguments, env):
            run(*arguments, env=env)
            (staged_paths[-1] / 'certificates' / (self.domain + '.key')).write_text('invalid private key')
        with patch.object(self.manager, 'load_setup', return_value=setup), \
                patch.object(setup, 'lego_binary', return_value=Path('fixture-lego')), \
                patch.object(self.manager, 'run', side_effect=invalid_key):
            with self.assertRaises(ssl.SSLError):
                self.manager.stage(self.arguments, self.domain)
        self.assertEqual(self.key.read_text(), self.key_text)
        self.assertEqual(list((self.root / '.setup-tools').iterdir()), [])

    def test_child_failure_shutdown_and_timeout_are_reaped_without_output(self):
        for stopped, times, status in [(False, [0, 0], 1), (True, [0, 0], None), (False, [0, 601], None)]:
            with self.subTest(stopped=stopped, status=status):
                child = Mock()
                child.__enter__ = Mock(return_value=child)
                child.__exit__ = Mock(return_value=False)
                child.poll.return_value = status
                child.wait.return_value = status
                with patch('dodo.certificates.subprocess.Popen', return_value=child) as popen, \
                        patch.object(self.updates.stopped, 'is_set', side_effect=[False, stopped]), \
                        patch('dodo.certificates.time.monotonic', side_effect=times):
                    with self.assertRaises((RuntimeError, TimeoutError)):
                        self.manager.run('fixture-lego', env={})
                self.assertEqual(popen.call_args.kwargs['stdin'], subprocess.DEVNULL)
                self.assertEqual(popen.call_args.kwargs['stdout'], subprocess.DEVNULL)
                self.assertEqual(popen.call_args.kwargs['stderr'], subprocess.DEVNULL)
                if status is None:
                    child.kill.assert_called_once()

    def test_scheduler_uses_stop_event_and_requires_supervision(self):
        self.updates.restart = None
        with patch('dodo.certificates.Thread') as thread:
            self.manager.start()
            thread.assert_not_called()
        self.updates.restart = Mock()
        with patch.object(self.updates.stopped, 'wait', side_effect=[False, True]) as wait, \
                patch.object(self.manager, 'check') as check:
            self.manager.watch()
        check.assert_called_once()
        self.assertEqual([call.args[0] for call in wait.call_args_list], [60, 3600])


if __name__ == '__main__':
    unittest.main()
