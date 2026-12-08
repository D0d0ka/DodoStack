"""Owner-initiated service installation; applications are imported only on restart."""
import json
import logging
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from threading import Lock, Thread
from urllib.parse import urlsplit

from .services import discover_services, disabled_services, ServiceConfigError
from .updates import source_url, UpdateError

log = logging.getLogger("dodo.servicestore")


class StoreError(Exception):
    """A public-safe installation error."""


class UntrustedService(StoreError):
    """An owner must acknowledge the warning for this exact repository."""


def repository_url(value):
    try:
        if not isinstance(value, str) or len(value) > 2048:
            raise UpdateError('Invalid URL')
        return source_url(value)
    except UpdateError:
        raise StoreError("Enter an HTTPS Git repository URL without credentials, query parameters or fragments.") from None


def github_repository(value):
    parts = urlsplit(value)
    path = parts.path.strip('/').split('/')
    if (parts.hostname != 'github.com' or parts.port not in {None, 443} or len(path) != 2
            or not re.fullmatch(r'[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?', path[0])
            or not re.fullmatch(r'[A-Za-z0-9_.-]+', path[1]) or path[1] in {'.', '..', '.git'}):
        return None
    return path[0], path[1].removesuffix('.git')


def copy_builtin(service, destination):
    """Copy source, never the template's local configuration or personal data."""
    if service.directory.is_symlink():
        raise StoreError("Service source contains a symbolic link or special file.")
    excluded = {".git", ".venv", "venv", "__pycache__", ".DS_Store", ".env",
                "instance", "uploads", "usericons", "chaticons", "postpictures", "apis.txt", "settings.json"}
    data_paths = {item['path'].lstrip('/') for item in (service.backup or {}).get('paths', [])}
    def include(source):
        relative = source.relative_to(service.directory)
        return not (source.name in excluded or source.name.startswith('.env.') and source.name != '.env.example'
                    or relative.as_posix() in data_paths
                    or source.suffix.lower() in {'.db', '.sqlite', '.sqlite3', '.pyc', '.key', '.pem'})
    def walk_error(error):
        raise StoreError("The built-in service source could not be read.")
    for folder, directories, files in os.walk(service.directory, onerror=walk_error):
        directories[:] = [name for name in directories if include(Path(folder) / name)]
        for name in directories + files:
            source = Path(folder) / name
            if not include(source):
                continue
            mode = source.lstat().st_mode
            if stat.S_ISLNK(mode) or not (stat.S_ISDIR(mode) or stat.S_ISREG(mode)):
                raise StoreError("Service source contains a symbolic link or special file.")
            target = destination / source.relative_to(service.directory)
            if stat.S_ISDIR(mode):
                target.mkdir(parents=True, exist_ok=True)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, target)


