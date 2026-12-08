"""Run service regression checks from an isolated full workspace copy."""
from pathlib import Path
import os
import shutil
import subprocess
import sys
import tempfile
import unittest


class RemainingServiceChecks(unittest.TestCase):
    def test_isolated_services(self):
        repo = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory(prefix='dodo-services-checks-') as directory:
            root = Path(directory)
            from checks.workspace_fixture import copy_workspace
            copy_workspace(repo, root)
            env = {k: v for k, v in os.environ.items() if not k.startswith('DODO_')
                   and k not in {'DATABASE_URL', 'UPLOAD_FOLDER', 'PYTHONPATH'}}
            env['DODO_SECRET_KEY'] = 'isolated-services-key'
            script = (repo / 'checks/remaining_services_fixture.py').read_text()
            result = subprocess.run([sys.executable, '-c', script], cwd=root, env=env,
                                    capture_output=True, text=True, timeout=60)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            print(result.stdout.strip())


if __name__ == '__main__':
    unittest.main()
