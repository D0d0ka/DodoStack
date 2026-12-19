"""Descriptor-relative source access; agent paths never reach runtime storage."""
from contextlib import contextmanager
import difflib
import hashlib
import os
from pathlib import Path, PurePosixPath
import stat

from dodo.services import discover_services
from dodo.servicestore import source_files
from .models import Problem

MAX_FILE = 512 * 1024
MAX_SOURCE = 40 * 1024 * 1024
TEXT_EXTENSIONS = {'.py', '.md', '.txt', '.json', '.js', '.cjs', '.mjs', '.css', '.html', '.svg',
                   '.toml', '.yaml', '.yml', '.ini', '.cfg', '.sql', '.sh', '.gitignore', '.csv'}
ASSET_EXTENSIONS = {'.png', '.jpg', '.jpeg', '.gif', '.webp', '.ico', '.woff', '.woff2'}
BLOCKED = {'.git', '.venv', 'venv', 'instance', 'credentials', 'uploads', '__pycache__', 'node_modules',
           'apis.txt', 'settings.json', 'secrets', '.ssh', '.aws', '.codex', '.agents', '.cache',
           '.pytest_cache', '.mypy_cache', 'build', 'dist', 'data', 'usericons', 'chaticons', 'postpictures'}


def parts(path):
    if (not isinstance(path, str) or not path or len(path) > 400 or '\\' in path or '\x00' in path
            or path.startswith('/') or any(p in {'', '.', '..'} for p in path.split('/'))):
        raise Problem('Use a normalized relative source path.')
    values = PurePosixPath(path).parts
    if any(p in BLOCKED or (p.startswith('.') and p not in {'.env.example', '.gitignore'}) for p in values):
        raise Problem('Runtime data and hidden paths are outside the agent boundary.')
    name = values[-1].lower()
    if (Path(name).suffix not in TEXT_EXTENSIONS | ASSET_EXTENSIONS
            and name not in {'.env.example', '.gitignore', 'dockerfile', 'license'}):
        raise Problem('This is not an allowed source or application asset type.')
    if any(marker in name for marker in ('secret', 'credential', 'private-key', 'private_key', 'token-store')):
        raise Problem('Credential files are outside the agent boundary.')
    return values


