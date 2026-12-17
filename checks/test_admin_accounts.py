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

    def test_owner_review_password_consent_rejection_and_staleness(self):
        owner_id, member_id = self.owner['id'], self.member['id']
        self.assertEqual(self.store.manage_account(self.admin['id'], 'member', password='replacement-password'), 'requested')
        self.assertIsNotNone(self.store.authenticate('member', 'fixture-password'))
        item = self.store.account_action_requests(owner_id)[0]
        with self.assertRaises(PermissionError):
            self.store.review_account_action(self.admin['id'], item['id'], 'approve')
        self.store.review_account_action(owner_id, item['id'], 'reject')
        self.assertIsNotNone(self.store.authenticate('member', 'fixture-password'))
        self.store.manage_account(self.admin['id'], 'member', password='replacement-password')
        item = self.store.account_action_requests(owner_id)[0]
        self.store.review_account_action(owner_id, item['id'], 'approve')
        self.assertIsNotNone(self.store.authenticate('member', 'replacement-password'))
        with self.assertRaises(ValueError):
            self.store.review_account_action(owner_id, item['id'], 'approve')
        self.store.request_password_reset('member')
        self.assertIsNone(self.store.manage_account(self.admin['id'], 'member', password='consented-password'))
        self.assertIsNotNone(self.store.authenticate('member', 'consented-password'))
        self.store.restrict_account(self.admin['id'], member_id, delete=False)
        item = self.store.account_action_requests(owner_id)[0]
        self.store.reset_password('member', 'changed-password')
        with self.assertRaises(ValueError):
            self.store.review_account_action(owner_id, item['id'], 'approve')
        self.assertTrue(self.store.account(member_id)['approved'])
        self.store.review_account_action(owner_id, item['id'], 'reject')

    def test_request_reasons_are_bounded_persisted_and_replaced(self):
        for action in ('password', 'pending'):
            def submit(reason):
                if action == 'password':
                    return self.store.manage_account(self.admin['id'], 'member', password='replacement-password', reason=reason)
                return self.store.restrict_account(self.admin['id'], self.member['id'], delete=False, reason=reason)
            with self.assertRaises(ValueError):
                submit('x' * 2001)
            with self.assertRaises(ValueError):
                submit('bad\x00reason')
            submit(' First line\nSecond line ')
            item = self.store.account_action_requests(self.owner['id'])[0]
            self.assertEqual(item['reason'], 'First line\nSecond line')
            submit('Updated reason')
            items = self.store.account_action_requests(self.owner['id'])
            self.assertEqual(len(items), 1)
            self.assertEqual(items[0]['reason'], 'Updated reason')
            self.store.review_account_action(self.owner['id'], items[0]['id'], 'reject')
        self.assertIsNotNone(self.store.authenticate('member', 'fixture-password'))
        self.assertTrue(self.store.account(self.member['id'])['approved'])

    def test_info_requires_approved_owner(self):
        self.assertEqual(self.store.admin_account_info(self.owner['id'], self.member['id'])['username'], 'member')
        for actor in (self.admin, self.member):
            with self.assertRaises(PermissionError):
                self.store.admin_account_info(actor['id'], self.member['id'])
        self.store.set_owner('manager')
        self.store.restrict_account(self.owner['id'], self.admin['id'], delete=False)
        with self.assertRaises(PermissionError):
            self.store.admin_account_info(self.admin['id'], self.member['id'])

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
        self.assertEqual(self.store.restrict_account(self.admin['id'], self.member['id'], delete=False), 'requested')
        self.assertTrue(self.store.account(self.member['id'])['approved'])
        item = self.store.account_action_requests(self.owner['id'])[0]
        self.store.review_account_action(self.owner['id'], item['id'], 'approve')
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
