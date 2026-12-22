"""Automatically provision the official runtime, then use an OS-restricted helper."""
try:
    import fcntl
except ImportError:
    fcntl = None
import importlib.metadata
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
from queue import Empty, Queue
from threading import BoundedSemaphore, Event, Thread
import time

from .copilot_isolation import mac_profile
from .copilot_proxy import broker
from .models import Problem

SDK_VERSION = '2.0.15'
MAX_OUTPUT = 2 * 1024 * 1024
MAX_TRANSCRIPT = 32 * 1024 * 1024
HELPERS = BoundedSemaphore(2)


class OAuthAuthenticationRejected(Problem):
    """The explicit OAuth credential failed before an inference request."""


def environment(home, cache):
    return {'PATH': os.defpath, 'HOME': str(home), 'TMPDIR': str(home), 'TMP': str(home), 'TEMP': str(home),
        'LANG': 'en_US.UTF-8', 'PYTHONUTF8': '1', 'PYTHONDONTWRITEBYTECODE': '1',
        'COPILOT_CLI_EXTRACT_DIR': str(cache), 'COPILOT_AUTO_UPDATE': 'false',
        'COPILOT_OTEL_ENABLED': 'false', 'COPILOT_TELEMETRY_DISABLED': 'true',
        'VIBE_COPILOT_CACHE': str(cache)}


def run_process(command, *, cwd, env, payload=b'', timeout=150, checkpoint=lambda: None, on_tool=None):
    if sys.platform not in {'darwin', 'linux'}:
        raise Problem('Managed Copilot requires macOS or Linux isolation. No unrestricted fallback is allowed.')
    output = bytearray()
    exceeded = Event()
    frames = Queue()
    replies = Queue()
    process = subprocess.Popen(command, cwd=cwd, env=env, stdin=subprocess.PIPE,
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, start_new_session=True)
    def write():
        try:
            process.stdin.write(payload + (b'\n' if on_tool else b''))
            process.stdin.flush()
            if on_tool:
                while (reply := replies.get()) is not None:
                    process.stdin.write(reply)
                    process.stdin.flush()
            process.stdin.close()
        except (BrokenPipeError, OSError):
            pass
    def read():
        try:
            if on_tool:
                total = 0
                while line := process.stdout.readline(MAX_OUTPUT + 1):
                    total += len(line)
                    if len(line) > MAX_OUTPUT or total > MAX_TRANSCRIPT:
                        exceeded.set(); break
                    frames.put(line)
                return
            while chunk := process.stdout.read1(65536):
                output.extend(chunk[:max(0, MAX_OUTPUT - len(output))])
                if len(output) >= MAX_OUTPUT:
                    exceeded.set(); break
        except OSError:
            pass
    writer = Thread(target=write, daemon=True); reader = Thread(target=read, daemon=True)
    writer.start(); reader.start()
    try:
        deadline = time.monotonic() + timeout
        final = None
        while process.poll() is None or (on_tool and (reader.is_alive() or not frames.empty())):
            checkpoint()
            if exceeded.is_set() or time.monotonic() > deadline:
                raise Problem('Copilot preparation or response reached its limit. Retry the connection.')
            if on_tool:
                try:
                    frame = json.loads(frames.get(timeout=.1))
                except Empty:
                    continue
                except (ValueError, UnicodeError):
                    raise Problem('Copilot returned invalid tool bridge data.') from None
                if not isinstance(frame, dict) or final is not None:
                    raise Problem('Copilot returned invalid tool bridge data.')
                if frame.get('type') == 'tool':
                    if set(frame) != {'type', 'call'}:
                        raise Problem('Copilot returned invalid tool bridge data.')
                    result = on_tool(frame['call'])
                    checkpoint()
                    reply = json.dumps({'type': 'tool_result', 'id': frame['call']['id'], 'text': result}, ensure_ascii=False).encode() + b'\n'
                    if len(reply) > MAX_OUTPUT:
                        raise Problem('Copilot tool result exceeds the bridge limit.')
                    replies.put(reply)
                else:
                    final = frame
                continue
            time.sleep(.1)
        replies.put(None)
        reader.join(2); writer.join(2)
        if process.returncode or exceeded.is_set():
            raise Problem('Copilot could not start securely. Retry or check the server platform support.')
        if on_tool:
            if final is None:
                raise Problem('Copilot ended without a final response. Review completed actions before continuing.')
            return json.dumps(final).encode()
        return bytes(output)
    finally:
        replies.put(None)
        if process.poll() is None:
            os.killpg(process.pid, signal.SIGKILL)
        process.wait()
        writer.join(2); reader.join(2)
        for stream in (process.stdin, process.stdout):
            try: stream.close()
            except OSError: pass


