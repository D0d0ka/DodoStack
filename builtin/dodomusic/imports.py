"""One durable import queue; only fixed error codes survive download failures."""
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import logging
import subprocess
import sys
from threading import Lock, Thread
import time
from urllib.parse import parse_qs, urlsplit

from .media import (MAX_BYTES, MediaError, discard, save_audio, save_cover, staging)


def youtube_id(value):
    try:
        url = urlsplit(value.strip())
        if (len(value) > 2048 or url.scheme != 'https' or url.username or url.password
                or url.port not in {None, 443} or url.fragment):
            raise ValueError
        if url.hostname == 'youtu.be':
            video = url.path.lstrip('/')
        elif url.hostname in {'music.youtube.com', 'www.youtube.com', 'youtube.com', 'm.youtube.com'} and url.path == '/watch':
            video = parse_qs(url.query).get('v', [''])[0]
        else:
            raise ValueError
        if not re.fullmatch(r'[A-Za-z0-9_-]{11}', video):
            raise ValueError
        return video
    except (ValueError, AttributeError):
        raise MediaError('invalid_url') from None


def artist_names(info):
    raw = info.get('artists') or info.get('artist') or info.get('creator') or info.get('channel') or info.get('uploader') or 'YouTube artist'
    values = raw if isinstance(raw, list) else [raw]
    names = []
    for value in values:
        for name in re.split(r'\s*(?:,|;| & | feat\.? | ft\.? | featuring | x )\s*', str(value), flags=re.I):
            name = name.strip()[:120]
            if name and name.casefold() not in {n.casefold() for n in names}:
                names.append(name)
    return names[:30] or ['YouTube artist']


def artist_key(name):
    return 'youtube:artist:' + name.lower()


def download(video_id, root, created):
    with staging(root) as folder:
        command = [sys.executable, '-m', 'yt_dlp', '--ignore-config', '--no-plugin-dirs',
            '--no-cache-dir', '--no-playlist', '--use-extractors', 'Youtube',
            '--format', 'bestaudio', '--write-info-json', '--write-thumbnail',
            '--quiet', '--no-warnings', '--no-progress', '--socket-timeout', '20',
            '--retries', '2', '--fragment-retries', '2', '--concurrent-fragments', '1',
            '--max-filesize', str(MAX_BYTES), '--match-filter', '!is_live & duration <= 21600',
            '--output', str(folder / 'source.%(ext)s'),
            '--', f'https://www.youtube.com/watch?v={video_id}']
        # Diagnostics may contain signed URLs. Never forward them to logs/status.
        with subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL) as process:
            started = time.monotonic()
            try:
                while process.poll() is None:
                    if time.monotonic() - started > 900:
                        raise MediaError('timeout')
                    if sum(p.stat().st_size for p in folder.rglob('*') if p.is_file()) > MAX_BYTES + 16 * 1024 * 1024:
                        raise MediaError('too_large')
                    time.sleep(0.25)
                if process.returncode:
                    raise MediaError('download_failed')
            finally:
                if process.poll() is None:
                    process.kill()
                process.wait()
        try:
            info_path = folder / 'source.info.json'
            if info_path.stat().st_size > 8 * 1024 * 1024:
                raise ValueError
            info = json.loads(info_path.read_text('utf-8'))
            if info.get('id') != video_id or info.get('is_live') or info.get('_type') in {'playlist', 'multi_video'}:
                raise ValueError
            audio_files = [p for p in folder.iterdir() if p.suffix.lower() in {'.m4a', '.webm', '.opus', '.ogg', '.mp3', '.mp4'}]
            if len(audio_files) != 1:
                raise ValueError
        except (OSError, ValueError, TypeError):
            raise MediaError('download_failed') from None
        audio, duration = save_audio(audio_files[0], root, created)
        cover = None
        for path in sorted(folder.iterdir()):
            if path.suffix.lower() in {'.jpg', '.jpeg', '.png', '.webp'}:
                try:
                    with path.open('rb') as stream:
                        cover = save_cover(stream, root, created)
                    break
                except MediaError:
                    continue
        artist = str(info.get('artist') or info.get('creator') or info.get('channel') or info.get('uploader') or 'YouTube artist')[:120]
        # The source channel ID is stable; never merge with an account-owned channel by name.
        channel_key = str(info.get('channel_id') or info.get('uploader_id') or artist.casefold())[:200]
        return dict(title=str(info.get('track') or info.get('title') or 'YouTube music')[:200],
                    artist=artist, artists=artist_names(info), source_key='youtube:' + channel_key,
                    audio=audio, cover=cover, duration=duration)


