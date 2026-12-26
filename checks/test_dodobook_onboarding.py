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

    def test_social_profiles_following_and_privacy(self):
        token = self.token()
        headers = {'X-CSRFToken': token}
        self.client.post('/api/user/update', data={'username': 'Social viewer'}, headers=headers)
        book = self.book
        with book.app.app_context():
            viewer_id = book.profiles(self.account).id
            target = book.User(username='Social target', bio='<script>private?</script>', profile_completed=True)
            other = book.User(username='Social other', profile_completed=True)
            book.db.session.add_all([target, other])
            book.db.session.flush()
            target_id, other_id = target.id, other.id
            public = book.Post(user_id=target_id, title='Target public post', content='hello')
            private = book.Post(user_id=target_id, title='Target friends post', content='secret', visibility='friends')
            book.db.session.add_all([public, private, book.Post(user_id=other_id, title='Other public post')])
            book.db.session.commit()
            private_id = private.id
        url = f'/users/{target_id}'
        page = self.client.get(url)
        self.assertEqual(page.status_code, 200)
        self.assertIn('Target public post', page.text)
        self.assertNotIn('Target friends post', page.text)
        self.assertNotIn('Other public post', page.text)
        self.assertIn('&lt;script&gt;', page.text)
        self.assertIn('Add friend', page.text)
        self.assertIn('>Follow</button>', page.text)
        self.assertIn(url, self.client.get('/').text)
        self.assertNotIn('Target public post', self.client.get('/?feed=following').text)
        follow_url = f'/api/follows/{target_id}'
        self.assertEqual(self.client.post(follow_url).status_code, 400)
        for _ in range(2):
            self.assertTrue(self.client.post(follow_url, headers=headers).json['success'])
        page = self.client.get('/?feed=following').text
        self.assertIn('Target public post', page)
        self.assertNotIn('Target friends post', page)
        self.assertNotIn('Other public post', page)
        self.assertIn('>Unfollow</button>', self.client.get(url).text)
        self.assertEqual(self.client.post(f'/api/posts/{private_id}/like', headers=headers).status_code, 404)
        self.assertTrue(self.client.post('/api/friends/request', json={'user_id': target_id}, headers=headers).json['success'])
        self.assertIn('Cancel friend request', self.client.get(url).text)
        with book.app.app_context():
            friendship = book.Friendship.query.filter_by(requester_id=viewer_id, addressee_id=target_id).one()
            friendship_id = friendship.id
        self.assertTrue(self.client.delete(f'/api/friends/cancel/{friendship_id}', headers=headers).json['success'])
        with book.app.app_context():
            friendship = book.Friendship(requester_id=target_id, addressee_id=viewer_id)
            book.db.session.add(friendship)
            book.db.session.commit()
            friendship_id = friendship.id
        self.assertIn('Accept friend request', self.client.get(url).text)
        self.assertTrue(self.client.post('/api/friends/respond', json={
            'friendship_id': friendship_id, 'action': 'accept'}, headers=headers).json['success'])
        self.assertIn('Target friends post', self.client.get(url).text)
        self.assertIn('Target friends post', self.client.get('/?feed=following').text)
        self.assertEqual(self.client.post(f'/api/follows/{viewer_id}', headers=headers).status_code, 400)
        self.assertEqual(self.client.post('/api/friends/request', json={'user_id': viewer_id}, headers=headers).status_code, 400)
        self.assertEqual(self.client.delete(follow_url).status_code, 400)
        self.assertTrue(self.client.delete(follow_url, headers=headers).json['success'])
        self.assertNotIn('Target public post', self.client.get('/?feed=following').text)
        # Following is per viewer, including when a second profile follows the same author.
        with book.app.app_context():
            book.db.session.add(book.Follow(follower_id=other_id, followed_id=target_id))
            book.db.session.commit()
        self.assertNotIn('Target public post', self.client.get('/?feed=following').text)
        self.service = 'dodoyap'
        self.assertEqual(self.client.get(url).status_code, 404)
        self.assertEqual(self.client.post(follow_url, headers={'X-CSRFToken': self.token()}).status_code, 404)
        self.assertNotIn('feed-tabs', self.client.get('/').text)
        self.service = 'dodobook'
        with book.app.app_context():
            book.soft_delete_user(book.db.session.get(book.User, target_id))
            book.db.session.commit()
            self.assertEqual(book.Follow.query.filter_by(followed_id=target_id).count(), 0)
        self.assertEqual(self.client.get(url).status_code, 404)
        self.assertEqual(self.client.post(follow_url, headers=headers).status_code, 404)
        self.assertEqual(self.client.get('/users/999999').status_code, 404)
        self.user = None
        self.assertEqual(self.client.get(f'/users/{other_id}').status_code, 303)
        self.assertEqual(self.client.get('/?feed=following').status_code, 303)

    def test_follower_count_directory_and_followers_only_posts(self):
        book = self.book
        headers = {'X-CSRFToken': self.token()}
        self.client.post('/api/user/update', data={'username': 'Followers author'}, headers=headers)
        response = self.client.post('/api/posts/create', data={
            'title': 'Followers exclusive', 'content': 'Only my followers', 'visibility': 'followers',
            'postmedia': (io.BytesIO(b'isolated follower image'), 'followers.png'),
        }, headers=headers)
        self.assertEqual(response.status_code, 302)
        with book.app.app_context():
            author_id = book.profiles(self.account).id
            post = book.Post.query.filter_by(user_id=author_id, title='Followers exclusive').one()
            self.assertEqual(post.visibility, 'followers')
            post_id = post.id
            image_url = '/static/' + book.PostImage.query.filter_by(post_id=post_id).one().filename
        self.assertIn('Followers exclusive', self.client.get('/').text)
        self.assertIn('Followers only', self.client.get(f'/users/{author_id}').text)
        with self.client.get(image_url) as image:
            self.assertEqual(image.status_code, 200)
            self.assertEqual(image.data, b'isolated follower image')
        self.assertIn('value="followers"', self.client.get('/makeapost').text)
        self.user = dict(self.account, id=self.account['id'] + 50000, username='follower-viewer')
        headers = {'X-CSRFToken': self.token()}
        self.client.post('/api/user/update', data={'username': 'Followers viewer'}, headers=headers)
        with book.app.app_context():
            viewer_id = book.profiles(self.user).id
            book.db.session.add(book.Friendship(requester_id=author_id, addressee_id=viewer_id, status='accepted'))
            # The author following the viewer must not grant the viewer access.
            book.db.session.add(book.Follow(follower_id=author_id, followed_id=viewer_id))
            book.db.session.commit()
        profile_url = f'/users/{author_id}'
        for path in ['/', profile_url, '/?feed=following']:
            self.assertNotIn('Followers exclusive', self.client.get(path).text)
        self.assertIn('0 followers', self.client.get(profile_url).text)
        self.assertIn("You aren't following anyone yet", self.client.get('/?feed=profiles').text)
        self.assertEqual(self.client.get(image_url).status_code, 404)
        self.assertEqual(self.client.post(f'/api/posts/{post_id}/like', headers=headers).status_code, 404)
        self.assertEqual(self.client.post(f'/api/posts/{post_id}/comment', json={'text': 'hidden'}, headers=headers).status_code, 404)
        for _ in range(2):
            self.assertTrue(self.client.post(f'/api/follows/{author_id}', headers=headers).json['success'])
        self.assertIn('1 follower</p>', self.client.get(profile_url).text)
        for path in ['/', profile_url, '/?feed=following']:
            self.assertIn('Followers exclusive', self.client.get(path).text)
        directory = self.client.get('/?feed=profiles').text
        self.assertIn('Profiles you follow', directory)
        self.assertIn('Followers author', directory)
        self.assertIn('1 followed', directory)
        self.assertNotIn('Followers exclusive', directory)
        self.assertIn(f'href="{profile_url}"', directory)
        with self.client.get(image_url) as image:
            self.assertEqual(image.status_code, 200)
            self.assertEqual(image.data, b'isolated follower image')
        self.assertTrue(self.client.post(f'/api/posts/{post_id}/like', headers=headers).json['liked'])
        self.assertTrue(self.client.post(f'/api/posts/{post_id}/comment', json={'text': 'visible'}, headers=headers).json['success'])
        book.init_db()
        self.assertIn('1 follower</p>', self.client.get(profile_url).text)
        self.assertTrue(self.client.delete(f'/api/follows/{author_id}', headers=headers).json['success'])
        self.assertIn('0 followers', self.client.get(profile_url).text)
        self.assertNotIn(f'class="followed-profile profile-link" href="{profile_url}"', self.client.get('/?feed=profiles').text)
        for path in ['/', profile_url, '/?feed=following']:
            self.assertNotIn('Followers exclusive', self.client.get(path).text)
        self.assertEqual(self.client.get(image_url).status_code, 404)
        self.assertEqual(self.client.post(f'/api/posts/{post_id}/like', headers=headers).status_code, 404)
        self.assertEqual(self.client.post(f'/api/posts/{post_id}/comment', json={'text': 'revoked'}, headers=headers).status_code, 404)
        self.service = 'dodoyap'
        self.assertNotIn('Profiles you follow', self.client.get('/?feed=profiles').text)

    def test_existing_profile_migration_and_repeated_initialization(self):
        self.book.init_db()
        with self.book.app.app_context():
            existing = self.book.db.session.get(self.book.User, 900)
            self.assertTrue(existing.profile_completed)
            self.assertEqual(existing.username, 'Existing profile')


if __name__ == '__main__':
    unittest.main()
