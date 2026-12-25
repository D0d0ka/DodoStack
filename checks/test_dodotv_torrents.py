"""Isolated torrent imports with stubbed peers; never contact public trackers."""
import io
import builtins
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
from threading import Event
from time import monotonic, sleep
import unittest
from unittest.mock import patch, MagicMock
from types import SimpleNamespace

from werkzeug.test import Client
from werkzeug.wrappers import Response

from dodo.auth import AccountStore, Identity
from builtin.DodoTV.app import create_app
from builtin.DodoTV.app.config import TestConfig
from builtin.DodoTV.app.extensions import db
from builtin.DodoTV.app.models import Episode, Movie, Season, TVShow
from builtin.DodoTV.app.utils.media import MediaError
from builtin.DodoTV.app.utils.torrents import (
    TORRENT_BYTES, TorrentEngine, TorrentManager, magnet_uri, video_files,
)


class Manifest:
    flag_pad_file = 1
    flag_symlink = 8

    def __init__(self, names=None, size=100):
        self.names = names or ['Series/first.mp4', 'Series/readme.txt', 'Series/second.mkv']
        self.size = size

    def files(self):
        return self

    def num_files(self):
        return len(self.names)

    def file_path(self, index):
        return self.names[index]

    def file_size(self, index):
        return self.size

    def file_flags(self, index):
        return 0

    def symlink(self, index):
        return ''


