"""Owner-only editing of fixed .env destinations, without importing services."""
from hashlib import sha256
from io import StringIO
import json
import os
from pathlib import Path
import re
import stat
import tempfile
from threading import Thread

from dotenv.parser import parse_stream

from .services import discover_services, ServiceConfigError

MAX_ENV_BYTES = 256 * 1024


class EnvironmentError(ValueError):
    pass


def parse_environment(content):
    if len(content.encode('utf-8')) > MAX_ENV_BYTES or '\x00' in content:
        raise EnvironmentError('Use a UTF-8 .env file of at most 256 KiB without null characters.')
    values = {}
    for binding in parse_stream(StringIO(content)):
        if binding.error or (binding.key is not None and (
                not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*', binding.key)
                or binding.value is None or binding.key.startswith('_DODO_'))):
            raise EnvironmentError(f'Invalid .env assignment at line {binding.original.line}. Use KEY=value.')
        if binding.key is not None:
            if binding.key in values:
                raise EnvironmentError(f'Duplicate variable at line {binding.original.line}.')
            values[binding.key] = binding.value
    return values


def read_file(path):
    """Read only a verified regular configuration file, with a bounded size."""
    try:
        previous = os.lstat(path)
        _validate_file(previous)
        # Windows has neither O_NOFOLLOW nor O_NONBLOCK. Validate before
        # opening and compare file identities before reading any contents.
        flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0)
        descriptor = os.open(path, flags | getattr(os, 'O_BINARY', 0))
    except FileNotFoundError:
        return None
    try:
        with os.fdopen(descriptor, 'rb') as source:
            info = os.fstat(source.fileno())
            _validate_file(info)
            current = os.lstat(path)
            _validate_file(current)
            if not os.path.samestat(previous, info) or not os.path.samestat(current, info):
                raise EnvironmentError('Configuration changed while opening. Reload the editor and try again.')
            data = source.read(MAX_ENV_BYTES + 1)
            if len(data) > MAX_ENV_BYTES:
                raise EnvironmentError('Configuration exceeds the 256 KiB editor limit.')
            return data.decode('utf-8')
    except UnicodeError:
        raise EnvironmentError('Configuration must use UTF-8 encoding.') from None


def _validate_file(info):
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or
            getattr(info, 'st_file_attributes', 0) & getattr(stat, 'FILE_ATTRIBUTE_REPARSE_POINT', 0x400)):
        raise EnvironmentError('Configuration must be a regular file, without links.')


def revision(content):
    return sha256((b'missing' if content is None else b'present\0' + content.encode('utf-8'))).hexdigest()


def write_file(path, content):
    # Service source discovery already excludes .env.* (except .env.example).
    descriptor, temporary = tempfile.mkstemp(prefix='.env.edit-', dir=path.parent)
    try:
        with os.fdopen(descriptor, 'w', encoding='utf-8', newline='') as target:
            target.write(content)
            target.flush()
            os.fsync(target.fileno())
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


