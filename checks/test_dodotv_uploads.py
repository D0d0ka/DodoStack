"""Isolated upload/playback regressions using real FFmpeg and temporary stores."""
import array
from concurrent.futures import ThreadPoolExecutor
import errno
import io
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import time
import uuid
from threading import Barrier, Event
import unittest
from unittest.mock import patch

from werkzeug.test import Client
from werkzeug.wrappers import Response

from dodo.auth import AccountStore, Identity
from builtin.DodoTV.app import create_app
from builtin.DodoTV.app.config import TestConfig
from builtin.DodoTV.app.extensions import db
from builtin.DodoTV.app.models import EmbeddedSubtitleSource, Episode, EpisodeUpload, Movie, Season, Subtitle, TrailerSubtitle, TVShow
from builtin.DodoTV.app.utils.media import probe_video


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
        for name, text in [('et', 'Tere, õun!'), ('en', 'Hello there!')]:
            (cls.root / f'{name}.srt').write_text(
                f'1\n00:00:00,200 --> 00:00:00,800\n{text}\n', encoding='utf-8')
        for extension, codec in [('mkv', 'srt'), ('mp4', 'mov_text'), ('ass.mkv', 'ass')]:
            target = cls.root / f'embedded.{extension}'
            subprocess.run([cls.ffmpeg, '-v', 'error', '-i', str(cls.root / 'ac3.mkv'),
                            '-i', str(cls.root / 'et.srt'), '-i', str(cls.root / 'en.srt'),
                            '-map', '0:v:0', '-map', '0:a:0', '-map', '1:0', '-map', '2:0',
                            '-c:v', 'copy', '-c:a', 'aac', '-c:s', codec,
                            '-metadata:s:s:0', 'language=et', '-metadata:s:s:0', 'title=Eesti',
                            '-metadata:s:s:1', 'language=en', '-metadata:s:s:1', 'title=English',
                            '-disposition:s:0', 'default', '-disposition:s:1', '0', '-y', str(target)], check=True)
            cls.fixtures[f'embedded.{extension}'] = target.read_bytes()
        class Config(TestConfig):
            SQLALCHEMY_DATABASE_URI = f'sqlite:///{cls.root / "tv.sqlite3"}'
            UPLOAD_FOLDER = cls.root / 'uploads'
            WTF_CSRF_ENABLED = True
            AUTO_INIT_DB = True
            FFMPEG_BINARY = cls.ffmpeg
            FFPROBE_BINARY = cls.ffprobe
            FRAME_COUNT = 1
        with patch('builtin.DodoTV.app.BASE_DIR', cls.root):
            cls.app = create_app(Config)
        cls.identity = Identity(AccountStore(cls.root / 'accounts.sqlite3', 'isolated-key'),
                                {'dodotv': 'dodotv.localhost'}, 8000)
        cls.identity.admin_tabs = {'dodotv': ('Dodo TV', '/admin/dodotv/admin/')}
        cls.owner = dict(id=1, username='owner', approved=True, is_owner=True,
                         is_admin=True, admin_permissions=[])

    @classmethod
    def tearDownClass(cls):
        cls.app.state['episode_uploads'].executor.shutdown(wait=True)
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

    def embedded_movie(self, filename='embedded.mkv'):
        response = self.post('/admin/movies/new', dict(title=f'Embedded {self.id()}', age_rating='PG-13', video=self.video(filename)))
        self.assertEqual(response.status_code, 302, response.text)
        page = self.client.get(response.headers['Location'].removeprefix('/admin/dodotv'))
        self.assertEqual(page.status_code, 200, page.text)
        self.assertIn('Embedded subtitles found', page.text)
        token = re.search(r'name="csrf_token" value="([^"]+)"', page.text).group(1)
        with self.app.app_context():
            source = EmbeddedSubtitleSource.query.join(Movie).filter(Movie.title == f'Embedded {self.id()}').one()
            self.assertEqual(len(source.movie.subtitles), 0)
            return source.id, source.movie_id, source.source_path, source.video_path, token

    def test_embedded_mkv_requires_choice_and_extracts_selected_track_for_player(self):
        source_id, movie_id, original, video, token = self.embedded_movie()
        original = self.root / 'uploads' / original
        self.assertTrue(original.is_file())
        endpoint = f'/admin/embedded-subtitles/{source_id}'
        response = self.client.post(endpoint, data=dict(csrf_token=token, action='extract', track='2'))
        self.assertEqual(response.status_code, 302, response.text)
        self.assertFalse(original.exists())
        with self.app.app_context():
            movie = db.session.get(Movie, movie_id)
            self.assertEqual(movie.video_path, video)
            self.assertEqual([(t.language, t.label, t.is_default) for t in movie.subtitles], [('et', 'Eesti', True)])
            subtitle_id = movie.subtitles[0].id
            self.assertIsNone(db.session.get(EmbeddedSubtitleSource, source_id))
        served = self.client.get(f'/subtitles/{subtitle_id}')
        self.assertEqual(served.status_code, 200)
        self.assertIn('Tere, õun!', served.text)
        self.assertIn('-->', served.text)
        self.assertEqual(self.client.post(endpoint, data=dict(csrf_token=token, action='extract', track='2')).status_code, 404)

    def test_embedded_skip_and_mp4_extraction_keep_the_playable_video(self):
        for action in ('skip', 'extract'):
            with self.subTest(action=action):
                source_id, movie_id, original, video, token = self.embedded_movie('embedded.mp4')
                self.assertEqual(original, video)
                response = self.client.post(f'/admin/embedded-subtitles/{source_id}',
                    json=dict(action=action, tracks=[2, 3]), headers={'X-CSRFToken': token})
                self.assertEqual(response.status_code, 200, response.text)
                self.assertTrue((self.root / 'uploads' / video).is_file())
                with self.app.app_context():
                    self.assertEqual(len(db.session.get(Movie, movie_id).subtitles), 2 if action == 'extract' else 0)

    def test_embedded_permissions_csrf_and_other_account(self):
        source_id, movie_id, original, _, token = self.embedded_movie()
        endpoint = f'/admin/embedded-subtitles/{source_id}'
        self.assertEqual(self.client.post(endpoint, json=dict(action='extract', tracks=[2])).status_code, 400)
        for user, expected in [(None, 403), (dict(self.owner, is_owner=False, admin_permissions=['accounts']), 403),
                               (dict(self.owner, id=22, username='another-owner'), 404)]:
            self.user = user
            response = self.client.post(endpoint, json=dict(action='extract', tracks=[2]), headers={'X-CSRFToken': token})
            self.assertEqual(response.status_code, expected)
            if user and user['id'] == 22:
                self.assertNotIn('Embedded subtitles found', self.client.get(f'/admin/movies/{movie_id}/edit').text)
        self.user = self.owner
        self.assertTrue((self.root / 'uploads' / original).exists())

    def test_embedded_failure_cleans_partial_tracks_and_allows_retry(self):
        source_id, movie_id, original, _, token = self.embedded_movie('embedded.ass.mkv')
        endpoint = f'/admin/embedded-subtitles/{source_id}'
        before = self.files()
        from builtin.DodoTV.app.utils.media import save_subtitle, MediaError
        calls = []
        def fail_second(*args, **kwargs):
            calls.append(1)
            if len(calls) == 2:
                raise MediaError('Fixture subtitle failure')
            return save_subtitle(*args, **kwargs)
        with patch('builtin.DodoTV.app.utils.embedded_subtitles.save_subtitle', side_effect=fail_second):
            response = self.client.post(endpoint, json=dict(action='extract', tracks=[2, 3]), headers={'X-CSRFToken': token})
        self.assertEqual(response.status_code, 400, response.text)
        self.assertEqual(self.files(), before)
        with self.app.app_context():
            self.assertEqual(len(db.session.get(Movie, movie_id).subtitles), 0)
        response = self.client.post(endpoint, json=dict(action='extract', tracks=[2, 3]), headers={'X-CSRFToken': token})
        self.assertEqual(response.status_code, 200, response.text)
        with self.app.app_context():
            self.assertEqual(len(db.session.get(Movie, movie_id).subtitles), 2)
        self.assertFalse((self.root / 'uploads' / original).exists())

    def test_embedded_replacement_delete_and_stale_choice_cleanup(self):
        source_id, movie_id, original, _, token = self.embedded_movie()
        endpoint = f'/admin/embedded-subtitles/{source_id}'
        response = self.post(f'/admin/movies/{movie_id}/edit', dict(title='Replacement', age_rating='PG-13', video=self.video()))
        self.assertEqual(response.status_code, 302, response.text)
        self.assertFalse((self.root / 'uploads' / original).exists())
        self.assertEqual(self.client.post(endpoint, json=dict(action='extract', tracks=[2]), headers={'X-CSRFToken': token}).status_code, 404)
        source_id, movie_id, original, video, token = self.embedded_movie()
        response = self.client.post(f'/admin/movies/{movie_id}/delete', data=dict(csrf_token=token))
        self.assertEqual(response.status_code, 302, response.text)
        self.assertFalse((self.root / 'uploads' / original).exists())
        self.assertFalse((self.root / 'uploads' / video).exists())
        with self.app.app_context():
            self.assertIsNone(db.session.get(EmbeddedSubtitleSource, source_id))

    def test_embedded_bulk_fallback_and_background_upload_prompt(self):
        response = self.post(self.path, dict(season=['1'], number=['1'], title=['Subtitled episode'], video_0=self.video('embedded.mkv')))
        self.assertEqual(response.status_code, 302, response.text)
        page = self.client.get(response.headers['Location'].removeprefix('/admin/dodotv'))
        self.assertIn('Embedded subtitles found', page.text)
        path, headers, content, _ = self.start_transfer(number=2, content=self.fixtures['embedded.mkv'])
        self.send_video(path, headers, content)
        self.assertEqual(self.client.post(path + '/process', headers=headers).status_code, 202)
        state = self.wait_transfer(path)
        self.assertEqual(state['state'], 'complete', state)
        embedded = state['embedded_subtitles']
        self.assertEqual(len(embedded['tracks']), 2)
        response = self.client.post(embedded['url'].removeprefix('/admin/dodotv'), json=dict(action='extract', tracks=[2, 3]), headers=headers)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertNotIn('embedded_subtitles', self.client.get(path).json)
        with self.app.app_context():
            episode = db.session.get(Episode, state['episode_id'])
            self.assertEqual(len(episode.subtitles), 2)

    def test_embedded_trailer_can_extract_and_remove_pending_source(self):
        response = self.post('/admin/shows/new', dict(title='Embedded trailer', age_rating='TV-14', trailer=self.video('embedded.mkv')))
        self.assertEqual(response.status_code, 302, response.text)
        page = self.client.get(response.headers['Location'].removeprefix('/admin/dodotv'))
        self.assertIn('Embedded subtitles found', page.text)
        token = re.search(r'name="csrf_token" value="([^"]+)"', page.text).group(1)
        with self.app.app_context():
            source = EmbeddedSubtitleSource.query.join(TVShow).filter(TVShow.title == 'Embedded trailer').one()
            source_id, show_id, original = source.id, source.show_id, source.source_path
        response = self.client.post(f'/admin/embedded-subtitles/{source_id}',
                                   data=dict(csrf_token=token, action='extract', track=['2', '3']))
        self.assertEqual(response.status_code, 302, response.text)
        with self.app.app_context():
            self.assertEqual(len(db.session.get(TVShow, show_id).trailer_subtitles), 2)
        self.assertFalse((self.root / 'uploads' / original).exists())

    def test_embedded_unsupported_image_tracks_explain_limit_without_retaining_copy(self):
        def image_track(path):
            info = probe_video(path)
            if path.suffix == '.mkv':
                info['subtitle_streams'] = [dict(index=2, codec='hdmv_pgs_subtitle', language='et', label='Eesti', supported=False, default=True)]
            return info
        with patch('builtin.DodoTV.app.utils.media.probe_video', side_effect=image_track):
            source_id, movie_id, original, video, token = self.embedded_movie('ac3.mkv')
        self.assertIsNone(original)
        page = self.client.get(f'/admin/movies/{movie_id}/edit')
        self.assertIn('cannot convert to text', page.text)
        self.assertNotIn('value="extract"', page.text)
        endpoint = f'/admin/embedded-subtitles/{source_id}'
        response = self.client.post(endpoint, json=dict(action='extract', tracks=[2]), headers={'X-CSRFToken': token})
        self.assertEqual(response.status_code, 400)
        self.assertIn('Select at least', response.json['error'])
        response = self.client.post(endpoint, data=dict(csrf_token=token, action='skip'))
        self.assertEqual(response.status_code, 302)
        self.assertTrue((self.root / 'uploads' / video).exists())

    def test_embedded_timeout_validation_stale_video_and_preserved_default(self):
        source_id, movie_id, original, video, token = self.embedded_movie()
        endpoint = f'/admin/embedded-subtitles/{source_id}'
        headers = {'X-CSRFToken': token}
        before = self.files()
        for data in ([1], dict(action='unknown'), dict(action='extract', tracks='all'), dict(action='extract', tracks=[{}])):
            self.assertEqual(self.client.post(endpoint, json=data, headers=headers).status_code, 400)
        with patch('builtin.DodoTV.app.utils.embedded_subtitles.subprocess.run', side_effect=subprocess.TimeoutExpired('fixture', 1)):
            response = self.client.post(endpoint, json=dict(action='extract', tracks=[2]), headers=headers)
        self.assertEqual(response.status_code, 400)
        self.assertIn('timed out', response.json['error'])
        self.assertEqual(self.files(), before)
        with self.app.app_context():
            movie = db.session.get(Movie, movie_id)
            movie.video_path = 'movies/new-version.mp4'
            db.session.commit()
        self.assertEqual(self.client.post(endpoint, json=dict(action='extract', tracks=[2]), headers=headers).status_code, 409)
        with self.app.app_context():
            movie = db.session.get(Movie, movie_id)
            movie.video_path = video
            movie.subtitles.append(Subtitle(language='en', label='Existing', file_path='subtitles/fixture.vtt', is_default=True))
            db.session.commit()
        response = self.client.post(endpoint, json=dict(action='extract', tracks=[2, 3]), headers=headers)
        self.assertEqual(response.status_code, 200, response.text)
        with self.app.app_context():
            tracks = db.session.get(Movie, movie_id).subtitles
            self.assertEqual(len(tracks), 3)
            self.assertEqual([t.label for t in tracks if t.is_default], ['Existing'])

    def test_embedded_normal_episode_upload_and_failed_movie_commit_cleanup(self):
        with self.app.app_context():
            season = Season(show_id=self.show_id, number=1)
            db.session.add(season)
            db.session.commit()
            season_id = season.id
        response = self.post(f'/admin/shows/{self.show_id}/episodes/new',
                             dict(season_id=str(season_id), number='1', title='Embedded normal episode', video=self.video('embedded.mkv')))
        self.assertEqual(response.status_code, 302, response.text)
        page = self.client.get(response.headers['Location'].removeprefix('/admin/dodotv'))
        self.assertIn('Embedded subtitles found', page.text)
        before = self.files()
        with patch('builtin.DodoTV.app.blueprints.admin.add_frames_to_db', side_effect=RuntimeError('Fixture database failure')), self.assertLogs(self.app.logger, level='ERROR'):
            response = self.post('/admin/movies/new', dict(title='Failed embedded movie', age_rating='PG-13', video=self.video('embedded.mkv')))
        self.assertEqual(response.status_code, 500)
        self.assertEqual(self.files(), before)
        with self.app.app_context():
            self.assertEqual(Movie.query.filter_by(title='Failed embedded movie').count(), 0)

    def test_embedded_concurrent_confirmations_commit_tracks_once(self):
        source_id, movie_id, original, _, token = self.embedded_movie()
        endpoint = f'/admin/embedded-subtitles/{source_id}'
        before = self.files()
        barrier = Barrier(2)
        from builtin.DodoTV.app.utils.embedded_subtitles import extract_tracks
        def simultaneous_extract(*args):
            tracks = extract_tracks(*args)
            barrier.wait(timeout=5)
            return tracks
        def confirm():
            return self.client.post(endpoint, json=dict(action='extract', tracks=[2]), headers={'X-CSRFToken': token}).status_code
        with patch('builtin.DodoTV.app.utils.embedded_subtitles.extract_tracks', side_effect=simultaneous_extract), ThreadPoolExecutor(max_workers=2) as pool:
            responses = list(pool.map(lambda _: confirm(), range(2)))
        self.assertEqual(sorted(responses), [200, 409])
        self.assertEqual(len(self.files() - before), 1)
        self.assertFalse((self.root / 'uploads' / original).exists())
        with self.app.app_context():
            self.assertEqual(len(db.session.get(Movie, movie_id).subtitles), 1)

    def test_embedded_subtitle_names_from_container_metadata(self):
        from builtin.DodoTV.app.utils.media import subtitle_metadata
        cases = [
            ({'TITLE': 'Eesti – täispikad', 'LANGUAGE': 'est'}, {}, 'Eesti – täispikad'),
            ({'title': '  ', 'name': 'English SDH'}, {}, 'English SDH'),
            ({'handler_name': 'English captions'}, {}, 'English captions'),
            ({'title-eng': 'Director commentary'}, {}, 'Director commentary'),
            ({'description': 'Original captions'}, {}, 'Original captions'),
            ({'language': 'eng', 'handler_name': 'SubtitleHandler'}, {}, 'English'),
            ({'language': 'est'}, {'forced': 1}, 'Estonian (forced)'),
            ({'language': 'en'}, {'hearing_impaired': 1}, 'English (SDH)'),
            ({'language': 'fi'}, {}, 'Finnish'),
            ({}, {}, 'Subtitles 2'),
        ]
        for tags, disposition, expected in cases:
            with self.subTest(tags=tags):
                result = subtitle_metadata(dict(tags=tags, disposition=disposition), 2)
                self.assertEqual(result['label'], expected)
        self.assertEqual(len(subtitle_metadata(dict(tags={'title': 'a' * 200}), 1)['label']), 96)

    def test_embedded_mp4_handler_names(self):
        target = self.root / f'handlers-{uuid.uuid4().hex}.mp4'
        try:
            subprocess.run([self.ffmpeg, '-v', 'error', '-i', str(self.root / 'embedded.mp4'),
                            '-map', '0', '-c', 'copy', '-metadata:s:s:0', 'handler_name=Estonian full captions',
                            '-metadata:s:s:1', 'handler_name=English SDH', str(target)], check=True)
            with self.app.app_context():
                labels = [t['label'] for t in probe_video(target)['subtitle_streams']]
            self.assertEqual(labels, ['Estonian full captions', 'English SDH'])
        finally:
            target.unlink(missing_ok=True)

    def test_embedded_mkv_names_are_kept_in_prompt_and_saved_tracks(self):
        target = self.root / f'named-{uuid.uuid4().hex}.mkv'
        subprocess.run([self.ffmpeg, '-v', 'error', '-i', str(self.root / 'embedded.mkv'),
                        '-map', '0', '-c', 'copy', '-metadata:s:s:0', 'title=Eesti – täispikad',
                        '-metadata:s:s:1', 'title=English SDH', str(target)], check=True)
        try:
            response = self.post('/admin/movies/new', dict(title='Named tracks', age_rating='PG-13', video=(io.BytesIO(target.read_bytes()), target.name)))
        finally:
            target.unlink(missing_ok=True)
        self.assertEqual(response.status_code, 302)
        page = self.client.get(response.headers['Location'].removeprefix('/admin/dodotv'))
        self.assertIn('Eesti – täispikad', page.text)
        self.assertIn('English SDH', page.text)
        token = re.search(r'name="csrf_token" value="([^"]+)"', page.text).group(1)
        with self.app.app_context():
            source = EmbeddedSubtitleSource.query.join(Movie).filter(Movie.title == 'Named tracks').one()
            source_id, movie_id = source.id, source.movie_id
        response = self.client.post(f'/admin/embedded-subtitles/{source_id}',
                                   json=dict(action='extract', tracks=[2, 3]), headers={'X-CSRFToken': token})
        self.assertEqual(response.status_code, 200, response.text)
        with self.app.app_context():
            self.assertEqual([t.label for t in db.session.get(Movie, movie_id).subtitles], ['Eesti – täispikad', 'English SDH'])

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
        from builtin.DodoTV.video_conversion import ConversionError
        before = self.files()
        def partial_failure(source, output, *args, **kwargs):
            output.write_bytes(b'partial conversion')
            raise ConversionError('Conversion failed')
        for missing_binary in (True, False):
            with self.subTest(missing_binary=missing_binary):
                if missing_binary:
                    context = patch.dict(self.app.config, FFMPEG_BINARY='/missing-ffmpeg')
                else:
                    context = patch('builtin.DodoTV.app.utils.media.convert_video', side_effect=partial_failure)
                with context:
                    response = self.post(self.path, dict(season='1', number='1', title='Fails', video_0=self.video()))
                self.assertEqual(response.status_code, 200)
                self.assertIn('No episodes were saved', response.text)
                self.assertEqual(self.files(), before)

    def test_database_failure_rolls_back_prepared_files_and_new_seasons(self):
        before = self.files()
        with patch('builtin.DodoTV.app.blueprints.admin.add_frames_to_db', side_effect=RuntimeError('fixture')):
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
                with self.subtitle_downloader(), patch('builtin.DodoTV.app.utils.youtube.save_video', side_effect=AssertionError('No video download')), patch('builtin.DodoTV.app.utils.youtube.ffmpeg_available', return_value=False):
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
                self.assertEqual(list((self.root / 'uploads' / 'temp').glob('youtube-*')), [])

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
        from builtin.DodoTV.app.utils.media import MediaError, save_subtitle
        calls = 0
        def fail_second(file):
            nonlocal calls
            calls += 1
            if calls == 2:
                raise MediaError('Fixture subtitle failure')
            return save_subtitle(file)
        with self.subtitle_downloader(), patch('builtin.DodoTV.app.utils.youtube.save_subtitle', side_effect=fail_second):
            response = self.client.post(endpoint, data=data)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.files(), before)
        with self.app.app_context():
            self.assertEqual(len(db.session.get(Movie, owner_id).subtitles), 1)

    def start_transfer(self, number=1, content=None, **changes):
        content = self.fixtures['ac3.mkv'] if content is None else content
        page = self.client.get(self.path)
        token = re.search(r'name="csrf_token" value="([^"]+)"', page.text).group(1)
        data = dict(id=uuid.uuid4().hex, season=1, number=number, title=f'Episode {number}',
                    filename='episode.mkv', size=len(content), publish=True)
        data.update(changes)
        headers = {'X-CSRFToken': token}
        response = self.client.post(f'/admin/shows/{self.show_id}/uploads', json=data, headers=headers)
        self.assertIn(response.status_code, (200, 201), response.text)
        path = f'/admin/shows/{self.show_id}/uploads/{data["id"]}'
        return path, headers, content, data

    def send_video(self, path, headers, content, offset=0):
        size = 1024 * 1024
        while offset < len(content):
            chunk = content[offset:offset + size]
            response = self.client.put(path, data=chunk, content_type='application/octet-stream',
                                       headers=dict(headers, **{'Upload-Offset': str(offset)}))
            self.assertEqual(response.status_code, 200, response.text)
            offset = response.json['offset']
        return offset

    def wait_transfer(self, path):
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            response = self.client.get(path)
            self.assertEqual(response.status_code, 200, response.text)
            if response.json['state'] in {'complete', 'failed'}:
                return response.json
            time.sleep(.025)
        self.fail('Background upload did not finish')

    def test_chunk_resume_idempotent_processing_and_audible_playback(self):
        path, headers, content, data = self.start_transfer()
        self.send_video(path, headers, content[:200])
        duplicate = self.client.put(path, data=content[:200],
                                   headers=dict(headers, **{'Upload-Offset': '0'}))
        self.assertEqual(duplicate.status_code, 409)
        self.assertEqual(duplicate.json['offset'], 200)
        create = self.client.post(f'/admin/shows/{self.show_id}/uploads', json=data, headers=headers)
        self.assertEqual(create.json['offset'], 200)
        self.send_video(path, headers, content, offset=200)
        entered, release = Event(), Event()
        from builtin.DodoTV.app.utils.media import save_video
        def slow_processing(*args, **kwargs):
            from builtin.DodoTV.app.utils.processing import report
            report('converting', percent=37, processed_seconds=37, duration_seconds=100, speed=2)
            entered.set()
            self.assertTrue(release.wait(10))
            return save_video(*args, **kwargs)
        try:
            with patch('builtin.DodoTV.app.utils.episode_uploads.save_video', side_effect=slow_processing) as convert:
                response = self.client.post(path + '/process', headers=headers)
                self.assertEqual(response.status_code, 202, response.text)
                self.assertTrue(entered.wait(5))
                self.assertEqual(self.client.get(path).status_code, 200)
                progress = self.client.get(path).json['processing']
                self.assertEqual(progress['stage'], 'converting')
                self.assertEqual(progress['percent'], 37)
                self.assertEqual(self.client.post(path + '/process', headers=headers).status_code, 202)
                release.set()
                state = self.wait_transfer(path)
                self.assertEqual(state['state'], 'complete', state)
                self.assertEqual(convert.call_count, 1)
        finally:
            release.set()
        response = self.client.post(path + '/process', headers=headers)
        self.assertEqual(response.json['episode_id'], state['episode_id'])
        with self.app.app_context():
            episode = Episode.query.filter_by(show_id=self.show_id).one()
            video = episode.video_path
            job = db.session.get(EpisodeUpload, data['id'])
            self.assertFalse(self.app.state['episode_uploads'].input_path(job).exists())
        self.assert_audible_mp4(video)

    def test_synchronous_movie_processing_is_live_account_scoped_and_single_use(self):
        from builtin.DodoTV.video_conversion import convert_video
        request_client = Client(self.client.application, Response)
        page = request_client.get('/admin/movies/new')
        csrf = re.search(r'name="csrf_token" value="([^"]+)"', page.text).group(1)
        api = '/admin/uploads/progress'
        self.assertEqual(request_client.post(api).status_code, 400)
        created = request_client.post(api, headers={'X-CSRFToken': csrf})
        self.assertEqual(created.status_code, 201)
        progress_id = created.json['id']
        status_url = api + '/' + progress_id
        entered, release = Event(), Event()

        def slow_convert(*args, **kwargs):
            kwargs['progress']('converting', percent=42, processed_seconds=84,
                               duration_seconds=200, speed=2, eta_seconds=58)
            entered.set()
            self.assertTrue(release.wait(10))
            return convert_video(*args, **kwargs)

        headers = {'X-CSRFToken': csrf, 'X-Upload-ID': progress_id}
        try:
            with patch('builtin.DodoTV.app.utils.media.convert_video', side_effect=slow_convert), ThreadPoolExecutor(1) as pool:
                future = pool.submit(request_client.post, '/admin/movies/new',
                                     data=dict(title='Live progress', age_rating='PG-13', video=self.video()), headers=headers)
                try:
                    self.assertTrue(entered.wait(5))
                    state = self.client.get(status_url).json
                    self.assertEqual(state['stage'], 'converting')
                    self.assertEqual(state['percent'], 42)
                    self.assertEqual(state['eta_seconds'], 58)
                    for user, code in [(None, 403), (dict(self.owner, id=900, username='other-owner'), 404),
                                       (dict(self.owner, is_owner=False, admin_permissions=['accounts']), 403)]:
                        self.user = user
                        self.assertEqual(self.client.get(status_url).status_code, code)
                    self.user = self.owner
                finally:
                    release.set()
                response = future.result(timeout=10)
        finally:
            self.user = self.owner
            release.set()
        self.assertEqual(response.status_code, 302, response.text)
        self.assertEqual(self.client.get(status_url).json['stage'], 'complete')
        before = self.files()
        response = request_client.post('/admin/movies/new', data=dict(title='Replay', age_rating='PG-13', video=self.video()), headers=headers)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(self.files(), before)

    def test_chunk_limit_is_per_file_and_success_survives_another_failure(self):
        content = self.fixtures['ac3.mkv']
        with patch.dict(self.app.config, MAX_CONTENT_LENGTH=1024 * 1024):
            for number in (10, 11):
                pending, token, _, _ = self.start_transfer(number=number, size=1024 * 1024)
                self.assertEqual(self.client.delete(pending, headers=token).status_code, 200)
        with patch.dict(self.app.config, MAX_CONTENT_LENGTH=1024 * 1024):
            first, headers, _, _ = self.start_transfer()
            self.send_video(first, headers, content)
            self.assertEqual(self.client.post(first + '/process', headers=headers).status_code, 202)
            self.assertEqual(self.wait_transfer(first)['state'], 'complete')
            second, headers, _, _ = self.start_transfer(number=2, content=b'broken video')
            self.send_video(second, headers, b'broken video')
            self.assertEqual(self.client.post(second + '/process', headers=headers).status_code, 202)
            self.assertEqual(self.wait_transfer(second)['state'], 'failed')
        with self.app.app_context():
            self.assertEqual(Episode.query.filter_by(show_id=self.show_id).one().number, 1)
        self.assertEqual(self.client.get(first).json['state'], 'complete')

    def test_chunk_authorization_csrf_and_validation(self):
        path, headers, content, _ = self.start_transfer()
        for method, suffix in [('PUT', ''), ('POST', '/process'), ('DELETE', '')]:
            self.assertEqual(self.client.open(path + suffix, method=method).status_code, 400)
        for user, expected in [(None, 403), (dict(self.owner, is_owner=False, admin_permissions=['accounts']), 403),
                               (dict(self.owner, id=22, username='another-owner'), 404)]:
            self.user = user
            for method, suffix in [('GET', ''), ('PUT', ''), ('POST', '/process'), ('DELETE', '')]:
                response = self.client.open(path + suffix, method=method, data=b'chunk' if method == 'PUT' else None,
                                           headers=dict(headers, **{'Upload-Offset': '0'}))
                self.assertEqual(response.status_code, expected)
        self.user = self.owner
        self.assertEqual(self.client.post(path + '/process', headers=headers).status_code, 409)
        response = self.client.put(path, data=b'x' * (1024 * 1024 + 1), headers=headers)
        self.assertEqual(response.status_code, 413)
        self.assertEqual(self.client.get(path).json['offset'], 0)
        _, _, _, data = self.start_transfer(number=2)
        for changes in [dict(id='../private'), dict(season=100), dict(number=0), dict(title=' '),
                        dict(filename='private.txt'), dict(size=0), dict(size=2**63)]:
            invalid = dict(data, id=uuid.uuid4().hex)
            invalid.update(changes)
            response = self.client.post(f'/admin/shows/{self.show_id}/uploads', json=invalid, headers=headers)
            self.assertEqual(response.status_code, 400, response.text)

    def test_interrupted_chunk_is_truncated_and_can_resume(self):
        path, headers, content, _ = self.start_transfer()
        self.send_video(path, headers, content[:100])
        response = self.client.open(path, method='PUT', data=content[100:200],
            headers=dict(headers, **{'Upload-Offset': '100'}), environ_overrides={'CONTENT_LENGTH': '200'})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.client.get(path).json['offset'], 100)
        self.send_video(path, headers, content, offset=100)
        response = self.client.delete(path, headers=headers)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.client.get(path).status_code, 404)

    def test_failed_background_processing_can_retry_without_resending_video(self):
        path, headers, content, _ = self.start_transfer()
        self.send_video(path, headers, content)
        with patch('builtin.DodoTV.app.utils.episode_uploads.add_frames_to_db', side_effect=RuntimeError('sensitive fixture detail')):
            with self.assertLogs(self.app.logger, level='ERROR') as logs:
                self.assertEqual(self.client.post(path + '/process', headers=headers).status_code, 202)
                state = self.wait_transfer(path)
                self.assertEqual(state['state'], 'failed')
            self.assertNotIn('sensitive fixture detail', str(logs.output))
        self.assertNotIn('sensitive fixture detail', state['error'])
        self.assertEqual(state['offset'], len(content))
        with self.app.app_context():
            self.assertEqual(Episode.query.filter_by(show_id=self.show_id).count(), 0)
        self.assertEqual(self.client.post(path + '/process', headers=headers).status_code, 202)
        self.assertEqual(self.wait_transfer(path)['state'], 'complete')

    def test_queued_upload_recovers_after_manager_restart(self):
        path, headers, content, data = self.start_transfer()
        self.send_video(path, headers, content)
        old = self.app.state['episode_uploads']
        with patch.object(old, 'start'):
            self.assertEqual(self.client.post(path + '/process', headers=headers).status_code, 202)
        old.executor.shutdown(wait=True)
        from builtin.DodoTV.app.utils.episode_uploads import EpisodeUploadManager
        manager = EpisodeUploadManager(self.app)
        self.app.state['episode_uploads'] = manager
        with self.app.app_context():
            orphan = self.root / 'uploads' / 'episodes' / 'uploads' / data['id']
            orphan.mkdir(parents=True, exist_ok=True)
            (orphan / 'partial.mp4').write_bytes(b'old incomplete conversion')
            manager.recover()
        self.assertEqual(self.wait_transfer(path)['state'], 'complete')
        self.assertFalse((orphan / 'partial.mp4').exists())
        with self.app.app_context():
            self.assertEqual(Episode.query.filter_by(show_id=self.show_id).count(), 1)

    def test_disk_full_during_chunk_preserves_offset_and_can_retry(self):
        path, headers, content, _ = self.start_transfer()
        with patch('builtin.DodoTV.app.blueprints.uploads.os.fsync',
                   side_effect=OSError(errno.ENOSPC, 'sensitive storage path')):
            response = self.client.put(path, data=content[:200],
                                       headers=dict(headers, **{'Upload-Offset': '0'}))
        self.assertEqual(response.status_code, 503)
        self.assertIn('disk space', response.json['error'])
        self.assertNotIn('sensitive storage path', response.text)
        self.assertEqual(self.client.get(path).json['offset'], 0)
        self.send_video(path, headers, content)
        self.assertEqual(self.client.post(path + '/process', headers=headers).status_code, 202)
        self.assertEqual(self.wait_transfer(path)['state'], 'complete')

    def test_conversion_timeout_and_killed_process_show_safe_specific_errors(self):
        from builtin.DodoTV.video_conversion import ConversionError
        for number, failure in enumerate(('timeout', 'killed'), start=1):
            with self.subTest(failure=failure):
                path, headers, content, _ = self.start_transfer(number=number)
                self.send_video(path, headers, content)
                code = 'conversion_timeout' if failure == 'timeout' else 'conversion_resources'
                with patch('builtin.DodoTV.app.utils.media.convert_video',
                           side_effect=ConversionError('sensitive tool diagnostics', code)):
                    with self.assertLogs(self.app.logger, level='ERROR'):
                        self.assertEqual(self.client.post(path + '/process', headers=headers).status_code, 202)
                        state = self.wait_transfer(path)
                self.assertEqual(state['state'], 'failed')
                self.assertIn('VIDEO_CONVERSION_TIMEOUT' if failure == 'timeout' else 'memory', state['error'])
                self.assertNotIn('sensitive', str(state))
                self.assertEqual(state['offset'], len(content))
                self.assertEqual(self.client.post(path + '/process', headers=headers).status_code, 202)
                self.assertEqual(self.wait_transfer(path)['state'], 'complete')

    def test_database_full_cannot_leave_status_poll_restarting_failed_work(self):
        import sqlite3
        from sqlalchemy.exc import OperationalError
        path, headers, content, _ = self.start_transfer()
        self.send_video(path, headers, content)
        original = sqlite3.OperationalError('private database details')
        original.sqlite_errorcode = sqlite3.SQLITE_FULL
        error = OperationalError('private SQL statement', {}, original)
        manager = self.app.state['episode_uploads']
        with patch.object(manager, '_process', side_effect=error) as process:
            with self.assertLogs(self.app.logger, level='ERROR') as logs:
                self.assertEqual(self.client.post(path + '/process', headers=headers).status_code, 202)
                state = self.wait_transfer(path)
            self.assertEqual(state['state'], 'failed')
            self.assertIn('disk space', state['error'])
            self.assertNotIn('private', str(logs.output))
            for _ in range(3):
                self.assertEqual(self.client.get(path).json['state'], 'failed')
            self.assertEqual(process.call_count, 1)
        self.assertEqual(self.client.post(path + '/process', headers=headers).status_code, 202)
        self.assertEqual(self.wait_transfer(path)['state'], 'complete')

    def test_srt_upload_and_serving_for_movie_episode_and_trailers(self):
        srt = ('\ufeff1\r\n00:00:00,500 --> 00:00:01,750\r\nTere, õun!\r\nTeine rida.\r\n\r\n'
               '2\r\n00:00:02,000 --> 00:00:03,250\r\nVeel teksti.\r\n').encode('utf-8')
        for kind in ('movie', 'episode', 'movie-trailer', 'show-trailer'):
            with self.subTest(kind=kind):
                if kind == 'show-trailer':
                    owner_id = self.show_id
                    with self.app.app_context():
                        db.session.get(TVShow, owner_id).trailer_path = 'trailers/fixture.mp4'
                        db.session.commit()
                    page = self.client.get(f'/admin/shows/{owner_id}/edit')
                    token = re.search(r'name="csrf_token" value="([^"]+)"', page.text).group(1)
                    endpoint = f'/admin/show/{owner_id}/trailer-subtitles/add'
                else:
                    owner_kind = kind.split('-')[0]
                    owner_id, _, values = self.subtitle_content(owner_kind)
                    token = values['csrf_token']
                    if kind.endswith('-trailer'):
                        with self.app.app_context():
                            db.session.get(Movie, owner_id).trailer_path = 'trailers/fixture.mp4'
                            db.session.commit()
                    endpoint = f'/admin/{owner_kind}/{owner_id}/{"trailer-subtitles" if kind.endswith("-trailer") else "subtitles"}/add'
                response = self.client.post(endpoint, data=dict(csrf_token=token, language='et', label='Eesti',
                                           file=(io.BytesIO(srt), 'captions.SRT'), is_default='y'))
                self.assertEqual(response.status_code, 302, response.text)
                with self.app.app_context():
                    model = TrailerSubtitle if kind.endswith('-trailer') else Subtitle
                    field = 'show_id' if kind == 'show-trailer' else ('episode_id' if kind == 'episode' else 'movie_id')
                    track = model.query.filter_by(**{field: owner_id}, language='et').one()
                    self.assertTrue(track.is_default)
                    self.assertTrue(track.file_path.endswith('.vtt'))
                    subtitle_id = track.id
                route = 'trailer-subtitles' if kind.endswith('-trailer') else 'subtitles'
                served = self.client.get(f'/{route}/{subtitle_id}')
                self.assertEqual(served.status_code, 200)
                self.assertEqual(served.mimetype, 'text/vtt')
                self.assertTrue(served.text.startswith('WEBVTT'))
                self.assertIn('00:00.500 --> 00:01.750', served.text)
                self.assertIn('Tere, õun!\nTeine rida.', served.text)
                self.assertIn('Veel teksti.', served.text)

    def test_ass_and_ssa_uploads_convert_dialogue_and_timing(self):
        from werkzeug.datastructures import FileStorage
        from builtin.DodoTV.app.utils.media import save_subtitle
        for extension, version, first_field, first_value in [('.ass', 'v4.00+', 'Layer', '0'),
                                                             ('.ssa', 'v4.00', 'Marked', 'Marked=0')]:
            with self.subTest(extension=extension), self.app.app_context():
                raw = (f'[Script Info]\nScriptType: {version}\n\n[Events]\n'
                       f'Format: {first_field}, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n'
                       f'Dialogue: {first_value},0:00:00.50,0:00:01.75,Default,,0,0,0,,Tere, õun!\\NTeine rida.\n')
                path = save_subtitle(FileStorage(io.BytesIO(raw.encode('utf-8')), filename='captions' + extension))
                converted = (self.root / 'uploads' / path).read_text()
                self.assertTrue(converted.startswith('WEBVTT'))
                self.assertIn('00:00.500 --> 00:01.750', converted)
                self.assertIn('Tere, õun!\nTeine rida.', converted)

    def test_bad_subtitles_and_conversion_failure_leave_no_files(self):
        from werkzeug.datastructures import FileStorage
        from builtin.DodoTV.app.utils.media import MediaError, save_subtitle
        before = self.files()
        for filename, contents in [('wrong.srt', b'not subtitles'), ('wrong.ass', b'not subtitles'),
                                   ('wrong.ssa', b'not subtitles'), ('wrong.vtt', b'not subtitles'),
                                   ('playlist.srt', b'#EXTM3U\nhttp://127.0.0.1/private'),
                                   ('wrong.txt', b'WEBVTT\n\n00:00.000 --> 00:01.000\nText'),
                                   ('encoding.srt', b'1\n00:00:00,000 --> 00:00:01,000\n\xff')]:
            with self.subTest(filename=filename), self.app.app_context():
                with self.assertRaises(MediaError):
                    save_subtitle(FileStorage(io.BytesIO(contents), filename=filename))
            self.assertEqual(self.files(), before)
        content = b'1\n00:00:00,000 --> 00:00:01,000\nText\n'
        for context in [patch.dict(self.app.config, FFMPEG_BINARY='/missing-ffmpeg'),
                        patch('builtin.DodoTV.app.utils.media.subprocess.run',
                              side_effect=subprocess.TimeoutExpired('fixture', 1))]:
            with context, self.app.app_context():
                with self.assertRaises(MediaError):
                    save_subtitle(FileStorage(io.BytesIO(content), filename='captions.srt'))
            self.assertEqual(self.files(), before)
        self.assertEqual(list((self.root / 'uploads' / 'temp').glob('subtitles-*')), [])


if __name__ == '__main__':
    unittest.main()