class ImportQueue:
    def __init__(self, store, root, *, on_published=None):
        self.store, self.root = store, Path(root)
        self.on_published = on_published
        self.lock = Lock()
        self.thread = None

    def wake(self, permitted):
        """Called on admin visits, never during import/discovery; recover interrupted work."""
        with self.lock:
            if self.thread and self.thread.is_alive():
                return
            with self.store.transaction() as db:
                db.execute("UPDATE import_jobs SET state='queued' WHERE state='running'")
                pending = db.execute("SELECT 1 FROM import_jobs WHERE state='queued' LIMIT 1").fetchone()
            if pending:
                self.thread = Thread(target=self.safe_run, args=(permitted,), name='dodomusic-import', daemon=True)
                self.thread.start()

    def safe_run(self, permitted):
        try:
            self.run(permitted)
        except Exception:
            # Database/storage outages leave durable work for the next admin visit.
            # Thread exception tracebacks must not expose downloader diagnostics.
            return

    def run(self, permitted):
        while True:
            with self.store.transaction() as db:
                job = db.execute("SELECT * FROM import_jobs WHERE state='queued' ORDER BY id LIMIT 1").fetchone()
                if not job:
                    return
                db.execute("UPDATE import_jobs SET state='running',code='' WHERE id=?", (job['id'],))
            created = []
            saved = False
            try:
                if not permitted(job['owner_id']):
                    raise MediaError('permission')
                with self.store.transaction() as db:
                    if db.execute('SELECT 1 FROM tracks WHERE source_id=?', (job['video_id'],)).fetchone():
                        raise MediaError('duplicate')
                result = download(job['video_id'], self.root, created)
                if not permitted(job['owner_id']):
                    raise MediaError('permission')
                names = result.get('artists') or [result['artist']]
                if len(names)>1:
                    result['source_key']=artist_key(names[0])
                    result['artist']=names[0]
                with self.store.transaction() as db:
                    existing = db.execute('SELECT id FROM channels WHERE source_key=?', (result['source_key'],)).fetchone()
                channel_cover = None
                if not existing and result['cover']:
                    # Independent files let a channel keep its artwork after track deletion.
                    from .media import media_path
                    with media_path(self.root, result['cover']).open('rb') as stream:
                        channel_cover = save_cover(stream, self.root, created)
                with self.store.transaction() as db:
                    db.execute('INSERT INTO channels(source_key,name,cover) VALUES (?,?,?) ON CONFLICT(source_key) DO NOTHING',
                               (result['source_key'], result['artist'], channel_cover))
                    channel = db.execute('SELECT id FROM channels WHERE source_key=?', (result['source_key'],)).fetchone()[0]
                    track = db.execute('INSERT INTO tracks(owner_id,channel_id,title,visibility,followers_only,audio,cover,duration,source_id) '
                        'VALUES (?,?,?,?,?,?,?,?,?)', (job['owner_id'], channel, result['title'], job['visibility'], job['followers_only'],
                            result['audio'], result['cover'], result['duration'], job['video_id'])).lastrowid
                    names = result.get('artists') or [result['artist']]
                    for name in names:
                        key = result['source_key'] if len(names)==1 else artist_key(name)
                        known=db.execute('SELECT source_key FROM channels WHERE owner_id IS NULL AND lower(name)=lower(?) ORDER BY id LIMIT 1',(name,)).fetchone()
                        if known: key=known[0]
                        db.execute('INSERT INTO channels(source_key,name) VALUES (?,?) ON CONFLICT(source_key) DO NOTHING', (key,name))
                        artist_id = db.execute('SELECT id FROM channels WHERE source_key=?',(key,)).fetchone()[0]
                        db.execute('INSERT OR IGNORE INTO track_artists VALUES (?,?)',(track,artist_id))
                    db.execute('UPDATE tracks SET channel_id=? WHERE id=?', (db.execute('SELECT channel_id FROM track_artists WHERE track_id=? ORDER BY channel_id LIMIT 1',(track,)).fetchone()[0],track))
                    db.execute("UPDATE import_jobs SET state='done',track_id=? WHERE id=?", (track, job['id']))
                saved = True
            except Exception as error:
                code = error.code if isinstance(error, MediaError) else 'duplicate' if isinstance(error, sqlite3.IntegrityError) else 'storage'
                with self.store.transaction() as db:
                    db.execute("UPDATE import_jobs SET state='failed',code=? WHERE id=?", (code, job['id']))
            finally:
                if not saved:
                    discard(self.root, created)
            if saved and self.on_published is not None:
                try:
                    self.on_published(track)
                except Exception:
                    logging.getLogger(__name__).warning('Could not enqueue music notification')
