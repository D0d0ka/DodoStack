"""Isolated viewing-list ownership and progress preservation regressions."""
import re
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from werkzeug.test import Client
from werkzeug.wrappers import Response

from dodo.auth import AccountStore, Identity
from subsites.DodoTV.app import create_app
from subsites.DodoTV.app.config import TestConfig
from subsites.DodoTV.app.extensions import db
from subsites.DodoTV.app.models import ContinueDismissal, Episode, Movie, Season, TVShow, WatchHistory, WatchProgress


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
        with patch('subsites.DodoTV.app.BASE_DIR', root):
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
        self.user = dict(id=101, username='viewer', approved=True, is_owner=False, is_admin=False, admin_permissions=[])
        def wsgi(environ, start_response):
            return self.app.serve(environ, start_response, path=environ['PATH_INFO'],
                                  identity=self.identity, user=self.user, service='dodotv', admin=False)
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


if __name__ == '__main__':
    unittest.main()
