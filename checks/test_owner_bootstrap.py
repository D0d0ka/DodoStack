"""Owner bootstrap and migration use only temporary shared account databases."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
import tempfile
import unittest

from dodo.auth import AccountStore, Identity
from dodo.framework import Request


class OwnerBootstrapTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / 'accounts.sqlite3'
        self.store = AccountStore(self.path, 'fixture-key')

    def register(self, name, **kwargs):
        return self.store.register(name, 'fixture-password', name + '@example.com',
            birth_date='2000-01-01', first_name='Test', last_name='User', dmail_local=name,
            approved=False, terms_version=kwargs.get('terms_version', self.store.current_terms()['id']))

    def test_first_account_is_approved_owner_and_second_is_pending_member(self):
        first = self.register('first')
        second = self.register('second')
        owner = self.store.account(first['id'])
        self.assertTrue(owner['is_owner'] and owner['is_admin'] and owner['approved'])
        self.assertTrue(first['approved'])
        member = self.store.account(second['id'])
        self.assertFalse(member['is_owner'] or member['is_admin'] or member['approved'])

    def test_parallel_registrations_choose_exactly_one_owner(self):
        with ThreadPoolExecutor(max_workers=2) as pool:
            users = list(pool.map(self.register, ['one', 'two']))
        accounts = [self.store.account(user['id']) for user in users]
        self.assertEqual(sum(user['is_owner'] for user in accounts), 1)
        self.assertTrue(min(accounts, key=lambda user: user['id'])['is_owner'])

    def test_private_signup_route_sends_first_owner_to_workspace(self):
        identity = Identity(self.store, {}, 8000, private=True)
        request = Request('POST', '/signup', {}, {}, {}, {identity.form_session: 'a' * 64})
        request.form = {key: [value] for key, value in {
            'username': 'first', 'password': 'fixture-password', 'password_confirmation': 'fixture-password',
            'email': 'first@example.com', 'birth_date': '2000-01-01', 'first_name': 'Test',
            'last_name': 'User', 'dmail_local': 'first', 'accept_terms': 'yes',
            'start_code': self.store.new_start_code(),
            'terms_version': str(self.store.current_terms()['id']), 'csrf': identity.form_token(request),
        }.items()}
        response = identity.handle_main(request)
        self.assertEqual(response.status, 303)
        self.assertEqual(response.headers['Location'], '/')
        account = self.store.list_accounts()[0]
        self.assertTrue(account['is_owner'] and account['approved'])

    def test_failed_registration_does_not_consume_first_owner(self):
        with self.assertRaises(ValueError):
            self.register('invalid', terms_version=0)
        self.assertTrue(self.store.account(self.register('valid')['id'])['is_owner'])

    def test_existing_ownerless_installation_repaired_only_once(self):
        first = self.register('first')
        self.register('second')
        with closing(self.store.connect()) as db, db:
            db.execute('UPDATE users SET is_owner=0,is_admin=0,approved=0')
            db.execute("DELETE FROM account_migrations WHERE name='first-account-owner'")
        repaired = AccountStore(self.path, 'fixture-key')
        self.assertTrue(repaired.account(first['id'])['is_owner'])
        with closing(repaired.connect()) as db, db:
            db.execute('UPDATE users SET is_owner=0,is_admin=0')
        reopened = AccountStore(self.path, 'fixture-key')
        self.assertFalse(any(user['is_owner'] for user in reopened.list_accounts()))


if __name__ == '__main__':
    unittest.main()
