"""OS filesystem restrictions inherited by the Copilot helper and descendants."""
import ctypes
import json
import os
from pathlib import Path
import platform
import sys
import sysconfig


class IsolationUnavailable(Exception):
    pass


def read_roots(cache, work):
    paths = sysconfig.get_paths()
    candidates = [paths['stdlib'], paths['purelib'], paths['platlib'], str(Path(sys.executable).resolve()),
        str(Path(sys.prefix) / 'bin'), str(Path(sys.prefix) / 'pyvenv.cfg'), cache, work,
        '/System', '/usr/lib', '/usr/lib64', '/usr/share/zoneinfo', '/usr/share/ca-certificates',
        '/lib', '/lib64', '/etc/ssl', '/etc/pki', '/etc/hosts', '/etc/resolv.conf', '/etc/nsswitch.conf',
        '/dev/null', '/dev/urandom', '/dev/random']
    if sys.platform == 'darwin':
        candidates.append(sys.base_prefix)
        candidates.extend(str(p) for p in Path(sys.base_prefix).parents if p.name.endswith('.framework'))
    else:
        candidates.extend(str(p) for p in (Path(sys.base_prefix) / 'lib').glob('libpython*'))
    return sorted({str(Path(p).resolve()) for p in candidates if Path(p).exists()})


def mac_profile(cache, work, proxy_port):
    if type(proxy_port) is not int or not 1 <= proxy_port <= 65535:
        raise IsolationUnavailable()
    roots = read_roots(cache, work)
    terms = ' '.join('(subpath ' + json.dumps(p) + ')' if Path(p).is_dir() else '(literal ' + json.dumps(p) + ')' for p in roots)
    parents = {str(parent) for root in roots for parent in Path(root).parents}
    metadata = ' '.join('(literal ' + json.dumps(p) + ')' for p in sorted(parents))
    return '''(version 1)
(deny default)
(allow file-read* (literal "/"))
(allow process-fork)
(allow process-exec)
(allow signal (target self))
(allow process-info* (target self))
(allow sysctl-read)
; Native TLS uses SecurityServer during certificate validation before GitHub authentication.
(allow mach-lookup (global-name "com.apple.SecurityServer"))
(allow mach-lookup (global-name "com.apple.system.logger") (global-name "com.apple.trustd.agent") (global-name "com.apple.trustd") (global-name "com.apple.SystemConfiguration.configd") (global-name "com.apple.networkd"))
(allow network-outbound (remote ip "localhost:''' + str(proxy_port) + '''"))
(allow file-read* ''' + terms + ''')
(allow file-read-metadata ''' + metadata + ''')
(allow file-write* (subpath ''' + json.dumps(str(Path(work).resolve())) + ''') (literal "/dev/null"))
'''


def linux_restrict(cache, work, proxy_port):
    if platform.machine().lower() not in {'x86_64', 'amd64', 'aarch64', 'arm64'}:
        raise IsolationUnavailable()
    libc = ctypes.CDLL(None, use_errno=True)
    syscall = libc.syscall
    syscall.restype = ctypes.c_long
    abi = syscall(444, 0, 0, 1)
    if abi < 4:
        raise IsolationUnavailable()
    fs = (1 << (16 if abi >= 5 else 15)) - 1
    class Attr(ctypes.Structure):
        _fields_ = [('fs', ctypes.c_uint64), ('net', ctypes.c_uint64), ('scope', ctypes.c_uint64)]
    attr = Attr(fs, 3, 3 if abi >= 6 else 0)
    ruleset = syscall(444, ctypes.byref(attr), 24 if abi >= 6 else 16, 0)
    if ruleset < 0:
        raise IsolationUnavailable()
    try:
        class PathRule(ctypes.Structure):
            _pack_ = 1
            _fields_ = [('access', ctypes.c_uint64), ('fd', ctypes.c_int32)]
        for path in read_roots(cache, work):
            fd = os.open(path, os.O_PATH | os.O_CLOEXEC)
            try:
                access = fs if Path(path).resolve() == Path(work).resolve() else 1 | 4 | (8 if Path(path).is_dir() else 0)
                if not Path(path).is_dir():
                    access &= 1 | 2 | 4 | (1 << 14) | ((1 << 15) if abi >= 5 else 0)
                rule = PathRule(access, fd)
                if syscall(445, ruleset, 1, ctypes.byref(rule), 0) < 0:
                    raise IsolationUnavailable()
            finally:
                os.close(fd)
        class PortRule(ctypes.Structure):
            _fields_ = [('access', ctypes.c_uint64), ('port', ctypes.c_uint64)]
        port = PortRule(2, proxy_port)
        if syscall(445, ruleset, 2, ctypes.byref(port), 0) < 0:
            raise IsolationUnavailable()
        if libc.prctl(38, 1, 0, 0, 0) != 0 or syscall(446, ruleset, 0) < 0:
            raise IsolationUnavailable()
    finally:
        os.close(ruleset)


def restrict(cache, work, proxy_port):
    if sys.platform == 'linux':
        linux_restrict(cache, work, proxy_port)
    elif sys.platform != 'darwin' or os.environ.get('VIBE_COPILOT_SANDBOX') != 'seatbelt':
        raise IsolationUnavailable()
