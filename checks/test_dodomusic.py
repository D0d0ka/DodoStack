"""Dodo Music's real HTTP/media checks run only in a temporary installation."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from checks.workspace_fixture import copy_workspace


class MusicTests(unittest.TestCase):
    def test_isolated_music_service(self):
        if not shutil.which('ffmpeg') or not shutil.which('ffprobe'):
            self.skipTest('FFmpeg and FFprobe are required for real audio checks')
        repo = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory(prefix='dodo-music-checks-') as directory:
            root = Path(directory)
            copy_workspace(repo, root, activate=False)
            shutil.copytree(repo / 'builtin/dodomusic', root / 'services/dodomusic',
                ignore=shutil.ignore_patterns('instance', '__pycache__', '.env', '.env.*'))
            env = {k: v for k, v in os.environ.items() if not k.startswith(('DODO_', '_DODO_'))
                   and k not in {'SOURCE', 'PYTHONPATH', 'DATABASE_URL', 'UPLOAD_FOLDER'}}
            env['DODO_SECRET_KEY'] = 'isolated-music-key'
            result = subprocess.run([sys.executable, '-c', (repo / 'checks/music_http_fixture.py').read_text()],
                cwd=root, env=env, capture_output=True, text=True, timeout=90)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            print(result.stdout.strip())


if __name__ == '__main__':
    unittest.main()
