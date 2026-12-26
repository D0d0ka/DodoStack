"""DodoYap notifications use copied service source and disposable shared accounts."""
import hashlib
import importlib.util
from pathlib import Path
import re
import shutil
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from werkzeug.test import Client
from werkzeug.wrappers import Response

from checks.test_notifications import browser_subscription
from dodo.auth import AccountStore, Identity
from dodo.notifications import PushNotifications


class YapPushTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='dodoyap-push-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        source = Path(__file__).resolve().parents[1] / 'builtin' / 'dodobook'
        target = self.root / 'dodobook'
        shutil.copytree(source, target, ignore=shutil.ignore_patterns('instance', 'uploads', '__pycache__', '.env'))
        name = 'dodoyap_push_fixture'
        spec = importlib.util.spec_from_file_location(name, target / 'server.py')
        self.book = importlib.util.module_from_spec(spec)
        sys.modules[name] = self.book
        self.addCleanup(sys.modules.pop, name, None)
        spec.loader.exec_module(self.book)
        self.addCleanup(self.book.db.engine.dispose)
        self.addCleanup(self.book.db.session.remove)
        self.accounts = AccountStore(self.root / 'accounts.sqlite3', 'yap-push-test')
        self.identity = Identity(self.accounts,
            {'dodoyap': 'dodoyap.example.test', 'dodobook': 'dodobook.example.test'}, 443,
            workspace_host='example.test', secure=True)
        self.sender = Mock()
        self.origin = 'https://dodoyap.example.test'
        self.manager = PushNotifications(self.accounts, lambda *_: self.identity, sender=self.sender)
        self.book.app.state['notifications'] = self.manager
        self.service = 'dodoyap'
        self.user = None
        def wsgi(environ, start_response):
            return self.book.app.serve(environ, start_response, path=environ['PATH_INFO'],
                                     identity=self.identity, user=self.user, service=self.service)
        self.client = Client(wsgi, Response)
        self.users, self.profiles, self.devices = {}, {}, {}
        with self.book.app.app_context():
            # Local profile IDs must never be treated as shared account IDs.
            self.book.db.session.add(self.book.User(id=900, username='Legacy profile', profile_completed=True))
            self.book.db.session.commit()
        for name in ('alice', 'bob', 'invited'):
            user = self.accounts.register(name, 'fixture-password', name + '@example.com',
                birth_date='2000-01-01', first_name='Test', last_name='User', dmail_local=name,
                approved=True, terms_version=self.accounts.current_terms()['id'])
            self.users[name] = user
            self.user = user
            self.client.post('/api/user/update', data={'username': name}, headers=self.headers())
            with self.book.app.app_context():
                self.profiles[name] = self.book.profiles(user).id
            self.devices[name] = browser_subscription(name)
            self.manager.save(user['id'], 'dodoyap', self.origin, self.devices[name])
        self.user = self.users['alice']
        with self.book.app.app_context():
            self.book.db.session.add(self.book.Friendship(requester_id=self.profiles['alice'],
                addressee_id=self.profiles['bob'], status='accepted'))
            self.book.db.session.commit()

    def headers(self):
        page = self.client.get('/profile')
        csrf = re.search(r"headers.set\('X-CSRFToken', \"([^\"]+)\"\)", page.text).group(1)
        return {'X-CSRFToken': csrf}

    def send(self, kind, chat_id, content='Private message content'):
        response = self.client.post('/api/chat/message', data={'type': kind, 'id': chat_id, 'content': content},
                                    headers=self.headers())
        self.assertEqual(response.status_code, 200, response.text)
        return response.json['message']['id']

    def check(self, name, kind, chat_id, message_id):
        self.user = self.users[name]
        device = hashlib.sha256(self.devices[name]['endpoint'].encode()).hexdigest()
        return self.client.get(f'/_push/check?device={device}&chat_type={kind}&chat_id={chat_id}&message_id={message_id}')

    def test_direct_message_after_commit_recipient_mapping_and_unread_rechecks(self):
        # A message sent through DodoBook still notifies the dodoYap subscriber.
        self.service = 'dodobook'
        message_id = self.send('direct', self.profiles['bob'])
        job = self.manager.queue.get_nowait()
        self.assertEqual(job[1], self.users['bob']['id'])
        self.assertNotEqual(job[1], self.profiles['bob'])
        self.assertNotIn('Private message content', str(job))
        self.manager.deliver(*job)
        self.assertEqual(self.sender.call_count, 1)
        self.assertEqual(self.sender.call_args.args[1]['url'],
                         f'/?chat_type=direct&chat_id={self.profiles["alice"]}')
        self.service = 'dodoyap'
        self.assertTrue(self.check('bob', 'direct', self.profiles['alice'], message_id).json['allowed'])
        self.assertFalse(self.check('invited', 'direct', self.profiles['alice'], message_id).json['allowed'])
        self.assertFalse(self.check('bob', 'direct', self.profiles['alice'], 2**64).json['allowed'])
        self.user = self.users['bob']
        self.client.get(f'/api/chat/messages?type=direct&id={self.profiles["alice"]}')
        self.assertFalse(self.check('bob', 'direct', self.profiles['alice'], message_id).json['allowed'])
        self.sender.reset_mock()
        self.manager.deliver(*job)
        self.sender.assert_not_called()

    def test_group_only_current_members_receive_and_leaving_revokes_delivery(self):
        with self.book.app.app_context():
            group = self.book.Group(name='Test group', created_by=self.profiles['alice'])
            self.book.db.session.add(group)
            self.book.db.session.flush()
            group_id = group.id
            for name in self.users:
                self.book.db.session.add(self.book.GroupMember(group_id=group_id, user_id=self.profiles[name],
                    status='invited' if name == 'invited' else 'member'))
            self.book.db.session.commit()
        message_id = self.send('group', group_id)
        job = self.manager.queue.get_nowait()
        self.assertEqual(job[1], self.users['bob']['id'])
        self.assertTrue(self.manager.queue.empty())
        self.assertTrue(self.check('bob', 'group', group_id, message_id).json['allowed'])
        self.assertFalse(self.check('invited', 'group', group_id, message_id).json['allowed'])
        with self.book.app.app_context():
            membership = self.book.GroupMember.query.filter_by(group_id=group_id, user_id=self.profiles['bob']).one()
            self.book.db.session.delete(membership)
            self.book.db.session.commit()
        self.assertFalse(self.check('bob', 'group', group_id, message_id).json['allowed'])
        self.manager.deliver(*job)
        self.sender.assert_not_called()

    def test_toggle_api_csrf_account_scope_and_disabled_check(self):
        self.user = self.users['bob']
        info = self.devices['bob']
        headers = self.headers()
        data = {'action': 'disable', 'endpoint': info['endpoint'], 'account_id': self.users['alice']['id']}
        self.assertEqual(self.client.post('/_push/subscription', json=data).status_code, 400)
        response = self.client.post('/_push/subscription', json=data, headers=headers)
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json['enabled'])
        self.assertTrue(self.manager.enabled(self.users['alice']['id'], 'dodoyap', self.origin,
                                            self.devices['alice']['endpoint']))
        self.user = self.users['alice']
        message_id = self.send('direct', self.profiles['bob'])
        self.assertFalse(self.check('bob', 'direct', self.profiles['alice'], message_id).json['allowed'])
        self.assertTrue(self.manager.queue.empty())
        self.sender.assert_not_called()

    def test_failed_message_transaction_never_enqueues(self):
        with patch.object(self.book.db.session, 'commit', side_effect=self.book.SQLAlchemyError()):
            response = self.client.post('/api/chat/message', data={
                'type': 'direct', 'id': self.profiles['bob'], 'content': 'Unsaved'}, headers=self.headers())
        self.assertEqual(response.status_code, 500)
        self.assertTrue(self.manager.queue.empty())

    def test_controls_manifest_assets_and_signed_out_access(self):
        self.assertIn('id="push-toggle"', self.client.get('/').text)
        self.assertIn('id="push-test"', self.client.get('/').text)
        self.assertIn('crossorigin="use-credentials"', self.client.get('/').text)
        self.assertIn('id="push-toggle"', self.client.get('/profile').text)
        response = self.client.get('/_push/worker.js')
        self.assertEqual(response.headers['Service-Worker-Allowed'], '/')
        self.assertIn('text/javascript', response.content_type)
        response.close()
        manifest = self.client.get('/static/yap.webmanifest')
        self.assertEqual(manifest.json['display'], 'standalone')
        manifest.close()
        self.service = 'dodobook'
        self.assertNotIn('id="push-toggle"', self.client.get('/').text)
        self.assertEqual(self.client.get('/_push/status').status_code, 404)
        self.user = None
        self.service = 'dodoyap'
        self.assertEqual(self.client.get('/_push/check').status_code, 401)


if __name__ == '__main__':
    unittest.main()
