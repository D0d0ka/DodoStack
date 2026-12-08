"""The authoring template runs through normal routes in a temporary workspace."""
from pathlib import Path
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

from checks.workspace_fixture import copy_workspace
from dodo.services import discover_services


class TemplateTests(unittest.TestCase):
    def test_template_routes_in_temporary_workspace(self):
        repo = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory(prefix='dodo-template-') as directory:
            root = Path(directory)
            copy_workspace(repo, root, activate=False)
            shutil.copytree(repo / 'DodoStack-service-template', root / 'services/example',
                ignore=shutil.ignore_patterns('.git', '.env', '.env.*', 'instance',
                                             '__pycache__', '*.pyc'))
            self.assertEqual(set(discover_services(root / 'services')), {'example'})
            env = {k: v for k, v in os.environ.items() if not k.startswith(('DODO_', '_DODO_'))
                   and k not in {'SOURCE', 'PYTHONPATH', 'DATABASE_URL', 'UPLOAD_FOLDER'}}
            env['DODO_SECRET_KEY'] = 'isolated-template-key'
            result = subprocess.run([sys.executable, '-c', (repo / 'checks/template_http_fixture.py').read_text()],
                cwd=root, env=env, capture_output=True, text=True, timeout=30)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == '__main__':
    unittest.main()
