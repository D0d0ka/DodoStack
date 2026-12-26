"""Music Web Push uses copied service source, disposable accounts and mocked providers."""
from contextlib import contextmanager
import hashlib
import importlib.util
from io import BytesIO
from pathlib import Path
import re
import shutil
import sqlite3
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

from werkzeug.test import Client
from werkzeug.wrappers import Response

from checks.test_notifications import browser_subscription
from dodo.auth import AccountStore, Identity
from dodo.notifications import PushNotifications


class MusicPushTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='dodomusic-push-')
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        target = self.root / 'dodomusic'
        shutil.copytree(Path(__file__).resolve().parents[1] / 'builtin/dodomusic', target,
                        ignore=shutil.ignore_patterns('instance', '__pycache__', '.env', '.env.*'))
        self.module_name = 'music_push_fixture'
        spec = importlib.util.spec_from_file_location(self.module_name, target / 'app.py',
                                                     submodule_search_locations=[str(target)])
        self.music = importlib.util.module_from_spec(spec)
        sys.modules[self.module_name] = self.music
        def unload():
            for name in list(sys.modules):
                if name == self.module_name or name.startswith(self.module_name + '.'):
                    sys.modules.pop(name, None)
        self.addCleanup(unload)
        spec.loader.exec_module(self.music)
        self.downloads = sys.modules[self.module_name + '.imports']
        self.accounts = AccountStore(self.root / 'accounts.sqlite3', 'music-push-test')
        self.identity = Identity(self.accounts, {'dodomusic': 'music.example.test'}, 443,
                                 workspace_host='example.test', secure=True)
        self.users = [self.accounts.register(name, 'fixture-password', name + '@example.com',
            birth_date='2000-01-01', first_name='Music', last_name='Test', dmail_local=name,
            approved=True, terms_version=self.accounts.current_terms()['id'])
            for name in ('alice', 'bob', 'other')]
        self.users = [self.accounts.account(user['id']) for user in self.users]
        self.origin = 'https://music.example.test'
        self.sender = Mock()
        self.manager = PushNotifications(self.accounts, lambda *_: self.identity, sender=self.sender)
        self.music.app.state['notifications'] = self.manager
        self.devices = [browser_subscription(str(i)) for i in range(3)]
        for user, device in zip(self.users, self.devices):
            self.manager.save(user['id'], 'dodomusic', self.origin, device)
        self.user = self.users[0]
        sessions = {user['id']: self.accounts.issue(dict(sub=user['id'], name=user['username'],
            aud='dodomusic', ver=self.accounts.session_version(user['id']), exp=int(time.time()) + 600))
            for user in self.users}
        def wsgi(environ, start_response):
            if self.user:
                environ['HTTP_COOKIE'] = (environ.get('HTTP_COOKIE', '') + '; '
                    + self.identity.service_session + '=' + sessions[self.user['id']]).lstrip('; ')
            return self.music.app.serve(environ, start_response, path=environ['PATH_INFO'],
                identity=self.identity, user=self.user, service='dodomusic')
        self.client = Client(wsgi, Response)
        @self.music.app.after_request
        def close_uploads(response):
            # The real host closes multipart streams after dispatch as well.
            self.music.request.close()
            return response
        with self.music.store.transaction() as db:
            self.channel = db.execute("INSERT INTO channels(id,owner_id,name) VALUES (1000,?,'Uploader')",
                                      (self.users[0]['id'],)).lastrowid
            db.execute('INSERT INTO channel_follows VALUES (?,?)', (self.users[1]['id'], self.channel))
        self.audio = 'audio/' + 'a' * 32 + '.m4a'
        audio = self.music.MEDIA / self.audio
        audio.parent.mkdir(parents=True)
        audio.write_bytes(b'local audio fixture')

    def csrf(self):
        response = self.client.get('/')
        self.assertEqual(response.status_code, 200)
        return re.search(r'name="csrf-token" content="([^"]+)"', response.text).group(1)

    def upload(self, visibility='public', *, title='Sensitive song title'):
        fields = dict(csrf_token=self.csrf(), title=title, visibility=visibility,
                      audio=(BytesIO(b'local upload fixture'), 'song.wav'))
        with patch.object(self.music, 'save_audio', return_value=(self.audio, 100)):
            return self.client.post('/track/save', data=fields)

    def publish(self, visibility='public'):
        response = self.upload(visibility)
        self.assertEqual(response.status_code, 303, response.text)
        return int(response.headers['Location'].rsplit('/', 1)[-1])

    def check(self, track_id, index=1):
        self.user = self.users[index]
        device = hashlib.sha256(self.devices[index]['endpoint'].encode()).hexdigest()
        return self.client.get(f'/_push/check?device={device}&track_id={track_id}')

    def test_new_upload_notifies_current_followers_once_after_commit(self):
        # Even a stale self-follow must never notify the uploader.
        with self.music.store.transaction() as db:
            db.execute('INSERT INTO channel_follows VALUES (?,?)', (self.users[0]['id'], self.channel))
        original = self.manager.notify
        def verify_commit(service, recipients, **kwargs):
            with self.music.store.transaction() as db:
                self.assertIsNotNone(db.execute('SELECT 1 FROM tracks WHERE id=?', (kwargs['data']['track_id'],)).fetchone())
            original(service, recipients, **kwargs)
        with patch.object(self.manager, 'notify', side_effect=verify_commit):
            track = self.publish()
        job = self.manager.queue.get_nowait()
        self.assertEqual(job[1], self.users[1]['id'])
        self.assertNotEqual(job[1], self.channel)
        self.assertTrue(self.manager.queue.empty())
        self.assertNotIn('Sensitive song title', str(job))
        self.manager.deliver(*job)
        self.sender.assert_called_once()
        self.assertEqual(self.sender.call_args.args[1]['url'], f'/track/{track}')
        self.assertTrue(self.check(track).json['allowed'])
        self.assertFalse(self.check(track, index=2).json['allowed'])
        self.assertFalse(self.check(2**64).json['allowed'])
        self.assertFalse(self.check('invalid').json['allowed'])

    def test_private_uploads_edits_and_failed_transactions_do_not_notify(self):
        track = self.publish('private')
        self.assertTrue(self.manager.queue.empty())
        response = self.client.post('/track/save', data=dict(csrf_token=self.csrf(), id=track,
                                    title='Edited song', visibility='public'))
        self.assertEqual(response.status_code, 303)
        self.assertTrue(self.manager.queue.empty())
        original = self.music.store.transaction
        @contextmanager
        def fail_commit():
            with original() as db:
                yield db
                if db.execute("SELECT 1 FROM tracks WHERE title='Unsaved song'").fetchone():
                    raise sqlite3.OperationalError('fixture commit failed')
        with patch.object(self.music.store, 'transaction', side_effect=fail_commit):
            response = self.upload(title='Unsaved song')
        self.assertEqual(response.status_code, 503)
        self.assertTrue(self.manager.queue.empty())
        with original() as db:
            self.assertIsNone(db.execute("SELECT 1 FROM tracks WHERE title='Unsaved song'").fetchone())

    def test_delivery_and_display_recheck_follow_visibility_listening_and_deletion(self):
        for change in ('unfollow', 'private', 'listened', 'delete'):
            with self.subTest(change=change):
                self.user = self.users[0]
                with self.music.store.transaction() as db:
                    db.execute('INSERT OR IGNORE INTO channel_follows VALUES (?,?)', (self.users[1]['id'], self.channel))
                track = self.publish('followers')
                job = self.manager.queue.get_nowait()
                self.assertTrue(self.check(track).json['allowed'])
                with self.music.store.transaction() as db:
                    if change == 'unfollow':
                        db.execute('DELETE FROM channel_follows WHERE account_id=?', (self.users[1]['id'],))
                    elif change == 'private':
                        db.execute('UPDATE tracks SET followers_only=0 WHERE id=?', (track,))
                    elif change == 'listened':
                        db.execute('INSERT INTO listening VALUES (?,?,0,0)', (self.users[1]['id'], track))
                    else:
                        db.execute('DELETE FROM tracks WHERE id=?', (track,))
                self.assertFalse(self.check(track).json['allowed'])
                self.manager.deliver(*job)
                self.sender.assert_not_called()

    def imported(self, visibility='public'):
        self.user = self.users[0]
        with patch.object(self.music.imports, 'wake'):
            response = self.client.post('/youtube-imports', data=dict(csrf_token=self.csrf(),
                url='https://youtu.be/push0000001', visibility=visibility))
        self.assertEqual(response.status_code, 303, response.text)
        result = dict(title='Sensitive imported title', artist='Primary artist', artists=['Primary artist', 'Second artist'],
            source_key='fixture:primary', audio=self.audio, cover=None, duration=100)
        with patch.object(self.downloads, 'download', return_value=result):
            self.music.imports.run(lambda _: True)
        with self.music.store.transaction() as db:
            job = db.execute("SELECT * FROM import_jobs WHERE video_id='push0000001'").fetchone()
        self.assertEqual(job['state'], 'done')
        return job['track_id']

    def test_import_credits_deduplicate_recipients_and_followers_only_excludes_artist_followers(self):
        with self.music.store.transaction() as db:
            for name in ('Primary artist', 'Second artist'):
                key = self.downloads.artist_key(name)
                channel = db.execute('INSERT INTO channels(source_key,name) VALUES (?,?)', (key, name)).lastrowid
                for user in self.users[1:]:
                    db.execute('INSERT INTO channel_follows VALUES (?,?)', (user['id'], channel))
        track = self.imported('followers')
        job = self.manager.queue.get_nowait()
        self.assertEqual(job[1], self.users[1]['id'])
        self.assertTrue(self.manager.queue.empty())
        self.assertTrue(self.check(track).json['allowed'])
        self.assertFalse(self.check(track, index=2).json['allowed'])
        self.manager.deliver(*job)
        self.sender.assert_called_once()
        self.assertNotIn('Sensitive imported title', str(self.sender.call_args))

    def test_public_import_notifies_secondary_artist_followers_and_commits_before_callback(self):
        with self.music.store.transaction() as db:
            channel = db.execute('INSERT INTO channels(source_key,name) VALUES (?,?)',
                (self.downloads.artist_key('Second artist'), 'Second artist')).lastrowid
            db.execute('INSERT INTO channel_follows VALUES (?,?)', (self.users[1]['id'], channel))
        original = self.music.imports.on_published
        def callback(track_id):
            with self.music.store.transaction() as db:
                self.assertEqual(db.execute('SELECT state FROM import_jobs WHERE track_id=?', (track_id,)).fetchone()[0], 'done')
            original(track_id)
        self.music.imports.on_published = Mock(side_effect=callback)
        track = self.imported()
        self.music.imports.on_published.assert_called_once_with(track)
        job = self.manager.queue.get_nowait()
        self.assertEqual(job[1], self.users[1]['id'])
        self.assertTrue(self.manager.queue.empty())

    def test_notification_failure_does_not_fail_committed_import(self):
        self.music.imports.on_published = Mock(side_effect=RuntimeError('fixture failure'))
        with self.assertLogs(self.downloads.__name__, level='WARNING'):
            track = self.imported()
        with self.music.store.transaction() as db:
            self.assertIsNotNone(db.execute('SELECT 1 FROM tracks WHERE id=?', (track,)).fetchone())
        self.assertTrue((self.music.MEDIA / self.audio).is_file())

    def test_controls_assets_identity_csrf_and_explicit_disable(self):
        response = self.client.get('/')
        self.assertIn('id="music-push-toggle"', response.text)
        self.assertIn('id="music-push-test"', response.text)
        self.assertIn('crossorigin="use-credentials"', response.text)
        manifest = self.client.get('/static/music.webmanifest')
        self.assertEqual(manifest.json['display'], 'standalone')
        manifest.close()
        for asset in ('/_push/worker.js', '/_push/client.js', '/static/music-notifications.js'):
            response = self.client.get(asset)
            self.assertEqual(response.status_code, 200)
            self.assertIn('javascript', response.content_type)
            response.close()
        self.user = self.users[1]
        csrf = self.csrf()
        data = dict(action='disable', endpoint=self.devices[1]['endpoint'])
        self.assertEqual(self.client.post('/_push/subscription', json=data).status_code, 400)
        response = self.client.post('/_push/subscription', json=data, headers={'X-CSRFToken': csrf})
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json['enabled'])
        self.user = self.users[0]
        track = self.publish()
        self.assertTrue(self.manager.queue.empty())
        self.assertFalse(self.check(track).json['allowed'])
        self.user = None
        self.assertEqual(self.client.get('/_push/check').status_code, 401)


if __name__ == '__main__':
    unittest.main()
