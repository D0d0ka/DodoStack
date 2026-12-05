"""Offline cleanup primitives. Never import applications or initialize databases."""
import argparse
from contextlib import contextmanager, closing
from dataclasses import dataclass, field
import os
from pathlib import Path
import sqlite3
import stat
import time


@dataclass
class Cleanup:
    apply: bool = False
    now: float | None = None
    files: int = 0
    bytes: int = 0
    rows: int = 0
    removed: set[Path] = field(default_factory=set, repr=False)

    def __post_init__(self):
        if self.now is None:
            self.now = time.time()

    @property
    def cutoff(self):
        return self.now - 48 * 3600

    def remove(self, path):
        """Only old regular files; never follow symlinks or traverse their parents."""
        path = Path(path).absolute()
        if has_symlink(path):
            return False
        try:
            info = path.lstat()
        except FileNotFoundError:
            return True
        if not stat.S_ISREG(info.st_mode) or info.st_mtime >= self.cutoff:
            return False
        if self.apply:
            path.unlink()
        self.removed.add(path)
        self.files += 1
        self.bytes += info.st_size
        return True

    def sweep(self, root, references, categories, protected=()):
        root = Path(root).absolute()
        if has_symlink(root):
            raise ValueError('Refusing a symlinked upload root')
        # Normalize references conservatively, including legacy leading slashes.
        keep = {os.path.normpath(str(value).replace('\\', '/').lstrip('/'))
                for value in references if value}
        protected = tuple(protected)
        for category in categories:
            folder = root / category
            if has_symlink(folder) or not folder.is_dir():
                continue
            for parent, directories, files in os.walk(folder, followlinks=False):
                directories[:] = sorted(d for d in directories if not (Path(parent) / d).is_symlink())
                for name in sorted(files):
                    path = Path(parent) / name
                    relative = path.relative_to(root).as_posix()
                    if relative not in keep and not any(
                            relative == p or relative.startswith(p.rstrip('/') + '/') for p in protected):
                        self.remove(path)

    def compact(self, db):
        unused = db.execute('PRAGMA freelist_count').fetchone()[0]
        page_size = db.execute('PRAGMA page_size').fetchone()[0]
        print(f'  SQLite reusable space: {unused * page_size} bytes')
        if self.apply and unused:
            db.execute('VACUUM')

    def report(self):
        action = 'Removed' if self.apply else 'Would remove'
        print(f'  {action}: {self.files} files, {self.bytes} bytes, {self.rows} metadata rows')


def has_symlink(path):
    path = Path(path).absolute()
    return any(p.is_symlink() for p in (path, *path.parents))


@contextmanager
def database(path, cleanup):
    path = Path(path).absolute()
    if has_symlink(path):
        raise ValueError('Refusing a symlinked database path')
    if not path.exists():
        print('  Database absent; skipped (no files examined).')
        yield None
        return
    mode = 'rw' if cleanup.apply else 'ro'
    with closing(sqlite3.connect(path.as_uri() + '?mode=' + mode, uri=True, timeout=5)) as db:
        db.row_factory = sqlite3.Row
        try:
            db.execute('BEGIN IMMEDIATE' if cleanup.apply else 'BEGIN')
            yield db
            if cleanup.apply:
                db.commit()
            else:
                db.rollback()
            cleanup.compact(db)
        except BaseException:
            db.rollback()
            raise


def references(db, fields):
    """Require every known reference column; unknown/incomplete schemas fail closed."""
    result = set()
    for table, columns in fields.items():
        # SQLite treats unknown quoted identifiers as strings in some contexts.
        present = {row['name'] for row in db.execute(f'PRAGMA table_info("{table}")')}
        if not set(columns) <= present:
            raise ValueError(f'Unsupported cleanup schema: {table}')
        for column in columns:
            result.update(row[0] for row in db.execute(f'SELECT "{column}" FROM "{table}"') if row[0])
    return result


def compact_only(path, cleanup):
    with database(path, cleanup):
        pass


def parser(description):
    result = argparse.ArgumentParser(description=description)
    mode = result.add_mutually_exclusive_group()
    mode.add_argument('--apply', action='store_true', help='Delete disposable data; stop the workspace first.')
    mode.add_argument('--dry-run', action='store_true', help='Preview only (the default).')
    return result


def main(callback, description):
    args = parser(description).parse_args()
    print(description + (' [APPLY; workspace must be stopped]' if args.apply else ' [DRY RUN]'))
    cleanup = Cleanup(apply=args.apply)
    try:
        callback(cleanup)
        cleanup.report()
    except (OSError, sqlite3.Error, ValueError) as exc:
        print(f'  Cleanup failed: {exc}')
        return 1
    return 0
