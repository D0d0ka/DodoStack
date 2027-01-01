"""Only executed in a temporary workspace; never downloads from YouTube."""
from contextlib import redirect_stdout, redirect_stderr
from http.cookies import SimpleCookie
import http.client
from io import BytesIO, StringIO
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import struct
import threading
import time
import unittest
from unittest.mock import patch
from urllib.parse import urlencode
import wave

from PIL import Image
from werkzeug.exceptions import NotFound

import server
from dodo.cleanup import Cleanup
from services.dodomusic import app as music
from services.dodomusic import imports as downloads
from services.dodomusic.cleanup import cleanup
from services.dodomusic.media import MediaError, discard, media_path, save_audio, save_cover


def wav_bytes():
    buffer = BytesIO()
    with wave.open(buffer, 'wb') as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(16000)
        audio.writeframes(b''.join(struct.pack('<h', int(5000 * math.sin(i / 16000 * 440 * 2 * math.pi))) for i in range(16000)))
    return buffer.getvalue()


def png_bytes():
    buffer = BytesIO()
    Image.new('RGB', (48, 48), '#613788').save(buffer, 'PNG')
    return buffer.getvalue()


def multipart(fields, uploads):
    boundary = 'dodomusic-fixture-boundary'
    parts = []
    for key, value in fields.items():
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{key}"\r\n\r\n{value}\r\n'.encode())
    for key, (filename, payload, mime) in (uploads.items() if isinstance(uploads, dict) else uploads):
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{key}"; filename="{filename}"\r\nContent-Type: {mime}\r\n\r\n'.encode() + payload + b'\r\n')
    parts.append(f'--{boundary}--\r\n'.encode())
    return b''.join(parts), f'multipart/form-data; boundary={boundary}'


