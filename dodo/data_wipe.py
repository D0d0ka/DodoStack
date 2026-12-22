"""Explicit offline deletion of manifest-declared data and optionally the checkout."""
import argparse
import os
from pathlib import Path
import shutil
from .file_access import remove_tree
import sys
import tempfile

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
    if service is not None:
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
            if not (path.suffix.lower() == '.bak' and not path.is_dir())
            if not any(path != other and path.is_relative_to(other) for other in unique)]


def backups_in(paths):
    """Find backups before mutations; never follow directory symlinks."""
    backups = []

    def scan_error(error):
        raise error

    for path in paths:
        if path.is_dir():
            for directory, _, filenames in os.walk(path, onerror=scan_error, followlinks=False):
                for name in sorted(filenames):
                    if Path(name).suffix.lower() == '.bak':
                        source = Path(directory) / name
                        reject_symlinks(source)
                        if not source.is_file():
                            raise ValueError(f'Backup is not a regular file: {source}')
                        backups.append(source)
    return backups


def preserve_backups(paths, *, backup_dir=None, dry_run=False):
    backups = backups_in(paths)
    if not backups:
        return
    for source in backups:
        print(f'{"Would preserve" if dry_run else "Preserving backup"}: {source}', flush=True)
    if dry_run:
        return
    if backup_dir is None:
        try:
            backup_dir = input('Move .bak files to directory (blank cancels wipe): ').strip()
        except EOFError:
            raise ValueError('Backup destination required; use --backup-dir') from None
        if not backup_dir:
            raise ValueError('Wipe cancelled; no files deleted')
    directory = absolute_path(Path(backup_dir).expanduser())
    reject_symlinks(directory)
    if any(directory == path or directory.is_relative_to(path) for path in paths):
        raise ValueError('Backup destination must be outside every deletion path')
    directory.mkdir(parents=True, exist_ok=True)
    # A private, unique directory prevents overwriting any existing backups.
    saved = Path(tempfile.mkdtemp(prefix='dodo-wipe-backups-', dir=directory))
    print(f'Backup destination: {saved}', flush=True)
    for index, source in enumerate(backups, 1):
        target = saved / str(index) / source.name
        target.parent.mkdir()
        reject_symlinks(source)
        shutil.move(str(source), str(target))
        print(f'Moved: {source} -> {target}', flush=True)


def wipe(root, *, dodostack=False, dry_run=False, service=None, backup_dir=None):
    paths = wipe_paths(root, dodostack, service=service)
    # Complete preservation before the first deletion, including external paths.
    preserve_backups(paths, backup_dir=backup_dir, dry_run=dry_run)
    with Progress('Wiping data' if not dry_run else 'Previewing wipe', len(paths),
                  heartbeat=False) as progress:
        for path in paths:
            reject_symlinks(path)
            if path.exists():
                print(f'{"Would delete" if dry_run else "Deleting"}: {path}', flush=True)
                if not dry_run:
                    if path.is_dir():
                        # rmtree removes child symlinks without following them.
                        remove_tree(path)
                    else:
                        path.unlink()
            progress.advance()
            progress.render()


def main(argv=None):
    parser = argparse.ArgumentParser(description=(
        'Permanently delete all declared workspace/service data, configuration, keys '
        '(preserving .bak files), including disabled services and configured external '
        'data paths. STOP the workspace and every standalone service first. '
        'Backups inside deletion paths must be moved first; prompts for a destination '
        'unless --backup-dir is supplied. Deletion cannot be rolled back.'))
    scope = parser.add_mutually_exclusive_group()
    scope.add_argument('--dodostack', action='store_true',
                        help='Also delete the entire DodoStack installation directory.')
    scope.add_argument('--service', metavar='ID',
                       help='Delete only this installed service’s declared data, configuration and keys; keep its source and shared data.')
    parser.add_argument('--dry-run', action='store_true',
                        help='Show the deletion plan without deleting anything.')
    parser.add_argument('--backup-dir', metavar='DIRECTORY',
                        help='Move .bak files out of deletion paths into a unique folder here before wiping.')
    args = parser.parse_args(argv)
    print('Offline wipe: the workspace and all services must be stopped.', flush=True)
    try:
        wipe(ROOT, dodostack=args.dodostack, dry_run=args.dry_run, service=args.service,
             backup_dir=args.backup_dir)
    except KeyboardInterrupt:
        print('\nWipe interrupted; completed deletions cannot be undone.', file=sys.stderr)
        return 130
    except (OSError, ValueError, ServiceConfigError) as exc:
        print(f'Wipe failed: {exc}; completed deletions cannot be undone.', file=sys.stderr)
        return 1
    print('Wipe preview complete.' if args.dry_run else 'Wipe complete.')
    return 0
