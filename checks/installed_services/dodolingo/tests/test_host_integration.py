"""Install only source copies into a temporary workspace; leave both checkouts in place."""
from pathlib import Path
import os
import shutil
import subprocess
import sys

from .conftest import HOST


def test_normal_workspace_http(tmp_path):
    from checks.workspace_fixture import copy_workspace
    copy_workspace(HOST, tmp_path, activate=False)
    source = Path(__file__).resolve().parents[1]
    shutil.copytree(source, tmp_path / 'services/language_lab', ignore=shutil.ignore_patterns(
        '.git', '.venv', '.env', '.env.*', 'instance', '__pycache__', '*.pyc', '.pytest_cache'))
    env = {key: value for key, value in os.environ.items()
           if not key.startswith(('DODO_', '_DODO_', 'DODOLINGO_'))
           and key not in {'SOURCE', 'PYTHONPATH', 'DATABASE_URL', 'UPLOAD_FOLDER'}}
    env['DODO_SECRET_KEY'] = 'isolated-dodolingo-http-fixture-key'
    result = subprocess.run([sys.executable, '-c', (source / 'tests/service_http_fixture.py').read_text()],
        cwd=tmp_path, env=env, capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stdout + result.stderr
