"""Installer and first-account admission use temporary files, no external calls."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import Mock, patch
import zipfile

from dotenv import dotenv_values
from dodo.auth import AccountStore, Identity
from dodo.data_backup import create_backup
from dodo.framework import Request
from checks.workspace_fixture import copy_workspace

REPO = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location('dodo_setup', REPO / 'setup/configure.py')
setup = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(setup)


class StartCodeTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='dodo-start-code-')
        self.addCleanup(temporary.cleanup)
        self.store = AccountStore(Path(temporary.name) / 'accounts.sqlite3', 'fixture-secret')
        self.identity = Identity(self.store, {}, 8000, private=True)

    def signup(self, code='', name='owner', **overrides):
        request = Request('POST', '/signup', {}, {}, {}, {self.identity.form_session: 'a' * 64})
        values = {
            'username': name, 'password': 'fixture-password', 'password_confirmation': 'fixture-password',
            'email': name + '@example.com', 'birth_date': '2000-01-01', 'first_name': 'Test',
            'last_name': 'User', 'dmail_local': name, 'accept_terms': 'yes',
            'terms_version': str(self.store.current_terms()['id']),
            'csrf': self.identity.form_token(request), 'start_code': code,
            **overrides,
        }
        request.form = {key: [value] for key, value in values.items()}
        return self.identity.handle_main(request)

    def test_missing_unconfigured_wrong_and_rotated_codes_reject_browser_signup(self):
        self.assertIn(b'Enter the start code', self.signup().body)
        old = self.store.new_start_code()
        current = self.store.new_start_code()
        for code in ('', 'incorrect', old, 'x' * 128):
            self.assertIn(b'Enter the start code', self.signup(code).body)
        self.assertEqual(self.store.list_accounts(), [])
        with closing(self.store.connect()) as db:
            digest = db.execute('SELECT digest FROM start_code').fetchone()[0]
        self.assertEqual(digest, hashlib.sha256(current.encode()).hexdigest())
        self.assertNotEqual(digest, current)
        self.assertNotIn(current.encode(), self.signup('wrong').body)

    def test_code_survives_failed_registration_and_is_consumed_on_commit(self):
        code = self.store.new_start_code()
        self.signup(code, terms_version='0')
        self.assertTrue(self.store.needs_start_code())
        self.assertEqual(self.signup(code).status, 303)
        self.assertFalse(self.store.needs_start_code())
        owner = self.store.account(self.store.list_accounts()[0]['id'])
        self.assertTrue(owner['is_owner'] and owner['approved'])
        with closing(self.store.connect()) as db:
            self.assertIsNone(db.execute('SELECT 1 FROM start_code').fetchone())
        with self.assertRaises(ValueError):
            self.store.new_start_code()
        self.assertEqual(self.signup(name='member').status, 303)
        member = next(self.store.account(user['id']) for user in self.store.list_accounts() if user['username'] == 'member')
        self.assertFalse(member['is_owner'] or member['approved'])

    def test_form_only_requests_code_while_no_accounts_exist_and_never_echoes_it(self):
        page = self.identity.auth_form('signup', '', '/')
        self.assertIn(b'name="start_code"', page.body)
        self.signup(self.store.new_start_code())
        page = self.identity.auth_form('signup', '', '/')
        self.assertNotIn(b'name="start_code"', page.body)
        self.assertNotIn(b'name="start_code"', self.identity.auth_form('login', '', '/').body)

    def test_concurrent_browser_signup_still_selects_one_owner(self):
        code = self.store.new_start_code()
        with ThreadPoolExecutor(max_workers=2) as pool:
            responses = list(pool.map(lambda name: self.signup(code, name), ('alice', 'bob')))
        self.assertTrue(all(response.status == 303 for response in responses))
        accounts = [self.store.account(user['id']) for user in self.store.list_accounts()]
        self.assertEqual(sum(bool(user['is_owner']) for user in accounts), 1)


class InstallerTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='dodo-setup-')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        shutil.copy2(REPO / '.env.example', self.root / '.env.example')
        self.addCleanup(patch.stopall)
        patch.object(setup, 'ROOT', self.root).start()

    def test_localhost_keeps_port_and_https_as_separate_questions(self):
        with patch('builtins.input', side_effect=['no', '8000', 'no', '12']) as prompts, patch.object(setup, 'check_port'):
            address = setup.fresh_configuration()
        values = dotenv_values(self.root / '.env')
        self.assertEqual(address, 'http://localhost:8000')
        self.assertEqual(values['DODO_HOST'], '127.0.0.1')
        self.assertEqual(values['DODO_MIN_PASSWORD_LENGTH'], '12')
        self.assertEqual(prompts.call_count, 4)
        if os.name != 'nt':
            self.assertEqual((self.root / '.env').stat().st_mode & 0o777, 0o600)

    def test_https_on_port_8000_keeps_the_selected_port(self):
        with patch('builtins.input', side_effect=['yes', '8000', 'yes', 'dodo.example.com', 'yes', '16']), \
                patch.object(setup, 'check_port'), \
                patch.object(setup, 'https_certificate', return_value=('instance/fullchain.pem', 'instance/key.pem')):
            self.assertEqual(setup.fresh_configuration(), 'https://dodo.example.com:8000')
        values = dotenv_values(self.root / '.env')
        self.assertEqual(values['DODO_PORT'], '8000')
        self.assertEqual(values['DODO_HTTPS'], 'true')
        self.assertEqual(values['DODO_WORKSPACE_HOSTS'], 'dodo.example.com')

    def test_network_without_domain_registers_lan_ip(self):
        with patch('builtins.input', side_effect=['yes', '8000', 'no', '192.168.1.20', 'no', '8']), \
                patch.object(setup, 'check_port'):
            self.assertEqual(setup.fresh_configuration(), 'http://192.168.1.20:8000')
        values = dotenv_values(self.root / '.env')
        self.assertEqual(values['DODO_WORKSPACE_HOSTS'], '192.168.1.20=dodostack.home.arpa')

    def test_dns_validation_needs_no_listening_socket(self):
        with patch('builtins.input', return_value='1'), patch.object(setup, 'check_port') as check:
            self.assertEqual(setup.certificate_challenge(), ['--dns', 'manual'])
        check.assert_not_called()

    def test_existing_installation_https_configuration_preserves_port(self):
        original_directory = Path.cwd()
        self.addCleanup(os.chdir, original_directory)
        (self.root / '.env').write_text('DODO_PORT=8000\nDODO_HOST=0.0.0.0\nDODO_HTTPS=false\n')
        with patch('builtins.input', side_effect=['yes', 'dodo.example.com']), \
                patch.object(setup, 'https_certificate', return_value=('instance/fullchain.pem', 'instance/key.pem')):
            self.assertEqual(setup.main(['--configure-https']), 0)
        values = dotenv_values(self.root / '.env')
        self.assertEqual(values['DODO_PORT'], '8000')
        self.assertEqual(values['DODO_HTTPS'], 'true')
        self.assertEqual(values['DODO_WORKSPACE_HOSTS'], 'dodo.example.com')

    def test_declining_certificate_terms_returns_to_https_choice(self):
        with patch('builtins.input', side_effect=['no', '8000', 'yes', 'dodo.example.com',
                                                 '1', 'no', 'owner@example.com', 'no', 'no', '8']), \
                patch.object(setup, 'check_port'), patch.object(setup, 'lego_binary') as lego:
            self.assertEqual(setup.fresh_configuration(), 'http://dodo.example.com:8000')
        lego.assert_not_called()
        self.assertEqual(dotenv_values(self.root / '.env')['DODO_HTTPS'], 'false')

    def test_not_stopped_answer_reasks_before_https_changes(self):
        original_directory = Path.cwd()
        self.addCleanup(os.chdir, original_directory)
        (self.root / '.env').write_text('DODO_PORT=8000\nDODO_HTTPS=false\n')
        with patch('builtins.input', side_effect=['no', 'yes', 'dodo.example.com']), \
                patch.object(setup, 'https_certificate', return_value=('cert.pem', 'key.pem')):
            self.assertEqual(setup.main(['--configure-https']), 0)
        self.assertEqual(dotenv_values(self.root / '.env')['DODO_HTTPS'], 'true')

    def test_dns_https_and_renewal_do_not_require_port_80_or_443(self):
        original_directory = Path.cwd()
        self.addCleanup(os.chdir, original_directory)
        key = self.root / 'instance/lego/certificates/dodo.example.com.key'
        key.parent.mkdir(parents=True)
        key.write_text('fixture-key')
        with patch('builtins.input', side_effect=['1', '', 'owner@example.com', 'yes']), \
                patch.object(setup, 'check_port') as check, patch.object(setup, 'run') as run, \
                patch.object(setup, 'lego_binary', return_value=Path('fixture-lego')), \
                patch('ssl.SSLContext.load_cert_chain'):
            setup.https_certificate('dodo.example.com')
            arguments = run.call_args.args
            self.assertIn('--dns', arguments)
            self.assertIn('*.dodo.example.com', arguments)
            self.assertNotIn('--http', arguments)
            self.assertEqual(setup.main(['--renew-https']), 0)
        check.assert_not_called()
        self.assertIn('renew', run.call_args.args)

    def test_occupied_port_reprompts(self):
        with patch('builtins.input', side_effect=['8000', '8001']), \
                patch.object(setup, 'check_port', side_effect=[OSError(), None]):
            self.assertEqual(setup.choose_port('127.0.0.1'), 8001)

    def test_duckdns_token_is_hidden_saved_and_reused_only_in_lego_environment(self):
        original_directory = Path.cwd()
        self.addCleanup(os.chdir, original_directory)
        key = self.root / 'instance/lego/certificates/dodostack.duckdns.org.key'
        key.parent.mkdir(parents=True)
        key.write_text('fixture-key')
        token = 'fixture-duckdns-secret'
        output = io.StringIO()
        with patch('builtins.input', side_effect=['3', 'yes', 'owner@example.com', 'yes']), \
                patch.object(setup.getpass, 'getpass', side_effect=['', 'bad token', token]) as hidden, \
                patch.object(setup, 'check_port') as check, patch.object(setup, 'run') as run, \
                patch.object(setup, 'lego_binary', return_value=Path('fixture-lego')), \
                patch('ssl.SSLContext.load_cert_chain'), patch('sys.stdout', output), \
                patch.dict(os.environ, {'DUCKDNS_TOKEN': 'unrelated-inherited-token'}):
            setup.https_certificate('dodostack.duckdns.org')
            issuance = run.call_args
            self.assertEqual(setup.main(['--renew-https']), 0)
            renewal = run.call_args
            self.assertEqual(os.environ['DUCKDNS_TOKEN'], 'unrelated-inherited-token')
            self.assertNotEqual(os.environ.get('DUCKDNS_TOKEN_FILE'), issuance.kwargs['env']['DUCKDNS_TOKEN_FILE'])
        check.assert_not_called()
        self.assertEqual(hidden.call_count, 3)
        token_file = self.root / 'instance/setup-duckdns-token'
        self.assertEqual(token_file.read_text(), token)
        if os.name != 'nt':
            self.assertEqual(token_file.stat().st_mode & 0o777, 0o600)
        self.assertNotIn(token, output.getvalue())
        self.assertNotIn(token, (self.root / 'instance/setup-https.json').read_text())
        for call, command in [(issuance, 'run'), (renewal, 'renew')]:
            self.assertIn(command, call.args)
            self.assertIn('duckdns', call.args)
            self.assertIn('*.dodostack.duckdns.org', call.args)
            self.assertNotIn(token, repr(call.args))
            self.assertNotIn('DUCKDNS_TOKEN', call.kwargs['env'])
            self.assertEqual(call.kwargs['env']['DUCKDNS_TOKEN_FILE'], str(token_file.resolve()))

    def test_duckdns_declined_terms_do_not_prompt_for_or_save_token(self):
        with patch('builtins.input', side_effect=['3', 'no', 'owner@example.com', 'no']), \
                patch.object(setup.getpass, 'getpass') as hidden, patch.object(setup, 'run') as run:
            with self.assertRaises(setup.HTTPSDeclined):
                setup.https_certificate('dodostack.duckdns.org')
        hidden.assert_not_called()
        run.assert_not_called()
        self.assertFalse((self.root / 'instance/setup-duckdns-token').exists())

    def test_duckdns_renewal_missing_token_fails_before_download_or_execution(self):
        with patch.object(setup, 'lego_binary') as lego, patch.object(setup, 'run') as run:
            with self.assertRaisesRegex(ValueError, 'DuckDNS token is missing'):
                setup.run_lego(['--dns', 'duckdns'], 'renew')
        lego.assert_not_called()
        run.assert_not_called()

    def test_real_occupied_loopback_port_is_rejected(self):
        with socket.socket() as listener:
            listener.bind(('127.0.0.1', 0))
            listener.listen()
            with self.assertRaises(OSError):
                setup.check_port('127.0.0.1', listener.getsockname()[1])

    def test_existing_configuration_and_invalid_domains_are_rejected(self):
        (self.root / '.env').write_text('KEEP=unchanged\n')
        with self.assertRaises(ValueError):
            setup.fresh_configuration()
        self.assertEqual((self.root / '.env').read_text(), 'KEEP=unchanged\n')
        for value in ('https://example.com', 'example.com:8000', '127.0.0.1', '../example.com', 'a..com', '*.example.com'):
            with self.subTest(value=value), self.assertRaises(ValueError):
                setup.domain_name(value)

    def test_restore_keeps_accounts_and_skips_configuration_questions(self):
        source = self.root / 'old'
        source.mkdir()
        (source / '.env').write_text('DODO_PORT=8123\nDODO_MIN_PASSWORD_LENGTH=13\n')
        store = AccountStore(source / 'instance/accounts.sqlite3', 'fixture-secret')
        store.register('owner', 'fixture-password', 'owner@example.com', birth_date='2000-01-01',
                       first_name='Test', last_name='User', dmail_local='owner', approved=True)
        backup = self.root / 'previous.bak'
        create_backup(source, backup, config={})
        with patch.dict(os.environ, {}, clear=True):
            setup.restore(backup)
        self.assertIn('DODO_PORT=8123', (self.root / '.env').read_text())
        with patch.object(setup, 'run') as run:
            setup.launch()
        self.assertEqual(run.call_args_list[0].args, (sys.executable, 'server.py'))
        self.assertEqual(run.call_count, 1)

    def test_restore_relocates_external_tls_and_preserves_original_files(self):
        source = self.root / 'old'
        source.mkdir()
        certificate = self.root / 'old-certificate.pem'
        key = self.root / 'old-key.pem'
        certificate.write_text('fixture-certificate')
        key.write_text('fixture-private-key')
        config = {'DODO_TLS_CERT_FILE': str(certificate), 'DODO_TLS_KEY_FILE': str(key)}
        (source / '.env').write_text('DODO_HTTPS=true\n' + '\n'.join(f'{name}={value}' for name, value in config.items()))
        backup = self.root / 'https.bak'
        create_backup(source, backup, config=config)
        with patch.dict(os.environ, {}, clear=True):
            setup.restore(backup)
        values = dotenv_values(self.root / '.env')
        self.assertEqual(values['DODO_TLS_KEY_FILE'], '.setup-tls/private-key.pem')
        self.assertEqual((self.root / values['DODO_TLS_CERT_FILE']).read_text(), 'fixture-certificate')
        self.assertEqual(key.read_text(), 'fixture-private-key')

    def test_restore_prepares_builtin_source_before_restoring_service_data(self):
        source = self.root / 'old'
        shutil.copytree(REPO / 'builtin/todo', source / 'services/todo')
        shutil.copytree(REPO / 'builtin/todo', self.root / 'builtin/todo')
        (source / '.env').write_text('SOURCE=\n')
        data = source / 'services/todo/instance/tasks.txt'
        data.parent.mkdir()
        data.write_text('fixture task')
        backup = self.root / 'services.bak'
        create_backup(source, backup, config={})

        def install(*arguments):
            self.assertEqual(arguments[1:], ('data.py', 'services', 'install', 'todo'))
            shutil.copytree(self.root / 'builtin/todo', self.root / 'services/todo')

        with patch.object(setup, 'run', side_effect=install) as run, patch.dict(os.environ, {}, clear=True):
            setup.restore(backup)
        run.assert_called_once()
        self.assertEqual((self.root / 'services/todo/instance/tasks.txt').read_text(), 'fixture task')

    def test_restore_skips_missing_external_service_and_its_environment(self):
        from contextlib import redirect_stderr
        source = self.root / 'old'
        package = source / 'services/unavailable'
        package.mkdir(parents=True)
        (package / 'app.py').write_text('raise RuntimeError("Do not import")')
        (package / 'logo.png').write_bytes(b'png')
        (package / 'service.json').write_text(json.dumps(dict(id='unavailable', name='Unavailable',
            description='Fixture', entrypoint='app:app', logo='logo.png',
            backup=dict(description='Fixture', paths=[dict(path='/.env', kind='file')]))))
        # An unavailable service's dotenv must not be read or affect restore paths.
        (package / '.env').write_bytes(b'\xff')
        (source / '.env').write_text('DODO_PORT=8123\n')
        (source / 'instance').mkdir()
        (source / 'instance/marker.txt').write_text('shared backup state')
        backup = self.root / 'missing-service.bak'
        output = io.StringIO()
        with redirect_stderr(output):
            create_backup(source, backup, config={})
            with patch.object(setup, 'run') as run, patch.dict(os.environ, {}, clear=True):
                setup.restore(backup)
        run.assert_not_called()
        self.assertFalse((self.root / 'services/unavailable').exists())
        self.assertEqual((self.root / 'instance/marker.txt').read_text(), 'shared backup state')
        self.assertIn('DODO_PORT=8123', (self.root / '.env').read_text())
        self.assertIn('Skipping unavailable service data: unavailable', output.getvalue())

    def test_real_http_first_signup_csrf_code_and_account_isolation(self):
        checkout = self.root / 'http-workspace'
        checkout.mkdir()
        copy_workspace(REPO, checkout, activate=False)
        (checkout / '.env').write_text('SOURCE=\nDODO_PRIVATE=true\nDODO_SECRET_KEY=isolated-setup-fixture\n')
        environment = {key: value for key, value in os.environ.items()
                       if not key.startswith(('DODO_', '_DODO_')) and key not in {'SOURCE', 'PYTHONPATH'}}
        result = subprocess.run([sys.executable, '-m', 'checks.setup_http_fixture'], cwd=checkout,
                                env=environment, capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_verified_lego_download_extracts_only_the_binary(self):
        for system, extension, binary in [('Linux', 'tar.gz', 'lego'), ('Darwin', 'tar.gz', 'lego'),
                                          ('Windows', 'zip', 'lego.exe')]:
            stream = io.BytesIO()
            payload = b'fixture-binary'
            if extension == 'zip':
                with zipfile.ZipFile(stream, 'w') as archive:
                    archive.writestr(binary, payload)
                    archive.writestr('../outside', 'must not extract')
            else:
                with tarfile.open(fileobj=stream, mode='w:gz') as archive:
                    member = tarfile.TarInfo(binary)
                    member.size = len(payload)
                    archive.addfile(member, io.BytesIO(payload))
            content = stream.getvalue()
            name = f'lego_v{setup.LEGO_VERSION}_{system.lower()}_amd64.{extension}'
            checksum = f'{hashlib.sha256(content).hexdigest()}  {name}\n'.encode()
            with self.subTest(system=system), patch.object(setup.platform, 'system', return_value=system), \
                    patch.object(setup.platform, 'machine', return_value='AMD64'), \
                    patch.object(setup, 'download', side_effect=[checksum, content]) as download:
                self.assertEqual(setup.lego_binary().read_bytes(), payload)
                base = f'https://github.com/go-acme/lego/releases/download/v{setup.LEGO_VERSION}/'
                self.assertEqual(download.call_args_list, [
                    unittest.mock.call(base + f'lego_{setup.LEGO_VERSION}_checksums.txt', 1024 * 1024),
                    unittest.mock.call(base + name, 128 * 1024 * 1024),
                ])
            self.assertFalse((self.root / '.setup-tools/outside').exists())
        with patch.object(setup, 'download', side_effect=[b'invalid', b'archive']):
            with self.assertRaisesRegex(ValueError, 'checksum'):
                setup.lego_binary()

    @unittest.skipIf(os.name == 'nt', 'POSIX standalone launcher')
    def test_standalone_shell_can_decline_without_python_git_or_mutations(self):
        result = subprocess.run(['/bin/sh', str(REPO / 'setup/setup.sh')], cwd=self.root,
                                input='maybe\nno\n', text=True, capture_output=True, env={'PATH': ''})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(list(self.root.iterdir()), [self.root / '.env.example'])

    @unittest.skipIf(os.name == 'nt', 'POSIX standalone launcher')
    def test_standalone_shell_sets_up_checkout_without_any_setup_helpers(self):
        # Reproduce the upstream checkout reported by the user, including the
        # lack of start-code support, instead of inventing configure.py in Git.
        source = self.root / 'upstream'
        # Never contend with the user's running workspace on its default port.
        with socket.socket() as reservation:
            reservation.bind(('127.0.0.1', 0))
            port = reservation.getsockname()[1]
        source.mkdir()
        copy_workspace(REPO, source, activate=False)
        shutil.rmtree(source / 'setup')
        (source / 'dodo/start_code.py').unlink()
        real_git = shutil.which('git')
        subprocess.run([real_git, 'init', '-q', str(source)], check=True)
        subprocess.run([real_git, 'config', 'gc.auto', '0'], cwd=source, check=True)
        subprocess.run([real_git, 'apply', '--reverse'], input=(REPO / 'setup/start_code.patch').read_bytes(), cwd=source, check=True)
        subprocess.run([real_git, 'add', '.'], cwd=source, check=True)
        subprocess.run([real_git, '-c', 'user.name=Setup fixture', '-c', 'user.email=setup@example.com',
                        '-c', 'commit.gpgsign=false', 'commit', '-qm', 'upstream without setup'], cwd=source, check=True)
        bin_path = self.root / 'bin'
        bin_path.mkdir()
        (bin_path / 'python3').symlink_to(sys.executable)
        wrapper = '''import runpy, subprocess, sys
from pathlib import Path
root = Path.cwd()
sys.prefix = str(root / '.venv')
namespace = runpy.run_path('setup/configure.py')
original_run = namespace['run']
def run(*arguments):
    if arguments[1:4] == ('-m', 'pip', 'install'):
        return  # Existing test environment supplies dependencies; never use PyPI.
    if arguments[1:] == ('server.py',):
        from dodo.auth import AccountStore
        from dotenv import dotenv_values
        store = AccountStore(root / 'instance/accounts.sqlite3', 'fixture')
        assert store.needs_start_code()
        with store.connect() as db:
            assert db.execute('SELECT digest FROM start_code').fetchone()
        assert dotenv_values(root / '.env')['DODO_PORT'] == '8000'
        assert (root / 'setup/new_start_code.sh').is_file()
        assert (root / 'setup/new_start_code.bat').is_file()
        (root / 'setup-ran').write_text('yes')
        return  # Never leave a server running in the test.
    original_run(*arguments)
namespace['main'].__globals__['run'] = run
raise SystemExit(namespace['main']([]))
'''.replace("['DODO_PORT'] == '8000'", f"['DODO_PORT'] == '{port}'")
        git = bin_path / 'git'
        git.write_text(f'#!{sys.executable}\n' + f'real_git = {real_git!r}\nsource = {str(source)!r}\nwrapper = {wrapper!r}\n' + '''import subprocess, sys
from pathlib import Path
if sys.argv[1] != 'clone':
    raise SystemExit(subprocess.call([real_git, *sys.argv[1:]]))
assert sys.argv[1:4] == ['clone', '--', 'https://github.com/D0d0ka/DodoStack.git']
root = Path(sys.argv[4])
subprocess.run([real_git, 'clone', '--no-local', source, str(root)], check=True)
assert not (root / 'setup/configure.py').exists()
python = root / '.venv/bin/python'
python.parent.mkdir(parents=True)
python.write_text('#!' + sys.executable + '\\n' + wrapper)
python.chmod(0o700)
''')
        git.chmod(0o700)
        standalone = self.root / 'setup.sh'
        shutil.copy2(REPO / 'setup/setup.sh', standalone)
        for existing in (False, True):
            destination = self.root / ('existing checkout' if existing else 'installation with spaces')
            if existing:
                # The exact retry case from the user's log: Git succeeded but
                # configure.py was missing, so do not attempt another clone.
                subprocess.run([real_git, 'clone', '--no-local', str(source), str(destination)], check=True, capture_output=True)
                python = destination / '.venv/bin/python'
                python.parent.mkdir(parents=True)
                python.write_text('#!' + sys.executable + '\n' + wrapper)
                python.chmod(0o700)
            with self.subTest(existing_checkout=existing):
                result = subprocess.run(['/bin/sh', str(standalone)], cwd=self.root,
                                        input=f'yes\n{self.root / "rejected directory"}\nno\n{destination}\nyes\nno\nno\n{port}\nno\n8\n', text=True, capture_output=True,
                                        env={**os.environ, 'PATH': str(bin_path)}, timeout=60)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertTrue((destination / 'setup-ran').is_file())
                self.assertFalse((self.root / 'rejected directory').exists())
                self.assertIn('Start code:', result.stdout)
                if existing:
                    self.assertIn('Using the existing DodoStack checkout', result.stdout)

    def test_generated_shell_and_batch_bundles_are_current(self):
        spec = importlib.util.spec_from_file_location('setup_builder', REPO / 'setup/build_installers.py')
        builder = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(builder)
        for name, content in builder.rendered_installers().items():
            self.assertEqual((REPO / name).read_text(encoding='utf-8'), content, name)

    def test_bootstrap_preserves_clean_checkout_and_repairs_batch_line_endings(self):
        import base64
        import zlib
        from dodo.updates import UpdateManager
        checkout = self.root / 'clean-checkout'
        checkout.mkdir()
        copy_workspace(REPO, checkout, activate=False)
        subprocess.run(['git', 'init', '-q', str(checkout)], check=True)
        for key, value in (('gc.auto', '0'), ('gc.autoDetach', 'false'), ('core.autocrlf', 'false')):
            subprocess.run(['git', 'config', key, value], cwd=checkout, check=True)
        subprocess.run(['git', 'add', '.'], cwd=checkout, check=True)
        subprocess.run(['git', '-c', 'user.name=Setup fixture', '-c', 'user.email=setup@example.com',
                        '-c', 'commit.gpgsign=false', 'commit', '-qm', 'clean source'], cwd=checkout, check=True)
        spec = importlib.util.spec_from_file_location('setup_builder', REPO / 'setup/build_installers.py')
        builder = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(builder)
        namespace = {'__name__': 'fixture_bootstrap'}
        exec(compile(builder.bootstrap_source(), '<trusted setup bootstrap>', 'exec'), namespace)
        bundle = json.loads(zlib.decompress(base64.b64decode(namespace['BUNDLE'])))
        for name in builder.FILES:
            self.assertEqual(bundle['files'][name]['content'].encode('utf-8'), (REPO / name).read_bytes(), name)
        for attempt in ('fresh', 'repeat', 'repair previous installer'):
            if attempt == 'repair previous installer':
                for name in ('start.bat', 'setup/new_start_code.bat'):
                    path = checkout / name
                    self.assertIn(b'\r\n', path.read_bytes())
                    path.write_bytes(path.read_bytes().replace(b'\r\n', b'\n'))
                self.assertTrue(UpdateManager(checkout).local_version()[1])
            with self.subTest(attempt=attempt):
                namespace['install'](checkout, bundle)
                status = subprocess.check_output(['git', 'status', '--porcelain', '--untracked-files=normal'],
                                                 cwd=checkout, text=True)
                self.assertEqual(status, '')
                updater = UpdateManager(checkout)
                self.assertFalse(updater.local_version()[1])
                self.assertEqual(updater.snapshot()['blocked'], '')
        # Real local edits must remain protected even after the installer repair.
        customized = checkout / 'start.bat'
        customized.write_bytes(customized.read_bytes() + b'REM local customization\r\n')
        with self.assertRaisesRegex(ValueError, 'will not overwrite local changes'):
            namespace['install'](checkout, bundle)
        self.assertIn(b'REM local customization', customized.read_bytes())

    def test_batch_payload_is_self_contained_and_preserves_interactive_input(self):
        source = (REPO / 'setup/setup.bat').read_text(encoding='utf-8').split('# DODO_PYTHON_PAYLOAD\n', 1)[1]
        namespace = {'__name__': 'fixture_windows_setup'}
        exec(compile(source, '<trusted batch payload>', 'exec'), namespace)
        with patch('builtins.input', side_effect=['maybe', 'no']), patch('subprocess.run') as run:
            self.assertEqual(namespace['windows_main'](), 0)
        run.assert_not_called()
        destination = self.root / 'Windows installation with spaces'
        with patch('builtins.input', side_effect=['yes', str(self.root / 'rejected directory'), 'no', str(destination), 'yes']), \
                patch('subprocess.run') as run, patch('subprocess.call', return_value=0) as call, \
                patch('shutil.which', return_value='git'):
            installer = Mock()
            namespace['install'] = installer
            self.assertEqual(namespace['windows_main'](), 0)
        installer.assert_called_once()
        self.assertEqual(installer.call_args.args[0], destination)
        self.assertEqual(run.call_args.args[0][-1], str(destination))
        call.assert_called_once_with([sys.executable, 'setup/configure.py'], cwd=destination)

    def test_bootstrap_refuses_to_overwrite_local_helper_changes(self):
        spec = importlib.util.spec_from_file_location('setup_bootstrap', REPO / 'setup/bootstrap.py')
        bootstrap = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(bootstrap)
        helper = self.root / 'setup/configure.py'
        helper.parent.mkdir()
        helper.write_text('local customization')
        bundle = {'files': {'setup/configure.py': {'content': 'bundled', 'previous_sha256': hashlib.sha256(b'').hexdigest()}},
                  'start_code_patch': ''}
        with self.assertRaisesRegex(ValueError, 'local changes'):
            bootstrap.install(self.root, bundle)
        self.assertEqual(helper.read_text(), 'local customization')

    def test_bootstrap_upgrades_clean_tracked_helpers_and_previous_wizard(self):
        import base64
        import zlib
        checkout = self.root / 'previous-checkout'
        checkout.mkdir()
        copy_workspace(REPO, checkout, activate=False)
        subprocess.run(['git', 'init', '-q', str(checkout)], check=True)
        # A full-source commit can otherwise leave background GC writing .git
        # while TemporaryDirectory removes the fixture.
        subprocess.run(['git', 'config', 'gc.auto', '0'], cwd=checkout, check=True)
        subprocess.run(['git', 'apply', '--reverse'], cwd=checkout,
                       input=(REPO / 'setup/wizard_account.patch').read_bytes(), check=True)
        subprocess.run(['git', 'apply', '--reverse'], cwd=checkout,
                       input=(REPO / 'setup/certificate_renewal.patch').read_bytes(), check=True)
        (checkout / 'dodo/certificates.py').unlink()
        (checkout / 'setup/configure.py').write_text('# Previous published setup helper\n')
        subprocess.run(['git', 'add', '.'], cwd=checkout, check=True)
        subprocess.run(['git', '-c', 'user.name=Setup fixture', '-c', 'user.email=setup@example.com',
                        '-c', 'commit.gpgsign=false', 'commit', '-qm', 'previous wizard'], cwd=checkout, check=True)
        spec = importlib.util.spec_from_file_location('setup_builder', REPO / 'setup/build_installers.py')
        builder = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(builder)
        namespace = {'__name__': 'fixture_bootstrap'}
        exec(compile(builder.bootstrap_source(), '<trusted setup bootstrap>', 'exec'), namespace)
        bundle = json.loads(zlib.decompress(base64.b64decode(namespace['BUNDLE'])))
        namespace['install'](checkout, bundle)
        namespace['install'](checkout, bundle)
        self.assertEqual((checkout / 'dodo/auth.py').read_bytes(), (REPO / 'dodo/auth.py').read_bytes())
        self.assertEqual((checkout / 'setup/configure.py').read_bytes(), (REPO / 'setup/configure.py').read_bytes())
        self.assertEqual((checkout / 'server.py').read_bytes(), (REPO / 'server.py').read_bytes())
        self.assertEqual((checkout / 'dodo/certificates.py').read_bytes(), (REPO / 'dodo/certificates.py').read_bytes())

    def test_old_bootstrap_bundle_preserves_newer_clean_tracked_helper(self):
        spec = importlib.util.spec_from_file_location('setup_bootstrap', REPO / 'setup/bootstrap.py')
        bootstrap = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(bootstrap)
        checkout = self.root / 'newer-checkout'
        checkout.mkdir()
        subprocess.run(['git', 'init', '-q', str(checkout)], check=True)
        subprocess.run(['git', 'config', 'gc.auto', '0'], cwd=checkout, check=True)
        helper = checkout / 'setup/configure.py'
        helper.parent.mkdir()
        for content in ('# older bundled helper\n', '# newer tracked helper\n'):
            helper.write_text(content)
            subprocess.run(['git', 'add', '.'], cwd=checkout, check=True)
            subprocess.run(['git', '-c', 'user.name=Setup fixture', '-c', 'user.email=setup@example.com',
                            '-c', 'commit.gpgsign=false', 'commit', '-qm', 'helper revision'], cwd=checkout, check=True)
        bundle = {'files': {'setup/configure.py': {'content': '# older bundled helper\n',
                   'previous_sha256': hashlib.sha256(b'').hexdigest()}},
                  'start_code_patch': subprocess.check_output(['git', 'diff', 'HEAD^', 'HEAD'], cwd=checkout).decode()}
        for _ in range(2):
            bootstrap.install(checkout, bundle)
            self.assertEqual(helper.read_text(), '# newer tracked helper\n')
            self.assertEqual(subprocess.check_output(['git', 'status', '--porcelain'], cwd=checkout), b'')
        helper.write_text('# local customization\n')
        with self.assertRaisesRegex(ValueError, 'local changes'):
            bootstrap.install(checkout, bundle)
        self.assertEqual(helper.read_text(), '# local customization\n')


if __name__ == '__main__':
    unittest.main()