class SourceTree:
    def __init__(self, root):
        self.root = Path(root).absolute()

    @contextmanager
    def parent(self, path, *, create=False):
        values = parts(path)
        # Open each component from / with O_NOFOLLOW, including the trusted root.
        # This also rejects replaced ancestor directories and hard-linked files.
        descriptor = os.open('/', os.O_RDONLY | os.O_DIRECTORY)
        try:
            for name in (*self.root.parts[1:], *values[:-1]):
                if create:
                    try:
                        os.mkdir(name, mode=0o700, dir_fd=descriptor)
                    except FileExistsError:
                        pass
                child = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=descriptor)
                os.close(descriptor)
                descriptor = child
            yield descriptor, values[-1]
        except (OSError, ValueError):
            raise Problem('Source path is unavailable or contains a link.') from None
        finally:
            os.close(descriptor)

    def read(self, path, *, maximum=MAX_FILE):
        with self.parent(path) as (directory, name):
            descriptor = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
            with os.fdopen(descriptor, 'rb') as stream:
                info = os.fstat(stream.fileno())
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > maximum:
                    raise Problem('Only bounded, regular, unlinked source files may be read.')
                return stream.read(maximum + 1)

    def existing(self, path):
        try:
            return self.read(path)
        except Problem:
            # Distinguish absence from a protected existing file; never treat a
            # symlink or unreadable destination as a nonexistent revision.
            with self.parent(path) as (directory, name):
                try:
                    os.stat(name, dir_fd=directory, follow_symlinks=False)
                except FileNotFoundError:
                    return None
            raise

    def write(self, path, content, expected=None):
        if not isinstance(content, bytes) or len(content) > MAX_FILE:
            raise Problem('Source file is too large.')
        with self.parent(path, create=True) as (directory, name):
            try:
                old = self.read(path)
            except Problem:
                try:
                    os.stat(name, dir_fd=directory, follow_symlinks=False)
                except FileNotFoundError:
                    old = None
                else:
                    raise
            revision = hashlib.sha256(old).hexdigest() if old is not None else 'new'
            if expected is not None and revision != expected:
                raise Problem('Source changed after review. Read and review it again.')
            temporary = '.vibe-' + os.urandom(12).hex()
            descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                                 0o600, dir_fd=directory)
            try:
                with os.fdopen(descriptor, 'wb') as stream:
                    stream.write(content)
                    stream.flush()
                    os.fsync(stream.fileno())
                os.replace(temporary, name, src_dir_fd=directory, dst_dir_fd=directory)
            finally:
                try:
                    os.unlink(temporary, dir_fd=directory)
                except FileNotFoundError:
                    pass
        return revision

    def delete(self, path, expected):
        with self.parent(path) as (directory, name):
            if hashlib.sha256(self.read(path)).hexdigest() != expected:
                raise Problem('Source changed after review. Read and review it again.')
            os.unlink(name, dir_fd=directory)

    def transfer(self, source, destination, expected, *, move=False):
        # Exclusive destination creation avoids replacing an unreviewed file.
        with self.parent(source) as (origin, name), self.parent(destination, create=True) as (target, new):
            content = self.read(source)
            if hashlib.sha256(content).hexdigest() != expected:
                raise Problem('Source changed after review. Read and review it again.')
            if move:
                os.link(name, new, src_dir_fd=origin, dst_dir_fd=target, follow_symlinks=False)
                try:
                    os.unlink(name, dir_fd=origin)
                except OSError:
                    os.unlink(new, dir_fd=target)
                    raise
            else:
                descriptor = os.open(new, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=target)
                try:
                    with os.fdopen(descriptor, 'wb') as stream:
                        stream.write(content)
                        stream.flush()
                        os.fsync(stream.fileno())
                except OSError:
                    os.unlink(new, dir_fd=target)
                    raise

    def files(self):
        result = []
        if not self.root.exists() or self.root.is_symlink():
            raise Problem('Project source directory is unavailable.')
        for folder, directories, filenames in os.walk(self.root, followlinks=False):
            directories[:] = sorted(n for n in directories if n not in BLOCKED and not n.startswith('.'))
            for name in sorted(filenames):
                relative = (Path(folder) / name).relative_to(self.root).as_posix()
                try:
                    parts(relative)
                    self.read(relative)
                except Problem:
                    continue
                result.append(relative)
                if len(result) > 3000:
                    raise Problem('Project contains too many source files.')
        return sorted(result)

    def diff(self, path, content):
        try:
            before = self.read(path)
        except Problem:
            before = b''
        try:
            return ''.join(difflib.unified_diff(before.decode('utf-8').splitlines(True),
                content.decode('utf-8').splitlines(True), fromfile=path, tofile=path))[:100_000]
        except UnicodeDecodeError:
            return 'Binary application asset.'


class WorkspaceSource:
    """Explicit source inventory shared with the installer's data exclusions.

    Host paths are never used as command mounts. Containers receive copies of
    this inventory, so no database/credential/runtime path exists in their view.
    """
    def __init__(self, root):
        self.root = Path(root).absolute()
        self._paths = None

    def inventory(self):
        if self._paths is not None:
            return self._paths.copy()
        allowed = set()
        for directory in ('dodo', 'static', 'checks', 'DodoStack-service-template'):
            path = self.root / directory
            if not path.is_dir() or path.is_symlink():
                continue
            for name in SourceTree(path).files():
                allowed.add(f'{directory}/{name}')
        for directory in ('builtin', 'services'):
            for service in discover_services(self.root / directory).values():
                for file in source_files(service):
                    relative = file.relative_to(self.root).as_posix()
                    try:
                        parts(relative)
                    except Problem:
                        continue
                    allowed.add(relative)
        for path in self.root.iterdir():
            if path.is_file() and not path.is_symlink():
                try:
                    parts(path.name)
                except Problem:
                    continue
                allowed.add(path.name)
        self._paths = sorted(allowed)
        return self._paths.copy()

    def read(self, path):
        if path not in self.inventory():
            raise Problem('This path is outside the workspace source inventory.')
        return SourceTree(self.root).read(path)

    def copy_to(self, destination):
        target = SourceTree(destination)
        total = 0
        for path in self.inventory():
            try:
                content = SourceTree(self.root).read(path)
            except Problem:
                continue
            total += len(content)
            if total > MAX_SOURCE:
                raise Problem('Workspace source snapshot exceeds the size limit.')
            target.write(path, content)
