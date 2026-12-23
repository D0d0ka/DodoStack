"""Executed only in a temporary workspace; exercises real loopback routes."""
from http.cookies import SimpleCookie
from contextlib import ExitStack
import http.client
from pathlib import Path
import re
import threading
import time
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import urlencode
import json

from checks import books_samples as samples

import server
from services.dodobooks import app as books


def multipart(fields, uploads):
    boundary = 'dodobooks-fixture-boundary'
    chunks = []
    for key, value in fields.items():
        chunks.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{key}"\r\n\r\n{value}\r\n'.encode())
    for key, (filename, payload) in uploads.items():
        chunks.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{key}"; filename="{filename}"\r\nContent-Type: application/octet-stream\r\n\r\n'.encode() + payload + b'\r\n')
    chunks.append(f'--{boundary}--\r\n'.encode())
    return b''.join(chunks), f'multipart/form-data; boundary={boundary}'


class BooksHTTPChecks(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd = server.DodoServer(('127.0.0.1', 0), None)
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()
        cls.identity = server.HOST_ROUTES['localhost'][0]
        cls.users = [server.accounts.register(name, 'fixture-password', name + '@example.com',
            birth_date='2000-01-01', first_name='Books', last_name='Fixture', dmail_local=name,
            approved=True, terms_version=server.accounts.current_terms()['id'])
            for name in ('booksowner', 'alice', 'bob', 'booksadmin', 'otheradmin')]
        server.accounts.set_role(cls.users[0]['id'], 'booksadmin', 'admin', ['dodobooks'])
        server.accounts.set_role(cls.users[0]['id'], 'otheradmin', 'admin', ['accounts'])
        cls.jars = {}
        cls.expires = int(time.time()) + 600

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        cls.thread.join()

    def call(self, path='/', *, user=1, admin=False, form=None, uploads=None, method=None, extra=None, service='dodobooks'):
        host = 'localhost' if admin else service + '.localhost'
        jar = self.jars.setdefault((user, admin, service), {})
        if user is not None:
            account = self.users[user]
            name = self.identity.main_session if admin else self.identity.service_session
            jar[name] = server.accounts.issue(dict(sub=account['id'], name=account['username'],
                aud='server' if admin else service, ver=server.accounts.session_version(account['id']),
                exp=self.expires))
        headers = {'Host': host, 'Origin': 'http://' + host,
                   'Cookie': '; '.join(f'{key}={value}' for key, value in jar.items())}
        body = None
        if uploads is not None:
            body, headers['Content-Type'] = multipart(form or {}, uploads)
        elif form is not None:
            body = urlencode(form)
            headers['Content-Type'] = 'application/x-www-form-urlencoded'
        headers.update(extra or {})
        connection = http.client.HTTPConnection('127.0.0.1', self.httpd.server_address[1], timeout=15)
        try:
            connection.request(method or ('POST' if body is not None else 'GET'), path, body=body, headers=headers)
            response = connection.getresponse()
            data = response.read()
            for cookie in response.headers.get_all('Set-Cookie') or []:
                jar.update({k: v.value for k, v in SimpleCookie(cookie).items()})
            return response.status, data, dict(response.getheaders())
        finally:
            connection.close()

    def token(self, *, user=1, admin=False):
        status, data, _ = self.call('/admin/dodobooks/library' if admin else '/', user=user, admin=admin)
        self.assertEqual(status, 200, data[:500])
        return re.search(rb'name="csrf-token" content="([^"]+)"', data)[1].decode()

    def upload(self, title, *, user=1, access='private', filename='test.pdf', data=b'%PDF-1.4\nfixture', admin=False):
        csrf = self.token(user=user, admin=admin)
        status, body, headers = self.call('/admin/dodobooks/library/upload' if admin else '/upload',
            user=user, admin=admin, form={'csrf_token': csrf, 'title': title, 'author': 'An Author',
                                        'description': 'A book\nfor testing', 'visibility': access},
            uploads={'file': (filename, data)})
        self.assertEqual(status, 303, body[:500])
        with books.store.transaction() as db:
            return dict(db.execute('SELECT * FROM books WHERE title=? ORDER BY id DESC', (title,)).fetchone())

    def test_private_public_and_revocation(self):
        private = self.upload('Private <script>title</script>')
        public = self.upload('Shared volume', access='public')
        pid, sid = private['id'], public['id']
        for path in (f'/book/{pid}', f'/book/{pid}/file', f'/book/{pid}/file?preview=1', f'/book/{pid}/edit'):
            self.assertEqual(self.call(path, user=2)[0], 404)
            self.assertEqual(self.call(path, user=0)[0], 404)
            self.assertEqual(self.call(path, user=3)[0], 404)
            self.assertEqual(self.call(path, user=None)[0], 303)
        self.assertNotIn(b'Private', self.call('/?view=public', user=2)[1])
        self.assertIn(b'Shared volume', self.call('/?view=public', user=2)[1])
        self.assertNotIn(b'Shared volume', self.call('/', user=2)[1])
        self.assertIn(b'&lt;script&gt;', self.call(f'/book/{pid}')[1])
        status, data, headers = self.call(f'/book/{sid}/file', user=2)
        self.assertEqual((status, data), (200, b'%PDF-1.4\nfixture'))
        self.assertIn('attachment', headers['Content-Disposition'])
        self.assertEqual(headers['Cache-Control'], 'no-store')
        status, _, headers = self.call(f'/book/{sid}/file?preview=1', user=2)
        self.assertEqual(status, 200)
        self.assertIn('inline', headers['Content-Disposition'])
        self.assertIn('sandbox', headers['Content-Security-Policy'])
        status, data, _ = self.call(f'/book/{sid}/file', user=2, extra={'Range': 'bytes=0-4'})
        self.assertEqual((status, data), (206, b'%PDF-'))
        self.assertEqual(self.call(f'/book/{sid}/file', user=2, method='HEAD')[1], b'')
        csrf = self.token(user=2)
        for action in ('save', 'delete'):
            self.assertEqual(self.call(f'/book/{pid}/{action}', user=2,
                form={'csrf_token': csrf, 'title': 'Stolen', 'visibility': 'public', 'confirm_delete': 'yes'})[0], 404)
        csrf = self.token()
        self.assertEqual(self.call(f'/book/{sid}/save', form={'csrf_token': csrf, 'title': 'Now private', 'visibility': 'private'})[0], 303)
        self.assertEqual(self.call(f'/book/{sid}/file', user=2)[0], 404)
        self.assertEqual(self.call(f'/book/{sid}/file')[0], 200)
        csrf = self.token()
        self.assertEqual(self.call(f'/book/{pid}/delete', form={'csrf_token': csrf})[0], 400)
        self.assertEqual(self.call(f'/book/{pid}/delete', form={'csrf_token': csrf, 'confirm_delete': 'yes'})[0], 303)
        self.assertFalse((books.MEDIA / private['storage_name']).exists())
        self.assertEqual(self.call(f'/book/{pid}')[0], 404)

    def test_admin_permissions(self):
        path = '/admin/dodobooks/library'
        for user in (1, 2, 4):
            self.assertEqual(self.call(path, user=user, admin=True)[0], 403)
        self.assertEqual(self.call('/library', user=3)[0], 404)
        row = self.upload('Admin public book', user=3, admin=True, access='private', filename='novel.epub', data=b'PK ebook')
        self.assertEqual(row['visibility'], 'public')
        self.assertIn(b'Admin public book', self.call('/?view=public', user=2)[1])
        private = self.upload('Private admin cannot remove')
        csrf = self.token(user=3, admin=True)
        for book_id, expected in ((private['id'], 404), (row['id'], 303)):
            self.assertEqual(self.call(f'{path}/{book_id}/delete', user=3, admin=True,
                form={'csrf_token': csrf, 'confirm_delete': 'yes'})[0], expected)
        self.assertEqual(self.call(f'/book/{row["id"]}/file', user=2)[0], 404)

    def test_validation_csrf_and_files(self):
        for path, admin, user in (('/upload', False, 1), ('/admin/dodobooks/library/upload', True, 3)):
            status, data, _ = self.call(path, admin=admin, user=user)
            self.assertEqual(status, 200)
            self.assertIn(b'enctype="multipart/form-data"', data)
        self.assertEqual(self.call('/upload', form={'title': 'No token'}, uploads={'file': ('bad.pdf', b'pdf')})[0], 400)
        csrf = self.token()
        before = set(books.MEDIA.glob('*'))
        for filename, data, access, status in (('bad.html', b'<script>', 'private', 400),
                ('empty.pdf', b'', 'private', 400), ('bad.pdf', b'pdf', 'everyone', 400)):
            self.assertEqual(self.call('/upload', form={'csrf_token': csrf, 'title': 'Rejected', 'visibility': access},
                uploads={'file': (filename, data)})[0], status)
        with patch.object(books, 'MAX_BYTES', 4):
            self.assertEqual(self.call('/upload', form={'csrf_token': csrf, 'title': 'Too large'},
                uploads={'file': ('big.pdf', b'12345')})[0], 413)
        self.assertEqual(set(books.MEDIA.glob('*')), before)
        with patch.object(books.store, 'transaction', side_effect=OSError('fixture storage error')):
            self.assertEqual(self.call('/upload', form={'csrf_token': csrf, 'title': 'Failed storage'},
                uploads={'file': ('book.pdf', b'pdf')})[0], 503)
        self.assertEqual(set(books.MEDIA.glob('*')), before)
        row = self.upload('Safe document', filename='../../report.txt', data=b'<script>alert(1)</script>')
        self.assertEqual(row['filename'], 'report.txt')
        self.assertEqual((books.MEDIA / row['storage_name']).stat().st_mode & 0o777, 0o600)
        status, _, headers = self.call(f'/book/{row["id"]}/file?preview=1')
        self.assertEqual(status, 200)
        self.assertIn('attachment', headers['Content-Disposition'])
        self.assertEqual(headers['Content-Type'], 'application/octet-stream')
        self.assertEqual(self.call('/static/../instance/books/' + row['storage_name'])[0], 404)
        self.assertEqual(self.call('/upload', form={'csrf_token': csrf, 'title': 'Cross origin'},
            uploads={'file': ('file.pdf', b'pdf')}, extra={'Origin': 'https://other.invalid'})[0], 403)

    def test_search_pagination_and_persistence(self):
        private = self.upload('Only alice searchable')
        with books.store.transaction() as db:
            for index in range(26):
                db.execute('''INSERT INTO books(owner_id,title,author,visibility,filename,storage_name,format,size)
                    VALUES (?,?,?,'public','unused.pdf',?,'pdf',1)''',
                    (self.users[1]['id'], f'Paged volume {index:02}', 'Shelf Author', f'fixture-{index}.pdf'))
        status, data, _ = self.call('/?view=public&q=Paged&page=2', user=2)
        self.assertEqual(status, 200)
        self.assertIn(b'Page 2 of 2', data)
        self.assertEqual(data.count(b'class="book-card"'), 2)
        self.assertIn(b'Paged volume', self.call('/?view=public&q=Shelf+Author', user=2)[1])
        self.assertNotIn(b'Only alice searchable', self.call('/?view=public&q=alice', user=2)[1])
        reopened = books.SQLiteStore(books.store.path, migrations=books.store.migrations)
        with reopened.transaction() as db:
            self.assertEqual(db.execute('SELECT visibility FROM books WHERE id=?', (private['id'],)).fetchone()[0], 'private')

    def test_epub_reader_images_and_access(self):
        book = self.upload('Readable EPUB', filename='novel.epub', data=samples.epub())
        book_id = book['id']
        base = f'/book/{book_id}'
        for path in (base + '/read', base + '/cover', base + '/resource?key=OEBPS/images/cover.jpg'):
            for user in (0, 2, 3):
                self.assertEqual(self.call(path, user=user)[0], 404)
            self.assertEqual(self.call(path, user=None)[0], 303)
        status, data, headers = self.call(base + '/read')
        self.assertEqual(status, 200, data[:500])
        self.assertIn(b'Hello, reader.', data)
        self.assertIn(b'/resource?key=OEBPS/images/cover.jpg', data)
        self.assertNotIn(b'secretScript', data)
        self.assertNotIn(b'tracker.invalid', data)
        self.assertEqual(headers['Cache-Control'], 'no-store')
        self.assertIn(b'The end.', self.call(base + '/read?section=1')[1])
        self.assertEqual(self.call(base + '/read?section=99')[0], 404)
        self.assertEqual(self.call(base + '/read?section=-1')[0], 400)
        self.assertEqual(self.call(base + '/read', method='HEAD')[1], b'')
        for path in ('/cover', '/resource?key=OEBPS/images/cover.jpg'):
            status, data, headers = self.call(base + path)
            self.assertEqual(status, 200)
            self.assertTrue(data.startswith(b'\xff\xd8'))
            self.assertEqual(headers['Content-Type'], 'image/jpeg')
            self.assertEqual(headers['Cache-Control'], 'no-store')
        self.assertEqual(self.call(base + '/resource?key=OEBPS/book.opf')[0], 404)
        csrf = self.token()
        self.assertEqual(self.call(base + '/save', form={'csrf_token': csrf, 'title': 'Shared EPUB', 'visibility': 'public'})[0], 303)
        self.assertEqual(self.call(base + '/read', user=2)[0], 200)
        self.assertEqual(self.call(base + '/cover', user=2)[0], 200)
        self.assertEqual(self.call(base + '/save', form={'csrf_token': csrf, 'title': 'Private EPUB', 'visibility': 'private'})[0], 303)
        self.assertEqual(self.call(base + '/read', user=2)[0], 404)
        self.assertEqual(self.call(base + '/cover', user=2)[0], 404)

    def test_upload_metadata_detection_and_overrides(self):
        for admin, user, path in ((False, 1, '/inspect'), (True, 3, '/admin/dodobooks/library/inspect')):
            csrf = self.token(user=user, admin=admin)
            before = set(books.MEDIA.glob('*'))
            status, data, _ = self.call(path, user=user, admin=admin, form={'csrf_token': csrf},
                                       uploads={'file': ('novel.epub', samples.epub())})
            self.assertEqual(status, 200, data[:500])
            detected = json.loads(data)['metadata']
            self.assertEqual(detected['title'], 'Detected EPUB title')
            self.assertEqual(detected['author'], 'Detected Author')
            self.assertEqual(set(books.MEDIA.glob('*')), before)
        self.assertEqual(self.call('/inspect', form={}, uploads={'file': ('novel.epub', samples.epub())})[0], 400)
        self.assertEqual(self.call('/admin/dodobooks/library/inspect', admin=True, user=2,
            form={}, uploads={'file': ('novel.epub', samples.epub())})[0], 403)
        csrf = self.token()
        status, _, headers = self.call('/upload', form={'csrf_token': csrf}, uploads={'file': ('novel.epub', samples.epub())})
        self.assertEqual(status, 303)
        with books.store.transaction() as db:
            book = db.execute('SELECT * FROM books WHERE id=?', (int(headers['Location'].rsplit('/', 1)[1]),)).fetchone()
        self.assertEqual(book['title'], 'Detected EPUB title')
        self.assertEqual(book['author'], 'Detected Author')
        self.assertEqual(book['description'], 'Detected description')
        self.assertEqual(book['visibility'], 'private')
        self.assertEqual(json.loads(book['metadata_json'])['metadata']['language'], 'et')
        self.assertIn(b'Fixture Press', self.call(headers['Location'])[1])
        override = self.upload('My custom title', filename='override.epub', data=samples.epub())
        self.assertEqual(override['title'], 'My custom title')
        self.assertEqual(override['author'], 'An Author')
        self.assertEqual(override['description'], 'A book\nfor testing')
        csrf = self.token()
        status, _, headers = self.call('/upload', form={'csrf_token': csrf}, uploads={'file': ('file_name.txt', b'Just some text.')})
        self.assertEqual(status, 303)
        self.assertIn(b'file name', self.call(headers['Location'])[1])
        self.assertIn(b'Just some text.', self.call(headers['Location'] + '/read')[1])
        # Existing records without extracted metadata remain readable.
        with books.store.transaction() as db:
            db.execute("UPDATE books SET metadata_json='{}' WHERE id=?", (override['id'],))
        self.assertIn(b'Hello, reader.', self.call(f'/book/{override["id"]}/read')[1])

    def test_existing_database_migration_preserves_books(self):
        with tempfile.TemporaryDirectory(prefix='dodobooks-migration-') as directory:
            path = Path(directory) / 'books.sqlite3'
            old = books.SQLiteStore(path, migrations=books.store.migrations[:1])
            with old.transaction() as db:
                db.execute('''INSERT INTO books(owner_id,title,visibility,filename,storage_name,format,size)
                    VALUES (1,'Existing title','private','existing.epub','existing.epub','epub',10)''')
            new = books.SQLiteStore(path, migrations=books.store.migrations)
            with new.transaction() as db:
                row = db.execute('SELECT * FROM books').fetchone()
                self.assertEqual(row['title'], 'Existing title')
                self.assertEqual(row['visibility'], 'private')
                self.assertEqual(row['storage_name'], 'existing.epub')
                self.assertEqual(row['metadata_json'], '{}')
                self.assertEqual(db.execute('PRAGMA user_version').fetchone()[0], 2)

    def catalog(self, query, *, user=1):
        from services.doodle import app as doodle
        with ExitStack() as stack:
            for name in ('youtube', 'reddit', 'wikipedia', 'modrinth', 'curseforge', 'steam'):
                stack.enter_context(patch.object(doodle, '_search_' + name + '_official', return_value=([], None)))
            return self.call('/api/social-search?' + urlencode({'q': query}), user=user, service='doodle')

    def test_doodle_book_catalog_and_artwork(self):
        public = self.upload('Catalog Õun public', access='public', filename='public.epub', data=samples.epub())
        private = self.upload('Catalog Õun private', filename='private.epub', data=samples.epub())
        public_cover = f'/catalog-cover/dodobooks/book/{public["id"]}'
        private_cover = f'/catalog-cover/dodobooks/book/{private["id"]}'
        for user, titles in ((1, {public['title'], private['title']}), (2, {public['title']}),
                             (0, {public['title']}), (3, {public['title']})):
            status, payload, _ = self.catalog('catalog õUN', user=user)
            self.assertEqual(status, 200, payload[:500])
            data = json.loads(payload)
            self.assertEqual({row['title'] for row in data['catalog_results']}, titles)
            self.assertEqual(data['counts']['catalog'], len(titles))
            for item in data['catalog_results']:
                self.assertEqual(item['service_name'], 'Dodo Books')
                self.assertEqual(item['kind'], 'book')
                self.assertIn('dodobooks.localhost', item['url'])
                self.assertEqual(item['cover_url'], f'/catalog-cover/dodobooks/book/{item["id"]}')
        self.assertNotEqual(self.catalog('Catalog Õun', user=None)[0], 200)
        for user in (0, 2, 3):
            self.assertEqual(self.call(private_cover, service='doodle', user=user)[0], 404)
        self.assertEqual(self.call(private_cover, service='doodle')[0], 200)
        status, data, headers = self.call(public_cover, service='doodle', user=2)
        self.assertEqual(status, 200)
        self.assertTrue(data.startswith(b'\xff\xd8'))
        self.assertEqual(headers['Cache-Control'], 'no-store')
        self.assertNotEqual(self.call(public_cover, service='doodle', user=None)[0], 200)
        self.assertEqual(self.call(public_cover.replace('/book/', '/track/'), service='doodle')[0], 404)
        # Current visibility is checked again after a result or cover URL was returned.
        csrf = self.token()
        self.assertEqual(self.call(f'/book/{public["id"]}/save', form={'csrf_token': csrf,
            'title': public['title'], 'visibility': 'private'})[0], 303)
        self.assertEqual(json.loads(self.catalog('Catalog Õun', user=2)[1])['catalog_results'], [])
        self.assertEqual(self.call(public_cover, service='doodle', user=2)[0], 404)
        # The host can remove a provider without Doodle importing its optional package.
        providers = server.service_apps['doodle'].state['catalog_search']
        with patch.dict(providers, {}, clear=True):
            self.assertEqual(json.loads(self.catalog('Catalog Õun')[1])['catalog_results'], [])
        can_access = self.identity.can_access_service
        with patch.object(self.identity, 'can_access_service',
                          side_effect=lambda service, user: service != 'dodobooks' and can_access(service, user)):
            self.assertEqual(json.loads(self.catalog('Catalog Õun')[1])['catalog_results'], [])
            self.assertEqual(self.call(private_cover, service='doodle')[0], 404)
        self.assertEqual(books.catalog_search('Catalog Õun', None), [])
        self.assertEqual(books.catalog_search('', self.users[1]['id']), [])
        self.assertEqual(len(books.catalog_search('Catalog Õun', self.users[1]['id'], limit=1)), 1)
        # Author and description are searchable too.
        self.assertIn(private['id'], {row['id'] for row in books.catalog_search('An Author', self.users[1]['id'])})
        self.assertIn(private['id'], {row['id'] for row in books.catalog_search('for testing', self.users[1]['id'])})


if __name__ == '__main__':
    unittest.main(verbosity=2)
