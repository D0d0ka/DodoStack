"""Offline DodoTV orphan-media and expired-transfer cleanup; no application startup."""
from datetime import datetime, timezone
import os
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError
from dodo.cleanup import database, main, references

BASE = Path(__file__).resolve().parent
FIELDS = {'movies': ('video_path', 'trailer_path', 'poster_path'),
          'tv_shows': ('poster_path', 'trailer_path'),
          'episodes': ('video_path', 'thumbnail_path'), 'subtitles': ('file_path',),
          'trailer_subtitles': ('file_path',), 'media_assets': ('path',),
          'embedded_subtitle_sources': ('source_path',)}


def paths(base=BASE):
    # Match server.py's root .env, then Config's service .env (neither overrides).
    load_dotenv(ROOT / '.env')
    load_dotenv(base / '.env')
    config = os.environ
    try:
        url = make_url(config.get('DATABASE_URL') or f'sqlite:///{base / "instance" / "dodotv.db"}')
    except ArgumentError:
        raise ValueError('Invalid DodoTV database configuration') from None
    if not url.drivername.startswith('sqlite') or url.database in (None, '', ':memory:') or url.query:
        raise ValueError('Cleanup requires a file-based SQLite database without URI options')
    db_path = base / 'instance' / url.database
    # Config resolves relative UPLOAD_FOLDER against the caller's working directory.
    upload = Path(config.get('UPLOAD_FOLDER') or base / 'uploads').absolute()
    return db_path, upload


def cleanup(context, *, db_path=None, upload=None):
    if db_path is None or upload is None:
        db_path, upload = paths()
    with database(db_path, context) as db:
        if db is None:
            return
        fields = dict(FIELDS)
        # Older installations have no pending sources until their next startup.
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='embedded_subtitle_sources'").fetchone():
            fields.pop('embedded_subtitle_sources')
        keep = references(db, fields, context)
        with context.progress('Reading upload jobs'):
            jobs = list(db.execute('SELECT id, extension, state, created_at FROM episode_uploads'))
        protected = []
        expired = []
        for job in jobs:
            context.check_cancel()
            job_id, extension = job['id'], job['extension']
            if not re.fullmatch(r'[a-f0-9]{32}', job_id) or not re.fullmatch(r'\.[a-z0-9]{1,7}', extension):
                raise ValueError('Unsupported upload metadata; no cleanup performed')
            try:
                created_at = datetime.fromisoformat(job['created_at'])
            except (TypeError, ValueError):
                raise ValueError('Invalid upload creation time; no cleanup performed') from None
            if created_at.tzinfo is None:
                created_at = created_at.replace(tzinfo=timezone.utc)
            created = created_at.timestamp()
            stale = created < context.cutoff
            category = f'episodes/uploads/{job_id}'
            frame_prefix = f'upload_{job_id}_'
            staging = f'temp/episode_uploads/{job_id}{extension}'
            if job['state'] in {'receiving', 'queued', 'processing', 'failed'} and (
                    not stale or job['state'] in {'queued', 'processing'}):
                protected.extend([category, staging])
                # Preview folders have a generated suffix, not a single fixed name.
                for folder in (Path(upload) / 'generated_frames').glob(frame_prefix + '*'):
                    protected.append('generated_frames/' + folder.name)
            elif job['state'] in {'receiving', 'failed'} and stale:
                expired.append(job)
            elif job['state'] == 'complete':
                # Only inputs are disposable; successful episode paths remain in keep.
                if created < context.now - 7 * 86400:
                    expired.append(job)
            else:
                # Future job states must not silently become disposable.
                raise ValueError('Unknown upload state; no cleanup performed')
        context.sweep(upload, keep, ('movies', 'shows', 'episodes', 'trailers',
                      'thumbnails', 'generated_frames', 'subtitles', 'temp'), protected)
        for job in expired:
            context.check_cancel()
            source = Path(upload) / 'temp' / 'episode_uploads' / (job['id'] + job['extension'])
            # Retain metadata if a recent file was deliberately left for the grace period.
            if source.exists() and source.absolute() not in context.removed:
                continue
            context.rows += 1
            if context.apply:
                db.execute('DELETE FROM episode_uploads WHERE id=?', (job['id'],))


if __name__ == '__main__':
    raise SystemExit(main(cleanup, 'DodoTV cleanup'))
