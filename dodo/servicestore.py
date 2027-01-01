"""Owner-initiated service installation; applications are imported only on restart."""
from datetime import datetime, timezone
import hashlib
import json
import logging
import os
from pathlib import Path
from pathlib import PurePosixPath
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import zipfile
from threading import Lock, Thread
from urllib.parse import urlsplit

from .services import (discover_services, configured_services, service_access_settings,
                       disabled_services, ServiceConfigError)
from .updates import source_url, UpdateError
from .file_access import remove_tree, is_link, directory

log = logging.getLogger("dodo.servicestore")
MAX_ARCHIVE_BYTES = 64 * 1024 * 1024
MAX_EXPANDED_BYTES = 256 * 1024 * 1024
MAX_ARCHIVE_ENTRIES = 10000


class StoreError(Exception):
    """A public-safe installation error."""


class UntrustedService(StoreError):
    """An owner must acknowledge the warning for this exact repository."""

    def __init__(self, message, *, repository=None, service=None, revision=None):
        super().__init__(message)
        self.repository = repository
        self.service = service
        self.revision = revision


class UntrustedUpdates(StoreError):
    def __init__(self, plan):
        super().__init__('Review the publishers before updating all services.')
        self.plan = plan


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


def source_files(service):
    """Enumerate source without traversing personal data or runtime directories."""
    if is_link(service.directory.lstat()):
        raise StoreError("Service source contains a symbolic link or special file.")
    excluded = {".git", ".venv", "venv", "__pycache__", ".ds_store", ".env",
                "instance", "uploads", "usericons", "chaticons", "postpictures", "apis.txt", "settings.json",
                ".pytest_cache", ".mypy_cache", ".ruff_cache", ".cache", "build", "dist", ".eggs"}
    data_paths = {item['path'].lstrip('/').casefold() for item in (service.backup or {}).get('paths', [])}
    def include(source):
        relative = source.relative_to(service.directory)
        name = source.name.casefold()
        return not (name in excluded or name.startswith('.env.') and name != '.env.example'
                    or name.endswith(('.egg-info', '.dist-info'))
                    or relative.as_posix().casefold() in data_paths
                    or source.suffix.lower() in {'.db', '.sqlite', '.sqlite3', '.pyc', '.key', '.pem'})
    def walk_error(error):
        raise StoreError("The built-in service source could not be read.")
    for folder, directories, files in os.walk(service.directory, onerror=walk_error):
        directories[:] = [name for name in directories if include(Path(folder) / name)]
        for name in directories + files:
            source = Path(folder) / name
            if not include(source):
                continue
            info = source.lstat()
            mode = info.st_mode
            if is_link(info) or not (stat.S_ISDIR(mode) or stat.S_ISREG(mode)):
                raise StoreError("Service source contains a symbolic link or special file.")
            if stat.S_ISREG(mode):
                yield source


def source_revision(service):
    digest = hashlib.sha256()
    for path in sorted(source_files(service)):
        relative = path.relative_to(service.directory).as_posix()
        content = hashlib.sha256()
        with path.open('rb') as stream:
            while chunk := stream.read(1024 * 1024):
                content.update(chunk)
        digest.update(json.dumps([relative, content.hexdigest(), bool(path.stat().st_mode & 0o111)]).encode())
    return digest.hexdigest()


def copy_builtin(service, destination):
    """Copy source, never the template's local configuration or personal data."""
    for source in source_files(service):
        target = destination / source.relative_to(service.directory)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)


def git_command(*args):
    return ['git', '-c', f'core.hooksPath={os.devnull}', '-c', 'http.followRedirects=false',
            '-c', 'protocol.allow=never', '-c', 'protocol.https.allow=always', *args]


