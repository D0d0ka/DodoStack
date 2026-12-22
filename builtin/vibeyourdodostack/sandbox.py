"""Checks execute against copies in a networkless, unprivileged container.

No live host source, service data, environment, Docker socket or provider key
is mounted. Missing isolation is an error, never a reason to run on the host.
"""
import os
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
from threading import Event, Thread
import time

from .filesystem import SourceTree
from .models import Problem, identifier


class Sandbox:
    def __init__(self):
        self.executable = shutil.which(os.environ.get('VIBE_CONTAINER_ENGINE', 'docker'))
        self.image = os.environ.get('VIBE_CHECK_IMAGE', 'python:3.13-slim')
        if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._:/@-]{0,250}', self.image):
            raise Problem('Invalid server-configured check image.')

    def status(self):
        if not self.executable:
            return {'available': False, 'message': 'Install Docker or Podman and provision the check image. Host commands are disabled.'}
        try:
            result = subprocess.run([self.executable, 'image', 'inspect', self.image],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5, env=self.environment())
            if result.returncode == 0:
                return {'available': True, 'message': 'Checks use a disposable, networkless container.', 'image': self.image}
        except (OSError, subprocess.TimeoutExpired):
            pass
        return {'available': False, 'message': 'Start the container engine and provision the configured image. Host commands are disabled.', 'image': self.image}

    @staticmethod
    def environment():
        # Container client may need HOME to locate its socket/context, but none
        # of these variables are forwarded into the container.
        return {key: value for key, value in os.environ.items()
                if key.upper() in {'PATH', 'HOME', 'DOCKER_HOST', 'DOCKER_CONTEXT', 'XDG_RUNTIME_DIR', 'CONTAINER_HOST',
                                   'SYSTEMROOT', 'WINDIR', 'USERPROFILE', 'APPDATA', 'LOCALAPPDATA', 'TEMP', 'TMP', 'PATHEXT'}}

    def command(self, name, snapshot):
        return [self.executable, 'run', '--name', name, '--rm', '--pull=never',
            '--network=none', '--read-only', '--cap-drop=ALL', '--security-opt=no-new-privileges',
            '--pids-limit=64', '--memory=512m', '--cpus=1', '--user=65534:65534',
            '--ulimit', 'nofile=256:256', '--ulimit', 'fsize=16777216:16777216',
            '--tmpfs', '/tmp:rw,nosuid,nodev,size=128m,mode=1777',
            '--tmpfs', '/work:rw,nosuid,nodev,size=64m,mode=1777',
            '--mount', f'type=bind,src={snapshot},dst=/source,readonly',
            '--env', 'PYTHONPATH=/source/workspace:/work:/work/project',
            '--env', 'PYTHONDONTWRITEBYTECODE=1', '--env', 'HOME=/tmp',
            '--env', 'PYTHONUNBUFFERED=1', '--workdir', '/work', '--entrypoint', '/bin/sh', self.image,
            '-c', 'cp -R /source/project /work/project && cd /work/project && exec /bin/sh -s']

    def probe(self, tree, workspace, kind, arguments, checkpoint):
        if kind not in {'run_tests', 'check_javascript', 'smoke_test'}:
            raise Problem('Unknown isolated check.')
        payload = json.dumps({'kind': kind, **arguments}, ensure_ascii=False).encode('utf-8')
        result = self.run(tree, workspace, 'VIBE_CHECK_CONTAINER=source-copy python /source/vibe_check_runner.py /source/vibe_check_config.json',
                          checkpoint, support=payload)
        try:
            report = json.loads(result['output'].rsplit('VIBE_CHECK_RESULT=', 1)[1].strip())
            if not isinstance(report, dict):
                raise ValueError()
            report['passed'] = report.get('passed') is True and result['exit_code'] == 0
        except (ValueError, KeyError, IndexError):
            report = {'passed': False, 'error': 'The isolated check did not produce a complete report. Inspect its output.'}
        return {**result, 'report': report}

    def run(self, tree, workspace, command, checkpoint, *, support=False):
        if not isinstance(command, str) or not command.strip() or len(command) > 4000 or '\x00' in command:
            raise Problem('Invalid check command.')
        if not self.status()['available']:
            raise Problem('Isolated checks are unavailable. Configure the container engine and local image first.')
        with tempfile.TemporaryDirectory(prefix='vibe-check-') as folder:
            snapshot = Path(folder).resolve()
            workspace.copy_to(snapshot / 'workspace')
            if support:
                (snapshot / 'vibe_check_runner.py').write_bytes(Path(__file__).with_name('check_runner.py').read_bytes())
                (snapshot / 'vibe_check_config.json').write_bytes(support)
            project = SourceTree(snapshot / 'project')
            for path in tree.files():
                project.write(path, tree.read(path))
            # Only the disposable snapshot needs to be readable by the
            # unprivileged container user. Live host files retain their modes.
            for directory, _, filenames in os.walk(snapshot):
                Path(directory).chmod(0o755)
                for filename in filenames:
                    (Path(directory) / filename).chmod(0o644)
            name = 'vibe-check-' + identifier()
            process = subprocess.Popen(self.command(name, snapshot), stdin=subprocess.PIPE,
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=self.environment(), start_new_session=sys.platform != 'win32')
            output = bytearray()
            exceeded = Event()
            def drain():
                total = 0
                while True:
                    chunk = process.stdout.read1(8192)
                    if not chunk:
                        break
                    total += len(chunk)
                    output.extend(chunk[:max(0, 128 * 1024 - len(output))])
                    if total > 1024 * 1024:
                        exceeded.set()
            reader = Thread(target=drain, daemon=True, name='vibe-check-output')
            reader.start()
            try:
                process.stdin.write(command.encode('utf-8') + b'\n')
                process.stdin.close()
                deadline = time.monotonic() + 90
                while process.poll() is None:
                    checkpoint()
                    if time.monotonic() >= deadline or exceeded.is_set():
                        raise Problem('The isolated check reached its time or output limit.')
                    time.sleep(0.15)
                reader.join(2)
                if exceeded.is_set():
                    raise Problem('The isolated check exceeded its output limit.')
                return {'exit_code': process.returncode, 'output': output.decode('utf-8', 'replace'),
                        'sandbox': 'networkless source copy'}
            finally:
                # Killing the client alone can leave a running container.
                # Always remove it explicitly, including on cancellation.
                try:
                    subprocess.run([self.executable, 'rm', '-f', name], timeout=10,
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=self.environment())
                finally:
                    if process.poll() is None:
                        process.kill()
                    process.wait(timeout=10)
                    reader.join(2)
                    process.stdout.close()
