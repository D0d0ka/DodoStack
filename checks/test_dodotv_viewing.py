"""Isolated viewing-list ownership and progress preservation regressions."""
import re
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from werkzeug.test import Client
from werkzeug.wrappers import Response

from dodo.auth import AccountStore, Identity
from builtin.DodoTV.app import create_app
from builtin.DodoTV.app.config import TestConfig
from builtin.DodoTV.app.extensions import db
from builtin.DodoTV.app.models import ContinueDismissal, Episode, Movie, Season, Subtitle, SubtitleTiming, TVShow, WatchHistory, WatchProgress


class ViewingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix='dodotv-viewing-')
        root = Path(cls.temp.name)
        class Config(TestConfig):
            SQLALCHEMY_DATABASE_URI = f'sqlite:///{root / "tv.sqlite3"}'
            UPLOAD_FOLDER = root / 'uploads'
            WTF_CSRF_ENABLED = True
            AUTO_INIT_DB = True
        with patch('builtin.DodoTV.app.BASE_DIR', root):
            cls.app = create_app(Config)
        cls.identity = Identity(AccountStore(root / 'accounts.sqlite3', 'isolated-key'),
                                {'dodotv': 'dodotv.localhost'}, 8000)
        cls.identity.admin_tabs = {'dodotv': ('Dodo TV', '/admin/dodotv/admin/')}

    @classmethod
    def tearDownClass(cls):
        cls.app.state['episode_uploads'].executor.shutdown(wait=True)
        db.session.remove()
        db.engine.dispose()
        cls.temp.cleanup()

    def setUp(self):
        self.admin = False
        self.user = dict(id=101, username='viewer', approved=True, is_owner=False, is_admin=False, admin_permissions=[])
        def wsgi(environ, start_response):
            return self.app.serve(environ, start_response, path=environ['PATH_INFO'],
                                  identity=self.identity, user=self.user, service='dodotv', admin=self.admin)
        self.client = Client(wsgi, Response)
        self.token = self.csrf()
        with self.app.app_context():
            movie = Movie(title=self.id(), video_path='movies/fixture.mp4', published=True)
            show = TVShow(title=self.id() + ' show', published=True)
            db.session.add_all([movie, show])
            db.session.flush()
            season = Season(show_id=show.id, number=1)
            db.session.add(season)
            db.session.flush()
            episode = Episode(show_id=show.id, season_id=season.id, season_number=1,
                              number=1, title='Episode', published=True, video_path='episodes/fixture.mp4')
            db.session.add(episode)
            db.session.commit()
            self.movie_id, self.episode_id = movie.id, episode.id

    def csrf(self):
        page = self.client.get('/')
        self.assertEqual(page.status_code, 200, page.text)
        return re.search(r'name="csrf-token" content="([^"]+)"', page.text).group(1)

    def save(self, kind, content_id, position=30):
        response = self.client.post('/api/progress', json=dict(kind=kind, id=content_id, position=position, duration=100),
                                    headers={'X-CSRFToken': self.token})
        self.assertEqual(response.status_code, 200, response.text)
        with self.app.app_context():
            field = 'movie_id' if kind == 'movie' else 'episode_id'
            return WatchProgress.query.filter_by(**{field: content_id}).order_by(WatchProgress.id.desc()).first().id

    def test_remove_movie_and_episode_keeps_progress_and_history_then_reappears_on_play(self):
        for kind, content_id in [('movie', self.movie_id), ('episode', self.episode_id)]:
            with self.subTest(kind=kind):
                progress_id = self.save(kind, content_id)
                with self.app.app_context():
                    progress = db.session.get(WatchProgress, progress_id)
                    db.session.add(WatchHistory(user_id=progress.user_id, **{kind + '_id': content_id}))
                    db.session.commit()
                path = f'/api/progress/{progress_id}/dismiss'
                page = self.client.get('/')
                self.assertIn(path, page.text)
                for _ in range(2):
                    response = self.client.post(path, headers={'X-CSRFToken': self.token, 'Accept': 'application/json'})
                    self.assertEqual(response.status_code, 200, response.text)
                self.assertNotIn(path, self.client.get('/').text)
                with self.app.app_context():
                    progress = db.session.get(WatchProgress, progress_id)
                    self.assertEqual(progress.position, 30)
                    self.assertEqual(ContinueDismissal.query.filter_by(progress_id=progress_id).count(), 1)
                    self.assertEqual(WatchHistory.query.filter_by(user_id=progress.user_id, **{kind + '_id': content_id}).count(), 1)
                self.save(kind, content_id, 42)
                self.assertIn(path, self.client.get('/').text)
                self.assertEqual(self.client.get(f'/api/progress/{kind}/{content_id}').json['position'], 42)

    def test_remove_requires_csrf_login_and_owns_progress(self):
        progress_id = self.save('movie', self.movie_id)
        path = f'/api/progress/{progress_id}/dismiss'
        self.assertEqual(self.client.post(path).status_code, 400)
        self.user = dict(self.user, id=202, username='other-viewer')
        other_token = self.csrf()
        self.assertEqual(self.client.post(path, headers={'X-CSRFToken': other_token}).status_code, 404)
        self.user = None
        self.assertEqual(self.client.post(path, headers={'X-CSRFToken': other_token}).status_code, 401)
        with self.app.app_context():
            self.assertIsNone(db.session.get(ContinueDismissal, progress_id))
            self.assertEqual(db.session.get(WatchProgress, progress_id).position, 30)

    def test_native_remove_redirects_to_home(self):
        progress_id = self.save('movie', self.movie_id)
        response = self.client.post(f'/api/progress/{progress_id}/dismiss', data={'csrf_token': self.token})
        self.assertEqual(response.status_code, 303)
        self.assertTrue(response.location.endswith('/#row-continue'))

    def test_mounted_previews_keep_admin_navigation(self):
        self.admin = True
        self.user = dict(self.user, is_owner=True)
        for path in (f'/movie/{self.movie_id}', f'/watch/movie/{self.movie_id}',
                     f'/watch/episode/{self.episode_id}', '/movie/999999', '/admin/'):
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertIn(response.status_code, (200, 404))
                self.assertEqual(response.text.count('aria-label="DodoStack administration"'), 1)
                self.assertIn('href="/admin/dodotv/admin/" aria-current="page"', response.text)
        self.admin = False
        self.assertNotIn('aria-label="DodoStack administration"',
                         self.client.get(f'/movie/{self.movie_id}').text)

    def timing_admin(self, kind, content_id):
        self.admin = True
        self.user = dict(self.user, is_owner=True)
        edit = f'/admin/{"movies" if kind == "movie" else "episodes"}/{content_id}/edit'
        response = self.client.get(edit)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIn('Save subtitle timing', response.text)
        token = re.search(r'name="csrf-token" content="([^"]+)"', response.text).group(1)
        return f'/admin/{kind}/{content_id}/subtitles/timing', token

    def playback_config(self, kind, content_id):
        self.admin = False
        response = self.client.get(f'/watch/{kind}/{content_id}')
        self.assertEqual(response.status_code, 200, response.text)
        return json.loads(re.search(r'<script type="application/json" id="player-config">(.*?)</script>', response.text, re.S).group(1))

    def test_video_timing_default_is_per_movie_or_episode_and_preserves_subtitle_files(self):
        with self.app.app_context():
            root = Path(self.app.config['UPLOAD_FOLDER'])
            source = root / 'subtitles' / 'timing.vtt'
            original = 'WEBVTT\n\n00:01.000 --> 00:02.000\nOriginal caption\n'
            source.write_text(original)
            db.session.add(Subtitle(movie_id=self.movie_id, language='et', label='Eesti', file_path='subtitles/timing.vtt', is_default=True))
            db.session.commit()
        for kind, content_id, offset in [('movie', self.movie_id, 2.5), ('episode', self.episode_id, -1.25)]:
            self.assertEqual(self.playback_config(kind, content_id)['subtitleOffset'], 0)
            endpoint, token = self.timing_admin(kind, content_id)
            response = self.client.post(endpoint, data={'csrf_token': token, 'seconds': str(offset)})
            self.assertEqual(response.status_code, 302)
            config = self.playback_config(kind, content_id)
            self.assertEqual(config['subtitleOffset'], offset)
            self.assertEqual(config['subtitlePreferenceScope'], 101)
        self.assertEqual(self.playback_config('movie', self.movie_id)['subtitleOffset'], 2.5)
        self.assertEqual(source.read_text(), original)
        self.user = dict(self.user, id=202, username='other-viewer', is_owner=False)
        self.assertEqual(self.playback_config('movie', self.movie_id)['subtitleOffset'], 2.5)
        self.assertEqual(self.playback_config('movie', self.movie_id)['subtitlePreferenceScope'], 202)
        with self.app.app_context():
            movie = db.session.get(Movie, self.movie_id)
            db.session.delete(movie)
            db.session.commit()
            self.assertIsNone(SubtitleTiming.query.filter_by(movie_id=self.movie_id).first())
            self.assertEqual(SubtitleTiming.offset_for('episode', self.episode_id), -1.25)

    def test_timing_validation_zero_and_admin_permission(self):
        endpoint, token = self.timing_admin('movie', self.movie_id)
        for value in ('2.5', '0', '-0.5'):
            self.assertEqual(self.client.post(endpoint, data={'csrf_token': token, 'seconds': value}).status_code, 302)
            with self.app.app_context():
                self.assertEqual(SubtitleTiming.offset_for('movie', self.movie_id), float(value))
        for value in ('', 'nan', 'inf', '-inf', '3600.1', '-3600.1', 'invalid'):
            response = self.client.post(endpoint, data={'csrf_token': token, 'seconds': value})
            self.assertEqual(response.status_code, 302, response.text)
            with self.app.app_context():
                self.assertEqual(SubtitleTiming.offset_for('movie', self.movie_id), -.5)
        self.assertEqual(self.client.post(endpoint, data={'seconds': '1'}).status_code, 400)
        for user in [None, dict(self.user, is_owner=False, is_admin=True, admin_permissions=['accounts'])]:
            self.user = user
            self.assertEqual(self.client.post(endpoint, data={'csrf_token': token, 'seconds': '100'}).status_code, 403)
        with self.app.app_context():
            self.assertEqual(SubtitleTiming.offset_for('movie', self.movie_id), -.5)


if __name__ == '__main__':
    unittest.main()