class MusicHTTPChecks(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd = server.DodoServer(('127.0.0.1', 0), None)
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()
        cls.identity = server.HOST_ROUTES['localhost'][0]
        cls.users = [server.accounts.register(name, 'fixture-password', name + '@example.com',
            birth_date='2000-01-01', first_name='Music', last_name='Fixture', dmail_local=name,
            approved=True, terms_version=server.accounts.current_terms()['id'])
            for name in ('musicowner', 'alice', 'bob', 'musicadmin', 'otheradmin')]
        server.accounts.set_role(cls.users[0]['id'], 'musicadmin', 'admin', ['dodomusic'])
        server.accounts.set_role(cls.users[0]['id'], 'otheradmin', 'admin', ['accounts'])
        cls.jars = {}
        cls.expires = int(time.time()) + 600
        cls.wav, cls.png = wav_bytes(), png_bytes()
        cls.source = Path('fixture.wav').absolute()
        cls.source.write_bytes(cls.wav)

    @classmethod
    def tearDownClass(cls):
        if music.imports.thread:
            music.imports.thread.join(10)
        cls.httpd.shutdown()
        cls.httpd.server_close()
        cls.thread.join()

    def call(self, path='/', *, user=1, admin=False, form=None, uploads=None, method=None, extra=None):
        host = 'localhost' if admin else 'dodomusic.localhost'
        jar = self.jars.setdefault((user, admin), {})
        if user is not None:
            account = self.users[user]
            cookie = self.identity.main_session if admin else self.identity.service_session
            jar[cookie] = server.accounts.issue(dict(sub=account['id'], name=account['username'],
                aud='server' if admin else 'dodomusic', ver=server.accounts.session_version(account['id']), exp=self.expires))
        headers = {'Host': host, 'Origin': 'http://' + host,
                   'Cookie': '; '.join(f'{key}={value}' for key, value in jar.items())}
        body = None
        if uploads is not None:
            body, headers['Content-Type'] = multipart(form or {}, uploads)
        elif form is not None:
            body = urlencode(form)
            headers['Content-Type'] = 'application/x-www-form-urlencoded'
        headers.update(extra or {})
        connection = http.client.HTTPConnection('127.0.0.1', self.httpd.server_address[1], timeout=20)
        try:
            connection.request(method or ('POST' if form is not None else 'GET'), path, body=body, headers=headers)
            response = connection.getresponse()
            payload = response.read()
            for header in response.headers.get_all('Set-Cookie') or []:
                jar.update({key: value.value for key, value in SimpleCookie(header).items()})
            return response.status, payload, dict(response.getheaders())
        finally:
            connection.close()

    def token(self, *, user=1, admin=False):
        status, body, _ = self.call('/admin/dodomusic/imports' if admin else '/', user=user, admin=admin)
        self.assertEqual(status, 200, body[:300])
        return re.search(rb'name="csrf-token" content="([^"]+)"', body).group(1).decode()

    def upload(self, title, *, user=1, visibility='private', cover=True):
        fields = dict(csrf_token=self.token(user=user), title=title, visibility=visibility)
        uploads = {'audio': ('song.wav', self.wav, 'audio/wav')}
        if cover:
            uploads['cover'] = ('cover.png', self.png, 'image/png')
        status, body, headers = self.call('/track/save', user=user, form=fields, uploads=uploads)
        self.assertEqual(status, 303, body[:400])
        return int(headers['Location'].rsplit('/', 1)[-1])

    def new_playlist(self, title, *, user=1, visibility='private'):
        status, body, headers = self.call('/playlist/save', user=user,
            form=dict(csrf_token=self.token(user=user), title=title, visibility=visibility),
            uploads={'cover': ('playlist.png', self.png, 'image/png')})
        self.assertEqual(status, 303, body[:300])
        return int(headers['Location'].rsplit('/', 1)[-1])

    def test_folder_processing_progress_is_live_account_owned_and_replay_safe(self):
        token = self.token()
        self.assertEqual(self.call('/api/folder-upload', form={'total': '2'})[0], 400)
        self.assertEqual(self.call('/api/folder-upload', user=None, form={'total': '2'})[0], 401)
        for total in ('0', '201', '-1', 'text'):
            self.assertEqual(self.call('/api/folder-upload', form={'csrf_token': token, 'total': total})[0], 400)
        status, body, _ = self.call('/api/folder-upload', form={'csrf_token': token, 'total': '2'})
        self.assertEqual(status, 200)
        upload_id = json.loads(body)['id']
        status_url = '/api/folder-upload/' + upload_id
        self.assertEqual(json.loads(self.call(status_url)[1]),
                         dict(state='queued', total=2, completed=0, remaining=2))
        for user in (0, 2):
            self.assertEqual(self.call(status_url, user=user)[0], 404)
        self.assertEqual(self.call(status_url, user=None)[0], 401)
        self.assertEqual(self.call('/upload/folder', user=2,
            form={'csrf_token': self.token(user=2)}, extra={'X-Folder-Upload': upload_id})[0], 404)
        waiting, release = threading.Event(), threading.Event()
        original = music.save_audio
        calls = 0
        def convert(*args, **kwargs):
            nonlocal calls
            calls += 1
            if calls == 2:
                waiting.set()
                if not release.wait(10):
                    raise RuntimeError('Fixture did not release conversion')
            return original(*args, **kwargs)
        results = []
        def upload():
            results.append(self.call('/upload/folder', form={'csrf_token': token},
                extra={'X-Folder-Upload': upload_id}, uploads=[
                    ('folder_audio', ('Progress/a.wav', self.wav, 'audio/wav')),
                    ('folder_audio', ('Progress/b.wav', self.wav, 'audio/wav'))]))
        with patch.object(music, 'save_audio', side_effect=convert):
            worker = threading.Thread(target=upload)
            worker.start()
            try:
                self.assertTrue(waiting.wait(10))
                self.assertEqual(json.loads(self.call(status_url)[1]),
                                 dict(state='processing', total=2, completed=1, remaining=1))
                self.assertEqual(self.call('/upload/folder', form={'csrf_token': token},
                                          extra={'X-Folder-Upload': upload_id})[0], 409)
            finally:
                release.set()
                worker.join(10)
        self.assertFalse(worker.is_alive())
        self.assertEqual(results[0][0], 303, results[0][1][:300])
        self.assertEqual(json.loads(self.call(status_url)[1]),
                         dict(state='done', total=2, completed=2, remaining=0))
        self.assertEqual(self.call('/upload/folder', form={'csrf_token': token},
                                  extra={'X-Folder-Upload': upload_id})[0], 409)
        # A failed second file reports failure without publishing the partial conversion.
        _, body, _ = self.call('/api/folder-upload', form={'csrf_token': token, 'total': '2'})
        failed_id = json.loads(body)['id']
        self.assertEqual(self.call('/upload/folder', form={'csrf_token': token},
            extra={'X-Folder-Upload': failed_id}, uploads=[
                ('folder_audio', ('Failure/a.wav', self.wav, 'audio/wav')),
                ('folder_audio', ('Failure/b.wav', b'invalid', 'audio/wav'))])[0], 400)
        self.assertEqual(json.loads(self.call('/api/folder-upload/' + failed_id)[1]),
                         dict(state='failed', total=2, completed=1, remaining=1))
        self.assertEqual(self.call(results[0][2]['Location'] + '/delete', form={'csrf_token': token})[0], 303)

    def test_folder_upload_is_immutable_private_and_excluded_from_feed(self):
        token = self.token()
        uploads = [('folder_audio', (name, self.wav if name.endswith('.wav') else b'ignored', 'application/octet-stream'))
                   for name in ['Private folder/02.wav', 'Private folder/sub/01.wav', 'Private folder/cover.txt',
                                'Private folder/.DS_Store', 'Private folder/._02.wav',
                                'Private folder/__MACOSX/extra.wav', 'Private folder/cover.jpg']]
        with patch.object(music, 'notify_new_track') as notify:
            status, body, headers = self.call('/upload/folder', form={'csrf_token': token}, uploads=uploads)
            self.assertEqual(status, 303, body[:300])
            notify.assert_not_called()
        path = headers['Location']
        playlist = int(path.rsplit('/', 1)[-1])
        with music.store.transaction() as db:
            row = db.execute('SELECT * FROM playlists WHERE id=?', (playlist,)).fetchone()
            self.assertEqual((row['title'], row['visibility'], row['folder_upload']), ('Private folder', 'private', 1))
            tracks = db.execute('SELECT * FROM tracks WHERE folder_playlist_id=? ORDER BY id', (playlist,)).fetchall()
        self.assertEqual([row['title'] for row in tracks], ['02', '01'])
        self.assertEqual(len(json.loads(self.call(f'/api/playlist/{playlist}/queue')[1])['tracks']), 2)
        status, page, _ = self.call(path)
        self.assertEqual(status, 200)
        self.assertIn(b'Delete folder playlist and tracks', page)
        self.assertNotIn(b'Edit playlist', page)
        self.assertNotIn(b'Move up', page)
        self.assertIn(b'Private folder', self.call('/playlists')[1])
        self.assertNotIn(playlist, [row['id'] for row in json.loads(self.call('/api/my-playlists')[1])['playlists']])
        normal = self.new_playlist('Folder isolation target')
        first = tracks[0]['id']
        media = [media_path(music.MEDIA, row['audio']) for row in tracks]
        self.assertTrue(all(path.is_file() for path in media))
        # Even followers and owners/admins of the workspace cannot read another account's folder.
        with music.store.transaction() as db:
            was_following = db.execute('SELECT 1 FROM channel_follows WHERE account_id=? AND channel_id=?', (self.users[2]['id'], tracks[0]['channel_id'])).fetchone()
            db.execute('INSERT OR IGNORE INTO channel_follows VALUES (?,?)', (self.users[2]['id'], tracks[0]['channel_id']))
        def restore_follow():
            if not was_following:
                with music.store.transaction() as db:
                    db.execute('DELETE FROM channel_follows WHERE account_id=? AND channel_id=?', (self.users[2]['id'], tracks[0]['channel_id']))
        self.addCleanup(restore_follow)
        for user in (None, 0, 2, 3):
            for url in (path, f'/api/playlist/{playlist}/queue', f'/track/{first}',
                        f'/media/track/{first}/audio', f'/media/track/{first}/cover'):
                self.assertEqual(self.call(url, user=user)[0], (401 if url.startswith('/api/') else 303) if user is None else 404, url)
        for url in (path + '/edit', f'/track/{first}/edit'):
            self.assertEqual(self.call(url)[0], 403)
        for url, fields in [('/playlist/save', dict(id=playlist, title='Published', visibility='public')),
                            ('/track/save', dict(id=first, title='Published', visibility='public')),
                            (f'/playlist/{normal}/track/{first}/add', {}),
                            (f'/track/{first}/reaction', dict(value=1)),
                            (path + '/bookmark', dict(action='save'))]:
            self.assertIn(self.call(url, form={'csrf_token': token, **fields})[0], (403, 404))
        for action in ('add', 'remove', 'up', 'down'):
            self.assertEqual(self.call(path + f'/track/{first}/{action}', form={'csrf_token': token})[0], 403)
        self.assertEqual(self.call(f'/api/progress/{first}', form={'csrf_token': token, 'position': '1'})[0], 200)
        self.assertNotIn(b'Private folder', self.call('/feed')[1])
        feed = self.call('/feed')[1]
        page_data = json.loads(re.search(rb'<script id="page-data"[^>]*>(.*?)</script>', feed).group(1))
        self.assertNotIn(first, [row['id'] for row in page_data])
        self.assertNotIn(first, [row['id'] for row in music.catalog_search('02', self.users[1]['id'])])
        for action in ('stream', 'cover', 'metadata'):
            with self.assertRaises(NotFound):
                music.linked_media('track', first, self.users[1]['id'], action)
        next_track = json.loads(self.call(f'/api/next/{first}')[1])['track']
        self.assertTrue(next_track is None or next_track['id'] not in [row['id'] for row in tracks])
        self.assertEqual(self.call(path + '/delete', form={'csrf_token': self.token(user=2)}, user=2)[0], 404)
        self.assertEqual(self.call(f'/track/{first}/delete', form={'csrf_token': token})[0], 303)
        self.assertFalse(media[0].exists())
        self.assertEqual(self.call(path + '/delete', form={'csrf_token': token})[0], 303)
        self.assertTrue(all(not path.exists() for path in media))
        with music.store.transaction() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM tracks WHERE folder_playlist_id=?', (playlist,)).fetchone()[0], 0)
        self.assertEqual(self.call(path)[0], 404)

    def test_folder_upload_validation_csrf_and_atomic_rollback(self):
        token = self.token()
        def upload(names, fields=None):
            return self.call('/upload/folder', form={'csrf_token': token} if fields is None else fields,
                uploads=[('folder_audio', (name, payload, 'audio/wav')) for name, payload in names])
        self.assertEqual(upload([('Folder/a.wav', self.wav)], {})[0], 400)
        for names in ([('../a.wav', self.wav)], [('/Folder/a.wav', self.wav)],
                      [('a.wav', self.wav)], [('Folder/a.wav', self.wav), ('Other/b.wav', self.wav)],
                      [('Folder/readme.txt', b'no audio')], [('Folder/.DS_Store', b'metadata')],
                      [('Folder/._song.wav', b'metadata')], [('Folder/__MACOSX/song.wav', b'metadata')]):
            self.assertEqual(upload(names)[0], 400)
        with music.store.transaction() as db:
            before = db.execute('SELECT count(*) FROM tracks').fetchone()[0]
            playlists = db.execute('SELECT count(*) FROM playlists').fetchone()[0]
        media_before = set(music.MEDIA.rglob('*.m4a'))
        self.assertEqual(upload([('Folder/a.wav', self.wav), ('Folder/b.wav', b'invalid audio')])[0], 400)
        self.assertEqual(set(music.MEDIA.rglob('*.m4a')), media_before)
        with music.store.transaction() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM tracks').fetchone()[0], before)
            self.assertEqual(db.execute('SELECT count(*) FROM playlists').fetchone()[0], playlists)

    def test_lyrics_upload_view_replace_remove_and_authorization(self):
        token = self.token()
        fields = dict(csrf_token=token, title='Lyrics fixture', visibility='private')
        text = 'Original fixture words õäöü\n<script>fixture</script>\nLast line'
        status, body, headers = self.call('/track/save', form={**fields, 'lyrics_text': 'File takes precedence'}, uploads={
            'audio': ('song.wav', self.wav, 'audio/wav'),
            'lyrics': ('words.TXT', ('\ufeff' + text.replace('\n', '\r\n')).encode(), 'text/plain')})
        self.assertEqual(status, 303, body[:300])
        path = headers['Location']
        track = int(path.rsplit('/', 1)[-1])
        status, body, _ = self.call(path)
        self.assertEqual(status, 200)
        self.assertIn('Original fixture words õäöü\n&lt;script&gt;fixture&lt;/script&gt;\nLast line'.encode(), body)
        self.assertNotIn(b'<script>fixture</script>', body)
        self.assertEqual(self.call(path, user=None)[0], 303)
        self.assertEqual(self.call(path, user=2)[0], 404)
        self.assertIn(b'name="remove_lyrics"', self.call(path + '/edit')[1])
        fields.update(id=track, visibility='public')
        self.assertEqual(self.call('/track/save', form=fields)[0], 303)
        self.assertIn(b'Original fixture words', self.call(path, user=2)[1])
        self.assertEqual(self.call('/track/save', form={**fields, 'csrf_token': self.token(user=2)},
            user=2, uploads={'lyrics': ('words.txt', b'Unauthorized replacement', 'text/plain')})[0], 404)
        self.assertEqual(self.call('/track/save', form={**fields, 'csrf_token': 'bad'},
            uploads={'lyrics': ('words.txt', b'Bad CSRF', 'text/plain')})[0], 400)
        for filename, payload in [('words.html', b'text'), ('words.txt', b'\xff'),
                                  ('words.txt', b'a\x00b'), ('words.txt', b' \n'),
                                  ('words.txt', b'x' * (256 * 1024 + 1))]:
            status, body, _ = self.call('/track/save', form=fields,
                uploads={'lyrics': (filename, payload, 'text/plain')})
            self.assertEqual(status, 400, body[:300])
            self.assertIn(b'UTF-8 TXT', body)
        with music.store.transaction() as db:
            self.assertEqual(db.execute('SELECT lyrics FROM tracks WHERE id=?', (track,)).fetchone()[0], text)
        self.assertEqual(self.call('/track/save', form=fields,
            uploads={'lyrics': ('replacement.txt', b'Replacement fixture\nSecond line', 'text/plain')})[0], 303)
        self.assertIn(b'Replacement fixture\nSecond line', self.call(path, user=2)[1])
        self.assertNotIn(b'Original fixture words', self.call(path)[1])
        fields['visibility'] = 'followers'
        self.assertEqual(self.call('/track/save', form=fields)[0], 303)
        self.assertEqual(self.call(path, user=2)[0], 404)
        with music.store.transaction() as db:
            channel = db.execute('SELECT id FROM channels WHERE owner_id=?', (self.users[1]['id'],)).fetchone()[0]
        follow = f'/channel/{channel}/follow'
        self.assertEqual(self.call(follow, user=2, form=dict(csrf_token=self.token(user=2), following='1'))[0], 303)
        self.assertIn(b'Replacement fixture', self.call(path, user=2)[1])
        self.assertEqual(self.call(follow, user=2, form=dict(csrf_token=self.token(user=2), following='0'))[0], 303)
        self.assertEqual(self.call(path, user=2)[0], 404)
        self.assertEqual(self.call('/track/save', form={**fields, 'remove_lyrics': '1'})[0], 303)
        self.assertNotIn(b'id="lyrics-heading"', self.call(path)[1])

    def test_lyrics_written_or_pasted_on_upload_and_edit(self):
        fields = dict(csrf_token=self.token(), title='Typed lyrics fixture', visibility='public',
                      lyrics_text='Written fixture õäöü\r\n<em>Plain text</em>')
        status, body, headers = self.call('/track/save', form=fields,
            uploads={'audio': ('song.wav', self.wav, 'audio/wav')})
        self.assertEqual(status, 303, body[:300])
        path = headers['Location']
        fields['id'] = int(path.rsplit('/', 1)[-1])
        self.assertIn('Written fixture õäöü\n&lt;em&gt;Plain text&lt;/em&gt;'.encode(), self.call(path, user=2)[1])
        self.assertIn(b'name="lyrics_text"', self.call(path + '/edit')[1])
        self.assertIn(b'&lt;em&gt;Plain text&lt;/em&gt;</textarea>', self.call(path + '/edit')[1])
        fields['lyrics_text'] = 'Pasted fixture\nAnother line'
        self.assertEqual(self.call('/track/save', form=fields)[0], 303)
        self.assertIn(b'Pasted fixture\nAnother line', self.call(path)[1])
        for invalid in ('x' * (256 * 1024 + 1), 'õ' * (128 * 1024 + 1), 'Null\x00byte'):
            self.assertEqual(self.call('/track/save', form={**fields, 'lyrics_text': invalid})[0], 400)
        self.assertIn(b'Pasted fixture', self.call(path)[1])
        self.assertEqual(self.call('/track/save', form={**fields, 'lyrics_text': ''})[0], 303)
        self.assertNotIn(b'id="lyrics-heading"', self.call(path)[1])

    def test_01_pages_assets_and_signed_out_access(self):
        for path in ('/', '/upload', '/playlists', '/channel', '/track/1', '/media/track/1/audio', '/media/track/1/cover', '/media/playlist/1/cover'):
            self.assertEqual(self.call(path, user=None)[0], 303, path)
        for path in ('/', '/upload', '/playlists', '/channel', '/channel/edit', '/playlist/new'):
            status, body, headers = self.call(path)
            self.assertEqual(status, 200, body[:500])
            self.assertIn(b'Dodo Music', body)
            self.assertEqual(headers['Referrer-Policy'], 'strict-origin')
            self.assertIn(b'<html lang="en">', body)
        self.assertEqual(self.call('/static/logo.png')[0], 200)
        self.assertEqual(self.call('/static/music.css')[0], 200)
        status, body, headers = self.call('/static/music.js')
        self.assertEqual(status, 200)
        self.assertIn('text/javascript', headers['Content-Type'])
        status, body, _ = self.call('/', admin=True)
        self.assertEqual(status, 200)
        self.assertIn(b'Dodo Music', body)

    def test_09_new_music_defaults_to_everyone(self):
        self.assertIn(b'value="public" selected',self.call('/upload')[1])
        token=self.token()
        status,body,headers=self.call('/track/save',form=dict(csrf_token=token,title='Default public upload'),
            uploads={'audio':('default.wav',self.wav,'audio/wav')})
        self.assertEqual(status,303,body[:300])
        track=int(headers['Location'].rsplit('/',1)[-1])
        self.assertEqual(self.call(f'/track/{track}',user=2)[0],200)
        private=self.upload('Still private',visibility='private')
        self.call('/track/save',form=dict(csrf_token=token,id=private,title='Still private'))
        self.assertEqual(self.call(f'/track/{private}',user=2)[0],404)
        self.assertIn(b'value="private" selected',self.call(f'/track/{private}/edit')[1])
        with patch.object(music.imports,'wake'):
            admin_token=self.token(user=0,admin=True)
            self.assertIn(b'value="public" selected',self.call('/admin/dodomusic/imports',user=0,admin=True)[1])
            status,body,_=self.call('/admin/dodomusic/imports',user=0,admin=True,
                form=dict(csrf_token=admin_token,url='https://music.youtube.com/watch?v=default0001'))
            self.assertEqual(status,303,body[:300])
        with music.store.transaction() as db:
            self.assertEqual(db.execute("SELECT visibility FROM import_jobs WHERE video_id='default0001'").fetchone()[0],'public')
            db.execute("DELETE FROM import_jobs WHERE video_id='default0001'")

    def test_02_real_audio_private_media_range_and_channel(self):
        track = self.upload('Private sound <script>alert(1)</script>')
        status, body, _ = self.call(f'/track/{track}')
        self.assertEqual(status, 200)
        self.assertIn(b'&lt;script&gt;', body)
        self.assertNotIn(b'<script>alert(1)</script>', body)
        for suffix in ('', '/edit'):
            self.assertEqual(self.call(f'/track/{track}' + suffix, user=2)[0], 404)
        for suffix in ('audio', 'cover'):
            path = f'/media/track/{track}/{suffix}'
            self.assertEqual(self.call(path, user=2)[0], 404)
            self.assertEqual(self.call(path, user=2, method='HEAD')[0], 404)
        status, data, headers = self.call(f'/media/track/{track}/audio', extra={'Range':'bytes=0-31'})
        self.assertEqual(status, 206)
        self.assertEqual(len(data), 32)
        self.assertTrue(headers['Content-Range'].startswith('bytes 0-31/'))
        self.assertEqual(headers['Cache-Control'], 'no-store')
        self.assertEqual(headers['Content-Type'], 'audio/mp4')
        self.assertEqual(self.call(f'/media/track/{track}/audio', extra={'Range':'bytes=999999999-'})[0], 416)
        status, data, headers = self.call(f'/media/track/{track}/cover')
        self.assertEqual(status, 200)
        self.assertEqual(Image.open(BytesIO(data)).format, 'JPEG')
        csrf = self.token()
        self.assertEqual(self.call('/channel/save', form={'csrf_token':csrf, 'name':'Alice tunes','description':'My music'},
            uploads={'cover':('channel.png',self.png,'image/png')})[0], 303)
        status, _, headers = self.call('/channel')
        self.assertEqual(status, 303)
        self.assertIn(b'Alice tunes', self.call(headers['Location'])[1])
        self.assertNotIn(b'Private sound', self.call(headers['Location'], user=2)[1])

    def test_catalog_search_respects_track_ownership(self):
        private = self.upload('Catalog fixture private', visibility='private')
        public = self.upload('Catalog fixture public', visibility='public')
        provider = server.service_apps['dodomusic'].catalog_search
        owner = provider('Catalog fixture', self.users[1]['id'])
        other = provider('Catalog fixture', self.users[2]['id'])
        self.assertEqual({row['path'] for row in owner}, {f'/track/{private}', f'/track/{public}'})
        self.assertEqual([row['path'] for row in other], [f'/track/{public}'])
        self.assertEqual(provider('%', self.users[2]['id']), [])

    def test_03_playlist_privacy_and_track_visibility_intersection(self):
        private_track = self.upload('Only Alice can hear this')
        public_track = self.upload('Everyone can hear this', visibility='public', cover=False)
        playlist = self.new_playlist('Private playlist secret')
        self.assertEqual(self.call(f'/playlist/{playlist}', user=2)[0], 404)
        self.assertEqual(self.call(f'/media/playlist/{playlist}/cover', user=2)[0], 404)
        csrf = self.token()
        for track in (private_track, public_track):
            self.assertEqual(self.call(f'/track/{track}/playlist', form=dict(csrf_token=csrf,playlist_id=playlist))[0], 303)
        self.assertEqual(self.call('/playlist/save', form=dict(csrf_token=csrf,id=playlist,title='Public mixtape',visibility='public'))[0], 303)
        status, body, _ = self.call(f'/playlist/{playlist}', user=2)
        self.assertEqual(status, 200)
        self.assertIn(b'Everyone can hear this', body)
        self.assertNotIn(b'Only Alice can hear this', body)
        self.assertNotIn(f'/track/{private_track}'.encode(), body)
        status, payload, _ = self.call(f'/api/playlist/{playlist}/queue', user=2)
        self.assertEqual(status, 200)
        self.assertEqual([item['id'] for item in json.loads(payload)['tracks']], [public_track])
        self.assertEqual(self.call(f'/api/playlist/{playlist}/queue', user=None)[0], 401)
        self.assertEqual(self.call(f'/media/track/{public_track}/audio', user=2)[0], 200)
        self.assertEqual(self.call('/track/save', form=dict(csrf_token=csrf,id=public_track,title='Now private',visibility='private'))[0], 303)
        self.assertNotIn(b'Now private', self.call(f'/playlist/{playlist}', user=2)[1])
        self.assertEqual(self.call(f'/media/track/{public_track}/audio', user=2)[0], 404)
        self.assertEqual(self.call(f'/playlist/{playlist}/track/{public_track}/up', form={'csrf_token':csrf})[0], 303)
        with music.store.transaction() as db:
            ids = [row[0] for row in db.execute('SELECT track_id FROM playlist_tracks WHERE playlist_id=? ORDER BY position', (playlist,))]
        self.assertEqual(ids, [public_track, private_track])
        self.assertEqual(self.call(f'/playlist/{playlist}/track/{private_track}/remove', form={'csrf_token':csrf})[0], 303)
        self.assertEqual(self.call(f'/playlist/{playlist}/delete', form={'csrf_token':csrf})[0], 303)
        self.assertEqual(self.call(f'/track/{private_track}')[0], 200)

    def test_04_mutations_require_owner_and_csrf(self):
        track = self.upload('Ownership boundary', visibility='public')
        playlist = self.new_playlist('Ownership playlist', visibility='public')
        bob = self.token(user=2)
        for path in (f'/track/{track}/delete', f'/playlist/{playlist}/delete', f'/playlist/{playlist}/track/{track}/add'):
            self.assertEqual(self.call(path, user=2, form={'csrf_token':bob})[0], 404)
        self.assertEqual(self.call('/track/save', user=2, form=dict(csrf_token=bob,id=track,title='Hijacked',visibility='public'))[0], 404)
        self.assertEqual(self.call('/playlist/save', user=2, form=dict(csrf_token=bob,id=playlist,title='Hijacked',visibility='public'))[0], 404)
        self.assertEqual(self.call(f'/track/{track}/delete', form={})[0], 400)
        self.assertEqual(self.call('/channel/save', form={'name':'Bad CSRF'})[0], 400)
        self.assertEqual(self.call('/playlist/save', form={'csrf_token':self.token(),'title':'Invalid','visibility':'unknown'})[0], 400)
        status, body, _ = self.call('/?q=' + 'x'*201)
        self.assertEqual(status, 400)

    def test_05_invalid_media_rolls_back_files_and_rows(self):
        with music.store.transaction() as db:
            count = db.execute('SELECT count(*) FROM tracks').fetchone()[0]
        before = set(music.MEDIA.rglob('*.jpg'))
        status, body, _ = self.call('/track/save', form={'csrf_token':self.token(),'title':'Invalid upload'},
            uploads={'cover':('cover.png',self.png,'image/png'), 'audio':('fake.mp3',b'not audio','audio/mpeg')})
        self.assertEqual(status, 400, body[:300])
        self.assertEqual(set(music.MEDIA.rglob('*.jpg')), before)
        with music.store.transaction() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM tracks').fetchone()[0], count)
        with self.assertRaises(MediaError):
            media_path(music.MEDIA, '../music.sqlite3')
        with self.assertRaises(MediaError):
            save_cover(BytesIO(b'not an image'), music.MEDIA, [])
        # A renamed playlist must never cause FFmpeg to fetch remote/local references.
        disguised = Path('malicious.mp3')
        disguised.write_text('#EXTM3U\nhttp://127.0.0.1/secret\n')
        created = []
        with self.assertRaises(MediaError):
            save_audio(disguised, music.MEDIA, created)
        discard(music.MEDIA, created)

    def test_05b_member_import_setting_and_isolation(self):
        self.assertFalse(music.app.config['YOUTUBE_IMPORT_ALL'])
        self.assertEqual(self.call('/youtube-imports', user=1)[0], 403)
        self.assertEqual(self.call('/youtube-imports', user=None)[0], 303)
        with patch.dict(music.app.config, YOUTUBE_IMPORT_ALL=True), patch.object(music.imports, 'wake'):
            self.assertIn(b'YouTube import', self.call('/', user=1)[1])
            token = self.token(user=1)
            self.assertEqual(self.call('/admin/dodomusic/imports', user=1, admin=True)[0], 403)
            self.assertEqual(self.call('/youtube-imports', user=1, form={'url':'https://youtu.be/member00001'})[0], 400)
            self.assertEqual(self.call('/youtube-imports', user=1,
                form=dict(csrf_token=token, url='https://youtu.be/member00001',visibility='private'))[0], 303)
            with music.store.transaction() as db:
                job = db.execute("SELECT * FROM import_jobs WHERE video_id='member00001'").fetchone()
                self.assertEqual(job['owner_id'], self.users[1]['id'])
                db.execute("UPDATE import_jobs SET state='failed',code='download_failed' WHERE id=?", (job['id'],))
            own = self.call('/youtube-imports', user=1)[1]
            other = self.call('/youtube-imports', user=2)[1]
            self.assertIn(('Import #' + str(job['id'])).encode(), own)
            self.assertNotIn(('Import #' + str(job['id'])).encode(), other)
            route = '/youtube-imports/' + str(job['id']) + '/retry'
            self.assertEqual(self.call(route, user=2, form=dict(csrf_token=self.token(user=2)))[0], 404)
            self.assertEqual(self.call(route, user=1, form=dict(csrf_token=token))[0], 303)
            with music.store.transaction() as db:
                db.execute('DELETE FROM import_jobs WHERE id=?', (job['id'],))
        self.assertFalse(music.can_import(server.accounts.account(self.users[1]['id'])))
        with patch.dict(music.app.config, YOUTUBE_IMPORT_ALL=True):
            self.assertFalse(music.can_import({'approved': False}))

    def test_05c_import_history_titles_artists_and_visibility(self):
        owner = self.users[3]['id']
        with music.store.transaction() as db:
            artist = db.execute("INSERT INTO channels(source_key,name) VALUES ('history:first','First <artist>')").lastrowid
            second = db.execute("INSERT INTO channels(source_key,name) VALUES ('history:second','Second & artist')").lastrowid
            track = db.execute("INSERT INTO tracks(owner_id,channel_id,title,visibility,audio,duration) "
                "VALUES (?,?,'History <song>','public','audio/history.m4a',10)", (owner, artist)).lastrowid
            db.executemany('INSERT INTO track_artists VALUES (?,?)', [(track, artist), (track, second)])
            job = db.execute("INSERT INTO import_jobs(owner_id,video_id,visibility,state,track_id) "
                "VALUES (?,'history0001','public','done',?)", (owner, track)).lastrowid
        try:
            with patch.object(music.imports, 'wake'):
                for user in (0, 3):
                    status, body, _ = self.call('/admin/dodomusic/imports', user=user, admin=True)
                    self.assertEqual(status, 200)
                    self.assertIn(b'History &lt;song&gt;', body)
                    self.assertIn(b'First &lt;artist&gt;, Second &amp; artist', body)
                    self.assertNotIn(b'History <song>', body)
                    self.assertNotIn(b'aria-label="Music player"', body)
                self.assertIn(b'History &lt;song&gt;', self.call('/youtube-imports', user=3)[1])
                with music.store.transaction() as db:
                    db.execute("UPDATE tracks SET visibility='private' WHERE id=?", (track,))
                self.assertIn(b'History &lt;song&gt;', self.call('/admin/dodomusic/imports', user=3, admin=True)[1])
                body = self.call('/admin/dodomusic/imports', user=0, admin=True)[1]
                self.assertNotIn(b'History &lt;song&gt;', body)
                self.assertNotIn(b'First &lt;artist&gt;', body)
                self.assertIn(('Import #' + str(job)).encode(), body)
                with music.store.transaction() as db:
                    db.execute('DELETE FROM tracks WHERE id=?', (track,))
                body = self.call('/admin/dodomusic/imports', user=3, admin=True)[1]
                self.assertNotIn(b'History &lt;song&gt;', body)
                self.assertIn(('Import #' + str(job)).encode(), body)
        finally:
            with music.store.transaction() as db:
                db.execute('DELETE FROM import_jobs WHERE id=?', (job,))
                db.execute('DELETE FROM tracks WHERE id=?', (track,))
                db.execute('DELETE FROM channels WHERE id IN (?,?)', (artist, second))

    def test_06_admin_import_queue_permissions_recovery_and_rollback(self):
        for user in (1, 2, 4):
            self.assertEqual(self.call('/admin/dodomusic/imports', user=user, admin=True)[0], 403)
        self.assertEqual(self.call('/imports', user=0)[0], 404)
        token = self.token(user=3, admin=True)
        self.assertEqual(self.call('/admin/dodomusic/imports', user=3, admin=True,
            form={'url':'https://music.youtube.com/watch?v=abcdefghijk'})[0], 400)
        for value in ('http://music.youtube.com/watch?v=abcdefghijk', 'https://youtube.com.evil/watch?v=abcdefghijk',
                      'https://user@youtube.com/watch?v=abcdefghijk', 'https://music.youtube.com/playlist?list=x',
                      'https://youtube.com:444/watch?v=abcdefghijk', 'file:///etc/passwd'):
            with self.assertRaises(MediaError): downloads.youtube_id(value)
        self.assertEqual(downloads.youtube_id('https://music.youtube.com/watch?v=abcdefghijk&list=ignored'), 'abcdefghijk')
        def fake_download(video, root, created):
            audio, duration = save_audio(self.source, root, created)
            cover = save_cover(BytesIO(self.png), root, created)
            if video == 'failure0001':
                raise MediaError('download_failed')
            return dict(title='Imported song ' + video, artist='Fixture Artist', source_key='youtube:fixture-artist',
                        audio=audio,cover=cover,duration=duration)
        with patch.object(downloads, 'download', side_effect=fake_download):
            for video in ('abcdefghijk','different01','failure0001'):
                status, body, _ = self.call('/admin/dodomusic/imports', user=3, admin=True,
                    form=dict(csrf_token=token,url='https://music.youtube.com/watch?v=' + video,visibility='public'))
                self.assertEqual(status, 303, body[:300])
                music.imports.thread.join(10)
                self.assertFalse(music.imports.thread.is_alive())
        with music.store.transaction() as db:
            artist = db.execute("SELECT * FROM channels WHERE source_key='youtube:fixture-artist'").fetchall()
            self.assertEqual(len(artist), 1)
            self.assertIsNone(artist[0]['owner_id'])
            self.assertEqual(db.execute('SELECT count(*) FROM tracks WHERE channel_id=?',(artist[0]['id'],)).fetchone()[0], 2)
            failed = db.execute("SELECT * FROM import_jobs WHERE video_id='failure0001'").fetchone()
            self.assertEqual((failed['state'], failed['code']), ('failed','download_failed'))
            self.assertIsNone(db.execute("SELECT 1 FROM tracks WHERE source_id='failure0001'").fetchone())
            references = {r[0] for r in db.execute('SELECT audio FROM tracks')} | {r[0] for r in db.execute('SELECT cover FROM tracks')}
            references |= {r[0] for r in db.execute('SELECT cover FROM channels')} | {r[0] for r in db.execute('SELECT cover FROM playlists')}
        disk = {p.relative_to(music.MEDIA).as_posix() for p in music.MEDIA.rglob('*') if p.is_file()}
        self.assertTrue(disk <= references, disk - references)
        self.assertEqual(self.call('/admin/dodomusic/imports', user=3, admin=True,
            form=dict(csrf_token=token,url='https://music.youtube.com/watch?v=abcdefghijk'))[0], 400)
        # Recover an interrupted job on the next admin visit; revoked permission blocks publication.
        with music.store.transaction() as db:
            db.execute("INSERT INTO import_jobs(owner_id,video_id,visibility,state) VALUES (?,?,?,'running')",
                       (self.users[4]['id'], 'revoked0001', 'private'))
        with patch.object(downloads, 'download') as blocked:
            self.assertEqual(self.call('/admin/dodomusic/imports', user=3, admin=True)[0], 200)
            music.imports.thread.join(10)
            blocked.assert_not_called()
        with music.store.transaction() as db:
            self.assertEqual(db.execute("SELECT code FROM import_jobs WHERE video_id='revoked0001'").fetchone()[0], 'permission')
        # Retry adopts the requesting admin and completes atomically.
        def fake_retry(video, root, created):
            return fake_download('retry000001', root, created)
        with patch.object(downloads, 'download', side_effect=fake_retry):
            status, body, _ = self.call(f"/admin/dodomusic/imports/{failed['id']}/retry", user=3, admin=True, form={'csrf_token':token})
            self.assertEqual(status, 303, body[:300])
            music.imports.thread.join(10)
        with music.store.transaction() as db:
            self.assertEqual(db.execute('SELECT state FROM import_jobs WHERE id=?',(failed['id'],)).fetchone()[0], 'done')
        self.assertNotIn(b'Traceback', self.call('/admin/dodomusic/imports',user=3,admin=True)[1])

    def test_07_search_pagination_cleanup_and_repeat_initialization(self):
        with music.store.transaction() as db:
            sample = db.execute('SELECT * FROM tracks LIMIT 1').fetchone()
            for i in range(28):
                db.execute('INSERT INTO tracks(owner_id,channel_id,title,visibility,audio,duration) VALUES (?,?,?,?,?,?)',
                    (sample['owner_id'],sample['channel_id'],f'Paging song {i:02}','public',sample['audio'],sample['duration']))
        status, body, _ = self.call('/?q=Paging&page=2')
        self.assertEqual(status, 200, body[:300])
        self.assertIn(b'Paging song 00', body)
        self.assertNotIn(b'Paging song 27', body)
        self.assertIn(b'2 / 2', body)
        self.assertNotIn(b'Paging song', self.call('/?q=%25')[1])
        fresh = music.music_store(music.store.path)
        with fresh.transaction() as db:
            self.assertEqual(db.execute('PRAGMA user_version').fetchone()[0], 9)
        orphan = music.MEDIA / 'audio' / ('f'*32 + '.m4a')
        orphan.write_bytes(b'orphan')
        os.utime(orphan, (time.time()-3*86400,)*2)
        linked = orphan.with_name('e'*32 + '.m4a')
        linked.symlink_to(orphan)
        with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
            cleanup(Cleanup(), Path(music.app.root_path))
            self.assertTrue(orphan.exists())
            cleanup(Cleanup(apply=True), Path(music.app.root_path))
        self.assertFalse(orphan.exists())
        self.assertTrue(linked.is_symlink())
        linked.unlink()
        # A missing reference column fails closed before touching files.
        incomplete = Path('incomplete')
        (incomplete / 'instance').mkdir(parents=True)
        with sqlite3.connect(incomplete/'instance/music.sqlite3') as db:
            db.execute('PRAGMA user_version=1')
            db.execute('CREATE TABLE tracks(audio TEXT)')
        with redirect_stdout(StringIO()), redirect_stderr(StringIO()), self.assertRaises(ValueError):
            cleanup(Cleanup(apply=True), incomplete)

    def test_075_social_discovery_and_progress(self):
        track=self.upload('Social public track',visibility='public')
        secret=self.upload('Secret progress')
        playlist=self.new_playlist('Discoverable mix',visibility='public')
        token=self.token(user=2)
        self.assertNotIn(b'Discoverable mix',self.call('/playlists',user=2)[1])
        self.assertIn(b'Discoverable mix',self.call('/?q=Discoverable',user=2)[1])
        self.assertEqual(self.call(f'/playlist/{playlist}/bookmark',user=2,form={'csrf_token':token})[0],303)
        self.assertIn(b'Discoverable mix',self.call('/playlists',user=2)[1])
        self.assertEqual(self.call(f'/track/{track}/reaction',user=2,form={'csrf_token':token,'value':'-1'})[0],303)
        self.assertNotIn(b'Social public track',self.call('/feed',user=2)[1])
        self.assertEqual(self.call(f'/api/progress/{secret}',user=2,form={'csrf_token':token,'position':'0.5'})[0],404)
        self.assertEqual(self.call(f'/api/progress/{track}',user=2,form={'csrf_token':token,'position':'0.5'})[0],200)
        result=json.loads(self.call('/api/resume',user=2)[1])
        self.assertEqual(result['track']['id'],track)
        self.assertEqual(result['position'],0.5)
        self.assertIsNone(json.loads(self.call('/api/resume',user=1)[1])['track'])
        self.assertEqual(self.call(f'/api/progress/{track}',user=2,form={'csrf_token':token,'position':'nan'})[0],400)
        self.assertEqual(downloads.artist_names({'artists':['Artist A','Artist B']}),['Artist A','Artist B'])
        self.assertEqual(downloads.artist_names({'artist':'Artist A & Artist B'}),['Artist A','Artist B'])

    def test_076_existing_multi_artist_migration(self):
        from services.dodomusic.models import music_store
        from dodo.storage import SQLiteStore
        path=Path('legacy-music.sqlite3')
        full=music_store(path)
        legacy=SQLiteStore(path,migrations=full.migrations[:1])
        with legacy.transaction() as db:
            channel=db.execute("INSERT INTO channels(source_key,name) VALUES ('youtube:combined','Artist A & Artist B')").lastrowid
            db.execute("INSERT INTO tracks(owner_id,channel_id,title,visibility,audio,duration,source_id) VALUES (1,?,'Duet','public','audio/test.m4a',10,'duet0000001')",(channel,))
        with full.transaction() as db:
            names=[r[0] for r in db.execute('SELECT c.name FROM channels c JOIN track_artists a ON a.channel_id=c.id ORDER BY c.name')]
            self.assertEqual(names,['Artist A','Artist B'])
            self.assertEqual(db.execute('SELECT count(*) FROM tracks').fetchone()[0],1)

    def test_077_liked_collection_and_artist_search(self):
        track=self.upload('Liked collection public',visibility='public')
        secret=self.upload('Liked collection secret')
        token=self.token(user=2)
        status,payload,_=self.call(f'/track/{track}/reaction',user=2,form={'csrf_token':token,'value':'1'},extra={'Accept':'application/json'})
        self.assertEqual(status,200)
        self.assertEqual(json.loads(payload)['value'],1)
        self.assertEqual(json.loads(self.call(f'/api/reaction/{track}',user=2)[1])['value'],1)
        self.assertIn(b'Liked collection public',self.call('/liked',user=2)[1])
        self.assertNotIn(b'Liked collection public',self.call('/liked',user=1)[1])
        self.assertIn(b'Liked music',self.call('/playlists',user=2)[1])
        ids=[t['id'] for t in json.loads(self.call('/api/liked/queue',user=2)[1])['tracks']]
        self.assertIn(track,ids)
        self.assertEqual(self.call(f'/track/{secret}/reaction',user=2,form={'csrf_token':token,'value':'1'})[0],404)
        self.assertEqual(self.call(f'/api/reaction/{secret}',user=2)[0],404)
        self.assertEqual(self.call('/api/liked/queue',user=None)[0],401)
        self.call(f'/track/{track}/reaction',user=2,form={'csrf_token':token,'value':'-1'})
        self.assertNotIn(b'Liked collection public',self.call('/liked',user=2)[1])
        status,body,_=self.call('/?q=Alice')
        self.assertEqual(status,200)
        self.assertIn(b'artist-result',body)
        self.assertIn(b'public tracks',body)

    def test_078_download_permissions_and_feed(self):
        track=self.upload('Downloadable song',visibility='public')
        token=self.token()
        self.assertEqual(self.call(f'/track/{track}/download')[0],404)
        self.assertEqual(self.call('/track/save',form=dict(csrf_token=token,id=track,title='Downloadable song',visibility='public',download_enabled='1'))[0],303)
        status,body,headers=self.call(f'/track/{track}/download',user=2)
        self.assertEqual(status,200)
        self.assertIn('attachment',headers['Content-Disposition'])
        self.assertIn('Downloadable_song.m4a',headers['Content-Disposition'])
        self.assertEqual(headers['Cache-Control'],'no-store')
        self.assertEqual(self.call(f'/track/{track}/download',user=None)[0],303)
        self.assertEqual(self.call('/track/save',form=dict(csrf_token=token,id=track,title='Downloadable song',visibility='private',download_enabled='1'))[0],303)
        self.assertEqual(self.call(f'/track/{track}/download',user=2)[0],404)
        with music.store.transaction() as db:
            db.execute("UPDATE tracks SET source_id='forced00001',duration=180,download_enabled=0 WHERE id=?",(track,))
            self.assertEqual(db.execute('SELECT download_enabled FROM tracks WHERE id=?',(track,)).fetchone()[0],1)
        self.call('/track/save',form=dict(csrf_token=token,id=track,title='Downloadable song',visibility='private'))
        self.assertEqual(self.call(f'/track/{track}/download')[0],200)
        self.assertIn(b'Download audio',self.call(f'/track/{track}')[1])
        self.assertEqual(self.call(f'/api/progress/{track}',form=dict(csrf_token=token,position='0.5'))[0],200)
        status,body,_=self.call('/feed')
        self.assertEqual(status,200)
        self.assertIn(b'Last listened',body)
        self.assertIn(b'Downloadable song',body)
        self.assertNotIn(b'Downloadable song',self.call('/feed',user=2)[1])
        self.assertIn(b'A little more you.',self.call('/')[1])

    def test_079_recent_plays_public_counts_and_playlist_recommendations(self):
        track=self.upload('Recent most listened',visibility='public')
        token=self.token()
        for number in range(3):
            status,body,_=self.call(f'/api/listen/{track}',form=dict(csrf_token=token,token=f'{number:032x}',seconds='1'))
            self.assertEqual(status,200,body[:300])
        self.call(f'/api/listen/{track}',form=dict(csrf_token=token,token=f'{0:032x}',seconds='1'))
        with music.store.transaction() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM play_events WHERE track_id=?',(track,)).fetchone()[0],3)
        self.call(f'/api/progress/{track}',form=dict(csrf_token=token,position='0.8'))
        self.assertEqual(json.loads(self.call(f'/api/progress/{track}')[1])['position'],0.8)
        self.call(f'/track/{track}/reaction',form=dict(csrf_token=token,value='1'))
        bob=self.token(user=2)
        self.call(f'/track/{track}/reaction',user=2,form=dict(csrf_token=bob,value='-1'))
        counts=json.loads(self.call(f'/api/reaction/{track}',user=2)[1])
        self.assertEqual((counts['likes'],counts['dislikes']),(1,1))
        playlist=self.new_playlist('Recommended public mix',user=2,visibility='public')
        self.call(f'/track/{track}/playlist',user=2,form=dict(csrf_token=bob,playlist_id=playlist))
        status,body,_=self.call('/feed')
        self.assertEqual(status,200)
        self.assertLess(body.index(b'Last listened'),body.index(b'Most listened'))
        self.assertLess(body.index(b'Most listened'),body.index(b'Try these'))
        self.assertIn(b'Recommended public mix',body)
        self.assertIn(b'Playlists for you',body)
        self.assertIn(b'data-open-menu',body)
        self.assertIn(b'data-track-menu',body)
        with music.store.transaction() as db:
            db.execute("UPDATE playlists SET visibility='private' WHERE id=?",(playlist,))
        self.assertNotIn(b'Recommended public mix',self.call('/feed')[1])

    def test_079b_channel_follows_and_conditional_feed(self):
        public = self.upload('Following public track', visibility='public')
        private = self.upload('Following private track', visibility='private')
        with music.store.transaction() as db:
            channel = db.execute('SELECT channel_id FROM tracks WHERE id=?', (public,)).fetchone()[0]
            artist = db.execute("INSERT INTO channels(source_key,name) VALUES ('fixture:follow','Followed artist')").lastrowid
            db.execute('INSERT INTO track_artists(track_id,channel_id) VALUES (?,?)', (public, artist))
        path = f'/channel/{channel}/follow'
        bob = self.token(user=2)
        following_section = b'<h2>Following</h2>'
        self.assertNotIn(following_section, self.call('/feed', user=2)[1])
        self.assertIn(b'>Follow</button>', self.call(f'/channel/{channel}', user=2)[1])
        self.assertNotIn(b'>Follow</button>', self.call(f'/channel/{channel}')[1])
        self.assertEqual(self.call(path, user=None, form={'following':'1'})[0], 401)
        self.assertEqual(self.call(path, user=2, form={'following':'1'})[0], 400)
        self.assertEqual(self.call(path, user=2, form=dict(csrf_token=bob, following='invalid'))[0], 400)
        self.assertEqual(self.call(path, form=dict(csrf_token=self.token(), following='1'))[0], 400)
        self.assertEqual(self.call('/channel/999999/follow', user=2, form=dict(csrf_token=bob, following='1'))[0], 404)
        for _ in range(2):
            self.assertEqual(self.call(path, user=2, form=dict(csrf_token=bob, following='1'))[0], 303)
        with music.store.transaction() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM channel_follows WHERE account_id=?', (self.users[2]['id'],)).fetchone()[0], 1)
        self.assertIn(b'>Unfollow</button>', self.call(f'/channel/{channel}', user=2)[1])
        self.assertNotIn(following_section, self.call('/feed')[1])

        def shelf():
            body = self.call('/feed', user=2)[1]
            self.assertIn(following_section, body)
            return body.split(following_section, 1)[1].split(b'</section>', 1)[0]

        self.assertIn(b'Following public track', shelf())
        self.assertNotIn(b'Following private track', shelf())
        self.assertEqual(self.call(f'/channel/{artist}/follow', user=2, form=dict(csrf_token=bob, following='1'))[0], 303)
        self.assertEqual(shelf().count(f'data-track-menu="{public}"'.encode()), 1)
        self.call(path, user=2, form=dict(csrf_token=bob, following='0'))
        self.assertIn(b'Following public track', shelf())  # Secondary artist still followed.
        self.call(f'/track/{public}/reaction', user=2, form=dict(csrf_token=bob, value='-1'))
        self.assertNotIn(b'Following public track', shelf())
        self.call(f'/track/{public}/reaction', user=2, form=dict(csrf_token=bob, value='0'))
        with music.store.transaction() as db:
            db.execute("UPDATE tracks SET visibility='private' WHERE id=?", (public,))
        self.assertNotIn(b'Following public track', shelf())
        self.assertIn(b'No new tracks from channels you follow yet.', shelf())
        self.assertEqual(self.call(f'/media/track/{private}/audio', user=2)[0], 404)
        self.assertEqual(self.call(f'/channel/{artist}/follow', user=2, form=dict(csrf_token=bob, following='0'))[0], 303)
        self.assertNotIn(following_section, self.call('/feed', user=2)[1])
        with music.store.transaction() as db:
            db.execute('DELETE FROM track_artists WHERE channel_id=?', (artist,))
            db.execute('DELETE FROM channels WHERE id=?', (artist,))

    def test_079c_followers_only_visibility_and_followed_channels(self):
        title = 'Only followers can hear this'
        track = self.upload(title, visibility='followers')
        private = self.upload('Private even for followers')
        alice, bob = self.token(), self.token(user=2)
        with music.store.transaction() as db:
            channel = db.execute('SELECT channel_id FROM tracks WHERE id=?', (track,)).fetchone()[0]
        follow = f'/channel/{channel}/follow'
        self.assertIn(b'0 followers', self.call(f'/channel/{channel}')[1])
        self.assertEqual(self.call('/following', user=None)[0], 303)
        self.assertIn(b"aren't following any channels", self.call('/following', user=2)[1])
        self.assertIn(b'value="followers" selected', self.call(f'/track/{track}/edit')[1])
        self.assertNotIn(b'value="followers"', self.call('/playlist/new')[1])
        self.assertEqual(self.call('/playlist/save', form=dict(csrf_token=alice, title='Invalid audience', visibility='followers'))[0], 400)
        self.call('/track/save', form=dict(csrf_token=alice, id=track, title=title, download_enabled='1'))
        self.assertIn(b'FOLLOWERS ONLY', self.call(f'/track/{track}')[1])
        playlist = self.new_playlist('Followers visibility intersection', visibility='public')
        self.call(f'/track/{track}/playlist', form=dict(csrf_token=alice, playlist_id=playlist))

        def verify_access(allowed):
            status = 200 if allowed else 404
            for path in (f'/track/{track}', f'/media/track/{track}/audio',
                         f'/media/track/{track}/cover', f'/track/{track}/download',
                         f'/api/progress/{track}', f'/api/reaction/{track}'):
                self.assertEqual(self.call(path, user=2)[0], status, path)
            self.assertEqual(self.call(f'/media/track/{track}/audio', user=2, method='HEAD')[0], status)
            self.assertEqual(self.call(f'/media/track/{track}/audio', user=2, extra={'Range':'bytes=0-31'})[0], 206 if allowed else 404)
            self.assertEqual(self.call(f'/track/{track}/reaction', user=2, form=dict(csrf_token=bob, value='1'))[0], 303 if allowed else 404)
            self.assertEqual(self.call(f'/api/progress/{track}', user=2, form=dict(csrf_token=bob, position='0.5'))[0], status)
            for path in ('/feed', '/liked', '/?q=Only+followers', f'/playlist/{playlist}'):
                body = self.call(path, user=2)[1]
                self.assertEqual(title.encode() in body, allowed, path)
            queue = json.loads(self.call(f'/api/playlist/{playlist}/queue', user=2)[1])['tracks']
            self.assertEqual(any(t['id'] == track for t in queue), allowed)
            self.assertEqual(bool(music.catalog_search(title, self.users[2]['id'])), allowed)
            if allowed:
                self.assertEqual(music.linked_media('track', track, self.users[2]['id'], action='metadata')['title'], title)
            else:
                for action in ('metadata', 'cover', 'stream'):
                    with self.assertRaises(NotFound):
                        music.linked_media('track', track, self.users[2]['id'], action=action)

        verify_access(False)
        self.assertEqual(self.call(follow, user=2, form=dict(csrf_token=bob, following='1'))[0], 303)
        self.assertIn(b'1 follower', self.call(f'/channel/{channel}', user=2)[1])
        self.assertIn(b'Alice tunes', self.call('/following', user=2)[1])
        self.assertNotIn(b'Alice tunes', self.call('/following', user=0)[1])
        self.assertIn(b'/following', self.call('/feed', user=2)[1])
        verify_access(True)
        self.assertEqual(self.call(f'/track/{private}', user=2)[0], 404)
        self.assertEqual(self.call(follow, user=2, form=dict(csrf_token=bob, following='0'))[0], 303)
        verify_access(False)
        self.assertNotIn(b'/following', self.call('/feed', user=2)[1])
        self.assertIn(b'0 followers', self.call(f'/channel/{channel}')[1])
        # Changing from followers-only to public/private must clear the flag.
        self.call('/track/save', form=dict(csrf_token=alice, id=track, title=title, visibility='public'))
        self.assertEqual(self.call(f'/track/{track}', user=2)[0], 200)
        self.call('/track/save', form=dict(csrf_token=alice, id=track, title=title, visibility='private'))
        self.assertEqual(self.call(f'/track/{track}', user=2)[0], 404)

    def test_079d_followed_channels_pagination_and_account_isolation(self):
        account = self.users[2]['id']
        with music.store.transaction() as db:
            for number in range(26):
                channel = db.execute('INSERT INTO channels(source_key,name) VALUES (?,?)',
                    (f'fixture:page-follow:{number}', f'Follow page {number:02}')).lastrowid
                db.execute('INSERT INTO channel_follows VALUES (?,?)', (account, channel))
        try:
            page1 = self.call('/following', user=2)[1]
            page2 = self.call('/following?page=2', user=2)[1]
            self.assertIn(b'Follow page 00', page1)
            self.assertNotIn(b'Follow page 25', page1)
            self.assertIn(b'Follow page 25', page2)
            self.assertIn(b'2 / 2', page2)
            self.assertNotIn(b'Follow page', self.call('/following', user=1)[1])
        finally:
            with music.store.transaction() as db:
                db.execute("DELETE FROM channels WHERE source_key LIKE 'fixture:page-follow:%'")

    def test_079e_import_followers_audience_uses_uploader_channel(self):
        token = self.token(user=3, admin=True)
        with music.store.transaction() as db:
            sample = db.execute('SELECT audio,duration FROM tracks LIMIT 1').fetchone()
        result = dict(title='Followers imported fixture', artist='Restricted fixture artist',
                      source_key='fixture:restricted-artist', audio=sample['audio'], cover=None,
                      duration=sample['duration'])
        with patch.object(downloads, 'download', return_value=result):
            self.assertEqual(self.call('/admin/dodomusic/imports', user=3, admin=True,
                form=dict(csrf_token=token, url='https://youtu.be/follow00001', visibility='followers'))[0], 303)
            music.imports.thread.join(10)
            self.assertFalse(music.imports.thread.is_alive())
        with music.store.transaction() as db:
            track = db.execute("SELECT * FROM tracks WHERE source_id='follow00001'").fetchone()
            self.assertEqual((track['visibility'], track['followers_only']), ('private', 1))
            owner_channel = db.execute('SELECT id FROM channels WHERE owner_id=?', (self.users[3]['id'],)).fetchone()[0]
        bob = self.token(user=2)
        try:
            self.call(f"/channel/{track['channel_id']}/follow", user=2, form=dict(csrf_token=bob, following='1'))
            self.assertEqual(self.call(f"/track/{track['id']}", user=2)[0], 404)
            self.call(f'/channel/{owner_channel}/follow', user=2, form=dict(csrf_token=bob, following='1'))
            self.assertEqual(self.call(f"/track/{track['id']}", user=2)[0], 200)
            shelf = self.call('/feed', user=2)[1].split(b'<h2>Following</h2>', 1)[1].split(b'</section>', 1)[0]
            self.assertIn(b'Followers imported fixture', shelf)
            self.call(f'/channel/{owner_channel}/follow', user=2, form=dict(csrf_token=bob, following='0'))
            self.assertEqual(self.call(f"/track/{track['id']}", user=2)[0], 404)
        finally:
            self.call(f"/channel/{track['channel_id']}/follow", user=2, form=dict(csrf_token=bob, following='0'))

    def test_08_downloader_canonicalizes_and_validates_actual_media(self):
        with music.store.transaction() as db:
            sample = db.execute('SELECT audio FROM tracks LIMIT 1').fetchone()[0]
        fixture_audio = media_path(music.MEDIA, sample).read_bytes()
        class FakeProcess:
            def __init__(inner, command, **options):
                self.assertIn('--no-playlist', command)
                self.assertIn('--no-plugin-dirs', command)
                self.assertEqual(command[-1], 'https://www.youtube.com/watch?v=download001')
                folder = Path(command[command.index('--output')+1]).parent
                (folder/'source.m4a').write_bytes(fixture_audio)
                (folder/'source.png').write_bytes(self.png)
                (folder/'source.info.json').write_text(json.dumps(dict(id='download001',track='Actual downloader path',
                    artist='Downloader Artist', channel_id='stable-source')))
                inner.returncode = 0
            def __enter__(inner): return inner
            def __exit__(inner, *args): pass
            def poll(inner): return 0
            def wait(inner): return 0
        created = []
        real_process = downloads.subprocess.Popen
        def fake_process(command, **options):
            # Only replace yt-dlp. FFprobe/FFmpeg still process real local media.
            if command[:3] == [downloads.sys.executable, '-m', 'yt_dlp']:
                return FakeProcess(command, **options)
            return real_process(command, **options)
        with patch.object(downloads.subprocess, 'Popen', side_effect=fake_process):
            result = downloads.download('download001', music.MEDIA, created)
        self.assertEqual(result['artist'], 'Downloader Artist')
        self.assertEqual(result['source_key'], 'youtube:stable-source')
        self.assertGreater(result['duration'], 0)
        self.assertTrue(media_path(music.MEDIA,result['audio']).is_file())
        discard(music.MEDIA, created)


if __name__ == '__main__':
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(MusicHTTPChecks)
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    if not result.wasSuccessful():
        raise SystemExit(1)
    print('Dodo Music: isolated HTTP, real audio/ranges, privacy, ownership, CSRF, imports, recovery and cleanup passed.')
