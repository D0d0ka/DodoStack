"""DodoBook first-visit setup with isolated service data and uploads."""
import importlib.util
import io
from pathlib import Path
import re
import shutil
import sqlite3
import sys
import tempfile
import unittest

from werkzeug.test import Client
from werkzeug.wrappers import Response
from dodo.auth import AccountStore, Identity


class DodoBookOnboardingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix='dodobook-onboarding-')
        cls.root = Path(cls.temp.name)
        source = Path(__file__).resolve().parents[1] / 'builtin' / 'dodobook'
        service = cls.root / 'dodobook'
        shutil.copytree(source, service, ignore=shutil.ignore_patterns('uploads', 'instance', '__pycache__', '.env'))
        (service / 'instance').mkdir()
        with sqlite3.connect(service / 'instance' / 'dodobook.db') as connection:
            connection.executescript('''
                CREATE TABLE user (
                    id INTEGER PRIMARY KEY, username VARCHAR(50) COLLATE NOCASE UNIQUE NOT NULL,
                    bio TEXT, profile_pic VARCHAR(256), role VARCHAR(20), last_seen DATETIME,
                    is_deleted BOOLEAN NOT NULL, created_at DATETIME
                );
                INSERT INTO user VALUES (900, 'Existing profile', '', '', 'user', NULL, 0, NULL);
            ''')
        spec = importlib.util.spec_from_file_location('dodobook_onboarding_fixture', service / 'server.py')
        cls.book = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = cls.book
        spec.loader.exec_module(cls.book)
        cls.accounts = AccountStore(cls.root / 'accounts.sqlite3', 'isolated-book-key')
        cls.identity = Identity(cls.accounts, {'dodobook': 'dodobook.localhost', 'dodoyap': 'dodoyap.localhost'}, 8000)
        cls.next_account_id = 1

    @classmethod
    def tearDownClass(cls):
        cls.book.db.session.remove()
        cls.book.db.engine.dispose()
        sys.modules.pop('dodobook_onboarding_fixture', None)
        cls.temp.cleanup()

    def setUp(self):
        account_id = type(self).next_account_id
        type(self).next_account_id += 1
        self.account = dict(id=account_id, username=f'account{account_id}', email=f'account{account_id}@example.com',
                            approved=True, is_admin=False, is_owner=False, admin_permissions=[])
        self.user = self.account
        self.service = 'dodobook'
        def wsgi(environ, start_response):
            return self.book.app.serve(environ, start_response, path=environ['PATH_INFO'],
                                       identity=self.identity, user=self.user, service=self.service)
        self.client = Client(wsgi, Response)

    def token(self):
        response = self.client.get('/profile')
        self.assertEqual(response.status_code, 200)
        return re.search(r"headers.set\('X-CSRFToken', \"([^\"]+)\"\)", response.text).group(1)

    def test_first_visit_setup_then_feed(self):
        response = self.client.get('/')
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.headers['Location'], '/profile')
        response = self.client.get('/profile')
        self.assertIn('Welcome to DodoBook', response.text)
        self.assertIn('Choose Picture', response.text)
        self.assertNotIn('Delete DodoBook profile</button>', response.text)
        response = self.client.post('/api/user/update', data={'username': 'My Book Name'},
                                    headers={'X-CSRFToken': self.token()})
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json['success'])
        self.assertEqual(self.client.get('/').status_code, 200)
        self.assertNotIn('Welcome to DodoBook', self.client.get('/profile').text)
        self.assertEqual(self.account['username'], f'account{self.account["id"]}')

    def test_picture_and_account_isolation(self):
        token = self.token()
        response = self.client.post('/api/user/update', data={
            'username': 'Name with icon', 'profilepic': (io.BytesIO(b'test-image'), 'icon.png'),
            'id': '900', 'user_id': '900',
        }, headers={'X-CSRFToken': token})
        self.assertEqual(response.status_code, 200)
        with self.book.app.app_context():
            profile = self.book.User.query.filter_by(username='Name with icon').one()
            picture = Path(self.book.app.root_path) / 'static' / profile.profile_pic
            self.assertTrue(profile.profile_completed)
            self.assertEqual(picture.read_bytes(), b'test-image')
            existing = self.book.db.session.get(self.book.User, 900)
            self.assertEqual(existing.username, 'Existing profile')
        self.user = dict(self.account, id=1000 + self.account['id'], username='other-account')
        self.assertEqual(self.client.get('/').headers['Location'], '/profile')
        self.assertIn('Welcome to DodoBook', self.client.get('/profile').text)

    def test_yap_setup_uses_shared_profile_and_chat_theme(self):
        self.service = 'dodoyap'
        self.assertEqual(self.client.get('/').headers['Location'], '/profile')
        self.assertEqual(self.client.get('/api/chat/messages?type=direct&id=900').status_code, 409)
        page = self.client.get('/profile').text
        self.assertIn('Welcome to dodoYap', page)
        self.assertIn('dodoyap.css', page)
        response = self.client.post('/api/user/update', data={'username': 'Shared chat profile'},
                                    headers={'X-CSRFToken': self.token()})
        self.assertEqual(response.status_code, 200)
        self.assertNotIn('id="feed"', self.client.get('/').text)
        self.service = 'dodobook'
        self.assertIn('id="feed"', self.client.get('/').text)
        self.assertEqual(self.client.get('/api/user/settings').json['username'], 'Shared chat profile')

    def test_yap_discovers_only_chats_the_account_can_open(self):
        self.service = 'dodoyap'
        token = self.token()
        self.client.post('/api/user/update', data={'username': 'Yap discovery'},
                         headers={'X-CSRFToken': token})
        self.assertFalse(self.client.get('/api/unread?find_chat=1').json['first_chat'])
        empty = self.client.get('/').text
        self.assertIn('No chats yet.', empty)
        self.assertRegex(empty, r'id="chat-input-field"[^>]* disabled')
        response = self.client.post('/api/groups/create', data={'name': 'First Yap group'},
                                    headers={'X-CSRFToken': token})
        self.assertEqual(response.status_code, 302)
        self.assertTrue(self.client.get('/api/unread?find_chat=1').json['first_chat'])
        self.assertIn('First Yap group', self.client.get('/').text)
        with self.book.app.app_context():
            user = self.book.profiles(self.account)
            membership = self.book.GroupMember.query.filter_by(user_id=user.id).one()
            membership.status = 'invited'
            self.book.db.session.commit()
        self.assertFalse(self.client.get('/api/unread?find_chat=1').json['first_chat'])
        self.service = 'dodobook'
        self.assertNotIn('first_chat', self.client.get('/api/unread?find_chat=1').json)

    def test_invalid_or_duplicate_name_keeps_setup_pending(self):
        token = self.token()
        for name, status in [('', 400), ('Existing profile', 409), ('x' * 51, 400)]:
            response = self.client.post('/api/user/update', data={'username': name}, headers={'X-CSRFToken': token})
            self.assertEqual(response.status_code, status)
            self.assertEqual(self.client.get('/').headers['Location'], '/profile')

    def test_setup_blocks_social_api_and_requires_csrf(self):
        self.assertEqual(self.client.get('/api/unread').status_code, 409)
        self.assertEqual(self.client.get('/makeapost').headers['Location'], '/profile')
        self.assertEqual(self.client.post('/api/user/update', data={'username': 'No CSRF'}).status_code, 400)
        self.assertEqual(self.client.get('/').headers['Location'], '/profile')

    def test_signed_out_requests_still_require_signin(self):
        self.user = None
        self.assertEqual(self.client.get('/profile').status_code, 303)
        self.assertEqual(self.client.post('/api/user/update', data={'username': 'Guest'}).status_code, 400)
        self.assertEqual(self.client.get('/api/user/settings').status_code, 401)

    def test_existing_profile_migration_and_repeated_initialization(self):
        self.book.init_db()
        with self.book.app.app_context():
            existing = self.book.db.session.get(self.book.User, 900)
            self.assertTrue(existing.profile_completed)
            self.assertEqual(existing.username, 'Existing profile')


if __name__ == '__main__':
    unittest.main()
