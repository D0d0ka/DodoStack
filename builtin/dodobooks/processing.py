"""Time-bound untrusted document parsing in a short-lived interpreter."""
from pathlib import Path
import json
import os
import subprocess
import sys
import tempfile
import threading

_slots = threading.BoundedSemaphore(4)


def inspect_file(path, kind, action='inspect', section=0, resource=''):
    if not _slots.acquire(timeout=5):
        return {'error': 'unavailable'}
    try:
        return _run(path, kind, action, section, resource)
    finally:
        _slots.release()


def _run(path, kind, action, section, resource):
    descriptor, output = tempfile.mkstemp(prefix='dodobooks-result-', suffix='.json')
    os.close(descriptor)
    try:
        try:
            subprocess.run([sys.executable, str(Path(__file__).with_name('reader.py')),
                            str(path), kind, action, str(section), resource, output],
                           stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           timeout=15, check=True)
        except (subprocess.SubprocessError, OSError):
            return {'error': 'unavailable'}
        result = Path(output)
        if result.stat().st_size > 16 * 1024 * 1024:
            return {'error': 'limited'}
        try:
            return json.loads(result.read_text(encoding='utf-8'))
        except (ValueError, OSError):
            return {'error': 'unavailable'}
    finally:
        Path(output).unlink(missing_ok=True)
