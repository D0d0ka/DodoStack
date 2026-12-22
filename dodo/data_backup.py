"""Offline, manifest-driven DodoStack data backup. No application is imported.

Stop the workspace and every standalone service before running backup, restore or wipe.
The ZIP contains data/configuration, not source code or the Python environment.
"""
import argparse
from contextlib import closing
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sqlite3
import stat
import sys
import tempfile
import zipfile

from dotenv import load_dotenv
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError

from dodo.services import discover_services
from dodo.cleanup import Progress

ROOT = Path(__file__).resolve().parent.parent
INDEX = '__dodostack_backup__.json'
FORMAT = 'dodostack-data-backup'
SQLITE_HEADER = b'SQLite format 3\x00'
SHARED_PATHS = [
    {'path': '.env', 'kind': 'file'},
    {'path': 'instance', 'kind': 'directory'},
]
TLS_PATHS = [
    {'path': '__tls__/certificate.pem', 'kind': 'file', 'env': 'DODO_TLS_CERT_FILE'},
    {'path': '__tls__/private-key.pem', 'kind': 'file', 'env': 'DODO_TLS_KEY_FILE'},
]


class FileProgress(Progress):
    """One bar for file counts, with byte progress for the active file."""

    def __init__(self, label, total):
        super().__init__(label, total, heartbeat=False)
        self.phase = label
        self.file_size = None
        self.file_bytes = 0

    def render(self, status=None, force=False):
        self.label = self.phase
        if self.file_size is not None:
            fraction = min(self.file_bytes / self.file_size, 1) if self.file_size else 1
            self.label += (f' | file {self.done + 1}/{self.total}: '
                           f'{self.file_bytes / 1048576:.1f}/{self.file_size / 1048576:.1f} MiB '
                           f'({fraction:.0%})')
        super().render(status, force)

    def begin_file(self, size):
        self.file_size, self.file_bytes = size, 0
        self.render()

    def advance_bytes(self, amount):
        self.file_bytes += amount
        self.render()

    def finish_file(self):
        self.file_size = None
        self.advance()
        self.render()


def copy_stream(source, sink, progress):
    while chunk := source.read(1024 * 1024):
        sink.write(chunk)
        if progress is not None:
            progress.advance_bytes(len(chunk))


def write_file(archive, path, name, progress):
    info = zipfile.ZipInfo.from_file(path, name)
    info.compress_type = archive.compression
    # ZipInfo's per-member compression setting (also used by ZipFile.write).
    info._compresslevel = archive.compresslevel
    progress.begin_file(info.file_size)
    with path.open('rb') as source, archive.open(info, 'w', force_zip64=True) as sink:
        copy_stream(source, sink, progress)
    progress.finish_file()


def absolute_path(path):
    path = Path(os.path.abspath(path))
    # macOS exposes standard temporary paths through system-owned aliases.
    if sys.platform == 'darwin':
        for alias in (Path('/tmp'), Path('/var'), Path('/etc')):
            if path.is_relative_to(alias) and alias.is_symlink() and alias.resolve() == Path('/private') / alias.name:
                return alias.resolve() / path.relative_to(alias)
    return path


def configuration(root, env_files=None):
    """Use exactly the same environment precedence as workspace/TV startup."""
    original = dict(os.environ)
    try:
        if env_files is None:
            tv = discover_services(root / 'services').get('dodotv')
            env_files = [root / '.env'] + ([tv.directory / '.env'] if tv else [])
        for path in env_files:
            load_dotenv(path)
        return dict(os.environ)
    finally:
        os.environ.clear()
        os.environ.update(original)


def specifications(root):
    specs = {item['path']: dict(item) for item in SHARED_PATHS + TLS_PATHS}
    for service in discover_services(root / 'services').values():
        if service.backup is None:
            raise ValueError(f'{service.id}: service.json has no backup description')
        for item in service.backup['paths']:
            relative = item['path'].removeprefix('/')
            name = f'services/{service.id}/{relative}'
            spec = dict(item, path=name, service=service.id, relative='/' + relative,
                        target_path=(service.directory.relative_to(root) / relative).as_posix())
            previous = specs.setdefault(name, spec)
            if previous != spec:
                raise ValueError(f'Conflicting backup definitions: {name}')
    names = sorted(specs)
    for index, name in enumerate(names):
        if any(other.startswith(name + '/') for other in names[index + 1:]):
            raise ValueError(f'Overlapping backup paths: {name}')
    return specs