class ServiceStore:
    def __init__(self, root, updates):
        self.root = Path(root).resolve()
        self.updates = updates
        self.lock = Lock()
        self.state = dict(busy=False, message="Choose a built-in service, an HTTPS Git repository or a ZIP upload.")
        self.status_file = self.root / 'instance' / 'servicestore.json'
        self.installations_file = self.root / 'instance' / 'service-installations.json'
        self.checks_file = self.root / 'instance' / 'service-updates.json'
        self.interval = max(60, int(os.environ.get('DODO_SERVICE_UPDATE_CHECK_SECONDS', '3600')))
        self.check_thread = None
        self.checks = {}
        self.checked = 'Never'
        self.checking = False
        try:
            saved = json.loads(self.status_file.read_text())
            if isinstance(saved.get('message'), str):
                self.state['message'] = saved['message']
        except (OSError, ValueError, AttributeError):
            pass

        try:
            saved = json.loads(self.checks_file.read_text(encoding='utf-8'))
            if isinstance(saved.get('services'), dict) and isinstance(saved.get('checked'), str):
                self.checks = {key: value for key, value in saved['services'].items()
                               if isinstance(value, dict) and all(isinstance(item, str) for item in value.values())}
                self.checked = saved['checked']
                for check in self.checks.values():
                    check.pop('blocked', None)
        except (OSError, ValueError, AttributeError):
            pass

        # Older updaters saved the installed version but left a stale available
        # check behind. Reconcile it before the first page, even if Git is offline.
        try:
            sources = self.installations()
            changed = False
            for service_id, check in list(self.checks.items()):
                source = sources.get(service_id, {})
                if (check.get('status') == 'available' and source.get('revision')
                        and source['revision'] == check.get('latest')
                        and source.get('kind') == check.get('kind') and source.get('source') == check.get('source')):
                    self.checks[service_id] = self.current_check(source, source.get('fingerprint', check.get('installed_fingerprint', '')))
                    changed = True
            if changed:
                self.write_checks(self.checks, self.checked)
        except (StoreError, OSError):
            pass

    def launch(self, target, args=(), *, name):
        if self.updates.offline:
            target(*args)
        else:
            Thread(target=target, args=args, daemon=True, name=name).start()

    def set_state(self, **values):
        with self.lock:
            self.state.update(values)

    def snapshot(self):
        with self.lock:
            return {**self.state, 'can_install': bool(self.updates.restart), 'checking': self.checking,
                    'checks': {key: dict(value) for key, value in self.checks.items()},
                    'checked': self.checked, 'check_interval': self.interval}

    @staticmethod
    def current_check(source, fingerprint):
        return dict(status='current', kind=source['kind'], source=source['source'], current=source['revision'],
                    latest=source['revision'], message='Up to date.', installed_fingerprint=fingerprint,
                    checked=datetime.now(timezone.utc).isoformat(timespec='seconds'))

    def write_checks(self, results, checked):
        self.checks_file.parent.mkdir(exist_ok=True)
        self.write_json(self.checks_file, dict(checked=checked, services=results))
        with self.lock:
            self.checks = {key: dict(value) for key, value in results.items()}
            self.checked = checked

    def mark_updated(self, service_id, source, fingerprint):
        snapshot = self.snapshot()
        results = snapshot['checks']
        results[service_id] = self.current_check(source, fingerprint)
        self.write_checks(results, results[service_id]['checked'])

    def installations(self):
        try:
            data = json.loads(self.installations_file.read_text(encoding='utf-8'))
        except FileNotFoundError:
            return {}
        except (OSError, ValueError):
            raise StoreError('Could not read service installation sources.') from None
        if (not isinstance(data, dict) or any(not isinstance(item, dict)
                or not {'kind', 'source', 'revision'} <= set(item) or set(item) - {'kind', 'source', 'revision', 'files', 'fingerprint'}
                or not isinstance(item['kind'], str)
                or item['kind'] not in {'builtin', 'git', 'local', 'zip'}
                or not isinstance(item['source'], str) or not isinstance(item['revision'], str)
                or item['revision'] and not re.fullmatch(r'[0-9a-f]{40,64}', item['revision'])
                or 'fingerprint' in item and (not isinstance(item['fingerprint'], str)
                    or not re.fullmatch(r'[0-9a-f]{64}', item['fingerprint']))
                or 'files' in item and (not isinstance(item['files'], list) or any(
                    not isinstance(name, str) or not name or '\\' in name or ':' in name or '\x00' in name
                    or PurePosixPath(name).is_absolute() or any(part in {'', '.', '..'} for part in name.split('/'))
                    for name in item['files']))
                for item in data.values())):
            raise StoreError('Invalid service installation sources.')
        return data

    def record_installation(self, service_id, kind, source, revision, *, files=None, fingerprint=None):
        data = self.installations()
        data[service_id] = dict(kind=kind, source=source, revision=revision)
        if files is not None:
            data[service_id]['files'] = sorted(files)
        if fingerprint is not None:
            data[service_id]['fingerprint'] = fingerprint
        self.installations_file.parent.mkdir(exist_ok=True)
        self.write_json(self.installations_file, data)

    def set_source(self, service_id, kind, value):
        installed, builtins = self.catalog()
        if service_id not in installed:
            raise StoreError('Choose an installed service.')
        if kind == 'builtin' and service_id in builtins:
            value = service_id
        elif kind == 'git':
            value = repository_url(value)
            repository = github_repository(value)
            if repository:
                value = f'https://github.com/{repository[0]}/{repository[1]}.git'
        else:
            raise StoreError('Choose an available built-in source or an HTTPS Git repository.')
        if not self.updates.operation.acquire(blocking=False):
            raise StoreError('An update check or installation is already in progress. Try again shortly.')
        try:
            previous = self.installations().get(service_id, {})
            revision = previous.get('revision', '') if previous.get('kind') == kind and previous.get('source') == value else ''
            same = previous.get('kind') == kind and previous.get('source') == value
            self.record_installation(service_id, kind, value, revision,
                                     files=previous.get('files') if same else None,
                                     fingerprint=previous.get('fingerprint') if same else None)
            with self.lock:
                self.checks.pop(service_id, None)
        finally:
            self.updates.operation.release()
        self.start_check()

    def start(self):
        def watch():
            while not self.updates.stopped.is_set():
                finished = self.check()
                if self.updates.stopped.wait(self.interval if finished else min(5, self.interval)):
                    break
        self.check_thread = Thread(target=watch, daemon=True, name='dodo-service-update-watch')
        self.check_thread.start()

    def check(self):
        if not self.updates.operation.acquire(blocking=False):
            return False
        self.check_locked()
        return True

    def start_check(self):
        if not self.updates.operation.acquire(blocking=False):
            raise StoreError('An update check or installation is already in progress. Try again shortly.')
        with self.lock:
            self.checking = True
        try:
            self.launch(self.check_locked, name='dodo-service-update-check')
        except RuntimeError:
            with self.lock:
                self.checking = False
            self.updates.operation.release()
            raise StoreError('The update check could not start. Try again shortly.') from None

    def check_locked(self):
        with self.lock:
            self.checking = True
        try:
            installed, builtins = self.catalog()
            sources = self.installations()
            checked = datetime.now(timezone.utc).isoformat(timespec='seconds')
            results = {}
            for service in installed.values():
                if self.updates.stopped.is_set():
                    return
                source = sources.get(service.id)
                if not source and service.id in builtins:
                    source = dict(kind='builtin', source=service.id, revision='')
                try:
                    results[service.id] = self.check_service(service, source, builtins)
                    results[service.id]['installed_fingerprint'] = source_revision(service)
                except Exception as error:
                    results[service.id] = dict(status='error', message='Could not check this service. Check its source and repository access.')
                    log.warning('Service update check failed service=%s type=%s', service.id, type(error).__name__)
                results[service.id]['checked'] = checked
            self.write_checks(results, checked)
        except Exception as error:
            self.set_state(message='Service update checks could not finish. Check the service catalog and installation sources.')
            log.warning('Service update checks failed type=%s', type(error).__name__)
        finally:
            with self.lock:
                self.checking = False
            self.updates.operation.release()

    def git_revision(self, directory):
        revision = self.run(git_command('rev-parse', 'HEAD'), cwd=directory, timeout=30, capture=True)
        if not re.fullmatch(r'[0-9a-f]{40,64}', revision):
            raise StoreError('Could not determine the service Git version.')
        return revision

    def check_service(self, service, source, builtins):
        if not source:
            return dict(status='unknown', message='Set the update source to check this service.')
        kind, value, current = source['kind'], source['source'], source['revision']
        if kind == 'zip':
            return dict(status='unknown', kind=kind,
                        message='Installed from ZIP. Upload a new ZIP to update, or set a Git or built-in update source.')
        if kind == 'local':
            return dict(status='unknown', kind=kind,
                        message='Locally reviewed project source. Publish another reviewed project version to update.')
        if kind == 'builtin':
            if value != service.id or value not in builtins:
                return dict(status='unknown', kind=kind, message='This built-in source is no longer available.')
            latest = source_revision(builtins[value])
            original_known = bool(current)
            current = current or source_revision(service)
            message = ('A built-in update is available.' if original_known else
                       'Built-in source differs from installed files; the original version was not recorded.')
        else:
            value = repository_url(value)
            output = self.run(git_command('ls-remote', '--exit-code', '--', value, 'HEAD'),
                              cwd=self.root, timeout=60, capture=True)
            if not re.fullmatch(r'[0-9a-f]{40,64}\s+HEAD', output):
                raise StoreError('Could not determine the latest service Git version.')
            latest = output.split()[0]
            message = 'A Git update is available.'
            if not current:
                # Older installs did not retain Git metadata. Compare source in
                # isolation; never import it or run its dependency/build steps.
                with tempfile.TemporaryDirectory(prefix='.service-install-check-', dir=self.root) as temporary:
                    package = Path(temporary) / 'source'
                    self.run(git_command('clone', '--depth=1', '--no-recurse-submodules', '--', value, str(package)),
                             cwd=self.root, timeout=180)
                    latest = self.git_revision(package)
                    remove_tree(package / '.git')
                    found = discover_services(Path(temporary))
                    if set(found) != {service.id}:
                        raise StoreError('The repository does not contain this service.')
                    current = source_revision(service)
                    if current == source_revision(found[service.id]):
                        current = latest
                        self.record_installation(service.id, kind, value, current,
                            files=[path.relative_to(service.directory).as_posix() for path in source_files(service)],
                            fingerprint=source_revision(service))
                    else:
                        message = 'Repository source differs from installed files; the original commit was not recorded.'
        available = current != latest
        return dict(status='available' if available else 'current', kind=kind, source=value,
                    current=current, latest=latest, message=message if available else 'Up to date.')

    def catalog(self):
        installed = configured_services(self.root, include_subservices=False)
        builtins = discover_services(self.root / 'builtin')
        return installed, builtins

    def readme(self, service_id):
        """Read only a catalog service's top-level, bounded UTF-8 documentation."""
        installed, builtins = self.catalog()
        service = installed.get(service_id) or builtins.get(service_id)
        if service is None:
            raise StoreError('Service not found.')
        body = ''
        message = 'This service does not include a README.md yet.'
        try:
            with directory(service.directory) as folder:
                with os.fdopen(folder.open('README.md', os.O_RDONLY), 'rb') as stream:
                    content = stream.read(256 * 1024 + 1)
            if len(content) > 256 * 1024:
                raise ValueError('README too large')
            body = content.decode('utf-8-sig')
            if body.strip():
                message = ''
        except FileNotFoundError:
            pass
        except (OSError, UnicodeError, ValueError):
            message = 'This README could not be displayed. It must be a regular UTF-8 file under 256 KiB.'
        return service, body, message, service_id in installed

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
            raise StoreError("Start DodoStack with python server.py to enable installation and restart.")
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
            self.launch(self.install, (kind, value), name='dodo-service-install')
        except RuntimeError:
            self.set_state(busy=False)
            with self.updates.requests:
                self.updates.maintenance = False
            self.updates.operation.release()
            raise StoreError("The installer could not start. Try again shortly.") from None

    def start_upload(self, upload, *, confirmed=False, service_id=None):
        if not self.updates.restart:
            raise StoreError('Start DodoStack with python server.py to enable installation and restart.')
        if upload is None or not upload.filename or not upload.filename.lower().endswith('.zip'):
            raise StoreError('Choose a ZIP file containing a DodoStack service.')
        if not confirmed:
            raise StoreError('Confirm that you trust the ZIP source: its code and dependency build steps run with server permissions.')
        if not self.updates.operation.acquire(blocking=False):
            raise StoreError('An update or service installation is already in progress. Try again shortly.')
        archive = None
        try:
            previous = None
            if service_id:
                previous = discover_services(self.root / 'services').get(service_id)
                source = self.installations().get(service_id)
                if previous is None or not source or source['kind'] != 'zip':
                    raise StoreError('Choose an installed ZIP service to update.')
                fingerprint = source_revision(previous)
            with tempfile.NamedTemporaryFile(prefix='.service-install-upload-', suffix='.zip',
                                             dir=self.root, delete=False) as target:
                archive = Path(target.name)
                total = 0
                while chunk := upload.stream.read(1024 * 1024):
                    total += len(chunk)
                    if total > MAX_ARCHIVE_BYTES:
                        raise StoreError('The ZIP file exceeds the 64 MiB upload limit.')
                    target.write(chunk)
            self.set_state(busy=True, message='Preparing ZIP service installation…')
            with self.updates.requests:
                self.updates.maintenance = True
            if previous is None:
                self.launch(self.install, ('zip', archive), name='dodo-service-install')
            else:
                self.set_state(message=f'Preparing {previous.name} ZIP update…')
                source = {**source, '_archive': archive}
                self.launch(self.apply_update, (previous, source, None, fingerprint),
                            name='dodo-service-update-install')
        except Exception as error:
            if archive is not None:
                try:
                    archive.unlink(missing_ok=True)
                except OSError:
                    log.warning('Could not remove temporary service ZIP upload')
            self.set_state(busy=False)
            with self.updates.requests:
                self.updates.maintenance = False
            self.updates.operation.release()
            if isinstance(error, StoreError):
                raise
            raise StoreError('The ZIP installer could not start. Check available disk space and try again.') from None

    def extract_upload(self, archive, stage, *, replacing=None):
        """Expand bounded regular files only, then copy the usual source-only payload."""
        raw = stage / 'archive'
        package = raw / 'source'
        package.mkdir(parents=True)
        try:
            with zipfile.ZipFile(archive) as source:
                entries = source.infolist()
                if len(entries) > MAX_ARCHIVE_ENTRIES:
                    raise StoreError('The ZIP contains too many entries (maximum 10000).')
                total = 0
                names = set()
                files = []
                for entry in entries:
                    name = entry.orig_filename
                    parts = name.rstrip('/').split('/')
                    mode = entry.external_attr >> 16
                    if (not name or '\\' in name or ':' in name or '\x00' in name
                            or any(part in {'', '.', '..'} for part in parts)
                            or stat.S_IFMT(mode) not in {0, stat.S_IFREG, stat.S_IFDIR}
                            or entry.flag_bits & 1):
                        raise StoreError('The ZIP contains unsafe paths, links, special files or encrypted entries.')
                    key = '/'.join(parts).casefold()
                    if key in names:
                        raise StoreError('The ZIP contains duplicate file paths.')
                    names.add(key)
                    total += entry.file_size
                    if total > MAX_EXPANDED_BYTES or entry.file_size > MAX_ARCHIVE_BYTES:
                        raise StoreError('The expanded ZIP exceeds the size limits (256 MiB total, 64 MiB per file).')
                    if not entry.is_dir() and parts[0] != '__MACOSX' and parts[-1] != '.DS_Store':
                        files.append((entry, parts))
                roots = [parts for _, parts in files if parts[-1] == 'service.json' and len(parts) <= 2]
                if len(roots) != 1:
                    raise StoreError('The ZIP must contain one service.json at its root or inside one top-level folder.')
                prefix = roots[0][:-1]
                for entry, parts in files:
                    if parts[:len(prefix)] != prefix:
                        raise StoreError('The ZIP must contain a single service folder.')
                    target = package.joinpath(*parts[len(prefix):])
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with source.open(entry) as incoming, target.open('xb') as outgoing:
                        shutil.copyfileobj(incoming, outgoing, length=1024 * 1024)
                    target.chmod(0o755 if entry.external_attr >> 16 & 0o111 else 0o644)
            service = self.validate(raw, replacing=replacing)
            result = stage / 'package'
            result.mkdir()
            copy_builtin(service, result)
            remove_tree(raw)
            return result
        except (zipfile.BadZipFile, RuntimeError, NotImplementedError, OSError, EOFError):
            raise StoreError('The ZIP is invalid or could not be extracted. Check the archive and available disk space.') from None

    def start_local_source(self, directory, expected, installed_fingerprint=''):
        """Trusted owner integration: publish a reviewed, fixed local source tree.

        This is not a browser-supplied path endpoint. Calling services must check
        ownership, CSRF and explicit source review. The same source validator,
        dependency handling, rollback journal and restart as Store are reused.
        """
        if not self.updates.restart:
            raise StoreError('Start DodoStack with python server.py to publish a service.')
        if not re.fullmatch('[a-f0-9]{64}', expected or ''):
            raise StoreError('Review the project source before publishing.')
        directory = Path(directory).absolute()
        if directory.is_symlink() or not directory.is_relative_to(self.root / 'services'):
            raise StoreError('Local project source must belong to an installed service.')
        if not self.updates.operation.acquire(blocking=False):
            raise StoreError('Another workspace operation is in progress. Try again shortly.')
        try:
            found = discover_services(directory.parent)
            service = next((item for item in found.values() if item.directory == directory), None)
            if service is None or source_revision(service) != expected:
                raise StoreError('The project source changed. Review it again before publishing.')
            installed, _ = self.catalog()
            previous = installed.get(service.id)
            if previous:
                if installed_fingerprint != source_revision(previous):
                    raise StoreError('Installed source changed. Review the current installation before publishing.')
                source = dict(kind='local', source='reviewed-local-source', _directory=directory,
                              fingerprint=installed_fingerprint,
                              files=[p.relative_to(previous.directory).as_posix() for p in source_files(previous)])
                target, args = self.apply_update, (previous, source, expected, installed_fingerprint)
            else:
                if installed_fingerprint:
                    raise StoreError('The installed service selection changed. Review the project again.')
                target, args = self.install, ('local', (directory, expected))
            self.set_state(busy=True, message='Publishing reviewed project source…')
            with self.updates.requests:
                self.updates.maintenance = True
            self.launch(target, args, name='dodo-local-source-publish')
        except Exception as error:
            self.set_state(busy=False)
            with self.updates.requests:
                self.updates.maintenance = False
            self.updates.operation.release()
            if isinstance(error, StoreError):
                raise
            raise StoreError('Local source publication could not start. Check the project and try again.') from None

    def start_activation(self, service_id, enabled, *, setting='enabled'):
        if setting not in {'enabled', 'admin_only'} or type(enabled) is not bool:
            raise StoreError('Choose a valid service setting.')
        if not self.updates.restart:
            raise StoreError('Start DodoStack with python server.py to change active services.')
        installed, _ = self.catalog()
        if service_id not in installed:
            raise StoreError('Choose an installed service.')
        if not self.updates.operation.acquire(blocking=False):
            raise StoreError('An update or service installation is already in progress. Try again shortly.')
        self.set_state(busy=True, message='Changing service settings…')
        with self.updates.requests:
            self.updates.maintenance = True
        try:
            self.launch(lambda service, value: self.activate(service, value, setting=setting),
                        (service_id, enabled), name='dodo-service-activation')
        except RuntimeError:
            self.set_state(busy=False)
            with self.updates.requests:
                self.updates.maintenance = False
            self.updates.operation.release()
            raise StoreError('The service change could not start. Try again shortly.') from None

    def activate(self, service_id, enabled, *, setting='enabled'):
        restarting = False
        settings = self.root / 'instance' / ('service-access.json' if setting == 'admin_only' else 'service-settings.json')
        previous = None
        changed = False
        try:
            previous = settings.read_bytes() if settings.exists() else None
            self.updates.drain()
            if setting == 'admin_only':
                data = service_access_settings(self.root)
                data[service_id] = enabled
            else:
                disabled = self.disabled()
                disabled.discard(service_id) if enabled else disabled.add(service_id)
                data = {'disabled': sorted(disabled)}
            settings.parent.mkdir(exist_ok=True)
            self.write_json(settings, data)
            changed = True
            self.save_result((f"{service_id}: {'Admins only' if enabled else 'All members'}." if setting == 'admin_only'
                              else f"{'Enabled' if enabled else 'Disabled'} {service_id}. Service files and data are preserved."))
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

    def start_remove(self, service_id, *, confirmed=False):
        if not confirmed:
            raise StoreError('Confirm deletion of the service files and service-local data.')
        if not self.updates.restart:
            raise StoreError('Restart support is required to remove services.')
        if not self.updates.operation.acquire(blocking=False):
            raise StoreError('Another workspace operation is in progress. Try again shortly.')
        try:
            installed, _ = self.catalog()
            service = installed.get(service_id)
            if service is None:
                raise StoreError('Choose an installed service.')
            if (service.directory.parent != self.root / 'services'
                    or service.directory.is_symlink() or service.directory.parent.is_symlink()):
                raise StoreError('Service removal requires a regular installed service directory.')
            self.set_state(busy=True, message=f'Removing {service.name}…')
            with self.updates.requests:
                self.updates.maintenance = True
            self.launch(self.remove, (service,), name='dodo-service-remove')
        except Exception as error:
            self.set_state(busy=False)
            with self.updates.requests:
                self.updates.maintenance = False
            self.updates.operation.release()
            if isinstance(error, StoreError):
                raise
            raise StoreError('Service removal could not start. Inspect the installation and try again.') from None

    def remove(self, service):
        temporary = None
        moved = False
        deleting = False
        keep_maintenance = False
        saved = {}
        previous_checks = self.snapshot()
        settings = self.root / 'instance' / 'service-settings.json'
        access_settings = self.root / 'instance' / 'service-access.json'
        try:
            self.updates.drain()
            # Recheck the fixed manifest destination after active requests finish.
            installed, _ = self.catalog()
            current = installed.get(service.id)
            if (current is None or current.directory != service.directory
                    or service.directory.is_symlink() or service.directory.parent.is_symlink()):
                raise StoreError('The installed service changed. Review it and try again.')
            sources = self.installations()
            disabled = self.disabled()
            checks = self.snapshot()['checks']
            for path in (self.installations_file, self.checks_file, settings, access_settings):
                saved[path] = path.read_bytes() if path.exists() else None
            temporary = Path(tempfile.mkdtemp(prefix='.service-install-remove-', dir=self.root))
            service.directory.rename(temporary / 'service')
            moved = True
            sources.pop(service.id, None)
            checks.pop(service.id, None)
            disabled.difference_update([service.id, *(child.id for child in service.subservices)])
            access = service_access_settings(self.root)
            access.pop(service.id, None)
            for child in service.subservices:
                access.pop(child.id, None)
            self.status_file.parent.mkdir(exist_ok=True)
            self.write_json(self.installations_file, sources)
            self.write_checks(checks, self.checked)
            self.write_json(settings, {'disabled': sorted(disabled)})
            if access_settings.exists():
                self.write_json(access_settings, access)
            self.save_result(f'Removed {service.name} and its service-local data. Shared accounts/mail and external data are preserved.')
            # After this point, a failed deletion must not reactivate partial source.
            deleting = True
            remove_tree(temporary)
            temporary = None
            self.updates.stopped.set()
            keep_maintenance = True
            self.updates.restart()
            self.set_state(message=f'Removed {service.name}.')
        except Exception as error:
            keep_maintenance = deleting
            if not deleting:
                try:
                    if moved:
                        (temporary / 'service').rename(service.directory)
                    for path, content in saved.items():
                        if content is None:
                            path.unlink(missing_ok=True)
                        else:
                            self.write_json(path, json.loads(content))
                    if temporary is not None:
                        temporary.rmdir()
                    with self.lock:
                        self.checks = previous_checks['checks']
                        self.checked = previous_checks['checked']
                except Exception:
                    keep_maintenance = True
            message = 'Service removal failed.'
            if keep_maintenance:
                message += ' Inspect retained .service-install-remove-* files, repair the installation and restart; maintenance remains active.'
            self.set_state(message=message)
            log.error('Service removal failed service=%s type=%s', service.id, type(error).__name__)
            try:
                self.save_result(message)
            except OSError:
                pass
        finally:
            if not keep_maintenance:
                with self.updates.requests:
                    self.updates.maintenance = False
            self.set_state(busy=False)
            self.updates.operation.release()

    def reviewed_update(self, service_id, expected, installed, builtins, sources, checks):
        service = installed.get(service_id)
        source = sources.get(service_id)
        if not source and service_id in builtins:
            source = dict(kind='builtin', source=service_id, revision='')
        check = checks.get(service_id, {})
        if (not service or not source or check.get('status') != 'available'
                or not re.fullmatch(r'[0-9a-f]{40,64}', expected or '')
                or check.get('latest') != expected or check.get('kind') != source['kind']
                or check.get('source') != source['source'] or not check.get('installed_fingerprint')):
            raise StoreError('Check for updates and review the available version before updating this service.')
        return service, dict(source), check['installed_fingerprint']

    def update_all_plan(self):
        installed, builtins = self.catalog()
        sources = self.installations()
        checks = self.snapshot()['checks']
        operations, versions, untrusted, signature = [], {}, [], []
        for service_id, check in sorted(checks.items()):
            if check.get('status') != 'available':
                continue
            expected = check.get('latest', '')
            try:
                service, source, fingerprint = self.reviewed_update(service_id, expected, installed, builtins, sources, checks)
            except StoreError:
                continue
            needs_review = source['kind'] == 'git' and not self.trusted_repository(source['source'])
            if needs_review:
                untrusted.append(dict(service=service.name, repository=source['source']))
            operations.append((service, source, expected, fingerprint))
            versions[service_id] = expected
            signature.append([service_id, source['kind'], source['source'], expected, fingerprint, bool(needs_review)])
        digest = hashlib.sha256(json.dumps(signature, sort_keys=True).encode()).hexdigest()
        return dict(operations=operations, versions=versions, untrusted=untrusted, digest=digest)

    def start_update_all(self, versions, digest, *, confirmed=False):
        if not self.updates.restart:
            raise StoreError('Start DodoStack with python server.py to update services.')
        if not self.updates.operation.acquire(blocking=False):
            raise StoreError('An update check or installation is already in progress. Try again shortly.')
        try:
            plan = self.update_all_plan()
            if not plan['operations']:
                raise StoreError('No services are ready to update. Check for updates.')
            if not isinstance(versions, dict) or versions != plan['versions'] or digest != plan['digest']:
                raise StoreError('The available update selection changed. Review it and try Update all again.')
            if plan['untrusted'] and not confirmed:
                raise UntrustedUpdates(plan['digest'])
            self.set_state(busy=True, message=f"Preparing {len(plan['operations'])} service updates…")
            with self.updates.requests:
                self.updates.maintenance = True
            self.launch(self.apply_updates, (plan['operations'],), name='dodo-service-update-all')
        except Exception as error:
            self.set_state(busy=False)
            with self.updates.requests:
                self.updates.maintenance = False
            self.updates.operation.release()
            if isinstance(error, StoreError):
                raise
            log.warning('Bulk service update preparation failed type=%s', type(error).__name__)
            raise StoreError('The service updates could not start. Try again shortly.') from None

    def apply_updates(self, operations):
        completed, failed, failure_details = [], [], []
        keep_maintenance = False
        recover_restart = False
        try:
            for number, (service, source, expected, fingerprint) in enumerate(operations, 1):
                if self.updates.stopped.is_set():
                    keep_maintenance = True
                    break
                self.set_state(message=f'Updating service {number}/{len(operations)}: {service.name}…')
                result = self.apply_update(service, source, expected, fingerprint, batch=True)
                (completed if result['success'] else failed).append(service.name)
                if not result['success']:
                    failure_details.append(f"{service.name}: {result.get('message', 'Update failed.')}")
                if result['fatal']:
                    recover_restart = result.get('recover_restart', False)
                    keep_maintenance = True
                    break
            pending = len(operations) - len(completed) - len(failed)
            message = f'Updated {len(completed)} service(s).'
            if failed:
                message += ' Failed: ' + '; '.join(failure_details)
            if pending:
                message += f' Not attempted: {pending}.'
            if keep_maintenance and not recover_restart:
                message += ' Repair the installation and restart DodoStack; maintenance remains active.'
            elif completed:
                message += ' Service data and activation settings are preserved.'
            self.set_state(message=message)
            try:
                self.save_result(message)
            except OSError:
                log.warning('Could not save bulk service update summary')
            if (completed and not keep_maintenance) or recover_restart:
                self.updates.stopped.set()
                keep_maintenance = True
                self.updates.restart()
        except Exception as error:
            keep_maintenance = True
            self.set_state(message='Service updates stopped unexpectedly. Inspect the installation and restart DodoStack; maintenance remains active.')
            log.error('Bulk service update failed type=%s', type(error).__name__)
        finally:
            if not keep_maintenance:
                with self.updates.requests:
                    self.updates.maintenance = False
            self.set_state(busy=False)
            self.updates.operation.release()

    def start_update(self, service_id, expected, *, confirmed=False):
        if not self.updates.restart:
            raise StoreError('Start DodoStack with python server.py to update services.')
        if not self.updates.operation.acquire(blocking=False):
            raise StoreError('An update check or installation is already in progress. Try again shortly.')
        try:
            installed, builtins = self.catalog()
            service, source, fingerprint = self.reviewed_update(service_id, expected, installed, builtins,
                                                               self.installations(), self.snapshot()['checks'])
            if source['kind'] == 'git':
                value = repository_url(source['source'])
                if not self.trusted_repository(value) and not confirmed:
                    raise UntrustedService('Review this publisher before updating.', repository=value,
                                           service=service_id, revision=expected)
            self.set_state(busy=True, message=f'Preparing {service.name} update…')
            with self.updates.requests:
                self.updates.maintenance = True
            self.launch(self.apply_update, (service, source, expected, fingerprint),
                        name='dodo-service-update-install')
        except Exception as error:
            self.set_state(busy=False)
            with self.updates.requests:
                self.updates.maintenance = False
            self.updates.operation.release()
            if isinstance(error, StoreError):
                raise
            log.warning('Service update preparation failed type=%s', type(error).__name__)
            raise StoreError('The service update could not start. Check the installation and try again.') from None

    @staticmethod
    def validate_backup_update(previous, replacement):
        if previous.backup is None or replacement.backup is None:
            raise StoreError('Services must declare their backup data paths before an automatic update.')
        def paths(service):
            return {item['path'].lstrip('/'): (item['kind'], item.get('env')) for item in service.backup['paths']}
        new_paths = paths(replacement)
        if any(new_paths.get(name) != settings for name, settings in paths(previous).items()):
            raise StoreError('The update changes existing data locations. Migrate those locations manually before updating.')

    def apply_update(self, previous, source, expected, reviewed_fingerprint, *, batch=False):
        dependencies_started = False
        restarting = False
        changes = []
        created_directories = []
        metadata_changed = False
        previous_sources = None
        previous_checks = None
        checks_changed = False
        result = dict(success=False, fatal=False, message='')
        # A failed rollback retains this directory for trusted local recovery.
        temporary = None
        retain_recovery = False
        try:
            temporary = Path(tempfile.mkdtemp(prefix='.service-install-update-', dir=self.root))
            package = temporary / previous.directory.name
            if source['kind'] == 'zip':
                try:
                    package = self.extract_upload(source['_archive'], temporary, replacing=previous.id)
                finally:
                    Path(source['_archive']).unlink(missing_ok=True)
                revision = None
            elif source['kind'] == 'builtin':
                builtin = discover_services(self.root / 'builtin').get(previous.id)
                if not builtin:
                    raise StoreError('The built-in source is no longer available.')
                package.mkdir()
                copy_builtin(builtin, package)
                revision = None
            elif source['kind'] == 'local':
                local = next(item for item in discover_services(Path(source['_directory']).parent).values()
                             if item.directory == Path(source['_directory']))
                package.mkdir()
                copy_builtin(local, package)
                revision = None
            else:
                self.run(git_command('clone', '--depth=1', '--no-recurse-submodules', '--',
                                     repository_url(source['source']), str(package)), cwd=self.root, timeout=180)
                revision = self.git_revision(package)
                remove_tree(package / '.git')
            replacement = self.validate(temporary, replacing=previous.id)
            revision = revision or source_revision(replacement)
            if source['kind'] == 'zip':
                expected = revision
            if revision != expected:
                raise StoreError('The available version changed. Check for updates and review it again.')
            self.validate_backup_update(previous, replacement)
            payload_fingerprint = source_revision(replacement)
            new_files = {path.relative_to(package).as_posix(): path for path in source_files(replacement)}
            self.set_state(message='Waiting for active requests before updating…')
            self.updates.drain()
            if source_revision(previous) != reviewed_fingerprint:
                raise StoreError('Installed service source changed after the check. Check again before updating.')
            old_files = {path.relative_to(previous.directory).as_posix(): path for path in source_files(previous)}
            # Only known managed files may be removed; legacy/untracked extras stay intact.
            removed = (set(source.get('files', [])) & set(old_files)) - set(new_files)
            data_roots = [item['path'].lstrip('/') for item in replacement.backup['paths']]
            removed = {name for name in removed if not any(name == root or name.startswith(root + '/') for root in data_roots)}
            for name in new_files:
                target = previous.directory / name
                if target.is_symlink() or target.exists() and name not in old_files:
                    raise StoreError('The update would overwrite a data path or change a file/directory layout.')
                for parent in target.parents:
                    if parent == previous.directory.parent:
                        break
                    if parent.is_symlink() or parent.exists() and not parent.is_dir():
                        raise StoreError('The update destination contains a link or incompatible directory.')
            old_requirements = previous.directory / 'requirements.txt'
            new_requirements = package / 'requirements.txt'
            if new_requirements.is_file() and (not old_requirements.is_file()
                    or old_requirements.read_bytes() != new_requirements.read_bytes()):
                self.set_state(message='Checking updated service requirements…')
                self.run([sys.executable, '-m', 'pip', 'install', '--dry-run', '--disable-pip-version-check', '--no-input',
                          '-r', str(new_requirements)], cwd=package, timeout=900)
                dependencies_started = True
                self.set_state(message='Installing updated service requirements…')
                self.run([sys.executable, '-m', 'pip', 'install', '--disable-pip-version-check', '--no-input',
                          '-r', str(new_requirements)], cwd=package, timeout=900)
            replacement = self.validate(temporary, replacing=previous.id)
            self.validate_backup_update(previous, replacement)
            if source_revision(previous) != reviewed_fingerprint:
                raise StoreError('Installed source changed during update preparation. Check again before updating.')
            # Build steps must not change the reviewed source payload.
            if source_revision(replacement) != payload_fingerprint:
                raise StoreError('The source payload changed during dependency installation.')
            self.set_state(message=f'Updating {previous.name}…')
            journal = temporary / 'rollback'
            for name in sorted(set(new_files) | removed):
                target = previous.directory / name
                saved = journal / name
                existed = name in old_files
                if existed:
                    saved.parent.mkdir(parents=True, exist_ok=True)
                    os.replace(target, saved)
                changes.append((target, saved if existed else None))
                if name in new_files:
                    missing = []
                    parent = target.parent
                    while parent != previous.directory and not parent.exists():
                        missing.append(parent)
                        parent = parent.parent
                    for directory in reversed(missing):
                        directory.mkdir()
                        created_directories.append(directory)
                    # Invalidate timestamp-based bytecode caches even for same-size edits.
                    stamp = max(time.time(), saved.stat().st_mtime + 1 if existed else 0)
                    os.utime(new_files[name], (stamp, stamp))
                    os.replace(new_files[name], target)
            installed = discover_services(self.root / 'services')[previous.id]
            previous_sources = self.installations()
            self.record_installation(previous.id, source['kind'], source['source'], expected,
                                     files=list(new_files), fingerprint=source_revision(installed))
            metadata_changed = True
            self.save_result(f'Updated {previous.name}. Service data and activation settings are preserved.')
            previous_checks = self.snapshot()
            self.mark_updated(previous.id, self.installations()[previous.id], source_revision(installed))
            checks_changed = True
            if not batch:
                # Restart ends the daemon worker along with the HTTP process.
                # Request it only after the staging cleanup in finally.
                restarting = True
            result['success'] = True
            log.info('Updated service=%s version=%s', previous.id, expected)
        except Exception as error:
            for target, saved in reversed(changes):
                try:
                    if saved is not None:
                        os.replace(saved, target)
                    else:
                        target.unlink(missing_ok=True)
                except OSError:
                    retain_recovery = True
            for directory in reversed(created_directories):
                try:
                    directory.rmdir()
                except OSError:
                    pass
            if metadata_changed:
                try:
                    self.write_json(self.installations_file, previous_sources)
                except OSError:
                    retain_recovery = True
            if checks_changed:
                try:
                    self.write_checks(previous_checks['checks'], previous_checks['checked'])
                except OSError:
                    retain_recovery = True
            message = str(error) if isinstance(error, (StoreError, UpdateError)) else 'The service update failed. Inspect the installation and try again.'
            if retain_recovery:
                restarting = True
                result['fatal'] = True
                message += ' Repair the installation and restart DodoStack; maintenance remains active.'
            elif dependencies_started:
                restarting = True
                result.update(fatal=True, recover_restart=True)
                message += ' Source was restored. Restarting DodoStack to recover after the failed dependency installation.'
            if retain_recovery:
                log.error('Service source rollback incomplete; recovery directory=%s', temporary.name)
            result['message'] = message
            self.set_state(message=message)
            log.warning('Service update failed service=%s type=%s', previous.id, type(error).__name__)
            try:
                self.save_result(message)
            except OSError:
                pass
        finally:
            if source['kind'] == 'zip':
                try:
                    Path(source['_archive']).unlink(missing_ok=True)
                except OSError:
                    log.warning('Could not remove temporary service ZIP upload')
            if temporary is not None and not retain_recovery:
                try:
                    remove_tree(temporary)
                except OSError:
                    log.warning('Could not remove service update staging directory=%s', temporary.name)
            if (result['success'] or result.get('recover_restart')) and not batch:
                try:
                    self.updates.stopped.set()
                    self.updates.restart()
                except Exception:
                    result.update(success=False, fatal=True, message='Automatic restart failed. Restart DodoStack manually; maintenance remains active.')
                    self.set_state(message=result['message'])
                    try:
                        self.save_result(result['message'])
                    except OSError:
                        pass
                    log.error('Service restart failed after committed update service=%s', previous.id)
            if not restarting and not batch:
                with self.updates.requests:
                    self.updates.maintenance = False
            if not batch:
                self.set_state(busy=False)
                self.updates.operation.release()
        return result

    def run(self, args, *, cwd, timeout, capture=False):
        try:
            # Child output can contain credentials or package-controlled text.
            result = subprocess.run(args, cwd=cwd, stdout=subprocess.PIPE if capture else subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL, text=True, encoding='utf-8', errors='replace', timeout=timeout,
                                    env={**os.environ, 'GIT_TERMINAL_PROMPT': '0',
                                                         'GCM_INTERACTIVE': 'never'})
        except (OSError, subprocess.TimeoutExpired):
            raise StoreError("An installation command could not finish. Check Git, connectivity and the Python environment.") from None
        if result.returncode:
            raise StoreError("Installation failed. Check repository access, requirements and available disk space.")
        return result.stdout.strip() if capture else None

    def validate(self, stage, *, replacing=None):
        # Reject links before inspecting manifests or requirements.
        for path in stage.rglob('*'):
            if is_link(path.lstat()) or not (path.is_dir() or path.is_file()):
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
            installed = discover_services(self.root / 'services', include_subservices=True)
        except ServiceConfigError:
            raise StoreError("The service manifest is invalid.") from None
        if replacing and service.id != replacing:
            raise StoreError('The update repository contains a different service.')
        replacing_ids = {key for key, item in installed.items()
                         if replacing is not None and (item.id == replacing or item.parent_id == replacing)}
        incoming_ids = {service.id, *(child.id for child in service.subservices)}
        if incoming_ids.intersection(set(installed) - replacing_ids):
            raise StoreError("A service with this ID is already installed.")
        commands = {name for item in installed.values() if item.id != replacing for name in item.commands}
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
        previous_sources = None
        source_recorded = False
        restarting = False
        recover_restart = False
        try:
            with tempfile.TemporaryDirectory(prefix='.service-install-', dir=self.root) as temporary:
                stage = Path(temporary)
                if kind == 'builtin':
                    service = discover_services(self.root / 'builtin')[value]
                    package = stage / service.directory.name
                    package.mkdir()
                    copy_builtin(service, package)
                elif kind == 'zip':
                    try:
                        package = self.extract_upload(value, stage)
                    finally:
                        Path(value).unlink(missing_ok=True)
                    value = 'uploaded-zip'
                elif kind == 'local':
                    directory, expected = value
                    service = next(item for item in discover_services(Path(directory).parent).values()
                                   if item.directory == Path(directory))
                    package = stage / 'project'
                    package.mkdir()
                    copy_builtin(service, package)
                    if source_revision(next(iter(discover_services(stage).values()))) != expected:
                        raise StoreError('The project source changed after review. Publish it again after reviewing.')
                    revision = expected
                    value = 'reviewed-local-source'
                else:
                    package = stage / 'download'
                    self.set_state(message="Downloading Git repository…")
                    self.run(git_command('clone', '--depth=1', '--no-recurse-submodules', '--', value, str(package)),
                             cwd=self.root, timeout=180)
                    revision = self.git_revision(package)
                    remove_tree(package / '.git')
                service = self.validate(stage)
                if kind in {'builtin', 'zip'}:
                    revision = source_revision(service)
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
                    self.set_state(message='Checking service requirements…')
                    self.run([sys.executable, '-m', 'pip', 'install', '--dry-run', '--disable-pip-version-check',
                              '--no-input', '-r', str(requirements)], cwd=package, timeout=900)
                    self.set_state(message="Installing service requirements…")
                    dependencies_started = True
                    self.run([sys.executable, '-m', 'pip', 'install', '--disable-pip-version-check',
                              '--no-input', '-r', str(requirements)], cwd=package, timeout=900)
                # Validate again after package build steps and before publishing.
                service = self.validate(stage)
                files = [path.relative_to(service.directory).as_posix() for path in source_files(service)]
                fingerprint = source_revision(service)
                destination.parent.mkdir(exist_ok=True)
                if destination.parent.is_symlink() or destination.exists() or destination.is_symlink():
                    raise StoreError("The destination directory changed; no files were replaced.")
                package.rename(destination)
                published = destination
                previous_sources = self.installations()
                self.record_installation(service.id, kind, value, revision, files=files, fingerprint=fingerprint)
                source_recorded = True
                message = (f"Installed {service.name}. Start DodoStack to activate the service."
                           if self.updates.offline else
                           f"Installed {service.name}. DodoStack restarted to activate the service.")
                self.save_result(message)
                self.set_state(message=message if self.updates.offline else "Restarting DodoStack to activate the service…")
                self.updates.stopped.set()
                self.updates.restart()
                restarting = True
                log.info("Installed service=%s; restarting", service.id)
        except Exception as error:
            rollback_failed = False
            if published is not None:
                try:
                    remove_tree(published)
                except OSError:
                    rollback_failed = True
            if source_recorded:
                try:
                    self.write_json(self.installations_file, previous_sources)
                except OSError:
                    rollback_failed = True
            message = str(error) if isinstance(error, (StoreError, UpdateError)) else "Service installation failed. Inspect the installation and try again."
            if rollback_failed:
                restarting = True
                message += ' Installation rollback needs repair; maintenance remains active.'
            if dependencies_started and not rollback_failed:
                restarting = True
                recover_restart = True
                message += ' Restarting the previous installation after the failed dependency installation.'
            self.set_state(message=message)
            log.error("Service installation failed type=%s: %s", type(error).__name__, message)
            try:
                self.save_result(message)
            except OSError:
                pass
        finally:
            if recover_restart:
                try:
                    self.updates.stopped.set()
                    self.updates.restart()
                except Exception:
                    message = 'Service installation failed and automatic recovery could not restart DodoStack. Restart manually; maintenance remains active.'
                    self.set_state(message=message)
                    try:
                        self.save_result(message)
                    except OSError:
                        pass
            if not restarting:
                with self.updates.requests:
                    self.updates.maintenance = False
            self.set_state(busy=False)
            self.updates.operation.release()
