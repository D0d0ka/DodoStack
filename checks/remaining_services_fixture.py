"""Executed only in a temporary source copy; uses real loopback HTTP routes."""
from base64 import b64encode
from contextlib import closing, contextmanager, ExitStack
from datetime import date, datetime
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
        cls.session_expires = int(time.time()) + 600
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

    def test_admin_pages_share_workspace_navigation(self):
        tabs = self.identity.allowed_admin_tabs(server.accounts.account(self.bootstrap['id']))
        paths = ['/admin', '/admin/terms', '/admin/info?account_id=' + str(self.bootstrap['id'])]
        paths.extend(url for _, url in tabs.values())
        for path in paths:
            with self.subTest(path=path):
                status, body, _ = self.call('server', path, user='bootstrap')
                self.assertEqual(status, 200, body[:500])
                self.assertEqual(body.count('aria-label="DodoStack administration"'), 1)
                for _, url in tabs.values():
                    self.assertIn('href="' + url + '"', body)
        status, body, _ = self.call('server', '/admin/servicestore/install', user='bootstrap', method='POST', data={})
        self.assertEqual(status, 403)
        self.assertIn('aria-label="DodoStack administration"', body)

    def call(self, service, path='/', *, user=0, method='GET', data=None, csrf=None, binary=False):
        host = 'localhost' if service == 'server' else service + '.localhost'
        jar = self.cookies.setdefault((service, user), {})
        if user is not None:
            account = self.bootstrap if user == 'bootstrap' else self.users[user]
            cookie_name = self.identity.main_session if service == 'server' else self.identity.service_session
            jar[cookie_name] = server.accounts.issue({
                'sub': account['id'], 'name': account['username'], 'aud': service,
                'ver': server.accounts.session_version(account['id']), 'exp': self.session_expires})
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
            body = response.read()
            if not binary:
                body = body.decode('utf-8')
            for cookie in response.headers.get_all('Set-Cookie') or []:
                parsed = SimpleCookie(cookie)
                jar.update({key: value.value for key, value in parsed.items()})
            return response.status, body, dict(response.getheaders())
        finally:
            connection.close()

    def catalog_search(self, path, *, user=0):
        # Exercise the real Social route without contacting external providers.
        from services.doodle import app as doodle
        with ExitStack() as stack:
            for name in ('youtube', 'reddit', 'wikipedia', 'modrinth', 'curseforge', 'steam'):
                stack.enter_context(patch.object(doodle, '_search_' + name + '_official', return_value=([], None)))
            return self.call('doodle', path, user=user)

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
        for service in ('todo', 'dodobook', 'dodoyap', 'dodocalender', 'dodokey', 'dodomail', 'dodotv'):
            self.assertEqual(self.call(service, user=None)[0], 303, service)
            self.assertEqual(self.call(service, '/api/private', user=None)[0], 401, service)

    def test_yap_chat_shares_book_messages_without_feed_queries(self):
        with book.app.app_context():
            if not book.friendship_between(self.profiles[0], self.profiles[1]):
                book.db.session.add(book.Friendship(requester_id=self.profiles[0],
                    addressee_id=self.profiles[1], status='accepted'))
                book.db.session.commit()
        with self.query_count(book.db.engine) as queries:
            status, body, _ = self.call('dodoyap')
        self.assertEqual(status, 200)
        self.assertIn('<title>dodoYap</title>', body)
        self.assertIn('dodoyap.css', body)
        self.assertIn('dodoYap.png', body)
        self.assertIn('data-view="chat"', body)
        self.assertNotIn('id="feed"', body)
        self.assertNotIn('data-view="feed"', body)
        self.assertNotIn('href="/makeapost"', body)
        self.assertFalse(any(re.search(r'\bFROM\s+post\b', sql, re.I) for sql in queries))
        token = self.token('dodoyap')
        data = urlencode(dict(type='direct', id=self.profiles[1], content='Shared Yap message'))
        self.assertEqual(self.call('dodoyap', '/api/chat/message', method='POST', data=data)[0], 400)
        self.assertEqual(self.call('dodoyap', '/api/chat/message', method='POST', data=data, csrf=token)[0], 200)
        path = '/api/chat/messages?type=direct&id=' + str(self.profiles[0])
        status, body, _ = self.call('dodobook', path, user=1)
        self.assertEqual(status, 200)
        self.assertIn('Shared Yap message', body)
        self.assertEqual(self.call('dodoyap', path, user=2)[0], 403)
        group_data = urlencode(dict(type='group', id=999999, content='Not a member'))
        self.assertEqual(self.call('dodoyap', '/api/chat/message', method='POST',
                                   data=group_data, csrf=token)[0], 403)
        self.assertEqual(self.call('dodoyap', '/makeapost')[0], 404)
        self.assertEqual(self.call('dodoyap', '/api/posts/create', method='POST', data='', csrf=token)[0], 404)
        self.assertIn('id="feed"', self.call('dodobook')[1])
        self.assertNotIn('dodoyap.css', self.call('dodobook')[1])
        for path in ('/addfriend', '/createagroup', '/profile'):
            status, body, _ = self.call('dodoyap', path)
            self.assertEqual(status, 200)
            self.assertIn('dodoyap.css', body)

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

    def test_doodle_tv_catalog_search(self):
        def cleanup_catalog():
            with server.service_apps['dodotv'].app_context():
                for model in (Movie, TVShow):
                    model.query.filter(model.title.like('Catalog fixture%')).delete()
                tvdb.session.commit()
        self.addCleanup(cleanup_catalog)
        with server.service_apps['dodotv'].app_context():
            tvdb.session.add_all([
                Movie(title='Catalog fixture movie', published=True),
                TVShow(title='Catalog fixture series', published=True),
                Movie(title='Catalog fixture secret', published=False),
            ])
            tvdb.session.commit()
        status, body, _ = self.catalog_search('/api/social-search?q=Catalog+fixture')
        self.assertEqual(status, 200)
        results = json.loads(body)['catalog_results']
        tv = [row for row in results if row['service'] == 'dodotv']
        self.assertEqual(json.loads(body)['counts']['catalog'], len(results))
        self.assertEqual(json.loads(body)['counts']['total'], len(results))
        status, web_body, _ = self.call('doodle', '/api/search?q=Catalog+fixture')
        self.assertEqual(status, 200)
        self.assertNotIn('catalog_results', json.loads(web_body))
        self.assertEqual({row['title'] for row in tv}, {'Catalog fixture movie', 'Catalog fixture series'})
        self.assertTrue(all('dodotv.localhost' in row['url'] for row in tv))
        self.assertNotEqual(self.catalog_search('/api/social-search?q=Catalog', user=None)[0], 200)
        providers = server.service_apps['doodle'].state['catalog_search']
        with patch.dict(providers, {}, clear=True):
            status, body, _ = self.catalog_search('/api/social-search?q=Catalog+fixture')
            self.assertEqual(json.loads(body)['catalog_results'], [])

    def test_doodle_music_catalog_search(self):
        from services.dodomusic.app import store
        with store.transaction() as db:
            channel = db.execute("INSERT INTO channels(owner_id,name) VALUES (?,?)",
                                 (self.users[0]['id'], 'Catalog artist')).lastrowid
            for visibility in ('public', 'private'):
                db.execute("INSERT INTO tracks(owner_id,channel_id,title,visibility,audio,duration) VALUES (?,?,?,?,?,?)",
                           (self.users[0]['id'], channel, 'Catalog music ' + visibility, visibility, 'fixture.mp3', 10))
        status, body, _ = self.catalog_search('/api/social-search?q=Catalog+music')
        self.assertEqual(status, 200)
        self.assertEqual({row['title'] for row in json.loads(body)['catalog_results']},
                         {'Catalog music public', 'Catalog music private'})
        status, body, _ = self.catalog_search('/api/social-search?q=Catalog+music', user=1)
        self.assertEqual(status, 200)
        results = json.loads(body)['catalog_results']
        self.assertEqual([row['title'] for row in results], ['Catalog music public'])
        self.assertIn('dodomusic.localhost', results[0]['url'])
        providers = server.service_apps['doodle'].state['catalog_search']
        with patch.dict(providers, {'dodomusic': providers['dodomusic']}, clear=True):
            status, body, _ = self.catalog_search('/api/social-search?q=Catalog+music', user=1)
            self.assertEqual(len(json.loads(body)['catalog_results']), 1)

    def test_book_linked_media_privacy_and_rendering(self):
        from services.dodomusic.app import store, MEDIA
        (MEDIA / 'audio').mkdir(parents=True, exist_ok=True)
        (MEDIA / ('audio/' + 'a' * 32 + '.m4a')).write_bytes(b'fixture audio bytes')
        with store.transaction() as db:
            channel = db.execute("INSERT INTO channels(owner_id,name) VALUES (?,?)",
                                 (self.users[0]['id'], 'Book media artist')).lastrowid
            track = db.execute("INSERT INTO tracks(owner_id,channel_id,title,visibility,audio,duration) VALUES (?,?,?,?,?,?)",
                (self.users[0]['id'], channel, 'Book media song', 'private', 'audio/' + 'a' * 32 + '.m4a', 10)).lastrowid
        def cleanup_music():
            with store.transaction() as db:
                db.execute('DELETE FROM tracks WHERE id=?', (track,))
                db.execute('DELETE FROM channels WHERE id=?', (channel,))
        self.addCleanup(cleanup_music)
        path = f'/linked-media/dodomusic/track/{track}'
        self.assertEqual(self.call('dodobook', path)[0], 200)
        self.assertEqual(self.call('dodobook', path, user=1)[0], 404)
        info = f'/linked-media-info/dodomusic/track/{track}'
        cover = f'/linked-media-cover/dodomusic/track/{track}'
        self.assertEqual(json.loads(self.call('dodobook', info)[1]), {'title': 'Book media song', 'has_cover': False})
        self.assertEqual(self.call('dodobook', info, user=1)[0], 404)
        self.assertEqual(self.call('dodobook', cover, user=1)[0], 404)
        (MEDIA / 'covers').mkdir(exist_ok=True)
        (MEDIA / ('covers/' + 'a' * 32 + '.jpg')).write_bytes(b'fixture cover')
        with store.transaction() as db:
            db.execute('UPDATE tracks SET cover=? WHERE id=?', ('covers/' + 'a' * 32 + '.jpg', track))
        self.assertTrue(json.loads(self.call('dodobook', info)[1])['has_cover'])
        self.assertEqual(self.call('dodobook', cover)[:2], (200, 'fixture cover'))
        status, payload, _ = self.catalog_search('/api/social-search?q=Book+media+song')
        self.assertEqual(status, 200)
        result = json.loads(payload)['catalog_results'][0]
        self.assertEqual(result['cover_url'], f'/catalog-cover/dodomusic/track/{track}')
        self.assertEqual(self.call('doodle', result['cover_url'])[:2], (200, 'fixture cover'))
        self.assertEqual(self.call('doodle', result['cover_url'], user=1)[0], 404)
        self.assertNotEqual(self.call('doodle', result['cover_url'], user=None)[0], 200)


        self.assertNotEqual(self.call('dodobook', path, user=None)[0], 200)
        with store.transaction() as db:
            db.execute('UPDATE tracks SET followers_only=1 WHERE id=?', (track,))
            db.execute('INSERT INTO channel_follows VALUES (?,?)', (self.users[1]['id'], channel))
        for route in (path, info, cover):
            self.assertEqual(self.call('dodobook', route, user=1)[0], 200, route)
        self.assertEqual(self.call('doodle', result['cover_url'], user=1)[0], 200)
        with store.transaction() as db:
            db.execute('DELETE FROM channel_follows WHERE account_id=? AND channel_id=?', (self.users[1]['id'], channel))
        for route in (path, info, cover):
            self.assertEqual(self.call('dodobook', route, user=1)[0], 404, route)
        self.assertEqual(self.call('doodle', result['cover_url'], user=1)[0], 404)
        with store.transaction() as db:
            db.execute("UPDATE tracks SET visibility='public',followers_only=0 WHERE id=?", (track,))
        self.assertEqual(self.call('dodobook', path, user=1)[0], 200)
        with book.app.app_context():
            post = book.Post(user_id=self.profiles[0], title='Linked media fixture',
                content=self.identity.service_url('dodomusic', f'/track/{track}'), visibility='public')
            book.db.session.add(post)
            book.db.session.flush()
            book.db.session.add(book.PostVideoLink(post_id=post.id,
                url=self.identity.service_url('dodotv', '/watch/movie/1'), order=0))
            book.db.session.commit()
        status, body, _ = self.call('dodobook')
        self.assertEqual(status, 200)
        self.assertIn(f'src="{path}"', body)
        self.assertIn('src="/linked-media/dodotv/movie/1"', body)
        self.assertIn('<audio', body)
        with patch.dict(book.app.state['linked_media'], {}, clear=True):
            self.assertEqual(self.call('dodobook', path)[0], 404)
            self.assertNotIn('src="/linked-media/', self.call('dodobook')[1])
        self.assertEqual(self.call('dodobook', '/linked-media/dodotv/movie/151')[0], 404)
        from services.DodoTV.app.utils.media import upload_root
        with server.service_apps['dodotv'].app_context():
            (upload_root() / 'book-fixture.mp4').write_bytes(b'fixture video bytes')
            movie = tvdb.session.get(Movie, 1)
            movie.video_path = 'book-fixture.mp4'
            tvdb.session.commit()
        status, body, headers = self.call('dodobook', '/linked-media/dodotv/movie/1')
        self.assertEqual((status, body), (200, 'fixture video bytes'))
        self.assertEqual(headers['Cache-Control'], 'no-store')
        with server.service_apps['dodotv'].app_context():
            movie = tvdb.session.get(Movie, 1)
            movie.video_path = None
            tvdb.session.commit()
        before = self.call('dodobook')[1].count('<audio')
        with book.app.app_context():
            post = book.Post(user_id=self.profiles[0], title='Untrusted media fixture',
                content='http://dodomusic.localhost.attacker.invalid:8000/track/1', visibility='public')
            book.db.session.add(post)
            book.db.session.commit()
        self.assertEqual(self.call('dodobook')[1].count('<audio'), before)


    def test_book_tv_preview_metadata_and_cover(self):
        from services.DodoTV.app.models import Season, Episode
        from services.DodoTV.app.utils.media import upload_root
        with server.service_apps['dodotv'].app_context():
            root = upload_root()
            (root / 'preview-show.jpg').write_bytes(b'show cover')
            (root / 'preview-episode.jpg').write_bytes(b'episode cover')
            show = TVShow(title='Preview show', published=True, poster_path='preview-show.jpg')
            tvdb.session.add(show)
            tvdb.session.flush()
            season = Season(show_id=show.id, number=1)
            tvdb.session.add(season)
            tvdb.session.flush()
            episode = Episode(show_id=show.id, season_id=season.id, title='Preview episode', published=True)
            tvdb.session.add(episode)
            tvdb.session.commit()
            episode_id, show_id = episode.id, show.id
        def cleanup_preview():
            with server.service_apps['dodotv'].app_context():
                tvdb.session.delete(tvdb.session.get(TVShow, show_id))
                tvdb.session.commit()
        self.addCleanup(cleanup_preview)
        info = f'/linked-media-info/dodotv/episode/{episode_id}'
        cover = f'/linked-media-cover/dodotv/episode/{episode_id}'
        self.assertEqual(json.loads(self.call('dodobook', info)[1]),
                         {'title': 'Preview show — Preview episode', 'has_cover': True})
        self.assertEqual(self.call('dodobook', cover)[:2], (200, 'show cover'))
        status, payload, _ = self.catalog_search('/api/social-search?q=Preview+show')
        self.assertEqual(status, 200)
        result = json.loads(payload)['catalog_results'][0]
        self.assertEqual(result['cover_url'], f'/catalog-cover/dodotv/show/{show_id}')
        status, payload, headers = self.call('doodle', result['cover_url'])
        self.assertEqual((status, payload), (200, 'show cover'))
        self.assertEqual(headers['Cache-Control'], 'no-store')

        self.assertEqual(json.loads(self.call('dodobook', '/linked-media-info/dodotv/movie/1')[1])['title'], 'Film 000')
        with server.service_apps['dodotv'].app_context():
            episode = tvdb.session.get(Episode, episode_id)
            episode.thumbnail_path = 'preview-episode.jpg'
            tvdb.session.commit()
        self.assertEqual(self.call('dodobook', cover)[:2], (200, 'episode cover'))
        with server.service_apps['dodotv'].app_context():
            tvdb.session.get(TVShow, show_id).published = False
            tvdb.session.commit()
        self.assertEqual(self.call('dodobook', info)[0], 404)
        self.assertEqual(self.call('doodle', result['cover_url'])[0], 404)
        self.assertEqual(self.call('dodobook', cover)[0], 404)
        self.assertNotEqual(self.call('dodobook', info, user=None)[0], 200)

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

    def test_mail_profile_pictures_follow_message_access_and_current_account_state(self):
        from io import BytesIO
        from PIL import Image
        from dodo.avatars import EMPTY_PNG
        picture = BytesIO()
        Image.new('RGB', (32, 32), 'blue').save(picture, format='PNG')
        sender = self.users[1]['id']
        server.accounts.set_avatar(sender, picture.getvalue())
        expected = server.accounts.avatar(sender)
        with closing(server.accounts.connect()) as db, db:
            message_id = db.execute('INSERT INTO user_mail(sender_id,recipient_id,subject,body) VALUES (?,?,?,?)',
                (sender, self.users[0]['id'], 'Picture fixture', 'Private text')).lastrowid
            unrelated = db.execute('INSERT INTO user_mail(sender_id,recipient_id,subject,body) VALUES (?,?,?,?)',
                (sender, self.users[2]['id'], 'Unrelated fixture', 'Private text')).lastrowid
            support = db.execute('INSERT INTO user_mail(sender_id,subject,body) VALUES (?,?,?)',
                (sender, 'Support picture fixture', 'Private support')).lastrowid
            external = db.execute("INSERT INTO user_mail(recipient_id,subject,body,external_sender,external_id) "
                "VALUES (?,'External picture fixture','External text','remote@example.com','avatar-fixture')",
                (self.users[0]['id'],)).lastrowid
        path = f'/mail/{message_id}/avatar/sender'
        try:
            listing = self.call('dodomail')[1]
            self.assertIn(path, listing)
            self.assertIn(f'/mail/{message_id}/avatar/recipient', self.call('dodomail', '/?folder=sent', user=1)[1])
            detail = self.call('dodomail', f'/mail/{message_id}')[1]
            self.assertIn(path, detail)
            self.assertIn(f'/mail/{message_id}/avatar/recipient', detail)
            status, body, headers = self.call('dodomail', path, binary=True)
            self.assertEqual((status, body), (200, expected))
            self.assertEqual(headers['Content-Type'], 'image/png')
            self.assertEqual(headers['Cache-Control'], 'no-store')
            self.assertEqual(headers['X-Content-Type-Options'], 'nosniff')
            self.assertEqual(self.call('dodomail', path + '?account_id=' + str(self.users[2]['id']), binary=True)[1], expected)
            self.assertEqual(self.call('dodomail', path, method='HEAD', binary=True)[1], b'')
            self.assertNotEqual(self.call('dodomail', path, user=None, binary=True)[0], 200)
            self.assertEqual(self.call('dodomail', path, user=2, binary=True)[0], 404)
            self.assertEqual(self.call('dodomail', f'/mail/{unrelated}/avatar/sender', binary=True)[0], 404)
            self.assertEqual(self.call('dodomail', f'/mail/{message_id}/avatar/unknown', binary=True)[0], 404)
            self.assertEqual(self.call('dodomail', f'/mail/{external}/avatar/sender', binary=True)[1], EMPTY_PNG)
            admin_path = f'/admin/dodomail/support/{support}/avatar'
            self.assertIn(admin_path, self.call('server', '/admin/dodomail/support', user='bootstrap')[1])
            self.assertEqual(self.call('server', admin_path, user='bootstrap', binary=True)[:2], (200, expected))
            self.assertEqual(self.call('server', admin_path, user=1, binary=True)[0], 403)
            self.assertEqual(self.call('dodomail', f'/support/{support}/avatar', user='bootstrap', binary=True)[0], 404)
            self.assertEqual(self.call('server', f'/admin/dodomail/support/{message_id}/avatar', user='bootstrap', binary=True)[0], 404)
            server.accounts.set_avatar(sender, None)
            self.assertEqual(self.call('dodomail', path, binary=True)[1], EMPTY_PNG)
            server.accounts.set_avatar(sender, picture.getvalue())
            server.accounts.restrict_account(self.bootstrap['id'], sender, delete=False)
            self.assertEqual(self.call('dodomail', path, binary=True)[1], EMPTY_PNG)
            server.accounts.manage_account(self.bootstrap['id'], self.users[1]['username'])
            self.assertEqual(self.call('dodomail', path, binary=True)[1], expected)
            with closing(server.accounts.connect()) as db, db:
                db.execute("UPDATE user_mail SET delivery_status='discarded' WHERE id=?", (message_id,))
            self.assertEqual(self.call('dodomail', path, binary=True)[0], 404)
        finally:
            server.accounts.set_avatar(sender, None)
            server.accounts.manage_account(self.bootstrap['id'], self.users[1]['username'])
            with closing(server.accounts.connect()) as db, db:
                db.executemany('DELETE FROM user_mail WHERE id=?', [(message_id,), (unrelated,), (support,), (external,)])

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

    def test_calendar_groups_matching_holidays_with_all_countries(self):
        labels = {'AU': 'Australia', 'EE': 'Estonia', 'GB-ENG': 'England'}
        holidays = {
            'AU': {date(2026, 12, 25): 'Christmas Day', date(2026, 12, 26): 'Boxing Day'},
            'EE': {date(2026, 12, 25): 'Christmas Day', date(2026, 12, 26): 'Second Day of Christmas'},
            'GB-ENG': {date(2026, 12, 25): 'Christmas Day', date(2026, 12, 26): 'Boxing Day'},
        }
        with calendar.calendar_database() as db:
            db.executemany('INSERT INTO holiday_countries(code) VALUES (?)', [(code,) for code in labels])
        try:
            with patch.object(calendar, 'countries', return_value=labels), patch.object(
                    calendar, 'country_calendar', side_effect=lambda code, year: holidays[code]):
                status, body, _ = self.call('dodocalender', '/?day=2026-12-25')
                self.assertEqual(status, 200)
                agenda = body.split('<section id="agenda"', 1)[1]
                self.assertEqual(agenda.count('<strong>Christmas Day</strong>'), 1)
                self.assertIn('<span>Australia, England, Estonia</span>', agenda)
                self.assertEqual(body.count('class="chip holiday" title="Christmas Day'), 1)
                status, body, _ = self.call('dodocalender', '/?day=2026-12-26')
                self.assertEqual(status, 200)
                agenda = body.split('<section id="agenda"', 1)[1]
                self.assertEqual(agenda.count('class="agenda-item holiday"'), 2)
                self.assertIn('<strong>Boxing Day</strong>', agenda)
                self.assertIn('<span>Australia, England</span>', agenda)
                self.assertIn('<strong>Second Day of Christmas</strong>', agenda)
                self.assertIn('<span>Estonia</span>', agenda)
        finally:
            with calendar.calendar_database() as db:
                db.execute('DELETE FROM holiday_countries')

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
