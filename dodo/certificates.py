"""Renew setup-managed DuckDNS certificates through the shared restart flow."""
import importlib.util
import json
import logging
from pathlib import Path
import re
import shutil
import ssl
import subprocess
import tempfile
from threading import Thread
import time

from .environment import read_file, write_file

log = logging.getLogger('dodo.certificates')
DAY = 86400


class CertificateRenewal:
    def __init__(self, root, updates, environment):
        self.root = Path(root).resolve()
        self.updates = updates
        self.environment = dict(environment)
        self.state = self.root / 'instance/certificate-renewal.json'
        self.thread = None

    def configuration(self):
        if self.environment.get('DODO_HTTPS', '').strip().lower() not in {'true', '1', 'yes', 'on'}:
            return None
        content = read_file(self.root / 'instance/setup-https.json')
        if content is None:
            return None
        arguments = json.loads(content)
        # Accept only the fixed argument forms written by setup, including older
        # installations. Manual DNS/HTTP and externally managed TLS stay manual.
        if not isinstance(arguments, list) or not all(isinstance(item, str) for item in arguments):
            raise ValueError('Invalid certificate settings')
        if '--dns' not in arguments or arguments[arguments.index('--dns') + 1:] != ['duckdns', '--accept-tos']:
            return None
        if len(arguments) not in {9, 11} or arguments[:2] != ['--path', 'instance/lego']:
            raise ValueError('Invalid certificate settings')
        if arguments[2] != '--email' or arguments[4] != '--domains':
            raise ValueError('Invalid certificate settings')
        domain = arguments[5]
        # Validate before deriving any paths from saved settings.
        if (len(domain) > 253 or '.' not in domain
                or any(not re.fullmatch(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?', part)
                       for part in domain.split('.'))):
            raise ValueError('Invalid certificate domain')
        if len(arguments) == 11 and arguments[6:8] != ['--domains', '*.' + domain]:
            raise ValueError('Invalid certificate settings')
        certificate = self.root / f'instance/lego/certificates/{domain}.crt'
        key = certificate.with_suffix('.key')
        for name, path in [('DODO_TLS_CERT_FILE', certificate), ('DODO_TLS_KEY_FILE', key)]:
            if (self.root / self.environment.get(name, '')).resolve() != path:
                return None
        return arguments, domain, certificate, key

    def start(self):
        if not self.updates.restart or self.thread is not None:
            return
        self.thread = Thread(target=self.watch, daemon=True, name='dodo-certificate-renewal')
        self.thread.start()

    def watch(self):
        # Let the worker become ready before any possible restart.
        if self.updates.stopped.wait(60):
            return
        while not self.updates.stopped.is_set():
            self.check()
            if self.updates.stopped.wait(3600):
                break

    def run(self, *arguments, env=None):
        """No interactive prompts or provider output; bound and reap the child."""
        if self.updates.stopped.is_set():
            raise RuntimeError('Server stopping')
        with subprocess.Popen([str(value) for value in arguments], cwd=self.root, env=env,
                              stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL) as child:
            deadline = time.monotonic() + 600
            try:
                while True:
                    if self.updates.stopped.is_set() or time.monotonic() >= deadline:
                        raise TimeoutError('Certificate renewal interrupted')
                    try:
                        result = child.wait(timeout=1)
                        break
                    except subprocess.TimeoutExpired:
                        continue
                if result:
                    raise RuntimeError('Certificate renewal failed')
            finally:
                if child.poll() is None:
                    child.kill()
                    child.wait()

    def load_setup(self):
        spec = importlib.util.spec_from_file_location('dodo_certificate_setup', self.root / 'setup/configure.py')
        setup = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(setup)
        setup.ROOT = self.root
        return setup

    def stage(self, arguments, domain):
        """Lego writes a disposable copy; serving TLS files remain untouched."""
        setup = self.load_setup()
        tools = self.root / '.setup-tools'
        tools.mkdir(exist_ok=True, mode=0o700)

        def reject_links(directory, names):
            for name in names:
                path = Path(directory) / name
                if path.is_symlink() or path.resolve() != path.absolute():
                    raise ValueError('Linked certificate state')
            return []

        def copy_private(source, destination):
            write_file(Path(destination), read_file(Path(source)))
            return destination

        source = self.root / 'instance/lego'
        if source.resolve() != source or tools.resolve() != tools:
            raise ValueError('Linked certificate directory')
        with tempfile.TemporaryDirectory(prefix='certificate-renewal-', dir=tools) as temporary:
            staged = Path(temporary) / 'lego'
            shutil.copytree(source, staged, copy_function=copy_private, ignore=reject_links)
            command = list(arguments)
            command[1] = str(staged)
            setup.run_lego(command, 'renew', '--days', '30', runner=self.run)
            certificate = staged / 'certificates' / (domain + '.crt')
            key = certificate.with_suffix('.key')
            ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER).load_cert_chain(certificate, key, password='')
            # Include Lego's renewal metadata; private atomic writers keep modes.
            return {suffix: read_file(staged / 'certificates' / (domain + suffix))
                    for suffix in ('.crt', '.key', '.json', '.issuer.crt')}

    def check(self):
        if not self.updates.restart or self.updates.stopped.is_set():
            return
        if not self.updates.operation.acquire(blocking=False):
            return
        draining = False
        restarting = False
        previous = {}
        try:
            configured = self.configuration()
            if configured is None:
                return
            arguments, domain, certificate, key = configured
            from cryptography import x509
            now = time.time()
            old_certificate = read_file(certificate)
            expires = x509.load_pem_x509_certificate(old_certificate.encode()).not_valid_after_utc.timestamp()
            if expires - now > 30 * DAY:
                return
            saved = json.loads(read_file(self.state) or '{}')
            if saved.get('domain') == domain and now - float(saved.get('attempted', 0)) < DAY:
                return
            write_file(self.state, json.dumps({'domain': domain, 'attempted': now}))
            log.info('Checking setup-managed DuckDNS certificate renewal')
            renewed = self.stage(arguments, domain)
            if renewed['.crt'] == old_certificate:
                return
            # Reject a mismatched/expired or shortened replacement before install.
            replacement = x509.load_pem_x509_certificate(renewed['.crt'].encode())
            if replacement.not_valid_after_utc.timestamp() <= max(now, expires):
                raise ValueError('Invalid renewed certificate')
            names = replacement.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
            if (replacement.not_valid_before_utc.timestamp() > now
                    or not set(arguments[index + 1] for index, value in enumerate(arguments)
                               if value == '--domains').issubset(names.get_values_for_type(x509.DNSName))):
                raise ValueError('Invalid renewed certificate names or validity')
            if self.updates.stopped.is_set():
                return
            draining = True
            self.updates.drain()
            for suffix, content in renewed.items():
                if content is not None:
                    path = certificate.parent / (domain + suffix)
                    previous[path] = read_file(path)
                    write_file(path, content)
            # Staging was removed before the restart callback can exit the worker.
            log.info('Certificate renewed; restarting DodoStack to load it')
            restarting = True
            try:
                self.updates.restart()
            except Exception:
                restarting = False
                raise
        except Exception:
            # Fixed diagnostics never include provider output, paths or tokens.
            log.error('Automatic DuckDNS certificate renewal failed; retrying after the daily interval. Check network access and saved token permissions.')
            try:
                for path, content in previous.items():
                    if content is None:
                        path.unlink(missing_ok=True)
                    else:
                        write_file(path, content)
            except Exception:
                restarting = True
                log.error('Certificate rollback failed; maintenance remains active. Repair the TLS files and restart DodoStack.')
        finally:
            if draining and not restarting:
                with self.updates.requests:
                    self.updates.maintenance = False
            self.updates.operation.release()