def prepare(checkpoint=lambda: None):
    if sys.platform not in {'darwin', 'linux'}:
        raise Problem('Managed Copilot currently supports macOS and Linux with Landlock 4 or later. No unrestricted fallback is allowed.')
    try:
        if importlib.metadata.version('microsoft-copilot-sdk') != SDK_VERSION:
            raise importlib.metadata.PackageNotFoundError()
    except importlib.metadata.PackageNotFoundError:
        raise Problem('Update VibeYourDodoStack through Service Store to install its managed Copilot dependency.') from None
    root = Path(__file__).resolve().parent / 'instance' / 'copilot-runtime'
    root.mkdir(parents=True, mode=0o700, exist_ok=True)
    if root.is_symlink():
        raise Problem('Copilot runtime storage is unavailable.')
    root.chmod(0o700)
    cache = root / SDK_VERSION
    cache.mkdir(mode=0o700, exist_ok=True)
    if cache.is_symlink():
        raise Problem('Copilot runtime storage is unavailable.')
    descriptor = os.open(root / '.prepare.lock', os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(descriptor, 'w') as lock:
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB); break
            except BlockingIOError:
                checkpoint(); time.sleep(.1)
        marker = cache / '.ready'
        if not marker.is_file() or marker.is_symlink():
            with tempfile.TemporaryDirectory(prefix='vibe-copilot-prepare-') as home:
                # No credentials are passed during download. The official SDK
                # pins its runtime and verifies GitHub release SHA256SUMS.
                run_process([sys.executable, '-I', '-m', 'copilot', 'download-runtime', '--in-process'],
                    cwd=home, env=environment(home, cache), timeout=300, checkpoint=checkpoint)
            if not any(cache.rglob('runtime.node')):
                raise Problem('The official Copilot runtime download did not complete. Retry the connection.')
            marker.write_text(SDK_VERSION, encoding='ascii'); marker.chmod(0o600)
    return cache


