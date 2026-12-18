"""Explicit offline deletion of manifest-declared data and optionally the checkout."""
import argparse
from pathlib import Path
import shutil
import sys

from dodo.data_backup import (
    ROOT, absolute_path, configuration, specifications, resolved_paths, reject_symlinks,
)
from dodo.cleanup import Progress


def wipe_paths(root, dodostack=False):
    """Resolve and validate the complete deletion plan before deleting anything."""
    root = absolute_path(root)
    reject_symlinks(root)
    specs = specifications(root)
    targets = resolved_paths(root, specs, configuration(root))
    paths = []
    for name, spec in specs.items():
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
    paths.append(root / 'backup.bak')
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


def wipe(root, *, dodostack=False, dry_run=False):
    paths = wipe_paths(root, dodostack)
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
    parser.add_argument('--dodostack', action='store_true',
                        help='Also delete the entire DodoStack installation directory.')
    parser.add_argument('--dry-run', action='store_true',
                        help='Show the deletion plan without deleting anything.')
    args = parser.parse_args(argv)
    print('Offline wipe: the workspace and all services must be stopped.', flush=True)
    try:
        wipe(ROOT, dodostack=args.dodostack, dry_run=args.dry_run)
    except KeyboardInterrupt:
        print('\nWipe interrupted; completed deletions cannot be undone.', file=sys.stderr)
        return 130
    except (OSError, ValueError) as exc:
        print(f'Wipe failed: {exc}; completed deletions cannot be undone.', file=sys.stderr)
        return 1
    print('Wipe preview complete.' if args.dry_run else 'Wipe complete.')
    return 0
