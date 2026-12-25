"""Shared interactive installer for the standalone POSIX/Windows batch launchers."""
from __future__ import annotations

import argparse
import getpass
import hashlib
import io
from ipaddress import IPv4Address
import json
import os
from pathlib import Path
import platform
import re
import socket
import stat
import subprocess
import sys
import tarfile
import tempfile
from urllib.request import urlopen
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
LEGO_VERSION = '4.26.0'


def yes(prompt, default=False):
    while True:
        value = input(prompt + (' [Yes/no] ' if default else ' [yes/No] ')).strip().lower()
        if not value:
            return default
        if value in {'y', 'yes'}:
            return True
        if value in {'n', 'no'}:
            return False
        print('Please answer yes or no.')


def number(prompt, default, minimum, maximum):
    while True:
        value = input(f'{prompt} [{default}]: ').strip() or str(default)
        if value.isascii() and value.isdigit() and minimum <= int(value) <= maximum:
            return int(value)
        print(f'Enter a whole number between {minimum} and {maximum}.')


def check_port(host, port):
    # Do not use SO_REUSEADDR: Windows could otherwise admit an occupied port.
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        if hasattr(socket, 'SO_EXCLUSIVEADDRUSE'):
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        listener.bind((host, port))


def choose_port(host):
    while True:
        port = number('Server port', 8000, 1, 65535)
        try:
            check_port(host, port)
            return port
        except OSError:
            print('That port is occupied or permission was denied. Choose another port.')


def domain_name(value):
    domain = value.strip().rstrip('.').encode('idna').decode('ascii').lower()
    if (len(domain) > 253 or '.' not in domain or domain.endswith('.localhost')
            or not re.fullmatch(r'[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?', domain)
            or all(part.isdigit() for part in domain.split('.'))
            or any(not part or len(part) > 63 or part.startswith('-') or part.endswith('-')
                   for part in domain.split('.'))):
        raise ValueError('Enter a domain only, e.g. dodo.example.com (without a scheme, port or path).')
    return domain


def run(*arguments, env=None):
    subprocess.run([str(arg) for arg in arguments], cwd=ROOT, check=True, env=env)


def private_write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if path.is_symlink():
        raise ValueError(f'Refusing to write through a symbolic link: {path}')
    descriptor, temporary = tempfile.mkstemp(prefix='.env.setup-', dir=path.parent)
    try:
        with os.fdopen(descriptor, 'w', encoding='utf-8', newline='\n') as output:
            output.write(text)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def update_dotenv(text, values):
    # dotenv accepts both bare and exported assignments. Remove old assignments
    # before appending, so a duplicate cannot override the setup's value.
    from dodo.environment import parse_environment
    parsed = parse_environment(text)
    parsed.update(values)
    return ''.join(f"{name}='{str(value or '').replace(chr(92), chr(92)*2).replace(chr(39), chr(92)+chr(39))}'\n"
                   for name, value in parsed.items())


def download(url, limit):
    with urlopen(url, timeout=60) as response:
        data = response.read(limit + 1)
    if len(data) > limit:
        raise ValueError('The download exceeds its size limit.')
    return data