class TorrentManifestTests(unittest.TestCase):
    def test_requirements_skip_unavailable_python314_binding(self):
        from pip._vendor.packaging.requirements import Requirement
        from pip._vendor.packaging.markers import default_environment
        requirements = Path(__file__).resolve().parents[1] / 'builtin/DodoTV/requirements.txt'
        dependency = next(Requirement(line) for line in requirements.read_text().splitlines()
                          if line.startswith('libtorrent'))
        for version, expected in [('3.12', True), ('3.13', True), ('3.14', False), ('3.15', False)]:
            with self.subTest(version=version):
                environment = dict(default_environment(), python_version=version)
                self.assertEqual(dependency.marker.evaluate(environment), expected)

    def test_missing_native_binding_has_actionable_fixed_error(self):
        from builtin.DodoTV.app.utils.torrents import libtorrent
        original_import = builtins.__import__
        def missing(name, *args, **kwargs):
            if name == 'libtorrent':
                raise ImportError('private native loader details')
            return original_import(name, *args, **kwargs)
        with patch('builtins.__import__', side_effect=missing), self.assertRaises(MediaError) as error:
            libtorrent()
        self.assertIn('Python 3.13', str(error.exception))
        self.assertNotIn('private native loader', str(error.exception))

    def test_archived_v1_v2_and_hybrid_torrents_keep_identity_trackers_and_magnet(self):
        try:
            import libtorrent as lt
        except ImportError:
            self.skipTest('Optional libtorrent dependency is not installed')
        with tempfile.TemporaryDirectory(prefix='dodotv-torrent-identity-') as temp:
            root = Path(temp)
            (root / 'video.mp4').write_bytes(b'original fixture data' * 2000)
            for flag in [lt.create_torrent.v1_only, lt.create_torrent.v2_only, 0]:
                with self.subTest(flag=flag):
                    files = lt.file_storage()
                    files.add_file('video.mp4', (root / 'video.mp4').stat().st_size)
                    builder = lt.create_torrent(files, 16384, flags=flag)
                    lt.set_piece_hashes(builder, str(root))
                    info = lt.torrent_info(builder.generate())
                    info.add_tracker('https://tracker.example/announce', 0)
                    info.add_tracker('udp://tracker.example:8080', 1)
                    engine = TorrentEngine(1, 1)
                    engine.archive(info, root, 0)
                    restored = lt.torrent_info(str(root / 'source.torrent'))
                    self.assertEqual(restored.info_hashes(), info.info_hashes())
                    self.assertEqual([(t.url, t.tier) for t in restored.trackers()],
                                     [(t.url, t.tier) for t in info.trackers()])
                    self.assertEqual(lt.parse_magnet_uri(lt.make_magnet_uri(restored)).info_hashes, info.info_hashes())
                    session = MagicMock()
                    with patch.object(engine, 'session', return_value=session):
                        engine.seed(root, 0)
                    params = session.add_torrent.call_args.args[0]
                    self.assertEqual(params.ti.info_hashes(), info.info_hashes())
                    self.assertEqual(params.ti.files().file_path(0), 'file-0.mp4')

    def test_discovered_public_peer_hints_survive_session_changes(self):
        try:
            engine = TorrentEngine(1, 1)
        except MediaError:
            self.skipTest('Optional libtorrent dependency is not installed')
        with tempfile.TemporaryDirectory(prefix='dodotv-peer-hints-') as temp:
            directory = Path(temp)
            handle = MagicMock()
            handle.get_peer_info.return_value = [SimpleNamespace(ip=('8.8.8.8', 5001)),
                                                SimpleNamespace(ip=('127.0.0.1', 8000))]
            engine.remember_peers(handle, directory)
            restarted = TorrentEngine(1, 1)
            fresh_handle = MagicMock()
            restarted.discover(fresh_handle, directory)
            fresh_handle.connect_peer.assert_called_once_with(('8.8.8.8', 5001))
            fresh_handle.force_reannounce.assert_called_once()
            fresh_handle.force_dht_announce.assert_called_once()

    def test_video_selection_and_size_limits(self):
        self.assertEqual([f['index'] for f in video_files(Manifest(), 100)], [0, 2])
        for manifest in (Manifest(size=101), Manifest(size=0), Manifest(['readme.txt']), Manifest(['video.exe'])):
            with self.subTest(manifest=manifest.names), self.assertRaises(MediaError):
                video_files(manifest, 100)
        pad = Manifest(['padding.mp4'])
        pad.file_flags = lambda index: 1
        with self.assertRaises(MediaError):
            video_files(pad, 100)

    def test_reject_unsafe_paths_links_and_unbounded_file_counts(self):
        for name in ['../video.mp4', '/video.mp4', 'C:/video.mp4', 'a\\video.mp4', 'a/../video.mp4',
                     'a/./video.mp4', 'a\x00.mp4', '']:
            with self.subTest(name=name), self.assertRaises(MediaError):
                video_files(Manifest([name]), 100)
        linked = Manifest(['video.mp4'])
        linked.symlink = lambda index: '../outside'
        with self.assertRaises(MediaError):
            video_files(linked, 100)
        with self.assertRaises(MediaError):
            video_files(Manifest(['video.mp4'] * 10001), 100)

    def test_real_libtorrent_parsing_without_network(self):
        try:
            import libtorrent as lt
        except ImportError:
            self.skipTest('Optional libtorrent dependency is not installed')
        # Hand-authored metadata, not media from any external source.
        blob = lt.bencode({b'info': {b'name': b'fixture', b'piece length': 16384, b'pieces': b'x' * 20,
                                   b'files': [{b'length': 10, b'path': [b'first.mp4']},
                                              {b'length': 20, b'path': [b'notes.txt']},
                                              {b'length': 30, b'path': [b'second.mkv']}]}})
        engine = TorrentEngine(1, 1)
        with patch.object(engine, 'session', side_effect=AssertionError('No networking for torrent files')):
            info = engine.inspect('', blob, Path('/unused'), Event())
        self.assertEqual([f['index'] for f in video_files(info, 100)], [0, 2])
        with self.assertRaises(MediaError):
            engine.inspect('', b'not bencoded', Path('/unused'), Event())
        params = magnet_uri('magnet:?xt=urn:btih:' + '1' * 40 + '&ws=http://127.0.0.1/private&x.pe=127.0.0.1:8000')
        self.assertEqual(list(params.url_seeds), [])
        self.assertEqual(list(params.peers), [])
        for source in ['https://example.test/a.torrent', 'magnet:?bad=1', 'magnet:?xt=\n', 'x' * 8193]:
            with self.subTest(source=source[:60]), self.assertRaises(MediaError):
                magnet_uri(source)

    def test_real_engine_magnet_and_selected_file_over_loopback(self):
        try:
            import libtorrent as lt
        except ImportError:
            self.skipTest('Optional libtorrent dependency is not installed')
        with tempfile.TemporaryDirectory(prefix='dodotv-torrent-loopback-') as temp:
            root = Path(temp)
            seed = root / 'seed'
            (seed / 'fixture').mkdir(parents=True)
            first = b'first original fixture\n' * 4000
            second = b'second original fixture\n' * 4000
            (seed / 'fixture' / 'first.mp4').write_bytes(first)
            (seed / 'fixture' / 'second.mp4').write_bytes(second)
            files = lt.file_storage()
            files.add_file('fixture/first.mp4', len(first))
            files.add_file('fixture/second.mp4', len(second))
            builder = lt.create_torrent(files, 16384, flags=lt.create_torrent.v1_only)
            lt.set_piece_hashes(builder, str(seed))
            info = lt.torrent_info(builder.generate())
            settings = dict(enable_dht=False, enable_lsd=False, enable_upnp=False, enable_natpmp=False,
                            listen_interfaces='127.0.0.1:0', outgoing_interfaces='127.0.0.1',
                            allow_multiple_connections_per_ip=True,
                            alert_mask=lt.alert.category_t.storage_notification | lt.alert.category_t.error_notification)
            seeder = lt.session(settings)
            params = lt.add_torrent_params()
            params.ti, params.save_path = info, str(seed)
            params.flags |= lt.torrent_flags.seed_mode
            params.flags &= ~(lt.torrent_flags.auto_managed | lt.torrent_flags.paused)
            handle = seeder.add_torrent(params)
            sessions = []
            try:
                deadline = monotonic() + 5
                while not seeder.listen_port() and monotonic() < deadline:
                    sleep(0.01)
                self.assertGreater(seeder.listen_port(), 0)
                peer_port = seeder.listen_port()
                class ConnectedSession:
                    def __init__(self):
                        self.session = lt.session(settings)
                        sessions.append(self.session)
                    def add_torrent(self, parameters):
                        torrent = self.session.add_torrent(parameters)
                        torrent.connect_peer(('127.0.0.1', peer_port))
                        return torrent
                    def __getattr__(self, name):
                        return getattr(self.session, name)
                engine = TorrentEngine(15, 15)
                engine.session = ConnectedSession
                directory = root / 'download'
                directory.mkdir()
                metadata = engine.inspect(lt.make_magnet_uri(info), None, directory, Event())
                self.assertEqual(len(video_files(metadata, 200000)), 2)
                self.assertFalse(any(directory.rglob('*.mp4')), 'Metadata inspection must not fetch payload')
                engine.archive(metadata, directory, 1)
                updates = []
                downloaded = engine.download(metadata, 1, directory, Event(), lambda *values: updates.append(values))
                self.assertEqual(downloaded.read_bytes(), second)
                self.assertFalse((directory / 'file-0.bin').exists(), 'Unselected video must stay in the partfile')
                self.assertEqual(updates[-1][0], len(second))
                sharing_session, sharing_handle = engine.seed(directory, 1)
                self.assertTrue(sharing_handle.flags() & lt.torrent_flags.upload_mode)
                seeder.pause()
                peer_port = sharing_session.listen_port()
                recipient = root / 'recipient'
                recipient.mkdir()
                received = engine.download(lt.torrent_info(builder.generate()), 1, recipient, Event(), lambda *args: None)
                self.assertEqual(received.read_bytes(), second)
                sharing_session.pause()
                sharing_session.remove_torrent(sharing_handle)
            finally:
                seeder.pause()
                seeder.remove_torrent(handle)
                for session in sessions:
                    session.pause()
                    for torrent in session.get_torrents():
                        session.remove_torrent(torrent)
                # Session destruction joins native I/O threads before temp files are removed.
                sessions.clear()
                if 'session' in locals():
                    del session
                del handle, seeder


class TorrentImportTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix='dodotv-torrent-tests-')
        cls.root = Path(cls.temp.name)
        ffmpeg, ffprobe = shutil.which('ffmpeg'), shutil.which('ffprobe')
        if not ffmpeg or not ffprobe:
            cls.temp.cleanup()
            raise unittest.SkipTest('FFmpeg and FFprobe are required')
        cls.video = cls.root / 'fixture.mp4'
        subprocess.run([ffmpeg, '-v', 'error', '-f', 'lavfi', '-i', 'color=c=blue:s=160x120:d=1',
                        '-c:v', 'libx264', '-y', str(cls.video)], check=True)
        class Config(TestConfig):
            SQLALCHEMY_DATABASE_URI = f'sqlite:///{cls.root / "tv.sqlite3"}'
            UPLOAD_FOLDER = cls.root / 'uploads'
            WTF_CSRF_ENABLED = True
            AUTO_INIT_DB = True
            FFMPEG_BINARY = ffmpeg
            FFPROBE_BINARY = ffprobe
            FRAME_COUNT = 1
        with patch('builtin.DodoTV.app.BASE_DIR', cls.root):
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
        self.token = re.search(r'name="csrf_token" value="([^"]+)"',
                               self.client.get('/admin/movies/new').text).group(1)
        self.headers = {'X-CSRFToken': self.token}
        self.manager = TorrentManager(self.app)
        self.app.state['torrents'] = self.manager
        self.downloads = []
        self.allow_download = Event()
        self.allow_download.set()
        self.download_failure = None
        test = self
        class Engine:
            def __init__(self, *args):
                pass
            def inspect(self, source, blob, directory, cancel):
                if blob == b'bad':
                    raise MediaError('The torrent file is invalid.')
                return Manifest(size=test.video.stat().st_size)
            def download(self, info, index, directory, cancel, progress):
                while not test.allow_download.wait(0.01):
                    if cancel.is_set():
                        raise MediaError('Torrent import cancelled.')
                if test.download_failure:
                    raise test.download_failure
                test.downloads.append(index)
                path = directory / 'selected.mp4'
                shutil.copyfile(test.video, path)
                progress(path.stat().st_size, 1024, 2)
                return path
        self.manager.engine_factory = Engine
        self.parser = patch('builtin.DodoTV.app.utils.torrents.magnet_uri', return_value=object())
        self.parser.start()
        self.addCleanup(self.parser.stop)
        self.addCleanup(self.stop_jobs)

    def stop_jobs(self):
        jobs = list(self.manager.jobs.values())
        for job in jobs:
            self.manager.discard(job.id, job.account_id)
        self.allow_download.set()
        for job in jobs:
            job.thread.join(3)
            self.assertFalse(job.thread.is_alive())
            shutil.rmtree(job.directory, ignore_errors=True)

    def create(self, magnet=False, payload=b'torrent'):
        data = {'magnet': 'magnet:?xt=urn:btih:' + '1' * 40} if magnet else {
            'torrent_file': (io.BytesIO(payload), 'fixture.torrent')}
        response = self.client.post('/admin/torrents', data=data, headers=self.headers)
        self.assertEqual(response.status_code, 202, response.text)
        return response.json['id']

    def wait(self, key, state):
        deadline = monotonic() + 4
        while monotonic() < deadline:
            response = self.client.get(f'/admin/torrents/{key}')
            self.assertEqual(response.status_code, 200, response.text)
            if response.json['state'] == state:
                return response.json
            sleep(0.01)
        self.fail(f'Torrent did not reach {state}: {response.text}')

    def ready(self, magnet=False, index=0):
        key = self.create(magnet)
        self.wait(key, 'selecting')
        response = self.client.post(f'/admin/torrents/{key}/select', json={'index': index}, headers=self.headers)
        self.assertEqual(response.status_code, 202, response.text)
        self.wait(key, 'ready')
        self.manager.jobs[key].thread.join(2)
        return key

    def save(self, path, key, **values):
        data = dict(csrf_token=self.token, title='Torrent test', age_rating='PG-13', torrent_job=key)
        data.update(values)
        return self.client.post(path, data=data)

    def test_file_list_selection_and_movie_import(self):
        key = self.create()
        status = self.wait(key, 'selecting')
        self.assertEqual([f['index'] for f in status['files']], [0, 2])
        self.assertEqual(self.downloads, [])
        for index in [1, -1, 99, '0', True]:
            response = self.client.post(f'/admin/torrents/{key}/select', json={'index': index}, headers=self.headers)
            self.assertEqual(response.status_code, 400)
        self.assertEqual(self.client.post(f'/admin/torrents/{key}/select', json={'index': 2},
                                          headers=self.headers).status_code, 202)
        self.wait(key, 'ready')
        response = self.save('/admin/movies/new', key, title='Chosen torrent movie')
        self.assertEqual(response.status_code, 302, response.text)
        self.assertEqual(self.downloads, [2])
        with self.app.app_context():
            movie = Movie.query.filter_by(title='Chosen torrent movie').one()
            self.assertTrue((self.root / 'uploads' / movie.video_path).is_file())
            self.assertGreater(movie.runtime, 0)
            self.assertTrue(movie.media_assets)
        self.assertEqual(self.client.get(f'/admin/torrents/{key}').status_code, 404)

    def test_magnet_movie_replacement_and_failure_rollback(self):
        key = self.ready(magnet=True)
        self.assertEqual(self.save('/admin/movies/new', key, title='Original torrent').status_code, 302)
        with self.app.app_context():
            movie = Movie.query.filter_by(title='Original torrent').one()
            movie_id, original = movie.id, movie.video_path
        key = self.ready(magnet=True)
        before = {p for p in (self.root / 'uploads').rglob('*') if p.is_file()}
        with patch('builtin.DodoTV.app.blueprints.admin.add_frames_to_db', side_effect=RuntimeError('private failure')):
            with self.assertLogs(self.app.logger, level='ERROR'):
                response = self.save(f'/admin/movies/{movie_id}/edit', key, title='Failed replacement')
        self.assertEqual(response.status_code, 500)
        self.assertNotIn('private failure', response.text)
        self.assertEqual({p for p in (self.root / 'uploads').rglob('*') if p.is_file()}, before)
        with self.app.app_context():
            movie = db.session.get(Movie, movie_id)
            self.assertEqual(movie.video_path, original)
            self.assertEqual(movie.title, 'Original torrent')
        self.assertEqual(self.save(f'/admin/movies/{movie_id}/edit', key, title='Replaced torrent').status_code, 302)
        self.assertFalse((self.root / 'uploads' / original).exists())

    def test_episode_create_and_replace(self):
        with self.app.app_context():
            show = TVShow(title='Torrent show', age_rating='TV-14')
            db.session.add(show)
            db.session.flush()
            season = Season(show_id=show.id, number=1)
            db.session.add(season)
            db.session.commit()
            show_id, season_id = show.id, season.id
        key = self.ready()
        response = self.save(f'/admin/shows/{show_id}/episodes/new', key, season_id=str(season_id), number='1')
        self.assertEqual(response.status_code, 302, response.text)
        with self.app.app_context():
            episode = Episode.query.filter_by(show_id=show_id).one()
            episode_id, old_path = episode.id, episode.video_path
        key = self.ready(True)
        response = self.save(f'/admin/episodes/{episode_id}/edit', key, season_id=str(season_id), number='1')
        self.assertEqual(response.status_code, 302, response.text)
        self.assertFalse((self.root / 'uploads' / old_path).exists())

    def test_pending_and_conflicting_sources_cannot_save(self):
        self.allow_download.clear()
        key = self.create()
        self.wait(key, 'selecting')
        self.assertEqual(self.save('/admin/movies/new', key).status_code, 200)
        self.assertIn('Finish the torrent download', self.save('/admin/movies/new', key).text)
        self.client.post(f'/admin/torrents/{key}/select', json={'index': 0}, headers=self.headers)
        self.assertEqual(self.save('/admin/movies/new', key).status_code, 200)
        # A lost selection response can be retried without starting another transfer.
        self.assertEqual(self.client.post(f'/admin/torrents/{key}/select', json={'index': 0},
                                          headers=self.headers).status_code, 202)
        self.assertEqual(self.client.post(f'/admin/torrents/{key}/select', json={'index': 2},
                                          headers=self.headers).status_code, 400)
        self.allow_download.set()
        self.wait(key, 'ready')
        for values in [dict(youtube_url='https://youtu.be/abcdefghijk'),
                       dict(video=(io.BytesIO(b'fake'), 'video.mp4'))]:
            response = self.save('/admin/movies/new', key, **values)
            self.assertEqual(response.status_code, 200)
            self.assertIn('Choose one video source', response.text)

    def test_csrf_permissions_and_account_isolation(self):
        key = self.create()
        self.wait(key, 'selecting')
        self.assertEqual(self.client.post('/admin/torrents', data={'magnet': 'x'}).status_code, 400)
        self.assertEqual(self.client.post(f'/admin/torrents/{key}/select', json={'index': 0}).status_code, 400)
        self.assertEqual(self.client.delete(f'/admin/torrents/{key}').status_code, 400)
        self.assertEqual(self.client.post(f'/admin/torrents/{key}/select', json=[0],
                                          headers=self.headers).status_code, 400)
        self.user = dict(self.owner, id=2, username='other-owner')
        for method, url, kwargs in [
            ('get', f'/admin/torrents/{key}', {}),
            ('post', f'/admin/torrents/{key}/select', {'json': {'index': 0}}),
            ('delete', f'/admin/torrents/{key}', {}),
        ]:
            response = getattr(self.client, method)(url, headers=self.headers, **kwargs)
            self.assertEqual(response.status_code, 404)
        self.assertEqual(self.save('/admin/movies/new', key).status_code, 404)
        for user in [None, dict(self.owner, is_owner=False, admin_permissions=['accounts'])]:
            self.user = user
            self.assertEqual(self.client.get(f'/admin/torrents/{key}').status_code, 403)
            self.assertEqual(self.client.post('/admin/torrents', headers=self.headers).status_code, 403)

    def test_bad_inputs_failed_download_and_discard_cleanup(self):
        for data in [{}, {'magnet': 'magnet:?x=1', 'torrent_file': (io.BytesIO(b'x'), 'a.torrent')},
                     {'torrent_file': [(io.BytesIO(b'x'), 'a.torrent'), (io.BytesIO(b'x'), 'b.torrent')]},
                     {'torrent_file': (io.BytesIO(b'x'), 'wrong.mp4')},
                     {'torrent_file': (io.BytesIO(b''), 'a.torrent')},
                     {'torrent_file': (io.BytesIO(b'x' * (TORRENT_BYTES + 1)), 'a.torrent')}]:
            self.assertEqual(self.client.post('/admin/torrents', data=data, headers=self.headers).status_code, 400)
        self.assertEqual(self.client.post('/admin/torrents', data={
            'torrent_file': (io.BytesIO(b'x' * (TORRENT_BYTES + 65536)), 'too-large.torrent')},
            headers=self.headers).status_code, 413)
        key = self.create(payload=b'bad')
        self.assertIn('invalid', self.wait(key, 'failed')['error'])
        self.client.delete(f'/admin/torrents/{key}', headers=self.headers)
        self.download_failure = RuntimeError('private tracker credential')
        key = self.create()
        self.wait(key, 'selecting')
        job = self.manager.jobs[key]
        with self.assertLogs(self.app.logger, level='ERROR'):
            self.client.post(f'/admin/torrents/{key}/select', json={'index': 0}, headers=self.headers)
            status = self.wait(key, 'failed')
        job.thread.join(2)
        self.assertNotIn('private tracker', status['error'])
        self.assertFalse(job.directory.exists())
        self.client.delete(f'/admin/torrents/{key}', headers=self.headers)
        key = self.create()
        self.wait(key, 'selecting')
        job = self.manager.jobs[key]
        self.assertEqual(self.client.delete(f'/admin/torrents/{key}', headers=self.headers).status_code, 200)
        job.thread.join(2)
        self.assertFalse(job.directory.exists())
        self.assertNotIn(key, self.manager.jobs)

    def test_limits_expiry_and_restart_cleanup(self):
        keys = [self.create(), self.create()]
        for key in keys:
            self.wait(key, 'selecting')
        response = self.client.post('/admin/torrents', data={'magnet': 'magnet:?x=1'}, headers=self.headers)
        self.assertEqual(response.status_code, 400)
        self.assertIn('Too many', response.text)
        for key in keys:
            job = self.manager.jobs[key]
            self.manager.discard(key, 1)
            job.thread.join(2)
        key = self.ready()
        job = self.manager.jobs[key]
        job.created -= 25 * 3600
        with self.manager.lock:
            self.manager.cleanup()
        self.assertFalse(job.directory.exists())
        orphan = self.manager.root / ('f' * 32)
        orphan.mkdir(parents=True)
        (orphan / 'old.mp4').write_bytes(b'orphan')
        media = self.root / 'uploads' / 'movies' / 'saved.mp4'
        media.write_bytes(b'keep')
        self.manager.recover()
        self.assertFalse(orphan.exists())
        self.assertEqual(media.read_bytes(), b'keep')

    def test_sharing_choice_stop_resume_restart_and_isolation(self):
        key = self.ready()
        job = self.manager.jobs[key]
        (job.directory / 'source.torrent').write_bytes(b'fixture metadata')
        engine = MagicMock()
        session, handle = MagicMock(), MagicMock()
        handle.status.return_value.num_peers = 2
        handle.status.return_value.list_peers = 5
        handle.status.return_value.num_complete = -1
        handle.status.return_value.num_incomplete = -1
        engine.seed.return_value = (session, handle)
        self.manager.engine_factory = lambda *args: engine
        response = self.save('/admin/movies/new', key, title='Shared torrent', torrent_seed='y')
        self.assertEqual(response.status_code, 302)
        self.assertTrue(self.manager.seeds[key]['enabled'])
        self.assertTrue((self.manager.seed_root / key / 'selected.mp4').is_file())
        page = self.client.get('/admin/media')
        self.assertEqual(page.status_code, 200)
        self.assertIn('Stop sharing', page.text)
        with self.app.app_context():
            from builtin.DodoTV.app.blueprints.admin import orphan_files
            self.assertFalse(any(f['path'].startswith('torrent_seeds/') for f in orphan_files()))
        path = f'/admin/torrents/{key}/sharing'
        self.assertEqual(self.client.post(path, data={'enabled': 'false'}).status_code, 400)
        self.user = dict(self.owner, id=2)
        self.assertEqual(self.client.post(path, data={'enabled': 'false'}, headers=self.headers).status_code, 404)
        self.user = self.owner
        self.assertEqual(self.client.post(path, data={'enabled': 'false'}, headers=self.headers).status_code, 302)
        session.pause.assert_called()
        self.assertNotIn(key, self.manager.sharing)
        restored = TorrentManager(self.app)
        restored.engine_factory = lambda *args: engine
        restored.recover()
        self.assertFalse(restored.seeds[key]['enabled'])
        self.assertFalse(restored.sharing)
        self.client.post(path, data={'enabled': 'true'}, headers=self.headers)
        self.assertIn(key, self.manager.sharing)
        restored.recover()
        self.assertIn(key, restored.sharing)
        self.assertEqual(restored.shared_torrents(1)[0]['peers'], 2)
        self.assertEqual(restored.shared_torrents(2), [])
        self.manager.set_sharing(key, 1, False)
        restored.set_sharing(key, 1, False)

    def test_remove_originals_keeps_imported_movie_and_checks_permissions(self):
        key = self.ready()
        job = self.manager.jobs[key]
        (job.directory / 'source.torrent').write_bytes(b'fixture metadata')
        self.assertEqual(self.save('/admin/movies/new', key, title='Keep imported video').status_code, 302)
        with self.app.app_context():
            movie = Movie.query.filter_by(title='Keep imported video').one()
            movie_id, video_path = movie.id, self.root / 'uploads' / movie.video_path
        original_bytes = video_path.read_bytes()
        download = f'/admin/torrents/{key}/file'
        response = self.client.get(download)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data, b'fixture metadata')
        self.assertIn('attachment', response.headers['Content-Disposition'])
        self.assertEqual(response.headers['Cache-Control'], 'no-store')
        remove = f'/admin/torrents/{key}/remove'
        self.assertEqual(self.client.post(remove, data={'confirm': 'delete-originals'}).status_code, 400)
        self.assertEqual(self.client.post(remove, headers=self.headers).status_code, 400)
        self.user = dict(self.owner, id=2)
        self.assertEqual(self.client.get(download).status_code, 404)

        self.assertEqual(self.client.post(remove, data={'confirm': 'delete-originals'}, headers=self.headers).status_code, 404)
        self.user = None
        self.assertEqual(self.client.get(download).status_code, 403)
        self.user = self.owner
        session, handle = MagicMock(), MagicMock()
        self.manager.sharing[key] = (session, handle)
        with patch('dodo.file_access.remove_tree', side_effect=OSError('fixture deletion failure')):
            self.assertEqual(self.client.post(remove, data={'confirm': 'delete-originals'}, headers=self.headers).status_code, 302)
        self.assertIn(key, self.manager.seeds)
        self.assertNotIn(key, self.manager.sharing)
        self.assertTrue((self.manager.seed_root / key).exists())
        def delete_after_stopping(directory):
            session.pause.assert_called_once()
            session.remove_torrent.assert_called_once_with(handle)
            shutil.rmtree(directory)
        with patch('dodo.file_access.remove_tree', side_effect=delete_after_stopping) as deletion:
            self.assertEqual(self.client.post(remove, data={'confirm': 'delete-originals'}, headers=self.headers).status_code, 302)
            deletion.assert_called_once_with(self.manager.seed_root / key)
        session.pause.assert_called_once()
        session.remove_torrent.assert_called_once_with(handle)
        self.assertNotIn(key, self.manager.seeds)
        self.assertFalse((self.manager.seed_root / key).exists())
        self.assertEqual(video_path.read_bytes(), original_bytes)
        with self.app.app_context():
            self.assertEqual(db.session.get(Movie, movie_id).video_path, str(video_path.relative_to(self.root / 'uploads')))
        self.assertEqual(self.client.get(download).status_code, 404)

    def test_missing_libtorrent_does_not_block_studio(self):
        self.manager.engine_factory = TorrentEngine
        original_import = builtins.__import__
        def missing(name, *args, **kwargs):
            if name == 'libtorrent':
                raise ImportError('fixture missing native module')
            return original_import(name, *args, **kwargs)
        with patch('builtins.__import__', side_effect=missing):
            self.assertEqual(self.client.get('/admin/movies/new').status_code, 200)
            self.assertEqual(self.client.get('/admin/media').status_code, 200)
            response = self.client.post('/admin/torrents', data={
                'torrent_file': (io.BytesIO(b'fixture'), 'test.torrent')}, headers=self.headers)
            self.assertEqual(response.status_code, 400)
            self.assertIn('Python 3.13', response.json['error'])


if __name__ == '__main__':
    unittest.main()
