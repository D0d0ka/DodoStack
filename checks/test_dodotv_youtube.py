"""Isolated YouTube-import regressions; no network downloads or personal data."""
import io
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image
from werkzeug.test import Client
from werkzeug.wrappers import Response

from dodo.auth import AccountStore, Identity
from subsites.DodoTV.app import create_app
from subsites.DodoTV.app.config import TestConfig
from subsites.DodoTV.app.extensions import db
from subsites.DodoTV.app.models import Episode, Movie, Season, TVShow
from subsites.DodoTV.app.utils.media import MediaError
from subsites.DodoTV.app.utils.youtube import youtube_url


class YouTubeImportTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix='dodotv-youtube-tests-')
        cls.root = Path(cls.temp.name)
        cls.ffmpeg = shutil.which('ffmpeg')
        cls.ffprobe = shutil.which('ffprobe')
        if not cls.ffmpeg or not cls.ffprobe:
            cls.temp.cleanup()
            raise unittest.SkipTest('FFmpeg and FFprobe are required')
        cls.video = cls.root / 'fixture.mp4'
        subprocess.run([cls.ffmpeg, '-v', 'error', '-f', 'lavfi', '-i',
                        'color=c=blue:s=160x120:d=1', '-c:v', 'libx264', '-y', str(cls.video)], check=True)
        class Config(TestConfig):
            SQLALCHEMY_DATABASE_URI = f'sqlite:///{cls.root / "tv.sqlite3"}'
            UPLOAD_FOLDER = cls.root / 'uploads'
            WTF_CSRF_ENABLED = True
            AUTO_INIT_DB = True
            FFMPEG_BINARY = cls.ffmpeg
            FFPROBE_BINARY = cls.ffprobe
            FRAME_COUNT = 1
        with patch('subsites.DodoTV.app.BASE_DIR', cls.root):
            cls.app = create_app(Config)
        accounts = AccountStore(cls.root / 'accounts.sqlite3', 'isolated-test-key')
        cls.identity = Identity(accounts, {'dodotv': 'dodotv.localhost'}, 8000)
        cls.identity.admin_tabs = {'dodotv': ('Dodo TV', '/admin/dodotv/admin/')}
        cls.owner = dict(id=1, username='owner', is_admin=True, is_owner=True, approved=True, admin_permissions=[])

    @classmethod
    def tearDownClass(cls):
        db.session.remove()
        db.engine.dispose()
        cls.temp.cleanup()

    def setUp(self):
        self.user = self.owner
        def wsgi(environ, start_response):
            return self.app.serve(environ, start_response, path=environ['PATH_INFO'],
                                  identity=self.identity, user=self.user, service='dodotv', admin=True)
        self.client = Client(wsgi, Response)
        self.options = []
        test = self
        class Downloader:
            def __init__(self, options):
                self.options = options
                test.options.append(options)
            def __enter__(self):
                return self
            def __exit__(self, *args):
                pass
            def extract_info(self, url, download=True):
                test.assertEqual(url, 'https://www.youtube.com/watch?v=abcdefghijk')
                folder = Path(self.options['outtmpl']).parent
                shutil.copy2(test.video, folder / 'video.mp4')
                if self.options['writethumbnail']:
                    Image.new('RGB', (160, 120), 'blue').save(folder / 'video.jpg')
                tracks = {}
                if self.options['writesubtitles'] or self.options['writeautomaticsub']:
                    (folder / 'video.et.vtt').write_text('WEBVTT\n\n00:00.000 --> 00:01.000\nTere!\n')
                    tracks['et'] = {'name': 'Estonian'}
                return {'id': 'abcdefghijk', 'requested_subtitles': tracks, 'subtitles': {'et': []}}
        self.downloader = patch('yt_dlp.YoutubeDL', Downloader)
        self.downloader.start()
        self.addCleanup(self.downloader.stop)

    def submit(self, path, **values):
        response = self.client.get(path)
        self.assertEqual(response.status_code, 200)
        token = re.search(r'name="csrf_token" value="([^"]+)"', response.text).group(1)
        data = dict(title='YouTube test', age_rating='PG-13', youtube_url='https://youtu.be/abcdefghijk',
                    youtube_subtitles='selected', youtube_languages='et,en',
                    youtube_subtitle_source='both', youtube_thumbnail='y', csrf_token=token)
        data.update(values)
        return self.client.post(path, data=data)

    def test_url_validation(self):
        self.assertEqual(youtube_url('https://youtu.be/abcdefghijk?list=ignored'),
                         'https://www.youtube.com/watch?v=abcdefghijk')
        for url in ['http://127.0.0.1/private', 'https://youtube.com.evil.test/watch?v=abcdefghijk',
                    'https://youtube.com/playlist?list=abc', 'file:///tmp/a',
                    'https://user:pass@youtube.com/watch?v=abcdefghijk']:
            with self.subTest(url=url), self.assertRaises(MediaError):
                youtube_url(url)

    def test_movie_create_and_replace_without_optional_media(self):
        response = self.submit('/admin/movies/new', published='y')
        self.assertEqual(response.status_code, 302, response.text)
        with self.app.app_context():
            movie = Movie.query.order_by(Movie.id.desc()).first()
            movie_id = movie.id
            old_video, old_poster = movie.video_path, movie.poster_path
            old_subtitle = movie.subtitles[0].file_path
            self.assertTrue(movie.published)
            self.assertEqual(movie.subtitles[0].language, 'et')
            self.assertTrue((self.root / 'uploads' / old_video).is_file())
        response = self.submit(f'/admin/movies/{movie_id}/edit', youtube_subtitles='none', youtube_thumbnail='')
        self.assertEqual(response.status_code, 302, response.text)
        with self.app.app_context():
            movie = db.session.get(Movie, movie_id)
            self.assertNotEqual(movie.video_path, old_video)
            self.assertEqual(movie.poster_path, old_poster)
            self.assertEqual(len(movie.subtitles), 0)
        self.assertFalse((self.root / 'uploads' / old_video).exists())
        self.assertFalse((self.root / 'uploads' / old_subtitle).exists())
        self.assertFalse(self.options[-1]['writethumbnail'])
        self.assertFalse(self.options[-1]['writesubtitles'])
        self.assertFalse(self.options[-1]['writeautomaticsub'])

    def test_episode_create_and_edit(self):
        with self.app.app_context():
            show = TVShow(title='Import series', age_rating='TV-14')
            db.session.add(show)
            db.session.flush()
            season = Season(show_id=show.id, number=1)
            db.session.add(season)
            db.session.commit()
            show_id, season_id = show.id, season.id
        response = self.submit(f'/admin/shows/{show_id}/episodes/new', season_id=str(season_id), number='1', published='y')
        self.assertEqual(response.status_code, 302, response.text)
        with self.app.app_context():
            episode = Episode.query.filter_by(show_id=show_id).one()
            episode_id = episode.id
            self.assertTrue(episode.video_path)
            self.assertTrue(episode.thumbnail_path)
            self.assertTrue(episode.published)
            self.assertEqual(len(episode.subtitles), 1)
        response = self.submit(f'/admin/episodes/{episode_id}/edit', season_id=str(season_id), number='1',
                               youtube_subtitles='all', youtube_subtitle_source='auto')
        self.assertEqual(response.status_code, 302, response.text)
        self.assertEqual(self.options[-1]['subtitleslangs'], ['all'])
        self.assertFalse(self.options[-1]['writesubtitles'])
        self.assertTrue(self.options[-1]['writeautomaticsub'])

    def test_validation_before_download(self):
        for values in [dict(youtube_languages=''), dict(youtube_languages='../../private'),
                       dict(youtube_url='http://127.0.0.1/'),
                       dict(video=(io.BytesIO(b'video'), 'movie.mp4'))]:
            with self.subTest(values=values):
                response = self.submit('/admin/movies/new', **values)
                self.assertEqual(response.status_code, 200)
        self.assertEqual(self.options, [])

    def test_manual_subtitles_and_uploaded_poster(self):
        image = io.BytesIO()
        Image.new('RGB', (200, 150), 'red').save(image, format='PNG')
        image.seek(0)
        response = self.submit('/admin/movies/new', title='Custom poster',
                               youtube_subtitle_source='manual', thumbnail=(image, 'poster.png'))
        self.assertEqual(response.status_code, 302)
        self.assertFalse(self.options[-1]['writethumbnail'])
        self.assertTrue(self.options[-1]['writesubtitles'])
        self.assertFalse(self.options[-1]['writeautomaticsub'])
        with self.app.app_context():
            movie = Movie.query.filter_by(title='Custom poster').one()
            self.assertEqual(len(movie.subtitles), 1)
            with Image.open(self.root / 'uploads' / movie.poster_path) as poster:
                self.assertEqual(poster.getpixel((0, 0)), (255, 0, 0))

    def test_failed_replacement_preserves_existing_video_and_subtitles(self):
        response = self.submit('/admin/movies/new', title='Preserve existing')
        self.assertEqual(response.status_code, 302)
        with self.app.app_context():
            movie = Movie.query.filter_by(title='Preserve existing').one()
            movie_id, video, subtitle = movie.id, movie.video_path, movie.subtitles[0].file_path
        before = {p for p in (self.root / 'uploads').rglob('*') if p.is_file()}
        with patch('subsites.DodoTV.app.blueprints.admin.add_frames_to_db', side_effect=RuntimeError('fixture failure')):
            with self.assertLogs(self.app.logger, level='ERROR'):
                response = self.submit(f'/admin/movies/{movie_id}/edit', title='Failed replacement')
        self.assertEqual(response.status_code, 500)
        self.assertEqual({p for p in (self.root / 'uploads').rglob('*') if p.is_file()}, before)
        with self.app.app_context():
            movie = db.session.get(Movie, movie_id)
            self.assertEqual(movie.title, 'Preserve existing')
            self.assertEqual(movie.video_path, video)
            self.assertEqual(movie.subtitles[0].file_path, subtitle)

    def test_download_failure_rolls_back_and_cleans_temp(self):
        before = set((self.root / 'uploads').rglob('*'))
        with patch('subsites.DodoTV.app.utils.youtube.save_subtitle', side_effect=MediaError('Bad subtitle')):
            response = self.submit('/admin/movies/new', title='Failed import')
        self.assertEqual(response.status_code, 200)
        self.assertIn('Bad subtitle', response.text)
        after = {p for p in (self.root / 'uploads').rglob('*') if p.is_file()}
        self.assertTrue(after.issubset(before))
        self.assertEqual(list((self.root / 'uploads' / 'temp').iterdir()), [])
        with self.app.app_context():
            self.assertIsNone(Movie.query.filter_by(title='Failed import').first())

    def test_admin_permission_and_csrf_required(self):
        self.user = None
        self.assertEqual(self.client.get('/admin/movies/new').status_code, 403)
        self.user = dict(self.owner, is_owner=False, is_admin=True, admin_permissions=['accounts'])
        self.assertEqual(self.client.get('/admin/movies/new').status_code, 403)
        self.user = self.owner
        self.assertEqual(self.client.post('/admin/movies/new', data={'title': 'No token'}).status_code, 400)
        self.assertEqual(self.options, [])


if __name__ == '__main__':
    unittest.main()
