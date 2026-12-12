"""Exercise pre-routing connection errors without opening personal stores."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from checks.workspace_fixture import copy_workspace


class HTTPConnectionTests(unittest.TestCase):
    def test_disconnects_and_unexpected_failures(self):
        repo = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory(prefix='dodo-connections-') as temporary:
            root = Path(temporary)
            copy_workspace(repo, root, activate=False)
            (root / '.env').write_text('DODO_SECRET_KEY=isolated-connection-key\nSOURCE=\n')
            env = {k: v for k, v in os.environ.items()
                   if not k.startswith(('DODO_', '_DODO_')) and k not in {'SOURCE', 'PYTHONPATH'}}
            result = subprocess.run([sys.executable, '-m', 'checks.connection_http_fixture'],
                                    cwd=root, env=env, capture_output=True, text=True, timeout=30)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
