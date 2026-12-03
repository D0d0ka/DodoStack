"""Isolated upload/playback regressions using real FFmpeg and temporary stores."""
import array
import io
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from werkzeug.test import Client
from werkzeug.wrappers import Response

from dodo.auth import AccountStore, Identity
from subsites.DodoTV.app import create_app
from subsites.DodoTV.app.config import TestConfig
from subsites.DodoTV.app.extensions import db
from subsites.DodoTV.app.models import Episode, Movie, Season, Subtitle, TVShow
from subsites.DodoTV.app.utils.media import probe_video


class UploadTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ffmpeg, cls.ffprobe = shutil.which('ffmpeg'), shutil.which('ffprobe')
        if not cls.ffmpeg or not cls.ffprobe:
            raise unittest.SkipTest('FFmpeg and FFprobe are required')
        cls.temp = tempfile.TemporaryDirectory(prefix='dodotv-upload-tests-')
        cls.root = Path(cls.temp.name)
        cls.fixtures = {}
        for name, video_codec, audio_codec in [('ac3.mkv', 'libx264', 'ac3'),
                                               ('pcm.mkv', 'mpeg4', 'pcm_s16le')]:
            target = cls.root / name
            subprocess.run([cls.ffmpeg, '-v', 'error', '-f', 'lavfi', '-i',
                            'color=c=blue:s=160x120:d=1', '-f', 'lavfi', '-i',
                            'sine=frequency=440:duration=1', '-c:v', video_codec,
                            '-c:a', audio_codec, '-shortest', '-y', str(target)], check=True)
            cls.fixtures[name] = target.read_bytes()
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
        cls.identity = Identity(AccountStore(cls.root / 'accounts.sqlite3', 'isolated-key'),
                                {'dodotv': 'dodotv.localhost'}, 8000)
        cls.identity.admin_tabs = {'dodotv': ('Dodo TV', '/admin/dodotv/admin/')}
        cls.owner = dict(id=1, username='owner', approved=True, is_owner=True,
                         is_admin=True, admin_permissions=[])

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
        with self.app.app_context():
            show = TVShow(title=self.id(), age_rating='TV-14')
            db.session.add(show)
            db.session.commit()
            self.show_id = show.id
        self.path = f'/admin/shows/{self.show_id}/bulk-upload'

    def post(self, path, data):
        response = self.client.get(path)
        self.assertEqual(response.status_code, 200, response.text)
        token = re.search(r'name="csrf_token" value="([^"]+)"', response.text).group(1)
        return self.client.post(path, data=dict(data, csrf_token=token))

    def video(self, name='ac3.mkv'):
        return io.BytesIO(self.fixtures[name]), name

    def files(self):
        return {p for p in (self.root / 'uploads').rglob('*') if p.is_file()}

    def assert_audible_mp4(self, relative):
        path = self.root / 'uploads' / relative
        self.assertEqual(path.suffix, '.mp4')
        with self.app.app_context():
            info = probe_video(path)
        self.assertEqual(info['codec'], 'h264')
        self.assertEqual(info['audio_codec'], 'aac')
        decoded = subprocess.run([self.ffmpeg, '-v', 'error', '-i', str(path),
                                  '-vn', '-f', 's16le', '-ac', '1', 'pipe:1'],
                                 capture_output=True, check=True).stdout
        samples = array.array('h', decoded)
        self.assertGreater(max(abs(value) for value in samples), 100)

    def test_movie_mkv_keeps_audible_audio_and_range_streaming(self):
        response = self.post('/admin/movies/new', dict(title='MKV audio', age_rating='PG-13', video=self.video()))
        self.assertEqual(response.status_code, 302, response.text)
        with self.app.app_context():
            movie = Movie.query.filter_by(title='MKV audio').one()
            relative, movie_id = movie.video_path, movie.id
        self.assert_audible_mp4(relative)
        response = self.client.get(f'/stream/movie/{movie_id}', headers={'Range': 'bytes=0-63'})
        self.assertEqual(response.status_code, 206)
        self.assertEqual(response.mimetype, 'video/mp4')
        self.assertEqual(len(response.data), 64)

    def test_bulk_explicit_titles_numbers_and_new_seasons(self):
        response = self.post(self.path, dict(season=['0', '2'], number=['3', '7'],
                                           title=['Special title', 'Exact episode name'], publish='y',
                                           video_0=self.video(), video_1=self.video('pcm.mkv')))
        self.assertEqual(response.status_code, 302, response.text)
        with self.app.app_context():
            episodes = Episode.query.filter_by(show_id=self.show_id).order_by(Episode.season_number).all()
            self.assertEqual([(ep.season_number, ep.number, ep.title, ep.published) for ep in episodes],
                             [(0, 3, 'Special title', True), (2, 7, 'Exact episode name', True)])
            paths = [ep.video_path for ep in episodes]
        for path in paths:
            self.assert_audible_mp4(path)
        self.assertFalse(any(p.suffix == '.mkv' for p in self.files()))

    def test_bulk_rejects_duplicate_and_invalid_rows_before_saving(self):
        cases = [dict(season=['1', '1'], number=['1', '1'], title=['One', 'Duplicate']),
                 dict(season=['100'], number=['1'], title=['Invalid season']),
                 dict(season=['1'], number=['0'], title=['Invalid episode']),
                 dict(season=['1'], number=['1'], title=[' ']),
                 dict(season=['1'], number=['1'], title=['x' * 256]),
                 dict(season=['1'] * 21, number=['1'] * 21, title=['Too many'] * 21)]
        for data in cases:
            with self.subTest(data=data):
                before = self.files()
                response = self.post(self.path, dict(data, video_0=self.video()))
                self.assertEqual(response.status_code, 200, response.text)
                self.assertIn('toast-error', response.text)
                self.assertEqual(self.files(), before)
        with self.app.app_context():
            self.assertEqual(Episode.query.filter_by(show_id=self.show_id).count(), 0)

    def test_bulk_failure_rolls_back_seasons_episodes_and_files(self):
        before = self.files()
        response = self.post(self.path, dict(season=['1', '2'], number=['1', '1'],
                                           title=['Valid first', 'Broken second'], video_0=self.video(),
                                           video_1=(io.BytesIO(b'broken'), 'broken.mkv')))
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIn('No episodes were saved', response.text)
        self.assertEqual(self.files(), before)
        with self.app.app_context():
            self.assertEqual(Episode.query.filter_by(show_id=self.show_id).count(), 0)
            self.assertEqual(Season.query.filter_by(show_id=self.show_id).count(), 0)

    def test_conversion_failure_cleans_original_and_partial_output(self):
        before = self.files()
        run = subprocess.run
        def partial_failure(command, **kwargs):
            if '-movflags' in command:
                Path(command[-1]).write_bytes(b'partial conversion')
                return subprocess.CompletedProcess(command, 1)
            return run(command, **kwargs)
        for missing_binary in (True, False):
            with self.subTest(missing_binary=missing_binary):
                if missing_binary:
                    context = patch.dict(self.app.config, FFMPEG_BINARY='/missing-ffmpeg')
                else:
                    context = patch('subsites.DodoTV.app.utils.media.subprocess.run', side_effect=partial_failure)
                with context:
                    response = self.post(self.path, dict(season='1', number='1', title='Fails', video_0=self.video()))
                self.assertEqual(response.status_code, 200)
                self.assertIn('No episodes were saved', response.text)
                self.assertEqual(self.files(), before)

    def test_database_failure_rolls_back_prepared_files_and_new_seasons(self):
        before = self.files()
        with patch('subsites.DodoTV.app.blueprints.admin.add_frames_to_db', side_effect=RuntimeError('fixture')):
            with self.assertLogs(self.app.logger, level='ERROR'):
                response = self.post(self.path, dict(season='1', number='1', title='Fails', video_0=self.video()))
        self.assertEqual(response.status_code, 500)
        self.assertEqual(self.files(), before)
        with self.app.app_context():
            self.assertEqual(Episode.query.filter_by(show_id=self.show_id).count(), 0)
            self.assertEqual(Season.query.filter_by(show_id=self.show_id).count(), 0)

    def test_existing_episode_numbers_are_not_overwritten(self):
        data = dict(season='1', number='5', title='Original', video_0=self.video())
        self.assertEqual(self.post(self.path, data).status_code, 302)
        before = self.files()
        response = self.post(self.path, dict(season='1', number='5', title='Overwrite', video_0=self.video()))
        self.assertEqual(response.status_code, 200)
        self.assertIn('already used', response.text)
        self.assertEqual(self.files(), before)
        with self.app.app_context():
            self.assertEqual(Episode.query.filter_by(show_id=self.show_id).one().title, 'Original')

    def test_bulk_requires_permission_and_csrf(self):
        self.user = None
        self.assertEqual(self.client.get(self.path).status_code, 403)
        self.user = dict(self.owner, is_owner=False, admin_permissions=['accounts'])
        self.assertEqual(self.client.get(self.path).status_code, 403)
        self.assertEqual(self.client.post(self.path, data={}).status_code, 403)
        self.user = self.owner
        self.assertEqual(self.client.post(self.path, data={}).status_code, 400)

    def subtitle_content(self, kind):
        with self.app.app_context():
            if kind == 'movie':
                owner = Movie(title='Subtitles fixture', age_rating='PG-13')
            else:
                season = Season(show_id=self.show_id, number=1)
                db.session.add(season)
                db.session.flush()
                owner = Episode(show_id=self.show_id, season_id=season.id, season_number=1,
                                number=1, title='Subtitles fixture')
            owner.video_path = f'movies/existing-{self.show_id}-{kind}.mkv'
            video = self.root / 'uploads' / owner.video_path
            video.write_bytes(self.fixtures['ac3.mkv'])
            original = f'subtitles/existing-{self.show_id}-{kind}.vtt'
            (self.root / 'uploads' / original).write_text('WEBVTT\n\n00:00.000 --> 00:01.000\nOriginal\n')
            owner.subtitles.append(Subtitle(language='en', label='Keep original',
                                             file_path=original, is_default=True))
            db.session.add(owner)
            db.session.commit()
            owner_id = owner.id
        edit = f'/admin/{"movies" if kind == "movie" else "episodes"}/{owner_id}/edit'
        response = self.client.get(edit)
        self.assertEqual(response.status_code, 200)
        self.assertIn('Add subtitles from YouTube', response.text)
        token = re.search(r'name="csrf_token" value="([^"]+)"', response.text).group(1)
        endpoint = f'/admin/{kind}/{owner_id}/subtitles/youtube'
        return owner_id, endpoint, dict(csrf_token=token, youtube_url='https://youtu.be/abcdefghijk',
                                       youtube_subtitles='selected', youtube_languages='et,en',
                                       youtube_subtitle_source='both')

    def subtitle_downloader(self):
        test = self
        class Downloader:
            def __init__(self, options):
                test.assertTrue(options['skip_download'])
                test.assertFalse(options['writethumbnail'])
                test.assertNotIn('format', options)
                self.options = options
            def __enter__(self):
                return self
            def __exit__(self, *args):
                pass
            def extract_info(self, url, download=True):
                folder = Path(self.options['outtmpl']).parent
                for lang in ('et', 'en'):
                    (folder / f'video.{lang}.vtt').write_text('WEBVTT\n\n00:00.000 --> 00:01.000\nCaption\n')
                return {'requested_subtitles': {'et': {'name': 'Estonian'}, 'en': {'name': 'English'}},
                        'subtitles': {'et': [], 'en': []}}
        return patch('yt_dlp.YoutubeDL', Downloader)

    def test_subtitles_only_preserve_movie_and_episode_and_existing_tracks(self):
        for kind, model in [('movie', Movie), ('episode', Episode)]:
            with self.subTest(kind=kind):
                owner_id, endpoint, data = self.subtitle_content(kind)
                before = {p: p.read_bytes() for p in self.files()}
                with self.subtitle_downloader(), patch('subsites.DodoTV.app.utils.youtube.save_video', side_effect=AssertionError('No video download')), patch('subsites.DodoTV.app.utils.youtube.ffmpeg_available', return_value=False):
                    response = self.client.post(endpoint, data=data)
                self.assertEqual(response.status_code, 302)
                for path, contents in before.items():
                    self.assertEqual(path.read_bytes(), contents)
                with self.app.app_context():
                    owner = db.session.get(model, owner_id)
                    self.assertTrue(owner.video_path.endswith('.mkv'))
                    self.assertEqual(len(owner.subtitles), 2)
                    existing = next(track for track in owner.subtitles if track.language == 'en')
                    self.assertEqual(existing.label, 'Keep original')
                    self.assertTrue(existing.is_default)
                    imported = next(track for track in owner.subtitles if track.language == 'et')
                    self.assertEqual(imported.label, 'Estonian')
                    self.assertFalse(imported.is_default)
                self.assertEqual(len(self.files() - before.keys()), 1)
                self.assertEqual(list((self.root / 'uploads' / 'temp').iterdir()), [])

    def test_subtitles_only_validation_and_permissions(self):
        _, endpoint, data = self.subtitle_content('movie')
        with patch('yt_dlp.YoutubeDL') as downloader:
            for values in [dict(youtube_url='http://127.0.0.1/'), dict(youtube_url=''),
                           dict(youtube_languages='../../secret'), dict(youtube_subtitles='none'),
                           dict(youtube_subtitle_source='invalid')]:
                self.assertEqual(self.client.post(endpoint, data=dict(data, **values)).status_code, 302)
            self.user = None
            self.assertEqual(self.client.post(endpoint, data=data).status_code, 403)
            self.user = dict(self.owner, is_owner=False, admin_permissions=['accounts'])
            self.assertEqual(self.client.post(endpoint, data=data).status_code, 403)
            self.user = self.owner
            self.assertEqual(self.client.post(endpoint, data={}).status_code, 400)
            downloader.assert_not_called()

    def test_subtitles_only_failure_rolls_back_files_and_tracks(self):
        owner_id, endpoint, data = self.subtitle_content('movie')
        before = self.files()
        from subsites.DodoTV.app.utils.media import MediaError, save_subtitle
        calls = 0
        def fail_second(file):
            nonlocal calls
            calls += 1
            if calls == 2:
                raise MediaError('Fixture subtitle failure')
            return save_subtitle(file)
        with self.subtitle_downloader(), patch('subsites.DodoTV.app.utils.youtube.save_subtitle', side_effect=fail_second):
            response = self.client.post(endpoint, data=data)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.files(), before)
        with self.app.app_context():
            self.assertEqual(len(db.session.get(Movie, owner_id).subtitles), 1)


if __name__ == '__main__':
    unittest.main()
