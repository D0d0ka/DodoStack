"""Link-resistant directory operations on POSIX and Windows.

Windows has no dir_fd API. Hold non-reparse ancestor handles without write or
delete sharing while operating below them; open files without following reparse
points. Never substitute unchecked path operations for the POSIX boundary.
"""
from contextlib import contextmanager
import os
from pathlib import Path
import stat
import shutil
import sys


def is_link(info):
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, 'st_file_attributes', 0) & 0x400)


def remove_tree(path):
    """Remove disposable trees, including Git's read-only objects on Windows."""
    def retry(function, filename, error):
        if (os.name != 'nt' or not isinstance(error, PermissionError)
                or function not in {os.unlink, os.remove, os.rmdir}):
            raise error
        info = os.lstat(filename)
        if is_link(info):
            raise error
        os.chmod(filename, info.st_mode | stat.S_IWRITE)
        function(filename)
    if sys.version_info >= (3, 12):
        shutil.rmtree(path, onexc=retry)
    else:
        shutil.rmtree(path, onerror=lambda function, filename, info: retry(function, filename, info[1]))


def component(name):
    if (not name or name in {'.', '..'} or any(c in name for c in '\\/:\0<>"|?*')
            or name.endswith((' ', '.')) or any(ord(c) < 32 for c in name)
            or name.split('.')[0].rstrip(' ').upper() in {'CON', 'PRN', 'AUX', 'NUL', 'CONIN$', 'CONOUT$',
                *(f'COM{i}' for i in '123456789¹²³'), *(f'LPT{i}' for i in '123456789¹²³')}):
        raise ValueError('Invalid file component')
    return name


def _windows_handle(path, *, folder=False, flags=0):
    import ctypes
    from ctypes import wintypes
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    create = kernel.CreateFileW
    create.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
                       wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    create.restype = wintypes.HANDLE
    class Information(ctypes.Structure):
        _fields_ = [('attributes', wintypes.DWORD), ('created', wintypes.FILETIME),
                    ('accessed', wintypes.FILETIME), ('written', wintypes.FILETIME),
                    ('volume', wintypes.DWORD), ('size_high', wintypes.DWORD),
                    ('size_low', wintypes.DWORD), ('links', wintypes.DWORD),
                    ('index_high', wintypes.DWORD), ('index_low', wintypes.DWORD)]
    query = kernel.GetFileInformationByHandle
    query.argtypes = [wintypes.HANDLE, ctypes.POINTER(Information)]
    query.restype = wintypes.BOOL
    close = kernel.CloseHandle
    close.argtypes = [wintypes.HANDLE]
    close.restype = wintypes.BOOL
    kind = kernel.GetFileType
    kind.argtypes = [wintypes.HANDLE]
    kind.restype = wintypes.DWORD
    # FILE_READ_ATTRIBUTES for directories; regular files are opened read-only
    # or as exclusive new files. No truncating/following fallback is permitted.
    if not folder and flags & (os.O_WRONLY | os.O_RDWR) and not flags & os.O_EXCL:
        raise ValueError('Windows writes require exclusive file creation')
    access = 0x80 if folder else (0x40000000 if flags & os.O_WRONLY else 0x80000000)
    disposition = 1 if flags & os.O_EXCL else 3  # CREATE_NEW / OPEN_EXISTING
    handle = create(str(path), access, 1, None, disposition,
                    0x00200000 | (0x02000000 if folder else 0), None)
    if handle == ctypes.c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        info = Information()
        if not query(handle, ctypes.byref(info)):
            raise ctypes.WinError(ctypes.get_last_error())
        if (kind(handle) != 1 or info.attributes & 0x400 or
                bool(info.attributes & 0x10) != folder or (not folder and info.links != 1)):
            raise OSError('Invalid file or directory')
    except BaseException:
        close(handle)
        raise
    return handle, close


class Directory:
    def __init__(self, path, descriptor=None):
        self.path, self.descriptor = path, descriptor

    def open(self, name, flags, mode=0o600):
        component(name)
        if self.descriptor is not None:
            descriptor = os.open(name, flags | os.O_NOFOLLOW | os.O_NONBLOCK, mode, dir_fd=self.descriptor)
            try:
                info = os.fstat(descriptor)
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                    raise OSError('Invalid file')
            except BaseException:
                os.close(descriptor)
                raise
            return descriptor
        import msvcrt
        handle, close = _windows_handle(self.path / name, flags=flags)
        try:
            return msvcrt.open_osfhandle(handle, (flags & (os.O_WRONLY | os.O_RDWR)) | os.O_BINARY | os.O_NOINHERIT)
        except BaseException:
            close(handle)
            raise

    def stat(self, name):
        component(name)
        if self.descriptor is not None:
            return os.stat(name, dir_fd=self.descriptor, follow_symlinks=False)
        return os.lstat(self.path / name)

    def unlink(self, name):
        component(name)
        if self.descriptor is not None:
            return os.unlink(name, dir_fd=self.descriptor)
        return os.unlink(self.path / name)

    def replace(self, source, target):
        component(source); component(target)
        if self.descriptor is not None:
            return os.replace(source, target, src_dir_fd=self.descriptor, dst_dir_fd=self.descriptor)
        return os.replace(self.path / source, self.path / target)

    def link(self, name, target, new):
        component(name); component(new)
        if self.descriptor is not None:
            return os.link(name, new, src_dir_fd=self.descriptor, dst_dir_fd=target.descriptor, follow_symlinks=False)
        return os.link(self.path / name, target.path / new, follow_symlinks=False)


@contextmanager
def directory(path, *, create=False):
    path = Path(path).absolute()
    if os.name == 'nt':
        held = []
        try:
            current = Path(path.anchor)
            held.append(_windows_handle(current, folder=True))
            for name in path.parts[1:]:
                component(name)
                current = current / name
                if create:
                    try:
                        current.mkdir(mode=0o700)
                    except FileExistsError:
                        pass
                held.append(_windows_handle(current, folder=True))
            yield Directory(path)
        finally:
            for handle, close in reversed(held):
                close(handle)
        return
    descriptor = os.open(path.anchor, os.O_RDONLY | os.O_DIRECTORY)
    try:
        for name in path.parts[1:]:
            if create:
                try:
                    os.mkdir(name, mode=0o700, dir_fd=descriptor)
                except FileExistsError:
                    pass
            child = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=descriptor)
            os.close(descriptor)
            descriptor = child
        yield Directory(path, descriptor)
    finally:
        os.close(descriptor)