def lego_binary():
    """Install a fixed release locally; verify its published SHA-256 checksum."""
    system = {'Linux': 'linux', 'Darwin': 'darwin', 'Windows': 'windows'}.get(platform.system())
    machine = platform.machine().lower()
    arch = {'x86_64': 'amd64', 'amd64': 'amd64', 'aarch64': 'arm64', 'arm64': 'arm64'}.get(machine)
    if not system or not arch:
        raise ValueError('Automatic lego installation supports Linux/macOS/Windows on x64 and ARM64.')
    name = 'lego.exe' if system == 'windows' else 'lego'
    directory = ROOT / '.setup-tools' / ('lego-' + LEGO_VERSION)
    binary = directory / name
    # Verify a fresh download each time; never reuse an unchecked partial file.
    extension = 'zip' if system == 'windows' else 'tar.gz'
    archive_name = f'lego_v{LEGO_VERSION}_{system}_{arch}.{extension}'
    base = f'https://github.com/go-acme/lego/releases/download/v{LEGO_VERSION}/'
    checksums = download(base + f'lego_{LEGO_VERSION}_checksums.txt', 1024 * 1024).decode('ascii')
    expected = next((line.split()[0] for line in checksums.splitlines()
                     if len(line.split()) == 2 and line.split()[1].lstrip('*') == archive_name), None)
    archive = download(base + archive_name, 128 * 1024 * 1024)
    if expected is None or hashlib.sha256(archive).hexdigest() != expected:
        raise ValueError('The downloaded lego archive does not match its published checksum.')
    if extension == 'zip':
        with zipfile.ZipFile(io.BytesIO(archive)) as source:
            member = source.getinfo(name)
            if member.file_size > 256 * 1024 * 1024:
                raise ValueError('The lego binary exceeds its size limit.')
            payload = source.read(member)
    else:
        with tarfile.open(fileobj=io.BytesIO(archive), mode='r:gz') as source:
            member = source.getmember(name)
            if not member.isfile() or member.size > 256 * 1024 * 1024:
                raise ValueError('Invalid lego binary.')
            with source.extractfile(member) as stream:
                payload = stream.read()
    directory.mkdir(parents=True, exist_ok=True)
    if binary.is_symlink():
        raise ValueError('The lego destination must not be a symbolic link.')
    binary.write_bytes(payload)
    binary.chmod(0o700)
    return binary


def certificate_challenge():
    print('Certificate validation is separate from the DodoStack server port.\n'
          '1. DNS TXT record: works with only your chosen server port open, such as 8000.\n'
          '2. HTTP: requires public port 80 during certificate issuance and renewal.\n'
          '3. DuckDNS: automatically updates DNS TXT records using your DuckDNS token.')
    method = number('Validation method', 1, 1, 3)
    if method == 1:
        print('Lego will show the DNS TXT record to add at your DNS provider, then wait for Enter.\n'
              'No inbound port 80 or 443 and no port forwarding are needed for DNS validation.')
        return ['--dns', 'manual']
    if method == 3:
        return ['--dns', 'duckdns']
    port = number('Local HTTP validation port (public port 80 must reach it)', 80, 1, 65535)
    check_port('0.0.0.0', port)
    return ['--http', '--http.port', f':{port}']


class HTTPSDeclined(Exception):
    """Return to HTTPS choices without saving configuration."""


def run_lego(arguments, *command, runner=None):
    runner = run if runner is None else runner
    if '--dns' in arguments and arguments[arguments.index('--dns') + 1] == 'duckdns':
        token_file = ROOT / 'instance/setup-duckdns-token'
        try:
            info = token_file.lstat()
        except FileNotFoundError:
            raise ValueError('DuckDNS token is missing. Run setup/configure.py --configure-https to save it again.') from None
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                or getattr(info, 'st_file_attributes', 0) & getattr(stat, 'FILE_ATTRIBUTE_REPARSE_POINT', 0)):
            raise ValueError('The DuckDNS token must be a regular, single-link file.')
        environment = os.environ.copy()
        environment.pop('DUCKDNS_TOKEN', None)
        environment['DUCKDNS_TOKEN_FILE'] = str(token_file.resolve())
        runner(lego_binary(), *arguments, *command, env=environment)
    else:
        runner(lego_binary(), *arguments, *command)