def launch_worker(data, cache, checkpoint=lambda: None, on_tool=None):
    with tempfile.TemporaryDirectory(prefix='vibe-copilot-session-') as directory, broker() as proxy:
        work = Path(directory).resolve()
        for name in ('copilot_worker.py', 'copilot_isolation.py'):
            (work / name).write_bytes((Path(__file__).parent / name).read_bytes())
        env = environment(work, cache)
        env['VIBE_COPILOT_PROXY_PORT'] = str(proxy.server_address[1])
        env['VIBE_COPILOT_PROXY_PASSWORD'] = proxy.password
        for key in ('HTTPS_PROXY', 'HTTP_PROXY', 'https_proxy', 'http_proxy'):
            env[key] = f'http://copilot:{proxy.password}@127.0.0.1:{proxy.server_address[1]}'
        env['COPILOT_SKIP_CLI_DOWNLOAD'] = '1'
        command = [sys.executable, '-I', str(work / 'copilot_worker.py')]
        if sys.platform == 'darwin':
            if not Path('/usr/bin/sandbox-exec').is_file():
                raise Problem('The macOS isolation facility is unavailable; Copilot will not run without it.')
            env['VIBE_COPILOT_SANDBOX'] = 'seatbelt'
            command = ['/usr/bin/sandbox-exec', '-p', mac_profile(cache, work, proxy.server_address[1]), *command]
        elif sys.platform != 'linux':
            raise Problem('This platform cannot isolate the Copilot helper.')
        payload = json.dumps(data, ensure_ascii=False).encode('utf-8')
        if len(payload) > 8 * 1024 * 1024:
            raise Problem('The Copilot context exceeds the input limit.')
        options = {'on_tool': on_tool, 'timeout': 45 * 60} if on_tool else {}
        raw = run_process(command, cwd=work, env=env, payload=payload, checkpoint=checkpoint, **options)
        try:
            result = json.loads(raw)
            if not isinstance(result, dict):
                raise ValueError()
        except (ValueError, UnicodeError):
            raise Problem('Copilot returned an invalid helper response. Retry the connection.') from None
        if result.get('error') == 'isolation':
            raise Problem('The operating system could not enforce Copilot isolation. Linux requires Landlock ABI 4 or later.')
        if result.get('error'):
            if proxy.failure == 'blocked_destination':
                raise Problem('Copilot requested a network destination outside its allowed GitHub services. Contact the workspace owner.')
            if proxy.failure == 'connection_failed':
                raise Problem('Copilot could not reach its verified GitHub endpoint. Check server DNS/connectivity and retry.')
            if result.get('code') == 'proxy_authentication':
                raise Problem('Copilot could not authenticate to its restricted network broker. Retry or contact the workspace owner.')
            if result.get('code') == 'rate_limit':
                raise Problem('GitHub rate limited the Copilot request. Wait and retry.')
            if result.get('code') in {'authentication', 'forbidden'}:
                if (not data.get('oauth_environment') and data.get('key', '').startswith(('gho_', 'ghu_'))
                        and result.get('phase') in {'runtime_start', 'model_listing', 'session_create'}
                        and (proxy.opened or not proxy.challenges)):
                    raise OAuthAuthenticationRejected('Copilot could not authenticate using the explicit OAuth token.')
                if not proxy.opened:
                    reason = 'broker_authentication' if proxy.challenges else 'authentication_initialization'
                    raise Problem('Copilot could not initialize GitHub authentication (' + reason + '). Retry or contact the workspace owner.')
                if data.get('key', '').startswith('ghu_'):
                    raise Problem('Copilot could not use this GitHub App user token. Check the app permissions and authorize it again, or use a personal fine-grained GitHub token with the Copilot Requests permission.')
                if data.get('key', '').startswith('gho_'):
                    raise Problem('Copilot rejected this OAuth token. For GitHub CLI, check that Copilot scope is granted and Copilot CLI is enabled in GitHub settings. If both are enabled, try a personal fine-grained token with Copilot Requests permission or contact GitHub Support.')
                if result.get('code') == 'forbidden':
                    raise Problem('GitHub denied Copilot access. Check app permissions or use a personal fine-grained GitHub token with the Copilot Requests permission.')
                raise Problem('Copilot could not authenticate the saved GitHub token. Reconnect or use a personal fine-grained GitHub token with the Copilot Requests permission.')
            if result.get('code') == 'network':
                raise Problem('Copilot could not connect through its restricted GitHub network broker. Retry or contact the workspace owner.')
            phase = result.get('phase')
            suffix = ' (' + phase + ')' if phase in {'startup', 'runtime_start', 'model_listing', 'session_create', 'inference'} else ''
            raise Problem('Copilot could not complete its isolated runtime request' + suffix + '. Retry or contact the workspace owner.')
        return result


def request(**data):
    checkpoint = data.pop('checkpoint', lambda: None)
    on_tool = data.pop('on_tool', None)
    options = {'on_tool': on_tool} if on_tool else {}
    if not HELPERS.acquire(blocking=False):
        raise Problem('Copilot is busy with other requests. Retry shortly.')
    try:
        cache = prepare(checkpoint)
        try:
            return launch_worker(data, cache, checkpoint, **options)
        except OAuthAuthenticationRejected:
            checkpoint()
            return launch_worker({**data, 'oauth_environment': True}, cache, checkpoint, **options)
    finally:
        HELPERS.release()