class EnvironmentManager:
    def __init__(self, root, updates, *, inherited=None, validate=None):
        self.root, self.updates = Path(root).resolve(), updates
        self.inherited = dict(os.environ if inherited is None else inherited)
        self.validate = validate
        self.last_status = None
        self.status_file = self.root / 'instance' / 'environment-status.json'

    def targets(self):
        try:
            installed = discover_services(self.root / 'services')
        except ServiceConfigError:
            raise EnvironmentError('The installed service manifests could not be read.') from None
        targets = {'stack': ('DodoStack', self.root)}
        for key, service in installed.items():
            folder = service.directory
            if (self.root / 'services').is_symlink() or folder.is_symlink() or folder.resolve().parent != self.root / 'services':
                raise EnvironmentError('Service configuration directories must not be symbolic links.')
            targets[key] = (service.name, folder)
        return targets

    def editor(self, target):
        targets = self.targets()
        if target not in targets:
            raise EnvironmentError('Choose DodoStack or an installed service.')
        name, folder = targets[target]
        try:
            content = read_file(folder / '.env')
            example = read_file(folder / '.env.example') or ''
        except OSError:
            raise EnvironmentError('Configuration could not be read. Check file permissions and links.') from None
        return dict(target=target, name=name, content=content or '', revision=revision(content),
                    example=example, exists=content is not None,
                    targets=[(key, value[0]) for key, value in targets.items()])

    def message(self):
        # Only fixed messages are persisted; .env contents never enter status or logs.
        try:
            code = self.last_status or json.loads(self.status_file.read_text(encoding='utf-8')).get('status')
        except (OSError, ValueError, AttributeError):
            code = None
        return {'saved': 'Configuration saved. DodoStack restarted to apply the changes.',
                'failed': 'Configuration could not be saved or applied. The previous file was restored.',
                'conflict': 'Configuration changed while saving. Reload the editor and try again.',
                'repair': 'Configuration rollback failed. Maintenance remains active; repair the configuration and restart DodoStack.'}.get(code, '')

    def set_status(self, code):
        self.last_status = code
        write_file(self.status_file, json.dumps({'status': code}) + '\n')

    def start_save(self, target, content, expected):
        content = content.replace('\r\n', '\n')
        parse_environment(content)
        if not self.updates.operation.acquire(blocking=False):
            raise EnvironmentError('Another configuration change, update or service operation is in progress. Try again shortly.')
        started = False
        try:
            editor = self.editor(target)
            if expected != editor['revision']:
                raise EnvironmentError('Configuration changed since this page was opened. Reload before saving.')
            path = self.targets()[target][1] / '.env'
            previous = read_file(path)
            if previous == content:
                return False
            if not self.updates.restart:
                raise EnvironmentError('Start DodoStack with python server.py to save settings and restart.')
            if target == 'stack':
                from .runtime import workspace_environment, listener_settings
                # Validate effective settings, including shell overrides and interpolation.
                try:
                    effective = workspace_environment(self.root, inherited=self.inherited, content=content)
                    for key in ('DODO_HTTPS', 'DODO_LOCALHOST_ENABLED', 'DODO_FEDERATION_LOCAL_TEST'):
                        if effective.get(key, 'false').strip().lower() not in {'true', 'false', '1', '0', 'yes', 'no', 'on', 'off'}:
                            raise ValueError('Invalid boolean setting')
                    for key in ('DODO_MIN_PASSWORD_LENGTH', 'DODO_UPDATE_CHECK_SECONDS', 'DODO_SERVICE_UPDATE_CHECK_SECONDS'):
                        if key in effective and int(effective[key]) < 1:
                            raise ValueError('Invalid integer setting')
                    listener_settings(self.root, effective)
                    if self.validate:
                        self.validate(effective)
                except (OSError, ValueError, EnvironmentError):
                    raise EnvironmentError('Invalid workspace settings. Check hostnames, ports, numeric values and TLS certificate/key files.') from None
            with self.updates.requests:
                self.updates.maintenance = True
            Thread(target=self.save, args=(target, content, expected), daemon=True,
                   name='dodo-environment-save').start()
            started = True
            return True
        except (OSError, RuntimeError):
            raise EnvironmentError('Configuration could not be saved. Check file permissions and try again.') from None
        finally:
            if not started:
                with self.updates.requests:
                    self.updates.maintenance = False
                self.updates.operation.release()

    def save(self, target, content, expected):
        restarting = False
        written = False
        previous = None
        path = None
        try:
            self.updates.drain()
            path = self.targets()[target][1] / '.env'
            previous = read_file(path)
            if revision(previous) != expected:
                self.set_status('conflict')
                return
            write_file(path, content)
            written = True
            self.set_status('saved')
            self.updates.restart()
            restarting = True
        except Exception:
            try:
                if written:
                    if previous is None:
                        path.unlink()
                    else:
                        write_file(path, previous)
            except Exception:
                restarting = True
            try:
                self.set_status('repair' if restarting else 'failed')
            except Exception:
                pass
        finally:
            if not restarting:
                with self.updates.requests:
                    self.updates.maintenance = False
            self.updates.operation.release()
