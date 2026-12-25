"""Validate and restore an offline DodoStack ZIP backup without starting apps."""
import argparse
from contextlib import closing
from io import StringIO
import json
import os
from pathlib import Path, PurePosixPath
from .file_access import remove_tree
import re
import sqlite3
import stat
import sys
import tempfile
import zipfile
import zlib

from dotenv import dotenv_values
from dotenv.parser import parse_stream

from dodo.services import discover_services

from dodo.data_backup import (ROOT, INDEX, FORMAT, configuration, specifications,
                           resolved_paths, reject_symlinks, is_sqlite, is_sidecar, absolute_path, destination,
                           Progress, FileProgress, copy_stream)


def validate_archive(archive, specs, *, skipped_services=None, installed_services=None):
    """Validate the entire namespace before creating or replacing any data."""
    members = {}
    for member in archive.infolist():
        name = member.filename
        clean = name[:-1] if member.is_dir() else name
        if (not clean or '\\' in name or ':' in name or '\x00' in name
                or PurePosixPath(clean).is_absolute()
                or any(part in {'', '.', '..'} for part in clean.split('/'))
                or clean in members):
            raise ValueError('Unsafe or duplicate path in backup')
        mode = member.external_attr >> 16
        kind = stat.S_IFMT(mode)
        if (kind not in {0, stat.S_IFREG, stat.S_IFDIR}
                or (kind == stat.S_IFDIR and not member.is_dir())
                or (kind == stat.S_IFREG and member.is_dir()) or member.flag_bits & 1):
            raise ValueError('Backup contains a link, special file or encrypted entry')
        members[clean] = member
    index = members.get(INDEX)
    if index is None or index.is_dir() or index.file_size > 1024 * 1024:
        raise ValueError('Not a DodoStack backup: missing or invalid index')
    try:
        metadata = json.loads(archive.read(index))
    except (ValueError, UnicodeError):
        raise ValueError('Invalid backup index') from None
    if (not isinstance(metadata, dict) or metadata.get('format') != FORMAT
            or type(metadata.get('version')) is not int or metadata['version'] not in {1, 2}
            or not isinstance(metadata.get('roots'), list)):
        raise ValueError('Unsupported backup format')
    entries = list(metadata['roots'])
    skipped_roots = set()
    skipped = set()
    if metadata['version'] == 1:
        # Legacy ZIPs used workspace-relative member names.
        legacy_paths = {entry.get('path') for entry in entries if isinstance(entry, dict)
                        and isinstance(entry.get('path'), str)}
        mapped = {}
        for name, spec in specs.items():
            target = spec.get('target_path', name)
            old = 'subsites/' + target.removeprefix('services/') if target.startswith('services/') else target
            # Preserve the locally configured destination; only ZIP member names
            # use the pre-Service-Store package directory.
            mapped[old if old in legacy_paths else target] = spec
        specs = mapped
        validation_specs = dict(specs)
        installed_packages = ({service.directory.name for service in installed_services.values()}
                              if installed_services is not None else
                              {spec['target_path'].split('/')[1] for spec in specs.values()
                               if spec.get('target_path', '').startswith('services/')})
        for entry in entries:
            if not isinstance(entry, dict) or not isinstance(entry.get('path'), str):
                continue  # The root validation below reports malformed entries.
            name = entry['path']
            parts = name.split('/')
            if (name not in specs and len(parts) >= 3 and parts[0] in {'services', 'subsites'}
                    and parts[1].isidentifier() and parts[1] not in installed_packages):
                skipped.add(parts[1])
                skipped_roots.add(name)
                validation_specs[name] = {'kind': entry.get('kind')}
    else:
        services = metadata.get('services')
        if not isinstance(services, dict):
            raise ValueError('Invalid backup services')
        known_services = (set(installed_services) if installed_services is not None else
                          {spec['service'] for spec in specs.values() if 'service' in spec})
        validation_specs = dict(specs)
        if any(not isinstance(entry, dict) or not isinstance(entry.get('path'), str)
               or entry['path'] not in specs
               or 'service' in specs[entry['path']] for entry in entries):
            raise ValueError('Service data must be grouped by service ID')
        for service_id, paths in services.items():
            if (not re.fullmatch(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?', service_id)
                    or not isinstance(paths, dict)):
                raise ValueError(f'Invalid backup service: {service_id}')
            missing = service_id not in known_services
            if missing:
                skipped.add(service_id)
            for relative, settings in paths.items():
                if (not isinstance(relative, str) or not relative.startswith('/')
                        or not isinstance(settings, dict) or set(settings) != {'kind', 'present'}):
                    raise ValueError(f'Invalid backup path for service {service_id}')
                name = f'services/{service_id}/{relative.removeprefix("/")}'
                if missing:
                    skipped_roots.add(name)
                    validation_specs[name] = {'kind': settings['kind']}
                elif name not in specs or specs[name].get('relative') != relative:
                    raise ValueError(f'Invalid backup path for service {service_id}')
                entries.append(dict(settings, path=name))
    roots = {}
    for entry in entries:
        if (not isinstance(entry, dict) or set(entry) != {'path', 'kind', 'present'}
                or not isinstance(entry['path'], str) or entry['path'] in roots
                or type(entry['present']) is not bool):
            raise ValueError('Invalid backup root')
        name = entry['path']
        if (not name or '\\' in name or ':' in name or '\x00' in name
                or any(part in {'', '.', '..'} for part in name.split('/'))
                or not isinstance(entry['kind'], str) or entry['kind'] not in {'file', 'directory', 'sqlite'}):
            raise ValueError('Invalid backup root')
        if name not in validation_specs or entry['kind'] != validation_specs[name]['kind']:
            raise ValueError(f'Backup path is not declared by this installation: {name}')
        roots[name] = entry
    if any(str(parent) in roots for name in roots for parent in PurePosixPath(name).parents):
        raise ValueError('Overlapping backup roots')
    grouped = {name: [] for name, entry in roots.items() if entry['present']}
    for name, member in members.items():
        if name == INDEX:
            continue
        owner = next((root for root in grouped if name == root or name.startswith(root + '/')), None)
        if owner is None:
            raise ValueError(f'Undeclared file in backup: {name}')
        directory = roots[owner]['kind'] == 'directory'
        if (not directory and (name != owner or member.is_dir())
                or directory and name == owner and not member.is_dir()):
            raise ValueError(f'Backup root has the wrong type: {owner}')
        grouped[owner].append(member)
        for parent in PurePosixPath(name).parents:
            if str(parent) in members and not members[str(parent)].is_dir():
                raise ValueError('Backup file is also used as a directory')
    for name, entries in grouped.items():
        if not entries:
            raise ValueError(f'Backup is missing its declared data: {name}')
    if skipped_services is not None:
        skipped_services.update(skipped)
    return {name: entries for name, entries in grouped.items() if name not in skipped_roots}, specs


def stage_root(archive, name, entries, spec, target, progress=None):
    reject_symlinks(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = Path(tempfile.mkdtemp(prefix='.dodo-restore-', dir=target.parent))
    payload = temporary / 'data'
    try:
        if spec['kind'] == 'directory':
            payload.mkdir(mode=0o700)
        directories = []
        files = []
        for member in entries:
            clean = member.filename.rstrip('/')
            relative = clean[len(name):].lstrip('/')
            output = payload / relative if relative else payload
            mode = (member.external_attr >> 16) & 0o777
            if member.is_dir():
                output.mkdir(parents=True, exist_ok=True, mode=0o700)
                directories.append((output, mode))
            else:
                output.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                if progress is not None:
                    progress.begin_file(member.file_size)
                with archive.open(member) as source, output.open('xb') as sink:
                    # Streaming reads check each member's CRC before any replacement.
                    copy_stream(source, sink, progress)
                if progress is not None:
                    progress.finish_file()
                output.chmod(mode or 0o600)
                files.append(output)
        if any(is_sidecar(path) for path in files):
            raise ValueError('Backup contains SQLite sidecars instead of a standalone snapshot')
        for output in files:
            if spec['kind'] == 'sqlite' or is_sqlite(output):
                if not is_sqlite(output):
                    raise ValueError(f'Backup database is not SQLite: {name}')
                with Progress('Checking restored database'), closing(
                        sqlite3.connect(output.as_uri() + '?mode=ro', uri=True)) as db:
                    if db.execute('PRAGMA quick_check').fetchone() != ('ok',):
                        raise ValueError(f'Backup database failed its integrity check: {name}')
        # Keep directories writable until extraction is finished.
        for folder, mode in sorted(directories, key=lambda item: len(item[0].parts), reverse=True):
            folder.chmod(mode or 0o700)
        return temporary, payload
    except BaseException:
        remove_tree(temporary)
        raise


def missing_tls_settings(root, archive, grouped, specs, config):
    """Recover missing TLS destinations without trusting archived absolute paths.

    Separate TLS members use a fixed local directory. Deduplicated TLS files
    must be identifiable inside a restored, available data directory. Explicit
    local settings retain the existing destination-consistency checks.
    """
    if '.env' not in grouped:
        return {}
    member = archive.getinfo('.env')
    if member.file_size > 1024 * 1024:
        raise ValueError('The backup .env file exceeds its size limit.')
    archived = dotenv_values(stream=StringIO(archive.read(member).decode('utf-8')), interpolate=False)
    relocated = {}
    for name, spec in specs.items():
        variable = spec.get('env')
        if not name.startswith('__tls__/') or config.get(variable) or variable in os.environ:
            continue
        if name in grouped:
            relocated[variable] = '.setup-tls/' + name.split('/')[-1]
        elif archived.get(variable):
            original = archived[variable].replace('\\', '/')
            candidates = []
            for owner, members in grouped.items():
                if specs[owner]['kind'] != 'directory':
                    continue
                for entry in members:
                    if not entry.is_dir() and (original == entry.filename or original.endswith('/' + entry.filename)):
                        target = destination(root, specs[owner], config) / entry.filename[len(owner) + 1:]
                        if target.is_relative_to(root):
                            candidates.append(target.relative_to(root).as_posix())
            if len(candidates) != 1:
                raise ValueError(f'Cannot locate a backed-up TLS file for {variable}; configure its destination before restoring.')
            relocated[variable] = candidates[0]
    return relocated


def rewrite_tls_settings(path, relocated):
    # Preserve other settings/comments, including multiline assignments. Remove
    # every old TLS assignment (also exported ones), then append the safe paths.
    content = path.read_bytes().decode('utf-8')
    newline = '\r\n' if '\r\n' in content else '\n'
    content = ''.join(binding.original.string for binding in parse_stream(StringIO(content))
                      if binding.key not in relocated)
    path.write_bytes((content.rstrip('\r\n') + newline + ''.join(
        f"{name}='{value.replace(chr(92), chr(92)*2).replace(chr(39), chr(92)+chr(39))}'{newline}"
        for name, value in relocated.items())).encode('utf-8'))


def restore_backup(root, source, config=None):
    root = Path(root).resolve()
    source = absolute_path(source)
    specs = specifications(root)
    check_configuration = config is None
    config = configuration(root) if config is None else config
    stages = {}
    changes = []
    retain_recovery = False
    try:
        with zipfile.ZipFile(source, 'r') as archive:
            with Progress('Validating backup index'):
                skipped = set()
                grouped, specs = validate_archive(archive, specs, skipped_services=skipped,
                                                  installed_services=discover_services(root / 'services'))
            for service in sorted(skipped):
                print(f'Skipping unavailable service data: {service}', file=sys.stderr)
            relocated = missing_tls_settings(root, archive, grouped, specs, config) if check_configuration else {}
            if relocated:
                config = {**config, **{name: str(root / value) for name, value in relocated.items()}}
            targets = resolved_paths(root, specs, config)
            file_count = sum(not entry.is_dir() for entries in grouped.values() for entry in entries)
            with FileProgress('Extracting files', file_count) as progress:
                for name in grouped:
                    target = targets[name]
                    if target is None:
                        raise ValueError(f'Configure {specs[name]["env"]} before restoring its file')
                    if source == target or source.is_relative_to(target):
                        raise ValueError('The backup archive must be outside all restored paths')
                    if target.exists() and (specs[name]['kind'] == 'directory') != target.is_dir():
                        raise ValueError(f'Restore destination has the wrong type: {name}')
                    stages[name] = stage_root(archive, name, grouped[name], specs[name], target, progress)
            if relocated:
                rewrite_tls_settings(stages['.env'][1], relocated)
        if check_configuration:
            # Restoring .env must not silently redirect the app away from restored data.
            env_names = ['.env'] + [name for name, spec in specs.items()
                                   if spec.get('service') == 'dodotv' and spec['relative'] == '/.env']
            files = [stages[name][1] if name in stages else destination(root, specs[name], {})
                     for name in env_names]
            archived_config = configuration(root, files)
            for variable, value in relocated.items():
                if archived_config.get(variable) == value:
                    archived_config[variable] = str(root / value)
            restored_targets = resolved_paths(root, specs, archived_config)
            for name in grouped:
                if restored_targets[name] != targets[name]:
                    raise ValueError(f'Archived settings change the destination of {name}; '
                                     f'set {specs[name].get("env", "its configuration")} explicitly before restoring')
        try:
            with Progress('Installing data roots', len(stages), heartbeat=False) as installing:
                for name, (temporary, payload) in stages.items():
                    target = targets[name]
                    reject_symlinks(target)
                    previous = temporary / 'previous'
                    if target.exists():
                        os.replace(target, previous)
                        changes.append((previous, target))
                    # Old WAL/journal files must never be replayed onto a restored DB.
                    if payload.is_file() and is_sqlite(payload):
                        for suffix in ('-wal', '-shm', '-journal'):
                            sidecar = target.with_name(target.name + suffix)
                            reject_symlinks(sidecar)
                            if sidecar.exists():
                                if not sidecar.is_file():
                                    raise ValueError(f'Invalid SQLite sidecar: {sidecar}')
                                saved = temporary / ('previous' + suffix)
                                os.replace(sidecar, saved)
                                changes.append((saved, sidecar))
                    os.replace(payload, target)
                    changes.append((target, payload))
                    installing.advance()
                    installing.render()
        except BaseException:
            # Reverse every completed rename, including removals of stale sidecars.
            try:
                with Progress('Rolling back data roots', len(changes), heartbeat=False) as rollback:
                    for current, original in reversed(changes):
                        os.replace(current, original)
                        rollback.advance()
                        rollback.render()
            except OSError as exc:
                retain_recovery = True
                locations = ', '.join(str(item[0]) for item in stages.values())
                raise ValueError(f'Restore rollback failed; recovery files retained at: {locations}') from exc
            raise
    except (zlib.error, EOFError, NotImplementedError) as exc:
        raise ValueError('Backup contains corrupt or unsupported compressed data') from exc
    finally:
        if not retain_recovery:
            for temporary, _ in stages.values():
                remove_tree(temporary)
    return len(stages)


def main(argv=None):
    parser = argparse.ArgumentParser(description=(
        'Restore DodoStack data from a ZIP backup. STOP the workspace and every '
        'standalone service first. Present backup roots replace their current contents. '
        'Missing roots are left unchanged; data for unavailable services is skipped. Only restore trusted backups.'))
    parser.add_argument('backup', nargs='?', type=Path, default=Path('backup.bak'),
                        help='Backup file (default: backup.bak).')
    args = parser.parse_args(argv)
    print('Offline restore: the workspace and all services must be stopped.', flush=True)
    try:
        count = restore_backup(ROOT, args.backup)
    except KeyboardInterrupt:
        print('\nRestore interrupted; completed replacements were rolled back.', file=sys.stderr)
        return 130
    except (OSError, ValueError, sqlite3.Error, zipfile.BadZipFile, RuntimeError) as exc:
        print(f'Restore failed: {exc}', file=sys.stderr)
        return 1
    print(f'Restored {count} data locations from {args.backup}.')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
