"""Exercise repeated interrupts without accessing personal workspace data."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from checks.workspace_fixture import copy_workspace


class ShutdownTests(unittest.TestCase):
    def test_repeated_interrupts_finish_worker_and_supervisor_cleanup(self):
        repo = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory(prefix='dodo-shutdown-') as temporary:
            root = Path(temporary)
            copy_workspace(repo, root, activate=False)
            (root / '.env').write_text('DODO_SECRET_KEY=isolated-shutdown-key\nSOURCE=\n')
            env = {k: v for k, v in os.environ.items()
                   if not k.startswith(('DODO_', '_DODO_')) and k not in {'SOURCE', 'PYTHONPATH'}}
            result = subprocess.run([sys.executable, '-m', 'checks.shutdown_fixture'],
                                    cwd=root, env=env, capture_output=True, text=True, timeout=30)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual(result.stdout.count('Exiting DodoStack...'), 1)
            self.assertNotIn('Traceback', result.stderr)


if __name__ == '__main__':
    unittest.main()
