"""Shared profile settings use temporary accounts and a loopback HTTP server."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from checks.workspace_fixture import copy_workspace


class ProfileSettingsTests(unittest.TestCase):
    def test_profile_http_routes(self):
        repo = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory(prefix='dodo-profile-') as temporary:
            root = Path(temporary)
            copy_workspace(repo, root, activate=False)
            (root / '.env').write_text('DODO_SECRET_KEY=isolated-profile-key\nSOURCE=\n')
            env = {k: v for k, v in os.environ.items()
                   if not k.startswith(('DODO_', '_DODO_')) and k not in {'SOURCE', 'PYTHONPATH'}}
            result = subprocess.run([sys.executable, '-m', 'checks.profile_http_fixture'], cwd=root,
                                    env=env, capture_output=True, text=True, timeout=60)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
