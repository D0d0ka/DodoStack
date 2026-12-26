"""Web Push uses disposable accounts, mocked providers and real payload encryption."""
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from werkzeug.test import Client
from werkzeug.wrappers import Response

from dodo.auth import AccountStore, Identity
from dodo.notifications import PushNotifications, PinnedSession, encode, install, send_webpush, subscription, vapid_subject, PROJECT_CONTACT
from dodo.web import WebApplication, csrf_token


def browser_subscription(token='one'):
    key = ec.generate_private_key(ec.SECP256R1())
    public = key.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    return {'endpoint': 'https://push.example.test/' + token,
            'keys': {'auth': encode(b'0123456789abcdef'), 'p256dh': encode(public)}}


class PushTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='dodo-push-')
        self.addCleanup(self.temp.cleanup)
        self.accounts = AccountStore(Path(self.temp.name) / 'accounts.sqlite3', 'push-test-key')
        self.users = []
        for name in ('alice', 'bob'):
            self.accounts.register(name, 'password123', name + '@example.com', birth_date='2000-01-01',
                first_name='Test', last_name='User', dmail_local=name, approved=True)
            user = self.accounts.account(self.accounts.account_id_by_email(name + '@example.com'))
            self.accounts.accept_terms(user['id'], self.accounts.current_terms()['id'])
            self.users.append(user)
        self.identity = Identity(self.accounts, {'dodoyap': 'dodoyap.example.test'}, 443,
                                 workspace_host='example.test', secure=True)
        self.origin = 'https://dodoyap.example.test'
        self.sender = Mock()
        self.manager = PushNotifications(self.accounts,
            lambda service, origin: self.identity if service == 'dodoyap' and origin == self.origin else None,
            sender=self.sender)
        self.info = browser_subscription()
        self.alice, self.bob = (user['id'] for user in self.users)

    def save(self, account=None, info=None):
        self.manager.save(account or self.alice, 'dodoyap', self.origin, info or self.info)

    def deliver(self, account=None, created=None):
        self.manager.deliver(created or int(time.time()), account or self.alice, 'dodoyap',
                             {'title': 'dodoYap', 'body': 'You have a new message.', 'url': '/', 'data': {}})

    def test_explicit_opt_in_and_account_origin_isolation(self):
        self.deliver()
        self.sender.assert_not_called()
        self.save()
        self.deliver(self.bob)
        self.sender.assert_not_called()
        self.deliver()
        self.assertEqual(self.sender.call_count, 1)
        self.assertTrue(self.manager.enabled(self.alice, 'dodoyap', self.origin, self.info['endpoint']))
        self.assertFalse(self.manager.enabled(self.bob, 'dodoyap', self.origin, self.info['endpoint']))
        self.assertFalse(self.manager.enabled(self.alice, 'dodobook', self.origin, self.info['endpoint']))
        self.manager.remove(self.bob, 'dodoyap', self.origin, self.info['endpoint'])
        self.assertTrue(self.manager.enabled(self.alice, 'dodoyap', self.origin, self.info['endpoint']))
        self.manager.remove(self.alice, 'dodoyap', self.origin, self.info['endpoint'])
        self.sender.reset_mock()
        self.deliver()
        self.sender.assert_not_called()

    def test_shared_browser_requires_explicit_transfer_and_revocation_disables(self):
        self.save()
        self.save(self.bob)
        self.assertFalse(self.manager.enabled(self.alice, 'dodoyap', self.origin, self.info['endpoint']))
        self.deliver()
        self.sender.assert_not_called()
        self.deliver(self.bob)
        self.assertEqual(self.sender.call_count, 1)
        self.accounts.revoke_sessions(self.bob)
        self.assertFalse(self.manager.enabled(self.bob, 'dodoyap', self.origin, self.info['endpoint']))
        self.sender.reset_mock()
        self.deliver(self.bob)
        self.sender.assert_not_called()

    def test_presence_expiry_and_stale_events(self):
        self.save()
        self.manager.presence(self.alice, 'dodoyap', self.origin, self.info['endpoint'], True)
        self.deliver()
        self.sender.assert_not_called()
        self.manager.presence(self.alice, 'dodoyap', self.origin, self.info['endpoint'], False)
        self.deliver(created=int(time.time()) - 301)
        self.sender.assert_not_called()
        self.deliver()
        self.assertEqual(self.sender.call_count, 1)

    def test_closed_browser_lease_defers_without_repeating_other_device(self):
        self.save()
        second = browser_subscription('other-device')
        self.save(info=second)
        self.manager.presence(self.alice, 'dodoyap', self.origin, self.info['endpoint'], True)
        completed = set()
        created = int(time.time())
        payload = {'title': 'dodoYap', 'body': 'New message', 'url': '/', 'data': {}}
        retry_at = self.manager.deliver(created, self.alice, 'dodoyap', payload, completed=completed)
        self.assertIsNotNone(retry_at)
        self.assertEqual(self.sender.call_count, 1)
        self.assertEqual(self.sender.call_args.args[0]['endpoint'], second['endpoint'])
        # No pagehide request: the browser has disappeared and its lease expires.
        with patch('dodo.notifications.time.time', return_value=retry_at + 1):
            self.assertIsNone(self.manager.deliver(created, self.alice, 'dodoyap', payload, completed=completed))
        self.assertEqual(self.sender.call_count, 2)
        self.assertEqual(self.sender.call_args.args[0]['endpoint'], self.info['endpoint'])

    def test_sender_thread_delivers_and_stops(self):
        self.save()
        self.manager.start()
        self.addCleanup(self.manager.stop)
        self.manager.notify('dodoyap', [self.alice], title='Test', body='Test')
        self.manager.queue.join()
        self.assertEqual(self.sender.call_count, 1)
        self.manager.stop()
        self.assertFalse(self.manager.thread.is_alive())

    def test_access_terms_and_missing_service_rechecked_before_send(self):
        self.save()
        for method in ('account_destination', 'can_access_service'):
            with patch.object(self.identity, method, return_value='/terms/accept' if method == 'account_destination' else False):
                self.deliver()
        with patch.object(self.manager, 'resolve_identity', return_value=None):
            self.deliver()
        self.sender.assert_not_called()

    def test_expired_endpoint_removed_transient_failure_retained(self):
        self.save()
        error = RuntimeError('provider detail must not be logged')
        error.response = Mock(status_code=503)
        self.sender.side_effect = error
        self.deliver()
        self.assertTrue(self.manager.enabled(self.alice, 'dodoyap', self.origin, self.info['endpoint']))
        error.response.status_code = 410
        self.deliver()
        self.assertFalse(self.manager.enabled(self.alice, 'dodoyap', self.origin, self.info['endpoint']))

    def test_keys_and_subscriptions_survive_restart_and_delete_cascades(self):
        self.save(self.bob)
        restarted = PushNotifications(self.accounts, lambda *_: self.identity, sender=self.sender)
        self.assertEqual(restarted.public_key, self.manager.public_key)
        self.assertEqual(restarted.private_key, self.manager.private_key)
        self.assertTrue(restarted.enabled(self.bob, 'dodoyap', self.origin, self.info['endpoint']))
        self.accounts.restrict_account(self.alice, self.bob, delete=True)
        with closing(self.accounts.connect()) as db, db:
            self.assertEqual(db.execute('SELECT count(*) FROM push_subscriptions').fetchone()[0], 0)

    def test_delivery_status_migration_preserves_existing_opt_in_and_keys(self):
        self.save()
        with closing(self.accounts.connect()) as db, db:
            db.execute('ALTER TABLE push_subscriptions RENAME TO legacy_push_subscriptions')
            db.execute('''CREATE TABLE push_subscriptions (
                endpoint TEXT PRIMARY KEY, account_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                service TEXT NOT NULL, origin TEXT NOT NULL, subscription TEXT NOT NULL,
                session_version INTEGER NOT NULL, created INTEGER NOT NULL,
                visible_until INTEGER NOT NULL DEFAULT 0)''')
            db.execute('INSERT INTO push_subscriptions SELECT endpoint,account_id,service,origin,subscription,'
                       'session_version,created,visible_until FROM legacy_push_subscriptions')
            db.execute('DROP TABLE legacy_push_subscriptions')
        upgraded = PushNotifications(self.accounts, lambda *_: self.identity, sender=self.sender)
        self.assertEqual(upgraded.public_key, self.manager.public_key)
        self.assertEqual(upgraded.status(self.alice, 'dodoyap', self.origin, self.info['endpoint']),
                         {'enabled': True, 'last_result': 'never', 'last_attempt': 0})

    def test_bounded_queue_and_device_count(self):
        for number in range(10):
            self.save(info=browser_subscription(str(number)))
        with self.assertRaises(ValueError):
            self.save(info=browser_subscription('eleven'))
        for _ in range(256):
            self.manager.notify('dodoyap', [self.alice], title='Test', body='Test')
        with self.assertLogs('dodo.notifications', level='WARNING'):
            self.manager.notify('dodoyap', [self.alice], title='Test', body='Test')
        self.assertEqual(self.manager.queue.qsize(), 256)
        with self.assertRaises(ValueError):
            self.manager.notify('dodoyap', [self.alice], title='Test', body='Test', url='//evil.test')

    def test_large_group_filters_opted_out_members_and_duplicate_ids(self):
        self.save(self.bob)
        self.manager.notify('dodoyap', [self.alice] * 1000 + [self.bob, self.bob], title='Test', body='Test')
        self.assertEqual(self.manager.queue.qsize(), 1)
        self.assertEqual(self.manager.queue.get_nowait()[1], self.bob)

    def test_reenable_prunes_revoked_devices(self):
        for number in range(10):
            self.save(info=browser_subscription(str(number)))
        self.accounts.revoke_sessions(self.alice)
        self.save(info=browser_subscription('new-device'))
        with closing(self.accounts.connect()) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM push_subscriptions').fetchone()[0], 1)

    def test_invalid_subscriptions(self):
        for endpoint in ('http://127.0.0.1/push', 'https://name:password@push.test/',
                         'https://push.test:444/', 'https://push.test/#fragment', 'https://push.test/\n'):
            with self.subTest(endpoint=endpoint), self.assertRaises(ValueError):
                subscription(dict(self.info, endpoint=endpoint))
        with self.assertRaises(ValueError):
            subscription(dict(self.info, keys={'p256dh': 'bad', 'auth': 'bad'}))

    def test_transport_uses_real_vapid_and_encrypted_payload(self):
        import http_ece
        private = ec.generate_private_key(ec.SECP256R1())
        public = private.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
        info = dict(self.info, keys={'p256dh': encode(public), 'auth': self.info['keys']['auth']})
        # requests.Response is expected by pywebpush.
        from requests import Response as ProviderResponse
        reply = ProviderResponse()
        reply.status_code = 201
        reply._content = b''
        with patch.object(PinnedSession, 'post', return_value=reply) as post:
            send_webpush(info, {'body': 'Functional encryption test'}, self.manager.private_key, PROJECT_CONTACT)
        args, kwargs = post.call_args
        self.assertEqual(args[0], info['endpoint'])
        self.assertIn('vapid ', kwargs['headers']['authorization'].lower())
        plaintext = http_ece.decrypt(kwargs['data'], private_key=private,
                                     auth_secret=b'0123456789abcdef', version='aes128gcm')
        self.assertEqual(json.loads(plaintext), {'body': 'Functional encryption test'})

    def test_local_contact_works_with_safari_and_public_contact_keeps_port(self):
        self.assertEqual(vapid_subject('http://localhost:8000'), PROJECT_CONTACT)
        self.assertEqual(vapid_subject('http://dodoyap.localhost:8000'), PROJECT_CONTACT)
        self.assertEqual(vapid_subject('https://workspace.example.com:8443/'), 'https://workspace.example.com:8443')
        self.assertEqual(vapid_subject('', 'mailto:owner@example.com'), 'mailto:owner@example.com')
        for value in ('https://localhost', 'http://example.com', 'https://name:password@example.com'):
            with self.assertRaises(ValueError):
                vapid_subject('', value)

    def test_explicit_browser_test_scope_cooldown_and_provider_status(self):
        self.save()
        other = browser_subscription('other')
        self.save(info=other)
        self.manager.presence(self.alice, 'dodoyap', self.origin, self.info['endpoint'], True)
        self.assertEqual(self.manager.test(self.bob, 'dodoyap', self.origin, self.info['endpoint']), 'disabled')
        self.assertEqual(self.manager.test(self.alice, 'dodoyap', self.origin, self.info['endpoint']), 'queued')
        self.assertEqual(self.manager.test(self.alice, 'dodoyap', self.origin, self.info['endpoint']), 'cooldown')
        self.manager.deliver(*self.manager.queue.get_nowait())
        self.assertEqual(self.sender.call_count, 1)
        self.assertTrue(self.sender.call_args.args[1]['test'])
        self.assertNotIn('_target', self.sender.call_args.args[1])
        self.assertEqual(self.manager.status(self.alice, 'dodoyap', self.origin, self.info['endpoint'])['last_result'], 'sent')
        failure = RuntimeError('must not leak provider details')
        failure.response = Mock(status_code=403)
        self.sender.side_effect = failure
        self.manager.presence(self.alice, 'dodoyap', self.origin, self.info['endpoint'], False)
        with self.assertLogs('dodo.notifications', level='ERROR') as logs:
            self.deliver()
        self.assertEqual(self.manager.status(self.alice, 'dodoyap', self.origin, self.info['endpoint'])['last_result'], 'provider_403')
        self.assertNotIn('must not leak', str(logs.output))
        self.assertNotIn(self.info['endpoint'], str(logs.output))

    def test_private_dns_and_redirects_never_followed(self):
        from dodo.federation import FederationError
        with patch('dodo.federation.socket.getaddrinfo', return_value=[(2, 1, 6, '', ('127.0.0.1', 443))]), \
             self.assertRaises(FederationError):
            PinnedSession().post(self.info['endpoint'], data=b'test')
        connection = Mock()
        connection.getresponse.return_value.status = 302
        with patch('dodo.notifications.PublicHTTPS', return_value=connection):
            response = PinnedSession().post(self.info['endpoint'], data=b'test')
        self.assertEqual(response.status_code, 302)
        self.assertEqual(connection.request.call_count, 1)
        connection.close.assert_called_once()

    def test_routes_use_shared_identity_csrf_and_current_device(self):
        app = WebApplication(__name__)
        app.state['notifications'] = self.manager
        install(app, services={'dodoyap'}, authorize=lambda account_id, data: True)
        @app.route('/token')
        def token():
            return csrf_token()
        user = self.users[0]
        service = 'dodoyap'
        def wsgi(environ, start_response):
            return app.serve(environ, start_response, path=environ['PATH_INFO'],
                             identity=self.identity, user=user, service=service)
        client = Client(wsgi, Response)
        csrf = client.get('/token').text
        data = {'action': 'enable', 'subscription': self.info}
        self.assertEqual(client.post('/_push/subscription', json=data).status_code, 400)
        response = client.post('/_push/subscription', json=data, headers={'X-CSRFToken': csrf})
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json['enabled'])
        response = client.post('/_push/subscription', json={'action': 'test', 'endpoint': self.info['endpoint']},
                               headers={'X-CSRFToken': csrf})
        self.assertEqual(response.status_code, 202)
        self.assertEqual(client.get('/_push/check?device=' + hashlib.sha256(
            self.info['endpoint'].encode()).hexdigest() + '&test=yes').json['allowed'], True)
        worker = client.get('/_push/worker.js')
        self.assertEqual(worker.headers['Service-Worker-Allowed'], '/')
        self.assertIn('text/javascript', worker.content_type)
        worker.close()
        user = None
        self.assertEqual(client.get('/_push/status').status_code, 401)
        user = self.users[0]
        service = 'dodobook'
        self.assertEqual(client.get('/_push/status').status_code, 404)


class NotificationHTTPTests(unittest.TestCase):
    def test_isolated_host_routes(self):
        from checks.workspace_fixture import copy_workspace
        repo = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory(prefix='dodo-push-http-') as temporary:
            root = Path(temporary)
            copy_workspace(repo, root, activate=False)
            shutil.copytree(root / 'builtin' / 'dodobook', root / 'services' / 'dodobook')
            env = {key: value for key, value in os.environ.items()
                   if not key.startswith(('DODO_', '_DODO_')) and key not in {'SOURCE', 'PYTHONPATH'}}
            env['DODO_SECRET_KEY'] = 'isolated-push-http-key'
            result = subprocess.run([sys.executable, '-m', 'checks.notifications_http_fixture'],
                                    cwd=root, env=env, capture_output=True, text=True, timeout=60)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == '__main__':
    unittest.main()
