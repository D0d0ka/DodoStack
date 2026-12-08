"""Executed only in a temporary source copy; uses real loopback HTTP routes."""
from base64 import b64encode
from contextlib import closing, contextmanager
from datetime import datetime
from http.cookies import SimpleCookie
import http.client
import json
import re
import threading
import time
import unittest
from unittest.mock import patch
from urllib.parse import urlencode

from sqlalchemy import event
import server
from services.dodobook import server as book
from services.dodocalender import app as calendar
from services.DodoTV.app.extensions import db as tvdb
from services.DodoTV.app.models import Movie, TVShow


class ServiceChecks(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd = server.DodoServer(('127.0.0.1', 0), None)
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()
        cls.port = cls.httpd.server_address[1]
        cls.identity = server.HOST_ROUTES['localhost'][0]
        cls.bootstrap = server.accounts.register('bootstrap', 'fixturepassword', 'bootstrap@example.com',
            birth_date='2000-01-01', first_name='Test', last_name='Owner', dmail_local='bootstrap', approved=True,
            terms_version=server.accounts.current_terms()['id'])
        cls.users = [server.accounts.register(name, 'fixturepassword', name + '@example.com',
                    birth_date='2000-01-01', first_name='Test', last_name='Fixture',
                    dmail_local=name, approved=True) for name in ('alice', 'bob', 'outsider')]
        for user in cls.users:
            server.accounts.accept_terms(user["id"], server.accounts.current_terms()["id"])
        cls.cookies = {}
        with book.app.app_context():
            cls.profiles = []
            for user in cls.users:
                profile = book.profiles(user)
                profile.profile_completed = True
                cls.profiles.append(profile.id)
            book.db.session.commit()
        with server.service_apps['dodotv'].app_context():
            for i in range(150):
                tvdb.session.add(Movie(title=f'Film {i:03}', description='x' * 20000,
                                      release_year=2000 + i % 20, published=True,
                                      created_at=datetime(2026, 1, i % 28 + 1)))
            tvdb.session.add(Movie(title='Unpublished fixture', published=False))
            tvdb.session.commit()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        cls.thread.join()
        book.db.session.remove()
        book.db.engine.dispose()
        tvdb.session.remove()
        tvdb.engine.dispose()

    def call(self, service, path='/', *, user=0, method='GET', data=None, csrf=None):
        host = 'localhost' if service == 'server' else service + '.localhost'
        jar = self.cookies.setdefault((service, user), {})
        if user is not None:
            account = self.users[user]
            cookie_name = self.identity.main_session if service == 'server' else self.identity.service_session
            jar[cookie_name] = server.accounts.issue({
                'sub': account['id'], 'name': account['username'], 'aud': service,
                'ver': server.accounts.session_version(account['id']), 'exp': int(time.time()) + 600})
        headers = {'Host': host, 'Cookie': '; '.join(f'{key}={value}' for key, value in jar.items())}
        if csrf:
            headers['X-CSRFToken'] = csrf
        if isinstance(data, dict):
            headers['Content-Type'] = 'application/json'
            data = json.dumps(data)
        elif isinstance(data, str):
            headers['Content-Type'] = 'application/x-www-form-urlencoded'
        connection = http.client.HTTPConnection('127.0.0.1', self.port, timeout=20)
        try:
            connection.request(method, path, body=data, headers=headers)
            response = connection.getresponse()
            body = response.read().decode('utf-8')
            for cookie in response.headers.get_all('Set-Cookie') or []:
                parsed = SimpleCookie(cookie)
                jar.update({key: value.value for key, value in parsed.items()})
            return response.status, body, dict(response.getheaders())
        finally:
            connection.close()

    def token(self, service, path='/', user=0):
        status, body, headers = self.call(service, path, user=user)
        self.assertEqual(status, 200, body[:300])
        match = re.search(r'name="csrf-token" content="([^"]+)"|name="csrf_token" value="([^"]+)"', body)
        self.assertIsNotNone(match, service)
        return next(value for value in match.groups() if value)

    @contextmanager
    def query_count(self, engine):
        statements = []
        def record(conn, cursor, statement, parameters, context, executemany):
            if statement.lstrip().upper().startswith('SELECT'):
                statements.append(statement)
        event.listen(engine, 'before_cursor_execute', record)
        try:
            yield statements
        finally:
            event.remove(engine, 'before_cursor_execute', record)

    def test_signed_out_services(self):
        for service in ('todo', 'dodobook', 'dodocalender', 'dodokey', 'dodomail', 'dodotv'):
            self.assertEqual(self.call(service, user=None)[0], 303, service)
            self.assertEqual(self.call(service, '/api/private', user=None)[0], 401, service)

    def test_authentication_runs_password_work_for_missing_accounts(self):
        verify = server.accounts.verify_password
        with patch.object(server.accounts, 'verify_password', wraps=verify) as check:
            self.assertIsNone(server.accounts.authenticate('missing@example.com', 'wrong'))
            self.assertEqual(check.call_count, 1)
            self.assertIsNone(server.accounts.authenticate('alice@example.com', 'wrong'))
            self.assertEqual(check.call_count, 2)
            self.assertEqual(server.accounts.authenticate('alice', 'fixturepassword')['id'], self.users[0]['id'])

    def test_book_feed_batch_queries_and_visibility(self):
        with book.app.app_context():
            for i in range(30):
                post = book.Post(user_id=self.profiles[0], title=f'Batch post {i}', content='Visible content')
                book.db.session.add(post)
                book.db.session.flush()
                book.db.session.add(book.PostImage(post_id=post.id, filename='uploads/postpictures/test.png'))
                book.db.session.add(book.Comment(post_id=post.id, user_id=self.profiles[1], text='Batch comment'))
                book.db.session.add(book.Like(post_id=post.id, user_id=self.profiles[0]))
            book.db.session.add(book.Post(user_id=self.profiles[2], title='Private outsider post',
                                          content='Do not expose this', visibility='friends'))
            book.db.session.commit()
        # Warm profile bookkeeping, then measure the full HTTP page render.
        self.call('dodobook')
        with self.query_count(book.db.engine) as queries:
            status, body, headers = self.call('dodobook')
        self.assertEqual(status, 200, body[:300])
        self.assertIn('Batch post 0', body)
        self.assertIn('Batch post 29', body)
        self.assertIn('Batch comment', body)
        self.assertNotIn('Private outsider post', body)
        self.assertEqual(headers['Cache-Control'], 'no-store')
        self.assertLessEqual(len(queries), 15)
        print(f'DodoBook feed: {len(queries)} SELECTs for 30 posts with images, comments and likes')

    def test_book_unread_counts_and_isolation(self):
        me, friend, outsider = self.profiles
        with book.app.app_context():
            book.db.session.add(book.Friendship(requester_id=me, addressee_id=friend, status='accepted'))
            group = book.Group(name='Unread group', created_by=me)
            book.db.session.add(group)
            book.db.session.flush()
            group_id = group.id
            book.db.session.add(book.GroupMember(group_id=group.id, user_id=me, status='member'))
            book.db.session.add_all([
                book.DirectMessage(sender_id=friend, receiver_id=me, content='incoming'),
                book.DirectMessage(sender_id=me, receiver_id=friend, content='outgoing'),
                book.DirectMessage(sender_id=outsider, receiver_id=me, content='not a friend'),
                book.GroupMessage(group_id=group.id, user_id=friend, content='other sender'),
                book.GroupMessage(group_id=group.id, user_id=me, content='my group message'),
            ])
            book.db.session.commit()
        with self.query_count(book.db.engine) as queries:
            status, body, headers = self.call('dodobook', '/api/unread')
        result = json.loads(body)
        self.assertEqual(status, 200)
        self.assertEqual(result[f'direct_{friend}'], 1)
        self.assertEqual(result[f'group_{group_id}'], 1)
        self.assertNotIn(f'direct_{outsider}', result)
        self.assertLessEqual(len(queries), 6)
        self.assertEqual(self.call('dodobook', f'/api/chat/messages?type=group&id={group_id}', user=2)[0], 403)
        self.call('dodobook', f'/api/chat/messages?type=direct&id={friend}')
        result = json.loads(self.call('dodobook', '/api/unread')[1])
        self.assertNotIn(f'direct_{friend}', result)
        self.assertEqual(result[f'group_{group_id}'], 1)
        print(f'DodoBook unread: {len(queries)} SELECTs; outgoing, unrelated and read messages excluded')

    def test_book_unread_query_count_is_constant_with_many_friends(self):
        me = self.profiles[0]
        with book.app.app_context():
            for i in range(25):
                friend = book.User(username=f'loadfriend{i}', profile_completed=True)
                book.db.session.add(friend)
                book.db.session.flush()
                book.db.session.add(book.Friendship(requester_id=me, addressee_id=friend.id, status='accepted'))
                book.db.session.add(book.DirectMessage(sender_id=friend.id, receiver_id=me, content='unread'))
            book.db.session.commit()
        with self.query_count(book.db.engine) as queries:
            status, body, headers = self.call('dodobook', '/api/unread')
        self.assertEqual(status, 200)
        counts = json.loads(body)
        self.assertGreaterEqual(sum(key.startswith('direct_') for key in counts), 25)
        self.assertLessEqual(len(queries), 6)
        print(f'DodoBook unread with 25 extra friends: {len(queries)} SELECTs')

    def test_existing_profile_does_not_wait_for_creation_lock(self):
        class RejectLock:
            def __enter__(self):
                raise AssertionError('Existing profiles must not acquire the creation lock')
            def __exit__(self, *args):
                pass
        with book.app.app_context(), patch.object(book.profiles, 'lock', RejectLock()):
            self.assertEqual(book.profiles(self.users[0]).id, self.profiles[0])

    def test_tv_browse_hydrates_only_visible_page(self):
        loaded = []
        def record(session, instance):
            if isinstance(instance, Movie):
                loaded.append(instance.id)
        event.listen(tvdb.session.session_factory, 'loaded_as_persistent', record)
        try:
            status, body, headers = self.call('dodotv', '/browse?type=movie&page=2&sort=title')
        finally:
            event.remove(tvdb.session.session_factory, 'loaded_as_persistent', record)
        self.assertEqual(status, 200, body[:300])
        self.assertIn('Film 024', body)
        self.assertIn('Film 047', body)
        self.assertNotIn('Film 000', body)
        self.assertNotIn('Unpublished fixture', body)
        self.assertLessEqual(len(loaded), 24)
        self.assertEqual(headers['Cache-Control'], 'no-store')
        print(f'DodoTV browse: {len(loaded)} full movie records loaded from a 150-film catalog')

    def test_tv_browse_preserves_unicode_sort_and_filters(self):
        with server.service_apps['dodotv'].app_context():
            tvdb.session.add_all([
                Movie(title='Sort Ä', published=True, release_year=1995),
                Movie(title='Sort Z', published=True, release_year=1995),
                TVShow(title='Sort a', description='Unique show phrase', published=True, release_year=1995),
                TVShow(title='Sort ö', published=False, release_year=1995),
            ])
            tvdb.session.commit()
        status, body, _ = self.call('dodotv', '/browse?q=Sort&sort=title&year=1995')
        self.assertEqual(status, 200)
        self.assertLess(body.index('Sort a'), body.index('Sort Z'))
        self.assertLess(body.index('Sort Z'), body.index('Sort Ä'))
        self.assertNotIn('Sort ö', body)
        status, body, _ = self.call('dodotv', '/browse?q=Unique+show+phrase&type=show')
        self.assertEqual(status, 200)
        self.assertIn('Sort a', body)
        self.assertNotIn('Sort Z', body)

    def test_mail_listing_omits_bodies_but_details_remain_private(self):
        with closing(server.accounts.connect()) as db, db:
            cursor = db.execute('INSERT INTO user_mail(sender_id,recipient_id,subject,body) VALUES (?,?,?,?)',
                                (self.users[1]['id'], self.users[0]['id'], 'Personal fixture', 'Private message body'))
            message_id = cursor.lastrowid
        connect = server.accounts.connect
        statements = []
        def tracked():
            db = connect()
            db.set_trace_callback(statements.append)
            return db
        with patch.object(server.accounts, 'connect', tracked):
            status, body, headers = self.call('dodomail')
        self.assertEqual(status, 200)
        self.assertIn('Personal fixture', body)
        self.assertNotIn('Private message body', body)
        listing = [sql for sql in statements if 'FROM user_mail AS mail' in sql]
        self.assertEqual(len(listing), 1)
        self.assertNotIn('mail.*', listing[0])
        self.assertNotIn('body', listing[0])
        self.assertIn('Private message body', self.call('dodomail', f'/mail/{message_id}')[1])
        self.assertEqual(self.call('dodomail', f'/mail/{message_id}', user=2)[0], 404)
        self.assertEqual(self.call('dodomail', f'/mail/{message_id}', method='POST', data={})[0], 400)

    def test_mail_announcements_permissions_delivery_and_isolation(self):
        from dodo.auth import DmailAddressTaken
        from dodo.mail import ANNOUNCEMENTS_ADDRESS
        path = '/admin/dodomail/announcements'
        self.assertEqual(self.call('server', path, user=None)[0], 303)
        self.assertEqual(self.call('server', path, user=1)[0], 403)
        self.assertEqual(self.call('dodomail', '/announcements')[0], 404)
        with closing(server.accounts.connect()) as db, db:
            # A scoped DodoMail administrator may broadcast without accounts permission.
            db.execute('UPDATE users SET is_admin=1, admin_permissions=? WHERE id=?',
                       ('["dodomail"]', self.users[0]['id']))
            db.execute('UPDATE users SET approved=0 WHERE id=?', (self.users[2]['id'],))
        try:
            token = self.token('server', path)
            self.assertEqual(self.call('server', path, method='POST',
                                      data=urlencode({'subject': 'No token', 'body': 'Blocked'}))[0], 400)
            self.assertEqual(self.call('server', path, method='POST', csrf=token,
                                      data=urlencode({'subject': ' ', 'body': 'Invalid'}))[0], 400)
            with closing(server.accounts.connect()) as db:
                self.assertEqual(db.execute('SELECT count(*) FROM mail_messages WHERE sender=?',
                                            (ANNOUNCEMENTS_ADDRESS,)).fetchone()[0], 0)
            status, _, headers = self.call('server', path, method='POST', csrf=token,
                data=urlencode({'subject': 'Workspace announcement <test>', 'body': 'Private broadcast <script>'}))
            self.assertEqual(status, 303)
            self.assertEqual(headers['Location'], path)
            self.assertIn('Announcement sent to 4 users.', self.call('server', path)[1])
            with closing(server.accounts.connect()) as db:
                rows = db.execute('SELECT id, recipient_id, is_read, folder FROM mail_messages WHERE sender=?',
                                  (ANNOUNCEMENTS_ADDRESS,)).fetchall()
            self.assertEqual({row['recipient_id'] for row in rows}, {user['id'] for user in self.users} | {self.bootstrap['id']})
            self.assertEqual(len(rows), 4)
            self.assertTrue(all(row['is_read'] == 0 and row['folder'] == 'inbox' for row in rows))
            message_id = next(row['id'] for row in rows if row['recipient_id'] == self.users[0]['id'])
            status, body, _ = self.call('dodomail', f'/messages/{message_id}')
            self.assertEqual(status, 200)
            self.assertIn(ANNOUNCEMENTS_ADDRESS, body)
            self.assertIn('Private broadcast &lt;script&gt;', body)
            self.assertEqual(self.call('dodomail', f'/messages/{message_id}', user=1)[0], 404)
            self.assertIn(ANNOUNCEMENTS_ADDRESS, self.call('dodomail', user=1)[1])
            with self.assertRaises(DmailAddressTaken):
                server.accounts.register('reserved', 'fixturepassword', 'reserved@example.com',
                    birth_date='2000-01-01', first_name='Reserved', last_name='Address',
                    dmail_local='dodoanouncements', approved=True)
        finally:
            with closing(server.accounts.connect()) as db, db:
                db.execute('UPDATE users SET is_admin=0, admin_permissions=? WHERE id=?',
                           ('[]', self.users[0]['id']))
                db.execute('UPDATE users SET approved=1 WHERE id=?', (self.users[2]['id'],))

    def test_calendar_skips_unused_holiday_generation_and_protects_events(self):
        with calendar.calendar_database() as db:
            event_id = db.execute('''INSERT INTO events(owner_id,title,event_date,event_time,notes,repeat,step,until_date)
                                    VALUES (?,?,?,?,?,?,?,?)''',
                                 (self.users[0]['id'], 'Private calendar event', '2026-11-21', '', '', 'none', 1, '')).lastrowid
        with patch.object(calendar, 'countries', side_effect=AssertionError('No holiday countries enabled')):
            status, body, headers = self.call('dodocalender', '/?day=2026-11-21')
        self.assertEqual(status, 200, body[:300])
        self.assertIn('Private calendar event', body)
        self.assertNotIn('Private calendar event', self.call('dodocalender', '/?day=2026-11-21', user=1)[1])
        self.assertEqual(self.call('dodocalender', f'/events/{event_id}', user=1)[0], 404)
        self.assertEqual(self.call('dodocalender', f'/events/{event_id}/edit', method='POST', data={})[0], 400)

    def test_vault_encrypted_revision_conflicts_and_account_isolation(self):
        csrf = self.token('dodokey')
        vault = {'version': 1, 'salt': b64encode(b's' * 16).decode(), 'nonce': b64encode(b'n' * 12).decode(),
                 'ciphertext': b64encode(b'c' * 32).decode()}
        data = {'revision': 0, 'vault': vault}
        self.assertEqual(self.call('dodokey', '/api/vault', method='PUT', data=data)[0], 400)
        self.assertEqual(self.call('dodokey', '/api/vault', method='PUT', data=data, csrf=csrf)[0], 200)
        self.assertEqual(self.call('dodokey', '/api/vault', method='PUT', data=data, csrf=csrf)[0], 409)
        status, body, headers = self.call('dodokey', '/api/vault', user=1)
        self.assertEqual(json.loads(body), {'revision': 0, 'vault': None})
        self.assertEqual(headers['Cache-Control'], 'no-store')
        self.assertEqual(json.loads(self.call('dodokey', '/api/vault')[1])['vault'], vault)

    def test_todo_accounts_and_csrf(self):
        from services.todo import app as todo
        with closing(todo.get_db()) as db, db:
            task_id = db.execute('INSERT INTO todos(title,user_id) VALUES (?,?)',
                                 ('Private todo fixture', self.users[0]['id'])).lastrowid
        self.assertIn('Private todo fixture', self.call('todo')[1])
        self.assertNotIn('Private todo fixture', self.call('todo', user=1)[1])
        self.assertEqual(self.call('todo', f'/delete/{task_id}', method='POST', data='')[0], 403)
        body = self.call('todo', user=1)[1]
        csrf = re.search(r'name="csrf" value="([^"]+)"', body).group(1)
        from urllib.parse import urlencode
        self.assertEqual(self.call('todo', f'/delete/{task_id}', user=1, method='POST', data=urlencode({'csrf': csrf}))[0], 303)
        self.assertIn('Private todo fixture', self.call('todo')[1])


unittest.main(argv=['remaining-services'], verbosity=2)