def https_certificate(domain):
    challenge = certificate_challenge()
    domains = ['--domains', domain]
    if '--dns' in challenge and yes(f'Also cover service subdomains (*.{domain})?', default=True):
        domains += ['--domains', '*.' + domain]
    while True:
        email = input("Let's Encrypt contact email: ").strip()
        if re.fullmatch(r'[^\s@]+@[^\s@]+\.[^\s@]+', email):
            break
        print('Enter a valid email address.')
    if not yes("Do you accept the Let's Encrypt terms (https://letsencrypt.org/repository/)?"):
        raise HTTPSDeclined('Certificate terms declined. Choose the HTTPS settings again.')
    if challenge == ['--dns', 'duckdns']:
        print('Your DuckDNS token will be saved locally for issuance and renewal in instance/setup-duckdns-token.')
        while True:
            token = getpass.getpass('DuckDNS token (hidden): ').strip()
            if token and not any(character.isspace() for character in token):
                break
            print('Enter a nonempty DuckDNS token without whitespace.')
        private_write(ROOT / 'instance/setup-duckdns-token', token)
    arguments = ['--path', 'instance/lego', '--email', email, *domains,
                 *challenge, '--accept-tos']
    run_lego(arguments, 'run')
    certificate = f'instance/lego/certificates/{domain}.crt'
    key = f'instance/lego/certificates/{domain}.key'
    import ssl
    ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER).load_cert_chain(ROOT / certificate, ROOT / key)
    (ROOT / key).chmod(0o600)
    private_write(ROOT / 'instance/setup-https.json', json.dumps(arguments))
    if challenge == ['--dns', 'duckdns']:
        print('DodoStack will automatically renew this DuckDNS certificate while running,\n'
              'then briefly restart to load it. Keep the saved token file private.')
    print('To renew manually: run setup/configure.py --renew-https with the .venv Python, then restart DodoStack.\n'
          'Manual DNS validation may ask for a new TXT record; DuckDNS reuses your saved token.\n'
          'HTTP validation needs public port 80.\n'
          'Service subdomains also need DNS records pointing to this server.')
    return certificate, key


