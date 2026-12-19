"""Explicit offline deletion of manifest-declared data and optionally the checkout."""
import argparse
from pathlib import Path
import shutil
import sys

from dodo.data_backup import (
    ROOT, absolute_path, configuration, specifications, resolved_paths, reject_symlinks, destination,
)
from dodo.cleanup import Progress
from dodo.services import discover_services, ServiceConfigError


def wipe_paths(root, dodostack=False, *, service=None):
    """Resolve and validate the complete deletion plan before deleting anything."""
    root = absolute_path(root)
    reject_symlinks(root)
    if service is not None and dodostack:
        raise ValueError('--service cannot be combined with --dodostack')
    installed = discover_services(root / 'services')
    if service is not None and service not in installed:
        raise ValueError('Choose an installed service ID (including disabled services).')
    specs = specifications(root)
    config = configuration(root)
    targets = resolved_paths(root, specs, config)
    paths = []
    for name, spec in specs.items():
        if service is not None and spec.get('service') != service:
            continue
        path = targets[name]
        if path is None:
            continue
        if path.exists() and (spec['kind'] == 'directory') != path.is_dir():
            raise ValueError(f'Wrong data path type: {name}')
        paths.append(path)
        if spec['kind'] == 'sqlite':
            paths.extend(path.with_name(path.name + suffix)
                         for suffix in ('-wal', '-shm', '-journal'))
    # The default archive also contains personal data and secrets.
    if service is None:
        paths.append(root / 'backup.bak')
    else:
        # Include raw TLS destinations too: backup resolution deduplicates TLS
        # files covered by data directories, but a service wipe must preserve them.
        preserved = [absolute_path(path) for spec in specs.values()
                     if spec.get('service') != service
                     and (path := destination(root, spec, config)) is not None]
        for name, spec in specs.items():
            if spec.get('service') != service and spec['kind'] == 'sqlite' and targets[name] is not None:
                path = targets[name]
                preserved.extend(path.with_name(path.name + suffix)
                                 for suffix in ('-wal', '-shm', '-journal'))
        preserved.append(root / 'backup.bak')
        for path in paths:
            if any(path == other or path.is_relative_to(other) or other.is_relative_to(path)
                   for other in preserved):
                raise ValueError('Service data overlaps shared or another service data path; refusing to wipe.')
            if any(path == item.directory or item.directory.is_relative_to(path)
                   or (item.id != service and path.is_relative_to(item.directory))
                   for item in installed.values()):
                raise ValueError('Service data overlaps an installation directory; refusing to wipe.')
    protected = (absolute_path(Path.home()), absolute_path(sys.prefix))
    for path in paths:
        reject_symlinks(path)
        if any(place == path or place.is_relative_to(path) for place in protected):
            raise ValueError(f'Data path contains the home or Python environment: {path}')
        if path.exists() and not (path.is_file() or path.is_dir()):
            raise ValueError(f'Data path is not a regular file or directory: {path}')
    if dodostack:
        if any(place == root or place.is_relative_to(root)
               for place in (absolute_path(Path.home()),)):
            raise ValueError('The workspace must not contain the home directory')
        # Delete external data first; retain the installation if that fails.
        paths = [path for path in paths if not path.is_relative_to(root)] + [root]
    unique = list(dict.fromkeys(paths))
    return [path for path in unique
            if not any(path != other and path.is_relative_to(other) for other in unique)]


def wipe(root, *, dodostack=False, dry_run=False, service=None):
    paths = wipe_paths(root, dodostack, service=service)
    with Progress('Wiping data' if not dry_run else 'Previewing wipe', len(paths),
                  heartbeat=False) as progress:
        for path in paths:
            reject_symlinks(path)
            if path.exists():
                print(f'{"Would delete" if dry_run else "Deleting"}: {path}', flush=True)
                if not dry_run:
                    if path.is_dir():
                        # rmtree removes child symlinks without following them.
                        shutil.rmtree(path)
                    else:
                        path.unlink()
            progress.advance()
            progress.render()


def main(argv=None):
    parser = argparse.ArgumentParser(description=(
        'Permanently delete all declared workspace/service data, configuration, keys '
        'and default backup.bak, including disabled services and configured external '
        'data paths. STOP the workspace and every standalone service first. '
        'Deletion starts immediately and cannot be rolled back.'))
    scope = parser.add_mutually_exclusive_group()
    scope.add_argument('--dodostack', action='store_true',
                        help='Also delete the entire DodoStack installation directory.')
    scope.add_argument('--service', metavar='ID',
                       help='Delete only this installed service’s declared data, configuration and keys; keep its source and shared data.')
    parser.add_argument('--dry-run', action='store_true',
                        help='Show the deletion plan without deleting anything.')
    args = parser.parse_args(argv)
    print('Offline wipe: the workspace and all services must be stopped.', flush=True)
    try:
        wipe(ROOT, dodostack=args.dodostack, dry_run=args.dry_run, service=args.service)
    except KeyboardInterrupt:
        print('\nWipe interrupted; completed deletions cannot be undone.', file=sys.stderr)
        return 130
    except (OSError, ValueError, ServiceConfigError) as exc:
        print(f'Wipe failed: {exc}; completed deletions cannot be undone.', file=sys.stderr)
        return 1
    print('Wipe preview complete.' if args.dry_run else 'Wipe complete.')
    return 0