def destination(root, spec, config):
    local_path = root / spec.get('target_path', spec['path'])
    value = config.get(spec.get('env', ''), '')
    if spec['path'].startswith('__tls__/') and not value:
        return None
    if not value:
        return local_path
    if spec['kind'] == 'sqlite':
        try:
            url = make_url(value)
        except ArgumentError:
            raise ValueError(f'{spec["env"]} is not a valid SQLite URL') from None
        if (url.drivername not in {'sqlite', 'sqlite+pysqlite'} or not url.database
                or url.database == ':memory:' or url.query):
            raise ValueError(f'{spec["env"]} must use a file-based SQLite database without URI options')
        # Relative SQLAlchemy SQLite names are relative to the service instance.
        return absolute_path(local_path.parent / url.database)
    # UPLOAD_FOLDER and TLS paths are relative to the command's working directory.
    return absolute_path(value)


def reject_symlinks(path):
    """Never traverse a symlink, including in a parent of a declared root."""
    for parent in (path, *path.parents):
        try:
            info = parent.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x400:
            raise ValueError(f'Symbolic links are not supported: {path}')


def resolved_paths(root, specs, config):
    result = {}
    for name, spec in specs.items():
        target = destination(root, spec, config)
        if target is not None:
            target = absolute_path(target)
            reject_symlinks(target)
            if target == root or root.is_relative_to(target):
                raise ValueError(f'Backup path must not contain the workspace: {name}')
        result[name] = target
    populated = [(name, path) for name, path in result.items() if path is not None]
    # TLS files already covered by a declared data directory need no second copy.
    for name, path in populated:
        if name.startswith('__tls__/') and any(
                other_name != name and specs[other_name]['kind'] == 'directory'
                and path.is_relative_to(other) for other_name, other in populated):
            result[name] = None
    populated = [(name, path) for name, path in result.items() if path is not None]
    for index, (name, path) in enumerate(populated):
        for other_name, other in populated[index + 1:]:
            if path == other or path.is_relative_to(other) or other.is_relative_to(path):
                raise ValueError(f'Configured backup paths overlap: {name}, {other_name}')
    return result


def is_sqlite(path):
    with path.open('rb') as source:
        return source.read(16) == SQLITE_HEADER


def is_sidecar(path):
    for suffix in ('-wal', '-shm', '-journal'):
        if path.name.endswith(suffix):
            database = path.with_name(path.name[:-len(suffix)])
            if database.is_file() and is_sqlite(database):
                return True
    return False


def members(path, name):
    """Stream regular files and empty directories; reject special file types."""
    reject_symlinks(path)
    if '\\' in name or ':' in name or '\x00' in name:
        raise ValueError(f'Unsupported backup filename: {name}')
    mode = path.stat().st_mode
    if stat.S_ISDIR(mode):
        yield path, name + '/', True
        for child in sorted(path.iterdir()):
            yield from members(child, name + '/' + child.name)
    elif stat.S_ISREG(mode):
        if not is_sidecar(path):
            yield path, name, False
    else:
        raise ValueError(f'Backup path is not a regular file or directory: {path}')


