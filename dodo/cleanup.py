"""Offline cleanup primitives. Never import applications or initialize databases."""
import argparse
from contextlib import contextmanager, closing
from dataclasses import dataclass, field
import os
from pathlib import Path
import signal
import sqlite3
import stat
import sys
from threading import Event, Thread
import time


class Progress:
    """Counted bars where totals are known, heartbeat bars for opaque SQLite work."""

    def __init__(self, label, total=None, *, cancel=None, heartbeat=True):
        self.label, self.total = label, total
        self.done = 0
        self.cancel = cancel
        self.heartbeat = heartbeat
        self.stopped = Event()
        self.started = time.monotonic()
        self.last_render = 0
        self.stream = sys.stderr
        self.tty = self.stream.isatty()
        self.thread = None

    def render(self, status=None, force=False):
        now = time.monotonic()
        if not force and now - self.last_render < (0.15 if self.tty else 2):
            return
        self.last_render = now
        elapsed = now - self.started
        if self.total is None:
            position = int(elapsed * 4) % 18
            bar = ' ' * position + '==>' + ' ' * (17 - position)
            detail = 'working; total unknown'
        else:
            fraction = min(self.done / self.total, 1) if self.total else 1
            filled = int(20 * fraction)
            bar = '#' * filled + '-' * (20 - filled)
            detail = f'{self.done}/{self.total} ({fraction:.0%})'
        state = (status + ('; ' + detail if self.total is not None else '')) if status else detail
        text = f'  {self.label} [{bar}] {state} | {elapsed:.1f}s'
        if self.tty:
            self.stream.write('\r\033[2K' + text + ('\n' if status else ''))
        else:
            self.stream.write(text + '\n')
        self.stream.flush()

    def check_cancel(self):
        if self.cancel is not None and self.cancel.is_set():
            raise KeyboardInterrupt

    def advance(self, amount=1):
        self.check_cancel()
        self.done += amount

    def _heartbeat(self):
        while not self.stopped.wait(0.2):
            self.render()

    def __enter__(self):
        self.check_cancel()
        self.render(force=True)
        if self.heartbeat:
            self.thread = Thread(target=self._heartbeat, daemon=True)
            self.thread.start()
        return self

    def __exit__(self, exc_type, exc, traceback):
        self.stopped.set()
        if self.thread is not None:
            self.thread.join()
        cancelled = exc_type is KeyboardInterrupt or (self.cancel is not None and self.cancel.is_set())
        if exc_type is None and not cancelled and self.total is not None:
            self.done = self.total
        status = 'interrupted' if cancelled else 'failed' if exc_type else 'done'
        self.render(status, force=True)


@dataclass
class Cleanup:
    apply: bool = False
    now: float | None = None
    files: int = 0
    bytes: int = 0
    rows: int = 0
    removed: set[Path] = field(default_factory=set, repr=False)
    cancelled: Event = field(default_factory=Event, repr=False)

    def __post_init__(self):
        if self.now is None:
            self.now = time.time()

    @property
    def cutoff(self):
        return self.now - 48 * 3600

    def check_cancel(self):
        if self.cancelled.is_set():
            raise KeyboardInterrupt

    def progress(self, label, total=None):
        return Progress(label, total, cancel=self.cancelled)

    def remove(self, path):
        """Only old regular files; never follow symlinks or traverse their parents."""
        self.check_cancel()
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
        categories = tuple(categories)

        def walk_files():
            for category in categories:
                folder = root / category
                if has_symlink(folder) or not folder.is_dir():
                    continue
                for parent, directories, files in os.walk(folder, followlinks=False):
                    self.check_cancel()
                    directories[:] = sorted(d for d in directories if not (Path(parent) / d).is_symlink())
                    for name in sorted(files):
                        yield Path(parent) / name

        with self.progress('Counting upload files'):
            total = 0
            for path in walk_files():
                self.check_cancel()
                total += 1
        with self.progress('Checking upload files', total) as progress:
            for path in walk_files():
                relative = path.relative_to(root).as_posix()
                if relative not in keep and not any(
                        relative == p or relative.startswith(p.rstrip('/') + '/') for p in protected):
                    self.remove(path)
                progress.advance()

    def compact(self, db):
        self.check_cancel()
        unused = db.execute('PRAGMA freelist_count').fetchone()[0]
        page_size = db.execute('PRAGMA page_size').fetchone()[0]
        print(f'  SQLite reusable space: {unused * page_size} bytes')
        if self.apply and unused:
            with self.progress('SQLite VACUUM'):
                db.execute('VACUUM')
                self.check_cancel()
        else:
            with self.progress('SQLite space check', 1) as progress:
                progress.advance()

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
        # A Python callback lets SIGINT be handled during long SQLite statements.
        db.set_progress_handler(lambda: int(cleanup.cancelled.is_set()), 10000)
        try:
            with cleanup.progress('Opening database'):
                db.execute('BEGIN IMMEDIATE' if cleanup.apply else 'BEGIN')
            yield db
            cleanup.check_cancel()
            if cleanup.apply:
                db.commit()
            else:
                db.rollback()
            cleanup.compact(db)
        except BaseException:
            db.set_progress_handler(None, 0)
            db.rollback()
            raise


def references(db, fields, cleanup=None):
    """Require every known reference column; unknown/incomplete schemas fail closed."""
    result = set()
    cleanup = cleanup or Cleanup()
    with cleanup.progress('Reading file references', sum(map(len, fields.values()))) as progress:
        for table, columns in fields.items():
            # SQLite treats unknown quoted identifiers as strings in some contexts.
            present = {row['name'] for row in db.execute(f'PRAGMA table_info("{table}")')}
            if not set(columns) <= present:
                raise ValueError(f'Unsupported cleanup schema: {table}')
            for column in columns:
                for row in db.execute(f'SELECT "{column}" FROM "{table}"'):
                    cleanup.check_cancel()
                    if row[0]:
                        result.add(row[0])
                progress.advance()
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
    print(description + (' [APPLY; workspace must be stopped]' if args.apply else ' [DRY RUN]'), flush=True)
    cleanup = Cleanup(apply=args.apply)
    previous_handler = signal.getsignal(signal.SIGINT)
    signal.signal(signal.SIGINT, lambda signum, frame: cleanup.cancelled.set())
    try:
        callback(cleanup)
        cleanup.check_cancel()
        cleanup.report()
    except KeyboardInterrupt:
        print('  Cleanup interrupted. It can be run again safely.', flush=True)
        return 130
    except (OSError, sqlite3.Error, ValueError) as exc:
        if cleanup.cancelled.is_set():
            print('  Cleanup interrupted. It can be run again safely.', flush=True)
            return 130
        print(f'  Cleanup failed: {exc}')
        return 1
    finally:
        signal.signal(signal.SIGINT, previous_handler)
    return 0
