"""Trusted rasterization worker; accepts only parent-validated SVG on stdin."""
import sys
if sys.platform == 'win32':
    import ctypes
    from ctypes import wintypes
    class Limits(ctypes.Structure):
        _fields_ = [('process_time', ctypes.c_int64), ('job_time', ctypes.c_int64),
                    ('flags', wintypes.DWORD), ('minimum', ctypes.c_size_t),
                    ('maximum', ctypes.c_size_t), ('processes', wintypes.DWORD),
                    ('affinity', ctypes.c_size_t), ('priority', wintypes.DWORD),
                    ('scheduling', wintypes.DWORD)]
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    kernel.CreateJobObjectW.restype = wintypes.HANDLE
    kernel.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    kernel.SetInformationJobObject.restype = wintypes.BOOL
    kernel.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    kernel.AssignProcessToJobObject.restype = wintypes.BOOL
    job = kernel.CreateJobObjectW(None, None)
    limits = Limits()
    limits.process_time, limits.flags = 5 * 10_000_000, 2  # 100 ns units; PROCESS_TIME
    # Keep the job handle alive until exit. A host that forbids nested jobs
    # fails closed rather than rendering without the CPU limit.
    if (not job or not kernel.SetInformationJobObject(job, 2, ctypes.byref(limits), ctypes.sizeof(limits))
            or not kernel.AssignProcessToJobObject(job, wintypes.HANDLE(-1))):
        raise SystemExit(1)
else:
    import resource
    resource.setrlimit(resource.RLIMIT_CPU, (5, 5))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
import resvg_py
content = sys.stdin.buffer.read(512*1024+1)
if len(content) > 512*1024:
    raise SystemExit(1)
sys.stdout.buffer.write(resvg_py.svg_to_bytes(svg_string=content.decode('utf-8'), width=int(sys.argv[1]), height=int(sys.argv[2])))
