"""Optional service suites run against disposable source copies, never live stores."""
import importlib.util
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from dodo.services import discover_services
from dodo.servicestore import copy_builtin

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / 'checks' / 'installed_services'


class InstalledServiceTests(unittest.TestCase):
    def run_service(self, service_id, *, pytest=False):
        definition = discover_services(ROOT / 'services').get(service_id)
        if definition is None:
            self.skipTest(f'{service_id} is not installed')
        if pytest and importlib.util.find_spec('pytest') is None:
            self.skipTest('Dodolingo checks require pytest from its requirements-dev.txt')
        with tempfile.TemporaryDirectory(prefix=f'dodo-check-{service_id}-') as temporary:
            source = Path(temporary) / definition.directory.name
            source.mkdir()
            copy_builtin(definition, source)
            shutil.copytree(FIXTURES / service_id, source, dirs_exist_ok=True)
            env = {key: value for key, value in os.environ.items()
                   if not key.startswith(('DODO_', '_DODO_', 'DODOLINGO_', 'YOUTUBE_MP3_'))
                   and key not in {'SOURCE', 'PYTHONPATH', 'DATABASE_URL', 'UPLOAD_FOLDER', 'SECRET_KEY'}}
            env.update(PYTHONPATH=str(ROOT), DODO_STACK_ROOT=str(ROOT), PYTEST_DISABLE_PLUGIN_AUTOLOAD='1')
            start = 'tests' if (FIXTURES / service_id / 'tests').is_dir() else '.'
            args = (['-m', 'pytest', '-q', 'tests'] if pytest else
                    ['-m', 'unittest', 'discover', '-s', start, '-v'])
            result = subprocess.run([sys.executable, *args], cwd=source, env=env,
                                    capture_output=True, text=True, timeout=180)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            if not pytest:
                self.assertRegex(result.stderr, r'Ran [1-9][0-9]* tests?\b')

    def test_minecraft(self):
        self.run_service('minecraft')

    def test_peaktube(self):
        self.run_service('peaktube')

    def test_youtubetomp3(self):
        self.run_service('youtubetomp3')

    def test_dodolingo(self):
        self.run_service('dodolingo', pytest=True)