def add_file(archive, path, name, kind, temporary, progress):
    if not is_sqlite(path):
        if kind == 'sqlite':
            raise ValueError(f'Not a SQLite database: {name}')
        write_file(archive, path, name, progress)
        return
    snapshot = temporary / 'snapshot.sqlite3'
    # SQLite's backup API includes committed WAL data without copying sidecars.
    with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)) as source:
        with closing(sqlite3.connect(snapshot)) as target:
            with Progress('SQLite snapshot', heartbeat=False) as database_progress:
                def copied(status, remaining, total):
                    database_progress.total = total if total > 0 else None
                    database_progress.done = max(0, total - remaining)
                    database_progress.render()
                source.backup(target, pages=256, progress=copied)
            with Progress('Checking SQLite snapshot'):
                if target.execute('PRAGMA quick_check').fetchone() != ('ok',):
                    raise ValueError(f'SQLite integrity check failed: {name}')
    snapshot.chmod(stat.S_IMODE(path.stat().st_mode) & 0o777)
    write_file(archive, snapshot, name, progress)
    snapshot.unlink()


def create_backup(root, output, ziplevel=9, config=None):
    root = Path(root).resolve()
    output = absolute_path(output)
    if type(ziplevel) is not int or not 0 <= ziplevel <= 9:
        raise ValueError('ZIP compression level must be between 0 and 9')
    specs = specifications(root)
    targets = resolved_paths(root, specs, configuration(root) if config is None else config)
    reject_symlinks(output)
    for path in targets.values():
        if path is not None and (output == path or output.is_relative_to(path)):
            raise ValueError('The output archive must be outside all backed-up paths')
    output.parent.mkdir(parents=True, exist_ok=True)
    index = {'format': FORMAT, 'version': 2,
             'created_at': datetime.now(timezone.utc).isoformat(), 'roots': [], 'services': {}}
    selected = []
    with Progress('Scanning backup files') as scanning:
        for name, spec in specs.items():
            path = targets[name]
            present = path is not None and path.exists()
            entry = {'kind': spec['kind'], 'present': present}
            if 'service' in spec:
                index['services'].setdefault(spec['service'], {})[spec['relative']] = entry
            else:
                index['roots'].append(dict(entry, path=name))
            if not present:
                continue
            if (spec['kind'] == 'directory') != path.is_dir():
                raise ValueError(f'Wrong backup path type: {name}')
            for source, member, directory in members(path, name):
                selected.append((source, member, directory, spec['kind']))
                if not directory:
                    scanning.advance()
                    scanning.label = f'Scanning backup files: {scanning.done} found'
    count = sum(not directory for _, _, directory, _ in selected)
    # Same-filesystem replacement leaves an existing backup intact on failure.
    with tempfile.TemporaryDirectory(prefix='.dodo-backup-', dir=output.parent) as temp:
        temporary = Path(temp)
        candidate = temporary / 'backup.zip'
        with zipfile.ZipFile(candidate, 'w', compression=zipfile.ZIP_DEFLATED,
                             compresslevel=ziplevel, allowZip64=True) as archive:
            with FileProgress('Packing files', count) as progress:
                for source, member, directory, kind in selected:
                    if directory:
                        archive.write(source, member)
                    else:
                        add_file(archive, source, member, kind, temporary, progress)
            archive.writestr(INDEX, json.dumps(index, ensure_ascii=False, indent=2))
        candidate.chmod(0o600)
        os.replace(candidate, output)
    return count


def main(argv=None):
    parser = argparse.ArgumentParser(description=(
        'Back up DodoStack data, configuration and keys as ZIP. '
        'STOP the workspace and all standalone services first. '
        'The backup contains secrets and is not encrypted.'))
    parser.add_argument('--ziplevel', type=int, choices=range(10), default=9,
                        help='ZIP DEFLATE compression level, 0–9 (default: 9).')
    parser.add_argument('--output', type=Path, default=Path('backup.bak'),
                        help='Output archive (default: backup.bak).')
    args = parser.parse_args(argv)
    print('Offline backup: the workspace and all services must be stopped.', flush=True)
    try:
        count = create_backup(ROOT, args.output, args.ziplevel)
    except KeyboardInterrupt:
        print('\nBackup interrupted; the previous archive is unchanged.', file=sys.stderr)
        return 130
    except (OSError, ValueError, sqlite3.Error, zipfile.BadZipFile) as exc:
        print(f'Backup failed: {exc}', file=sys.stderr)
        return 1
    print(f'Backup created: {args.output} ({count} files, ZIP level {args.ziplevel}).')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
