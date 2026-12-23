"""Discover service manifests without importing or starting service applications."""
from dataclasses import dataclass, replace
from importlib import import_module
import json
from pathlib import Path
import re

from .service_startup import read_disabled


class ServiceConfigError(ValueError):
    """A service manifest is invalid or conflicts with another service."""


@dataclass(frozen=True)
class Service:
    id: str
    directory: Path
    name: str
    description: str
    entrypoint: str
    logo: Path
    search_aliases: tuple[str, ...]
    admin_label: str | None
    order: int
    commands: dict
    backup: dict | None = None
    admin_only: bool = False
    parent_id: str | None = None
    subservices: tuple['Service', ...] = ()

    def import_target(self, target):
        module, attribute = target.split(':')
        imported = import_module(f'services.{self.directory.name}.{module}')
        try:
            return getattr(imported, attribute)
        except AttributeError:
            raise ServiceConfigError(f'{self.directory / "service.json"}: target {target} does not exist') from None

    def load_app(self):
        return self.import_target(self.entrypoint)


def discover_services(root: Path, *, include_subservices=False) -> dict[str, Service]:
    """Read packages without imports; optionally expand their bundled services."""
    services = {}
    commands = {'set-admin', 'set-owner'}
    if not root.exists():
        return services
    if not root.is_dir():
        raise ServiceConfigError(f'Service directory is not a directory: {root}')
    pending = [(directory, None, None) for directory in sorted(root.iterdir())]
    for directory, bundled, parent_id in pending:
        manifest = directory / 'service.json'
        if not directory.is_dir() or not manifest.is_file():
            continue
        def fail(message):
            raise ServiceConfigError(f'{manifest}: {message}')
        if parent_id is None:
            try:
                data = json.loads(manifest.read_text(encoding='utf-8'))
            except (OSError, ValueError):
                fail('could not read a valid JSON object')
        else:
            data = bundled
        required = {'id', 'name', 'description', 'entrypoint', 'logo'}
        allowed = required | {'search_aliases', 'order'}
        if parent_id is None:
            allowed |= {'admin_label', 'admin_only', 'commands', 'backup', 'subservices'}
        if not isinstance(data, dict) or required - data.keys() or data.keys() - allowed:
            fail('expected service metadata; optional search_aliases, order and package-only admin_label, admin_only, commands, backup, subservices')
        for key in required:
            if not isinstance(data[key], str) or not data[key].strip():
                fail(f'{key} must be a nonempty string')
        service_id = data['id']
        if not re.fullmatch(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?', service_id) or service_id in {'stack', 'accounts', 'updates'}:
            fail('id must be a lowercase DNS label other than stack, accounts or updates')
        if service_id in {'servicestore', 'environment', 'connections', 'setup-wizard'}:
            fail(f'{service_id} is reserved for workspace administration')
        if service_id in services:
            fail(f'duplicate service id: {service_id}')
        if not directory.name.isidentifier():
            fail('service directory must be a Python package name')
        def validate_target(target):
            if not isinstance(target, str) or not re.fullmatch(r'[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*:[A-Za-z_]\w*', target):
                fail('entrypoint and command handlers must use module:attribute inside the service directory')
            module = directory.joinpath(*target.split(':')[0].split('.'))
            if not module.with_suffix('.py').is_file() and not (module / '__init__.py').is_file():
                fail(f'module does not exist for {target}')
        validate_target(data['entrypoint'])
        try:
            logo = (directory / data['logo']).resolve()
        except (OSError, ValueError):
            fail('logo must be a valid relative file path')
        if not logo.is_relative_to(directory.resolve()) or not logo.is_file() or logo.suffix.lower() != '.png':
            fail('logo must reference a PNG file inside the service directory')
        aliases = data.get('search_aliases', [])
        if not isinstance(aliases, list) or any(not isinstance(item, str) or not item.strip() for item in aliases):
            fail('search_aliases must be a list of nonempty strings')
        admin_label = data.get('admin_label')
        if admin_label is not None and (not isinstance(admin_label, str) or not admin_label.strip()):
            fail('admin_label must be a nonempty string or null')
        admin_only = data.get('admin_only', False)
        if type(admin_only) is not bool or (admin_only and not admin_label):
            fail('admin_only must be boolean and requires admin_label when true')
        order = data.get('order', 100)
        if type(order) is not int:
            fail('order must be an integer')
        backup = data.get('backup')
        if backup is not None:
            if (not isinstance(backup, dict) or set(backup) != {'description', 'paths'}
                    or not isinstance(backup['description'], str) or not backup['description'].strip()
                    or not isinstance(backup['paths'], list)):
                fail('backup requires a description string and paths list')
            for item in backup['paths']:
                if (not isinstance(item, dict) or set(item) - {'path', 'kind', 'env'}
                        or not {'path', 'kind'} <= item.keys()
                        or not isinstance(item['kind'], str)
                        or item['kind'] not in {'file', 'directory', 'sqlite'}):
                    fail('backup paths require path and kind (file, directory or sqlite), with optional env')
                path = item['path']
                # A single leading slash denotes the service root, not the OS root.
                relative = path.removeprefix('/') if isinstance(path, str) else ''
                if (not relative or '\\' in relative
                        or any(p in {'', '.', '..'} for p in relative.split('/'))
                        or ':' in relative or '\x00' in relative):
                    fail('backup paths must be normalized paths relative to the service directory; a single leading / is allowed')
                if 'env' in item and (not isinstance(item['env'], str)
                                      or not re.fullmatch(r'[A-Z][A-Z0-9_]*', item['env'])):
                    fail('backup env must be an uppercase environment variable name')
        service_commands = data.get('commands', {})
        if not isinstance(service_commands, dict):
            fail('commands must be an object')
        for command, settings in service_commands.items():
            if not re.fullmatch(r'[a-z][a-z0-9-]*', command) or command in commands:
                fail(f'duplicate or invalid command: {command}')
            if (not isinstance(settings, dict) or set(settings) != {'handler', 'help'}
                    or not isinstance(settings['help'], str) or not settings['help'].strip()):
                fail(f'command {command} requires handler and help strings')
            validate_target(settings['handler'])
            commands.add(command)
        services[service_id] = Service(
            service_id, directory, data['name'], data['description'], data['entrypoint'],
            logo, tuple(aliases), admin_label, order, service_commands, backup, admin_only, parent_id,
        )
        if parent_id is not None:
            parent = services[parent_id]
            services[service_id] = replace(services[service_id], admin_label=parent.admin_label,
                                           admin_only=parent.admin_only)
        children = data.get('subservices', [])
        if not isinstance(children, list) or len(children) > 32:
            fail('subservices must be a list of at most 32 service objects')
        for child in children:
            if not isinstance(child, dict):
                fail('subservices must contain service objects')
            pending.append((directory, {'entrypoint': data['entrypoint'],
                                        'order': order + 1, **child}, service_id))
    for key, service in list(services.items()):
        if service.parent_id is None:
            services[key] = replace(service, subservices=tuple(
                child for child in services.values() if child.parent_id == key))
    return dict(sorted(((key, service) for key, service in services.items()
                        if include_subservices or service.parent_id is None),
                       key=lambda pair: (pair[1].order, pair[0])))


def disabled_services(workspace):
    """Persistent activation settings are included in the shared instance backup."""
    try:
        return read_disabled(workspace)
    except (OSError, ValueError):
        raise ServiceConfigError('Could not read service activation settings') from None


def active_services(workspace):
    disabled = disabled_services(workspace)
    return {key: value for key, value in configured_services(workspace).items()
            if key not in disabled and value.parent_id not in disabled}


def service_access_settings(workspace):
    try:
        data = json.loads((Path(workspace) / 'instance' / 'service-access.json').read_text(encoding='utf-8'))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        raise ServiceConfigError('Could not read service access settings') from None
    if (not isinstance(data, dict) or any(
            not isinstance(key, str) or not re.fullmatch(r'[a-z0-9][a-z0-9-]{0,62}', key)
            or type(value) is not bool for key, value in data.items())):
        raise ServiceConfigError('Invalid service access settings')
    return data


def configured_services(workspace, *, include_subservices=True):
    overrides = service_access_settings(workspace)
    packages = {key: replace(service, admin_only=overrides.get(key, service.admin_only),
                         admin_label=service.admin_label or (service.name if overrides.get(key) else None))
            for key, service in discover_services(Path(workspace) / 'services').items()}
    if not include_subservices:
        return packages
    result = dict(packages)
    for parent in packages.values():
        for child in parent.subservices:
            result[child.id] = replace(child, admin_only=parent.admin_only, admin_label=parent.admin_label)
    return dict(sorted(result.items(), key=lambda pair: (pair[1].order, pair[0])))


SERVICES = active_services(Path(__file__).resolve().parent.parent)
