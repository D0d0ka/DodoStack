"""Owner-only mutations and account search use temporary account stores."""
from contextlib import closing
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from checks.workspace_fixture import copy_workspace
from dodo.auth import AccountStore


class AdminAccountTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = AccountStore(Path(self.temp.name) / 'accounts.sqlite3', 'fixture-key')
        self.owner = self.register('owner')
        self.admin = self.register('manager')
        self.member = self.register('member')
        self.store.set_role(self.owner['id'], 'manager', 'admin', ['accounts'])

    def register(self, name, approved=True):
        return self.store.register(name, 'fixture-password', name + '@example.com',
            birth_date='2000-01-01', first_name='Test', last_name='User', dmail_local=name,
            approved=approved, terms_version=self.store.current_terms()['id'])

    def test_only_approved_owners_publish_or_delete(self):
        version = self.store.current_terms()['id']
        for actor in (self.admin, self.member):
            with self.assertRaises(PermissionError):
                self.store.publish_terms(actor['id'], 'Changed terms', version)
            with self.assertRaises(PermissionError):
                self.store.restrict_account(actor['id'], self.member['id'], delete=True)
        self.assertIsNotNone(self.store.account(self.member['id']))
        self.assertEqual(self.store.current_terms()['id'], version)
        # Account admins retain approval management, without gaining deletion rights.
        self.store.restrict_account(self.admin['id'], self.member['id'], delete=False)
        self.assertFalse(self.store.account(self.member['id'])['approved'])
        self.store.manage_account(self.admin['id'], 'member')
        self.assertTrue(self.store.account(self.member['id'])['approved'])
        self.store.restrict_account(self.owner['id'], self.member['id'], delete=True)
        self.assertIsNone(self.store.account(self.member['id']))
        self.store.publish_terms(self.owner['id'], 'Changed terms', version)
        self.assertNotEqual(self.store.current_terms()['id'], version)

    def test_pending_owner_and_last_owner_guards(self):
        self.store.set_owner('manager')
        self.store.restrict_account(self.owner['id'], self.admin['id'], delete=False)
        with self.assertRaises(PermissionError):
            self.store.restrict_account(self.admin['id'], self.member['id'], delete=True)
        with self.assertRaises(PermissionError):
            self.store.publish_terms(self.admin['id'], 'Changed', self.store.current_terms()['id'])
        with self.assertRaises(ValueError):
            self.store.restrict_account(self.owner['id'], self.owner['id'], delete=True)
        self.assertIsNotNone(self.store.account(self.owner['id']))

    def test_search_filters_pagination_and_private_fields(self):
        self.register('pending', approved=False)
        self.store.request_password_reset('member')
        rows, page = self.store.account_page(search='MEM', status='reset', role='member')
        self.assertEqual([row['username'] for row in rows], ['member'])
        self.assertEqual(page.total, 1)
        self.assertFalse({'email', 'real_name', 'birth_date', 'password_hash'} & rows[0].keys())
        self.assertEqual(self.store.account_page(status='pending')[0][0]['username'], 'pending')
        self.assertEqual(self.store.account_page(role='admin')[0][0]['username'], 'manager')
        for search in ('%', '_', "' OR 1=1 --", 'Test User', 'member@example.com'):
            self.assertEqual(self.store.account_page(search=search)[1].total, 0)
        # Seed additional rows without spending time hashing identical fixture passwords.
        with closing(self.store.connect()) as db, db:
            for i in range(25):
                db.execute("""INSERT INTO users(username,password_hash,email,approved,session_version,
                           birth_date,real_name,dmail_address) VALUES (?,?,?,1,0,?,?,?)""",
                           (f'extra{i:02}', 'unused', f'extra{i}@example.com',
                            '2000-01-01', 'Test User', f'extra{i}@dmail'))
        rows, page = self.store.account_page(search='extra', page='1')
        self.assertEqual((len(rows), page.total, page.pages), (20, 25, 2))
        rows, page = self.store.account_page(search='extra', page='999')
        self.assertEqual((len(rows), page.page), (5, 2))
        self.assertEqual(self.store.account_page(page='invalid')[1].page, 1)


class AdminAccountHTTPTests(unittest.TestCase):
    def test_admin_http_routes(self):
        repo = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory(prefix='dodo-admin-accounts-') as temporary:
            root = Path(temporary)
            copy_workspace(repo, root, activate=False)
            (root / '.env').write_text('DODO_SECRET_KEY=isolated-admin-key\nSOURCE=\n')
            env = {k: v for k, v in os.environ.items()
                   if not k.startswith(('DODO_', '_DODO_')) and k not in {'SOURCE', 'PYTHONPATH'}}
            result = subprocess.run([sys.executable, '-m', 'checks.admin_accounts_http_fixture'], cwd=root,
                                    env=env, capture_output=True, text=True, timeout=60)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
