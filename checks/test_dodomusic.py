"""Dodo Music's real HTTP/media checks run only in a temporary installation."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from checks.workspace_fixture import copy_workspace
from builtin.dodomusic.models import music_store
from builtin.dodomusic.folder_progress import FolderProgress, ProgressError
from dodo.storage import SQLiteStore


class MusicTests(unittest.TestCase):
    def test_folder_progress_limits_expiry_and_failed_requests(self):
        progress = FolderProgress()
        now = time.monotonic()
        with patch('builtin.dodomusic.folder_progress.time.monotonic', return_value=now):
            first = progress.create(1, 2)
            progress.create(1, 1)
            with self.assertRaises(ProgressError) as error:
                progress.create(1, 1)
            self.assertEqual(error.exception.status, 429)
            with self.assertRaises(ProgressError) as error:
                progress.snapshot(2, first)
            self.assertEqual(error.exception.status, 404)
        with progress.processing(1, first) as report:
            report(completed=1)
            # In-flight requests survive pruning; abandoned preparations expire.
            with patch('builtin.dodomusic.folder_progress.time.monotonic', return_value=now + 1000):
                self.assertEqual(progress.snapshot(1, first)['remaining'], 1)
                other = progress.create(1, 1)
            report(completed=2, state='saving')
        self.assertEqual(progress.snapshot(1, first)['state'], 'done')
        with self.assertRaises(RuntimeError):
            with progress.processing(1, other):
                raise RuntimeError('Fixture conversion failure')
        self.assertEqual(progress.snapshot(1, other)['state'], 'failed')
        for owner in range(2, 18):
            progress.create(owner, 1)
            progress.create(owner, 1)
        with self.assertRaises(ProgressError) as error:
            progress.create(18, 1)
        self.assertEqual(error.exception.status, 429)
        with patch('builtin.dodomusic.folder_progress.time.monotonic', return_value=10**12):
            progress.create(18, 1)

    def test_lyrics_migration_preserves_existing_tracks(self):
        with tempfile.TemporaryDirectory(prefix='dodo-music-lyrics-') as directory:
            store = music_store(Path(directory) / 'music.sqlite3')
            previous = SQLiteStore(store.path, migrations=store.migrations[:7])
            with previous.transaction() as db:
                channel = db.execute("INSERT INTO channels(owner_id,name) VALUES (41,'Existing')").lastrowid
                track = db.execute("INSERT INTO tracks(owner_id,channel_id,title,visibility,audio,duration) VALUES (41,?,'Existing track','private','audio/test.m4a',10)", (channel,)).lastrowid
            with store.transaction() as db:
                row = db.execute('SELECT title,lyrics FROM tracks WHERE id=?', (track,)).fetchone()
                self.assertEqual(tuple(row), ('Existing track', ''))
                self.assertEqual(db.execute('PRAGMA user_version').fetchone()[0], 9)

    def test_followers_audience_migration_preserves_data(self):
        with tempfile.TemporaryDirectory(prefix='dodo-music-audience-') as directory:
            store = music_store(Path(directory) / 'music.sqlite3')
            previous = SQLiteStore(store.path, migrations=store.migrations[:6])
            with previous.transaction() as db:
                channel = db.execute("INSERT INTO channels(owner_id,name) VALUES (41,'Existing')").lastrowid
                track = db.execute("INSERT INTO tracks(owner_id,channel_id,title,visibility,audio,duration) VALUES (41,?,'Existing track','private','audio/test.m4a',10)", (channel,)).lastrowid
                db.execute('INSERT INTO channel_follows VALUES (42,?)', (channel,))
                db.execute("INSERT INTO import_jobs(owner_id,video_id,visibility) VALUES (41,'existing001','public')")
            with store.transaction() as db:
                self.assertEqual(db.execute('SELECT followers_only FROM tracks WHERE id=?', (track,)).fetchone()[0], 0)
                self.assertEqual(db.execute('SELECT followers_only FROM import_jobs').fetchone()[0], 0)
                self.assertEqual(db.execute('SELECT channel_id FROM channel_follows WHERE account_id=42').fetchone()[0], channel)
                db.execute('UPDATE tracks SET followers_only=1 WHERE id=?', (track,))
            with store.transaction() as db:
                self.assertEqual(db.execute('SELECT followers_only FROM tracks WHERE id=?', (track,)).fetchone()[0], 1)

    def test_follow_migration_preserves_existing_channels(self):
        with tempfile.TemporaryDirectory(prefix='dodo-music-migration-') as directory:
            store = music_store(Path(directory) / 'music.sqlite3')
            previous = SQLiteStore(store.path, migrations=store.migrations[:5])
            with previous.transaction() as db:
                channel = db.execute("INSERT INTO channels(owner_id,name) VALUES (41,'Existing channel')").lastrowid
            with store.transaction() as db:
                self.assertEqual(db.execute('SELECT name FROM channels WHERE id=?', (channel,)).fetchone()[0], 'Existing channel')
                self.assertEqual(db.execute('SELECT count(*) FROM channel_follows').fetchone()[0], 0)
                db.execute('INSERT INTO channel_follows VALUES (?,?)', (42, channel))
            with store.transaction() as db:
                self.assertEqual(db.execute('SELECT channel_id FROM channel_follows WHERE account_id=42').fetchone()[0], channel)
                db.execute('DELETE FROM channels WHERE id=?', (channel,))
                self.assertEqual(db.execute('SELECT count(*) FROM channel_follows').fetchone()[0], 0)

    def test_isolated_music_service(self):
        if not shutil.which('ffmpeg') or not shutil.which('ffprobe'):
            self.skipTest('FFmpeg and FFprobe are required for real audio checks')
        repo = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory(prefix='dodo-music-checks-') as directory:
            root = Path(directory)
            copy_workspace(repo, root, activate=False)
            shutil.copytree(repo / 'builtin/dodomusic', root / 'services/dodomusic',
                ignore=shutil.ignore_patterns('instance', '__pycache__', '.env', '.env.*'))
            env = {k: v for k, v in os.environ.items() if not k.startswith(('DODO_', '_DODO_'))
                   and k not in {'SOURCE', 'PYTHONPATH', 'DATABASE_URL', 'UPLOAD_FOLDER'}}
            env['DODO_SECRET_KEY'] = 'isolated-music-key'
            result = subprocess.run([sys.executable, '-c', (repo / 'checks/music_http_fixture.py').read_text()],
                cwd=root, env=env, capture_output=True, text=True, timeout=90)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            print(result.stdout.strip())


if __name__ == '__main__':
    unittest.main()
