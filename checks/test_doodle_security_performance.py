"""Isolated Doodle regression checks: no personal databases or external requests."""
import importlib
import importlib.util
from pathlib import Path
import random
from contextlib import closing
import re
import shutil
import sys
import os
import subprocess
import sqlite3
import tempfile
import threading
import unittest
from unittest.mock import patch

from bs4 import BeautifulSoup
from werkzeug.test import Client
from werkzeug.wrappers import Response
from dodo.auth import AccountStore, Identity


class DoodleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix='doodle-checks-')
        cls.root = Path(cls.temp.name)
        source = Path(__file__).resolve().parents[1] / 'builtin' / 'doodle'
        service = cls.root / 'doodle'
        service.mkdir()
        for path in source.glob('*.py'):
            shutil.copy2(path, service / path.name)
        shutil.copytree(source / 'templates', service / 'templates')
        spec = importlib.util.spec_from_loader('doodle_checks_fixture', loader=None, is_package=True)
        package = importlib.util.module_from_spec(spec)
        package.__path__ = [str(service)]
        sys.modules[spec.name] = package
        cls.module = importlib.import_module(spec.name + '.app')
        cls.db = importlib.import_module(spec.name + '.database')
        cls.crawler = importlib.import_module(spec.name + '.crawler')
        cls.urls = importlib.import_module(spec.name + '.urls')
        cls.identity = Identity(AccountStore(cls.root / 'accounts.sqlite3', 'isolated-check-key'),
                                {'doodle': 'doodle.localhost'}, 8000)

    @classmethod
    def tearDownClass(cls):
        cls.module._social_pool.shutdown(wait=True)
        for name in list(sys.modules):
            if name.startswith('doodle_checks_fixture'):
                sys.modules.pop(name)
        cls.temp.cleanup()

    def setUp(self):
        self.user = dict(id=1, username='member', approved=True, is_admin=False,
                         is_owner=False, admin_permissions=[])
        self.admin = False
        def wsgi(environ, start_response):
            return self.module.app.serve(environ, start_response, path=environ['PATH_INFO'],
                                         identity=self.identity, user=self.user, service='doodle',
                                         admin=self.admin, api=True)
        self.client = Client(wsgi, Response)
        with closing(self.db.get_connection()) as conn, conn:
            for table in ('media_assets', 'pages', 'hidden_domains', 'search_history'):
                conn.execute(f'DELETE FROM {table}')
        self.db._invalidate_search_cache()

    def test_normal_http_workspace_and_service_routes(self):
        repo = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory(prefix='dodo-http-checks-') as directory:
            root = Path(directory)
            from checks.workspace_fixture import copy_workspace
            copy_workspace(repo, root)
            env = {k: v for k, v in os.environ.items() if not k.startswith('DODO_')
                   and k not in {'DATABASE_URL', 'UPLOAD_FOLDER', 'PYTHONPATH'}}
            env['DODO_SECRET_KEY'] = 'isolated-http-check-key'
            script = (repo / 'checks/doodle_http_fixture.py').read_text()
            result = subprocess.run([sys.executable, '-c', script], cwd=root, env=env,
                                    capture_output=True, text=True, timeout=30)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_account_connections_close_after_commit_and_rollback(self):
        accounts = self.identity.accounts
        opened = []
        connect = accounts.connect
        def tracked_connection():
            connection = connect()
            opened.append(connection)
            return connection
        with patch.object(accounts, 'connect', tracked_connection):
            account = accounts.register('closecheck', 'fixturepassword', 'closecheck@example.com',
                                        birth_date='2000-01-01', first_name='Test', last_name='Fixture',
                                        dmail_local='closecheck', approved=True)
            self.assertEqual(accounts.account(account['id'])['username'], 'closecheck')
            with self.assertRaises(sqlite3.IntegrityError):
                accounts.register('closecheck', 'fixturepassword', 'other@example.com',
                                  birth_date='2000-01-01', first_name='Test', last_name='Fixture',
                                  dmail_local='closecheckother', approved=True)
            self.assertIsNone(accounts.account_id_by_email('other@example.com'))
        for connection in opened:
            with self.assertRaises(sqlite3.ProgrammingError):
                connection.execute('SELECT 1')

    def test_youtube_host_confusion_and_canonical_iframes(self):
        video = 'dQw4w9WgXcQ'
        for host in ('youtube.com.attacker.example', 'notyoutube.com', 'youtu.be.attacker.example'):
            url = f'https://{host}/embed/{video}'
            self.assertIsNone(self.urls.youtube_video_id(url))
            soup = BeautifulSoup(f'<iframe src="{url}"></iframe>', 'html.parser')
            self.assertEqual(self.crawler.CrawlerManager._extract_media_assets(soup, 'https://example.com', 'test'), [])
        for url in (f'https://www.youtube.com/watch?v={video}', f'https://youtu.be/{video}',
                    f'https://www.youtube-nocookie.com/embed/{video}', f'https://m.youtube.com/shorts/{video}'):
            self.assertEqual(self.urls.youtube_video_id(url), video)
        self.assertIsNone(self.urls.youtube_video_id('javascript:alert(1)'))
        self.assertIsNone(self.urls.youtube_video_id('https://youtube.com/embed/bad?x=1'))
        soup = BeautifulSoup(f'<iframe src="https://www.youtube.com/embed/{video}?autoplay=1"></iframe>', 'html.parser')
        assets = self.crawler.CrawlerManager._extract_media_assets(soup, 'https://example.com', 'test')
        self.assertEqual(assets[0]['embed_url'], f'https://www.youtube-nocookie.com/embed/{video}')

    def test_old_media_entries_cannot_return_arbitrary_iframes(self):
        page_id = self.db.upsert_page('https://example.com/dodo', 'dodo', 'dodo unique content')
        self.db.replace_media_assets(page_id, [dict(kind='youtube', url='https://youtube.com.attacker.example/dodo',
                                                   title='dodo', embed_url='javascript:alert(1)')])
        result = self.client.get('/api/search/media?q=dodo&kind=youtube')
        self.assertEqual(result.status_code, 200)
        self.assertTrue(all(not item.get('embed_url') and not item.get('media_match')
                            for item in result.json['results']))
        self.db.replace_media_assets(page_id, [dict(kind='youtube', url='https://youtu.be/dQw4w9WgXcQ',
                                                   title='dodo', embed_url='https://attacker.example/dodo')])
        self.assertEqual(self.client.get('/api/search/media?q=dodo&kind=youtube').json['results'][0]['embed_url'],
                         'https://www.youtube-nocookie.com/embed/dQw4w9WgXcQ')

    def test_search_limits_reject_before_database_work(self):
        for route in ('search', 'search/suggestions', 'search/media', 'recommended', 'social-search'):
            response = self.client.get('/api/' + route, query_string={'q': 'word ' * 2000})
            self.assertEqual(response.status_code, 400)
            self.assertIn('512', response.json['message'])
        self.assertEqual(self.client.get('/api/search', query_string={'q': 'dodo', 'exclude': 'x' * 513}).status_code, 400)
        self.assertEqual(self.db.get_search_history(), [])

    def test_hidden_results_and_admin_permissions_on_routes(self):
        self.db.upsert_page('https://visible.example/dodo', 'dodo visible', 'dodo public unique')
        self.db.upsert_page('https://child.hidden.example/dodo', 'dodo hidden', 'dodo hidden unique')
        self.db.add_hidden_domain('hidden.example')
        response = self.client.get('/api/search?q=dodo')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.json['results']), 1)
        self.assertNotIn('hidden_domains', response.json['filters'])
        self.user.update(is_admin=True, admin_permissions=['accounts'])
        self.assertEqual(len(self.client.get('/api/search?q=dodo').json['results']), 1)
        self.user['admin_permissions'] = ['doodle']
        self.assertEqual(len(self.client.get('/api/search?q=dodo').json['results']), 2)
        self.admin = True
        self.assertEqual(len(self.client.get('/api/search?q=dodo').json['results']), 2)
        self.user['admin_permissions'] = ['accounts']
        # The workspace HTTP gate enforces admin access before app.serve.
        self.assertEqual(len(self.client.get('/api/search?q=dodo').json['results']), 1)

    def test_catalog_results_belong_to_social_tab(self):
        template = (self.root / 'doodle/templates/search.html').read_text()
        page = BeautifulSoup(template, 'html.parser')
        self.assertIsNotNone(page.select_one('#tab-social #catalogResults'))
        self.assertIsNone(page.select_one('#tab-all #catalogResults'))
        empty = self.client.get('/api/social-search?q=').json
        self.assertEqual(empty['catalog_results'], [])
        self.assertEqual(empty['counts']['catalog'], 0)

    def test_social_providers_overlap_and_keep_response_shape(self):
        barrier = threading.Barrier(6)
        def provider(query, limit):
            barrier.wait(timeout=5)
            return [{'title': query, 'url': 'https://example.com'}], None
        names = ('youtube', 'reddit', 'wikipedia', 'modrinth', 'curseforge', 'steam')
        from contextlib import ExitStack
        with ExitStack() as stack:
            for name in names:
                stack.enter_context(patch.object(self.module, '_search_' + name + '_official', provider))
            response = self.client.get('/api/social-search?q=dodo')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json['counts']['total'], 6)
        self.assertEqual(response.json['errors'], {})
        for name in names:
            self.assertEqual(len(response.json[name]), 1)

    def test_social_admission_is_bounded_and_recovers(self):
        for _ in range(4):
            self.module._social_requests.acquire()
        try:
            self.assertEqual(self.client.get('/api/social-search?q=dodo').status_code, 503)
        finally:
            for _ in range(4):
                self.module._social_requests.release()
        with patch.object(self.module, '_search_youtube_official', side_effect=RuntimeError('fixture')):
            names = ('reddit', 'wikipedia', 'modrinth', 'curseforge', 'steam')
            from contextlib import ExitStack
            with ExitStack() as stack:
                for name in names:
                    stack.enter_context(patch.object(self.module, '_search_' + name + '_official', return_value=([], None)))
                with self.assertLogs('doodle_checks_fixture.app', level='ERROR'):
                    self.assertEqual(self.client.get('/api/social-search?q=dodo').status_code, 500)
        self.assertTrue(self.module._social_requests.acquire(blocking=False))
        self.module._social_requests.release()

    def test_crawler_blocks_private_and_rebound_redirect_addresses(self):
        from urllib3 import HTTPConnectionPool
        for address in ('127.0.0.1', '10.0.0.1', '169.254.169.254', '::1', '::ffff:127.0.0.1'):
            with patch.object(self.crawler.socket, 'getaddrinfo', return_value=[(None, None, None, None, (address, 80))]):
                with self.assertRaises(self.crawler.BlockedDestination):
                    self.crawler.public_destination('http://example.com')
        public = [(None, None, None, None, ('93.184.216.34', 80))]
        private = [(None, None, None, None, ('127.0.0.1', 80))]
        response = unittest.mock.Mock(status=302, headers={'Location': 'http://other.example/'})
        with patch.object(self.crawler.socket, 'getaddrinfo', side_effect=[public, private]), \
             patch.object(HTTPConnectionPool, 'urlopen', return_value=response) as fetch:
            with self.assertRaises(self.crawler.BlockedDestination):
                self.crawler.fetch_page('http://example.com')
            self.assertEqual(fetch.call_count, 1)

    def test_media_summarizes_each_source_page_once(self):
        page_id = self.db.upsert_page('https://example.com/dodo', 'dodo', 'dodo ' * 1000)
        self.db.replace_media_assets(page_id, [dict(kind='pictures', url=f'https://example.com/dodo{i}.png',
                                                   title='dodo') for i in range(20)])
        with patch.object(self.db, '_make_snippet', wraps=self.db._make_snippet) as snippet:
            result = self.client.get('/api/search/media?q=dodo&kind=pictures')
        self.assertEqual(result.status_code, 200)
        self.assertEqual(len(result.json['results']), 20)
        self.assertEqual(snippet.call_count, 1)

    def test_snippets_match_original_selection_with_duplicate_phrases(self):
        # Snapshot of 80 outputs from the original exhaustive window selection.
        import hashlib
        import json
        outputs = []
        rng = random.Random(59)
        for _ in range(80):
            content = ' '.join(rng.choice(['dodo', 'cat', 'dog.', 'words', 'dodo cat', 'õun', '\n']) for _ in range(100))
            keywords = rng.choice([['dodo'], ['dodo cat', 'cat', 'dodo'], ['none'], []])
            outputs.append(self.db._make_snippet(content, keywords))
        digest = hashlib.sha256(json.dumps(outputs, ensure_ascii=False).encode()).hexdigest()
        self.assertEqual(digest, '4fdb28f7b3b9b200462f216deeb35e8b9ebfb63fa1599cfcf57bb4d607fa9546')


if __name__ == '__main__':
    unittest.main()