class ServiceStore:
    def __init__(self, root, updates):
        self.root = Path(root).resolve()
        self.updates = updates
        self.lock = Lock()
        self.state = dict(busy=False, message="Choose a built-in service or an HTTPS Git repository.")
        self.status_file = self.root / 'instance' / 'servicestore.json'
        try:
            saved = json.loads(self.status_file.read_text())
            if isinstance(saved.get('message'), str):
                self.state['message'] = saved['message']
        except (OSError, ValueError, AttributeError):
            pass

    def set_state(self, **values):
        with self.lock:
            self.state.update(values)

    def snapshot(self):
        with self.lock:
            return {**self.state, 'can_install': bool(self.updates.restart)}

    def catalog(self):
        installed = discover_services(self.root / 'services')
        builtins = discover_services(self.root / 'builtin')
        return installed, builtins

    def repository_catalog(self):
        path = self.root / 'builtin' / 'servicestore.json'
        try:
            data = json.loads(path.read_text(encoding='utf-8'))
        except FileNotFoundError:
            return {'repositories': [], 'trusted_github_accounts': []}
        except (OSError, ValueError):
            raise StoreError('Could not read builtin/servicestore.json.') from None
        if (not isinstance(data, dict) or set(data) != {'repositories', 'trusted_github_accounts'}
                or not isinstance(data['repositories'], list) or not isinstance(data['trusted_github_accounts'], list)
                or any(not isinstance(account, str) or not re.fullmatch(
                    r'[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?', account)
                       for account in data['trusted_github_accounts'])):
            raise StoreError('Invalid Service Store catalog format.')
        return {'repositories': list(dict.fromkeys(repository_url(url) for url in data['repositories'])),
                'trusted_github_accounts': list(dict.fromkeys(account.lower() for account in data['trusted_github_accounts']))}

    def trusted_repository(self, value):
        repository = github_repository(repository_url(value))
        return bool(repository and repository[0].lower() in self.repository_catalog()['trusted_github_accounts'])

    def disabled(self):
        return disabled_services(self.root)

    def start_install(self, kind, value, *, confirmed=False):
        if not self.updates.restart:
            raise StoreError("Start DodoStack with .venv/bin/python server.py to enable installation and restart.")
        if kind == 'builtin':
            try:
                installed, builtins = self.catalog()
            except ServiceConfigError:
                raise StoreError("The service catalog contains an invalid manifest.") from None
            if value not in builtins:
                raise StoreError("Choose a service from the built-in catalog.")
            if value in installed:
                raise StoreError("This service is already installed.")
        elif kind == 'git':
            value = repository_url(value)
            if not self.trusted_repository(value) and not confirmed:
                raise UntrustedService('This publisher is not on your trusted GitHub accounts list.')
            repository = github_repository(value)
            if repository:
                value = f'https://github.com/{repository[0]}/{repository[1]}.git'
        else:
            raise StoreError("Choose a built-in service or a Git repository.")
        if not self.updates.operation.acquire(blocking=False):
            raise StoreError("An update or service installation is already in progress. Try again shortly.")
        self.set_state(busy=True, message="Preparing service installation…")
        with self.updates.requests:
            self.updates.maintenance = True
        try:
            Thread(target=self.install, args=(kind, value), daemon=True, name='dodo-service-install').start()
        except RuntimeError:
            self.set_state(busy=False)
            with self.updates.requests:
                self.updates.maintenance = False
            self.updates.operation.release()
            raise StoreError("The installer could not start. Try again shortly.") from None

    def start_activation(self, service_id, enabled):
        if not self.updates.restart:
            raise StoreError('Start DodoStack with .venv/bin/python server.py to change active services.')
        installed, _ = self.catalog()
        if service_id not in installed:
            raise StoreError('Choose an installed service.')
        if not self.updates.operation.acquire(blocking=False):
            raise StoreError('An update or service installation is already in progress. Try again shortly.')
        self.set_state(busy=True, message='Changing active services…')
        with self.updates.requests:
            self.updates.maintenance = True
        try:
            Thread(target=self.activate, args=(service_id, enabled), daemon=True, name='dodo-service-activation').start()
        except RuntimeError:
            self.set_state(busy=False)
            with self.updates.requests:
                self.updates.maintenance = False
            self.updates.operation.release()
            raise StoreError('The service change could not start. Try again shortly.') from None

    def activate(self, service_id, enabled):
        restarting = False
        settings = self.root / 'instance' / 'service-settings.json'
        previous = None
        changed = False
        try:
            previous = settings.read_bytes() if settings.exists() else None
            self.updates.drain()
            disabled = self.disabled()
            disabled.discard(service_id) if enabled else disabled.add(service_id)
            settings.parent.mkdir(exist_ok=True)
            self.write_json(settings, {'disabled': sorted(disabled)})
            changed = True
            self.save_result(f"{'Enabled' if enabled else 'Disabled'} {service_id}. Service files and data are preserved.")
            self.updates.stopped.set()
            self.updates.restart()
            restarting = True
        except Exception as error:
            if changed:
                try:
                    if previous is None:
                        settings.unlink()
                    else:
                        self.write_json(settings, json.loads(previous))
                except OSError:
                    restarting = True
            message = 'Could not change active services. Inspect the installation and try again.'
            self.set_state(message=message)
            log.error('Service activation failed type=%s', type(error).__name__)
        finally:
            if not restarting:
                with self.updates.requests:
                    self.updates.maintenance = False
            self.set_state(busy=False)
            self.updates.operation.release()

    def run(self, args, *, cwd, timeout):
        try:
            # Child output can contain credentials or package-controlled text.
            result = subprocess.run(args, cwd=cwd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                    timeout=timeout, env={**os.environ, 'GIT_TERMINAL_PROMPT': '0',
                                                         'GCM_INTERACTIVE': 'never'})
        except (OSError, subprocess.TimeoutExpired):
            raise StoreError("An installation command could not finish. Check Git, connectivity and the Python environment.") from None
        if result.returncode:
            raise StoreError("Installation failed. Check repository access, requirements and available disk space.")

    def validate(self, stage):
        # Reject links before inspecting manifests or requirements.
        for path in stage.rglob('*'):
            if path.is_symlink() or not (path.is_dir() or path.is_file()):
                raise StoreError("Service source contains a symbolic link or special file.")
            if path.is_file() and path.suffix == '.py':
                try:
                    compile(path.read_bytes(), str(path), 'exec')
                except (SyntaxError, ValueError):
                    raise StoreError("The service contains invalid Python source.") from None
        try:
            found = discover_services(stage)
            if len(found) != 1:
                raise StoreError("The repository must contain one service.json at its root.")
            service = next(iter(found.values()))
            installed = discover_services(self.root / 'services')
        except ServiceConfigError:
            raise StoreError("The service manifest is invalid.") from None
        if service.id in installed:
            raise StoreError("A service with this ID is already installed.")
        commands = {name for item in installed.values() for name in item.commands}
        if commands.intersection(service.commands):
            raise StoreError("A service command conflicts with an installed service.")
        return service

    @staticmethod
    def write_json(path, data):
        temporary = path.with_suffix('.tmp')
        temporary.write_text(json.dumps(data), encoding='utf-8')
        temporary.chmod(0o600)
        os.replace(temporary, path)

    def save_result(self, message):
        self.status_file.parent.mkdir(exist_ok=True)
        self.write_json(self.status_file, {'message': message})

    def install(self, kind, value):
        dependencies_started = False
        published = None
        restarting = False
        try:
            with tempfile.TemporaryDirectory(prefix='.service-install-', dir=self.root) as temporary:
                stage = Path(temporary)
                if kind == 'builtin':
                    service = discover_services(self.root / 'builtin')[value]
                    package = stage / service.directory.name
                    package.mkdir()
                    copy_builtin(service, package)
                else:
                    package = stage / 'download'
                    self.set_state(message="Downloading Git repository…")
                    self.run(['git', '-c', 'core.hooksPath=/dev/null', '-c', 'http.followRedirects=false', '-c', 'protocol.allow=never',
                              '-c', 'protocol.https.allow=always', 'clone', '--depth=1',
                              '--no-recurse-submodules', '--', value, str(package)], cwd=self.root, timeout=180)
                    shutil.rmtree(package / '.git')
                service = self.validate(stage)
                # Built-ins keep their package names; Git IDs are normalized to Python names.
                name = package.name if kind == 'builtin' else service.id.replace('-', '_')
                if not name.isidentifier():
                    name = 'service_' + name
                if package.name != name:
                    package = package.rename(stage / name)
                destination = self.root / 'services' / name
                if destination.parent.is_symlink() or destination.exists() or destination.is_symlink():
                    raise StoreError("The destination directory already exists; no files were replaced.")
                requirements = package / 'requirements.txt'
                self.set_state(message="Waiting for active requests before installing…")
                self.updates.drain()
                if requirements.is_file():
                    self.set_state(message="Installing service requirements…")
                    dependencies_started = True
                    self.run([sys.executable, '-m', 'pip', 'install', '--disable-pip-version-check',
                              '--no-input', '-r', str(requirements)], cwd=package, timeout=900)
                # Validate again after package build steps and before publishing.
                service = self.validate(stage)
                destination.parent.mkdir(exist_ok=True)
                if destination.parent.is_symlink() or destination.exists() or destination.is_symlink():
                    raise StoreError("The destination directory changed; no files were replaced.")
                package.rename(destination)
                published = destination
                message = f"Installed {service.name}. DodoStack restarted to activate the service."
                self.save_result(message)
                self.set_state(message="Restarting DodoStack to activate the service…")
                self.updates.stopped.set()
                self.updates.restart()
                restarting = True
                log.info("Installed service=%s; restarting", service.id)
        except Exception as error:
            if published is not None:
                shutil.rmtree(published)
            message = str(error) if isinstance(error, (StoreError, UpdateError)) else "Service installation failed. Inspect the installation and try again."
            if dependencies_started:
                # pip can partially change the shared environment even on failure.
                restarting = True
                message += " Repair .venv and restart DodoStack; maintenance remains active."
            self.set_state(message=message)
            log.error("Service installation failed type=%s: %s", type(error).__name__, message)
            try:
                self.save_result(message)
            except OSError:
                pass
        finally:
            if not restarting:
                with self.updates.requests:
                    self.updates.maintenance = False
            self.set_state(busy=False)
            self.updates.operation.release()