def fresh_configuration():
    if (ROOT / '.env').exists() or (ROOT / 'instance/accounts.sqlite3').exists():
        raise ValueError('Setup will not overwrite an existing configuration. Edit .env or run server.py with the .venv Python.')
    network = yes('Allow connections from other devices (all network interfaces, 0.0.0.0)?')
    host = '0.0.0.0' if network else '127.0.0.1'
    port = choose_port(host)
    domain = ''
    browser_host = 'localhost'
    workspace_hosts = ''
    certificate = key = ''
    secure = False
    if network and yes('Do you already have a domain?'):
        while True:
            try:
                domain = domain_name(input('Domain name: '))
                browser_host = workspace_hosts = domain
                break
            except (ValueError, UnicodeError) as error:
                print(error)
    elif network:
        default = re.sub(r'[^a-z0-9-]', '-', socket.gethostname().lower().split('.')[0]).strip('-') or 'dodostack'
        while True:
            address = input(f'Server IPv4 address or hostname used by other devices [{default}]: ').strip().lower() or default
            if (address in {'localhost', '127.0.0.1', '0.0.0.0'} or address.endswith('.localhost')
                    or len(address) > 253 or any(not re.fullmatch(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?', part)
                                               for part in address.split('.'))):
                print('Enter an IPv4 address or hostname, without a scheme, port or path.')
                continue
            if address.split('.')[-1].isdigit():
                try:
                    IPv4Address(address)
                except ValueError:
                    print('Enter a valid IPv4 address.')
                    continue
                workspace_hosts = address + '=dodostack.home.arpa'
                print('Service links use *.dodostack.home.arpa; configure local DNS for those service names.')
            else:
                workspace_hosts = address
            browser_host = address
            break
    while True:
        secure = yes('Enable HTTPS? (This does not change the server port.)')
        if secure:
            if not domain:
                print('A publicly trusted certificate needs a domain you control; localhost is not eligible.')
                while True:
                    try:
                        domain = domain_name(input('Domain for the HTTPS certificate: '))
                        browser_host = workspace_hosts = domain
                        break
                    except (ValueError, UnicodeError) as error:
                        print(error)
            try:
                certificate, key = https_certificate(domain)
            except HTTPSDeclined as error:
                print(error)
                continue
        break
    minimum = number('Minimum password length', 8, 1, 255)
    values = {
        'DODO_HOST': host, 'DODO_PORT': str(port), 'DODO_LOCALHOST_ENABLED': 'true',
        'DODO_HTTPS': str(secure).lower(), 'DODO_TLS_CERT_FILE': certificate,
        'DODO_TLS_KEY_FILE': key, 'DODO_MIN_PASSWORD_LENGTH': str(minimum),
    }
    if workspace_hosts:
        values['DODO_WORKSPACE_HOSTS'] = workspace_hosts
    template = (ROOT / '.env.example').read_text(encoding='utf-8')
    for name, value in values.items():
        pattern = rf'(?m)^{name}=.*$'
        if re.search(pattern, template):
            template = re.sub(pattern, lambda _: f'{name}={value}', template)
        else:
            template = template.rstrip() + f'\n{name}={value}\n'
    private_write(ROOT / '.env', template.rstrip() + '\n')
    return f'{"https" if secure else "http"}://{browser_host}:{port}'


def restore(backup):
    """Prepare known service source, then reuse the existing transactional restore."""
    from dodo.data_backup import INDEX, FORMAT, specifications, resolved_paths
    from dodo.data_restore import restore_backup, validate_archive
    from dodo.services import discover_services
    from dotenv import dotenv_values
    with zipfile.ZipFile(backup) as archive:
        entry = archive.getinfo(INDEX)
        if entry.file_size > 1024 * 1024:
            raise ValueError('The backup index exceeds its size limit.')
        metadata = json.loads(archive.read(entry))
        if metadata.get('format') != FORMAT or metadata.get('version') != 2:
            raise ValueError('Setup supports v2 DodoStack backups; use data.py restore_backup for older backups.')
        service_ids = metadata.get('services')
        if not isinstance(service_ids, dict):
            raise ValueError('Invalid backup service list.')
        builtins = {}
        for manifest in (ROOT / 'builtin').glob('*/service.json'):
            builtins[json.loads(manifest.read_text(encoding='utf-8'))['id']] = manifest.parent
        installed = discover_services(ROOT / 'services')
        for service in service_ids:
            if service not in installed and service in builtins:
                run(sys.executable, 'data.py', 'services', 'install', service)
        specs = specifications(ROOT)
        grouped, _ = validate_archive(archive, specs, installed_services=discover_services(ROOT / 'services'))
        # Only restore to this new installation. Never trust archived absolute paths.
        config = {}
        if '.env' in grouped:
            env = archive.getinfo('.env')
            if env.file_size > 1024 * 1024:
                raise ValueError('The backup .env file exceeds its size limit.')
            config.update(dotenv_values(stream=io.StringIO(archive.read(env).decode('utf-8')), interpolate=False))
        for service in service_ids:
            env_name = f'services/{service}/.env'
            if env_name in grouped:
                env = archive.getinfo(env_name)
                if env.file_size > 1024 * 1024:
                    raise ValueError('A backup service .env file exceeds its size limit.')
                for name, value in dotenv_values(stream=io.StringIO(archive.read(env).decode('utf-8')), interpolate=False).items():
                    config.setdefault(name, value)
        relocated = {}
        # A backup can originate on another machine/OS. Restore configured data
        # to manifest defaults here, never to an arbitrary archived absolute path.
        for name, spec in specs.items():
            variable = spec.get('env')
            if not variable:
                continue
            if name.startswith('__tls__/'):
                if name in grouped:
                    relocated[variable] = '.setup-tls/' + name.split('/')[-1]
                elif config.get(variable):
                    original = config[variable].replace('\\', '/')
                    # TLS already contained in a directory backup is not copied twice.
                    candidates = [member for member in archive.namelist()
                                  if not member.endswith('/') and (original == member or original.endswith('/' + member))
                                  and any(member == root or member.startswith(root + '/') for root in grouped)]
                    if len(candidates) != 1:
                        raise ValueError('Cannot locate a backed-up TLS file.')
                    relocated[variable] = candidates[0]
            elif name in grouped:
                target = Path(spec.get('target_path', name))
                relocated[variable] = ('sqlite:///' + target.name if spec['kind'] == 'sqlite' else target.as_posix())
        config.update({variable: value if value.startswith('sqlite:') else str(ROOT / value)
                       for variable, value in relocated.items()})
        for name, path in resolved_paths(ROOT, specs, config).items():
            if name in grouped and path is not None and not path.is_relative_to(ROOT):
                raise ValueError('Restore destinations must stay inside the new installation.')
    restore_backup(ROOT, backup, config=config)
    if relocated:
        env = ROOT / '.env'
        private_write(env, update_dotenv(env.read_text(encoding='utf-8') if env.exists() else '', relocated))
        print('Backup data paths were adjusted to this installation directory.')
    print('Backup restored. Using the restored configuration.')


def launch():
    from dodo.auth import AccountStore
    store = AccountStore(ROOT / 'instance/accounts.sqlite3', 'local-setup-command')
    if store.needs_start_code():
        run(sys.executable, '-m', 'dodo.start_code')
    print('Starting DodoStack. Press Ctrl+C to stop.', flush=True)
    run(sys.executable, 'server.py')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--renew-https', action='store_true', help='Renew the setup-managed certificate; stop server first.')
    parser.add_argument('--configure-https', action='store_true', help='Add HTTPS to an existing installation; stop server first. Keeps the server port.')
    args = parser.parse_args(argv)
    os.chdir(ROOT)
    if sys.version_info < (3, 11):
        raise ValueError('Python 3.11 or newer is required.')
    if args.configure_https:
        from dodo.environment import parse_environment
        env = ROOT / '.env'
        if env.is_symlink():
            raise ValueError('The configuration must not be a symbolic link.')
        original = env.read_text(encoding='utf-8')
        values = parse_environment(original)
        print('Stop DodoStack before continuing. This changes HTTPS settings and preserves the server port.')
        while not yes('Is DodoStack stopped?'):
            print('Stop DodoStack before continuing. Press Ctrl+C to leave setup.')
        while True:
            try:
                domain = domain_name(input('Domain for the HTTPS certificate: '))
                certificate, key = https_certificate(domain)
                break
            except (HTTPSDeclined, ValueError, UnicodeError) as error:
                print(error)
        hosts = values.get('DODO_WORKSPACE_HOSTS', '')
        if domain not in {entry.removeprefix('https://').split(':')[0].split('=')[-1] for entry in hosts.split(',')}:
            hosts = ','.join(filter(None, (hosts, domain)))
        private_write(env, update_dotenv(original, dict(DODO_HTTPS='true', DODO_TLS_CERT_FILE=certificate,
                      DODO_TLS_KEY_FILE=key, DODO_WORKSPACE_HOSTS=hosts)))
        print('HTTPS configured. Start DodoStack again on its existing port.')
        return 0
    if args.renew_https:
        arguments = json.loads((ROOT / 'instance/setup-https.json').read_text(encoding='utf-8'))
        if '--http' in arguments:
            port = int(arguments[arguments.index('--http.port') + 1].lstrip(':')) if '--http.port' in arguments else 80
            check_port('0.0.0.0', port)
        run_lego(arguments, 'renew', '--days', '30')
        print('Certificate checked/renewed. Restart DodoStack to load it.')
        return 0
    venv = ROOT / '.venv'
    python = venv / ('Scripts/python.exe' if os.name == 'nt' else 'bin/python')
    if Path(sys.prefix).resolve() != venv.resolve():
        if not python.exists():
            from setup.python_runtime import choose
            run(choose(ROOT), '-m', 'venv', venv)
        return subprocess.call([str(python), str(Path(__file__).resolve())], cwd=ROOT)
    run(sys.executable, '-m', 'pip', 'install', '--upgrade', 'pip')
    run(sys.executable, '-m', 'pip', 'install', '-r', 'requirements.txt')
    if yes('Restore a previous DodoStack .bak backup?'):
        while True:
            backup = Path(input('Full path to a trusted .bak file: ').strip()).expanduser().resolve()
            if backup.suffix.lower() == '.bak' and backup.is_file():
                break
            print('Enter the path to an existing .bak file.')
        if (ROOT / '.env').exists() or (ROOT / 'instance/accounts.sqlite3').exists():
            raise ValueError('Setup only restores into a fresh installation. To restore an existing installation, stop the server and use data.py restore_backup.')
        restore(backup)
    else:
        address = fresh_configuration()
        print(f'\nOpen {address}/signup to create the first account.', flush=True)
    launch()
    return 0


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except (KeyboardInterrupt, EOFError):
        print('\nSetup/server interrupted.', file=sys.stderr)
        raise SystemExit(130)
    except (OSError, ValueError, subprocess.CalledProcessError, zipfile.BadZipFile, KeyError) as error:
        print(f'Setup failed: {error}', file=sys.stderr)
        raise SystemExit(1)
