"""Resumable episode transfers and one background media worker per service."""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
import shutil
from threading import RLock
from time import monotonic

from dodo.web import url_for
from sqlalchemy.exc import IntegrityError
from werkzeug.datastructures import FileStorage

from ..extensions import db
from ..models import EmbeddedSubtitleSource, Episode, EpisodeUpload, Season, TVShow, utcnow
from .media import (MediaError, add_frames_to_db, delete_relative, generate_frames,
                    media_failure_message, resolve_path, save_video, upload_root)
from .processing import reporting, report
from .embedded_subtitles import stage_embedded

CHUNK_BYTES = 1024 * 1024


class EpisodeUploadManager:
    def __init__(self, app):
        self.app = app
        self.lock = RLock()
        self.active = set()
        self.failures = {}
        self.progress = {}
        self.started = {}
        self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix='dodotv-media')
        self.last_cleanup = -3600

    def cleanup(self):
        """Expire disposable, abandoned transfers; never remove saved episodes."""
        with self.lock:
            if monotonic() - self.last_cleanup < 3600:
                return
            cutoff = utcnow() - timedelta(days=2)
            expired = EpisodeUpload.query.filter(
                EpisodeUpload.state.in_(['receiving', 'failed']), EpisodeUpload.created_at < cutoff).all()
            for job in expired:
                if job.id not in self.active:
                    try:
                        self.input_path(job).unlink(missing_ok=True)
                    except OSError:
                        self.app.logger.warning('Could not remove expired episode upload staging file')
                        continue
                    db.session.delete(job)
                    self.progress.pop(job.id, None)
            EpisodeUpload.query.filter(EpisodeUpload.state == 'complete',
                EpisodeUpload.created_at < utcnow() - timedelta(days=7)).delete(synchronize_session=False)
            db.session.commit()
            self.last_cleanup = monotonic()

    def recover(self):
        self.cleanup()
        jobs = [job.id for job in EpisodeUpload.query.filter(
            EpisodeUpload.state.in_(['queued', 'processing'])).order_by(EpisodeUpload.created_at).all()]
        for job_id in jobs:
            self.start(job_id)

    def input_path(self, job):
        folder = upload_root() / 'temp' / 'episode_uploads'
        return folder / f'{job.id}{job.extension}'

    def status(self, job):
        path = self.input_path(job)
        try:
            offset = path.stat().st_size
        except FileNotFoundError:
            offset = 0
        result = dict(id=job.id, state=job.state, offset=job.size if job.state == 'complete' else offset,
                    size=job.size, chunk_size=CHUNK_BYTES, error=job.error,
                    warning=job.warning, episode_id=job.episode_id)
        if job.id in self.failures:
            result.update(state='failed', error=self.failures[job.id])
        result['processing'] = dict(self.progress.get(job.id, dict(stage='preparing', percent=None)))
        if job.id in self.started:
            result['processing']['elapsed_seconds'] = max(0, monotonic() - self.started[job.id])
        if result['state'] == 'complete':
            result['processing'] = dict(stage='complete', percent=100)
        elif result['state'] == 'failed':
            result['processing'] = dict(stage='failed', percent=None)
        if job.state == 'complete' and job.episode_id:
            source = EmbeddedSubtitleSource.query.filter_by(episode_id=job.episode_id, account_id=job.account_id, trailer=False).first()
            if source is not None:
                result['embedded_subtitles'] = dict(url=url_for('admin.embedded_subtitles', source_id=source.id), tracks=source.tracks)
        return result

    def start(self, job_id):
        """Idempotent within the process; queued/processing jobs survive restarts."""
        with self.lock:
            if job_id not in self.active:
                self.failures.pop(job_id, None)
                self.active.add(job_id)
                try:
                    self.executor.submit(self.process, job_id)
                except Exception:
                    self.active.discard(job_id)
                    raise

    def process(self, job_id):
        started = monotonic()
        with self.lock:
            self.started[job_id] = started
        def update(stage, **values):
            with self.lock:
                self.progress[job_id] = dict(values, stage=stage, elapsed_seconds=monotonic() - started)
        try:
            with self.app.app_context(), reporting(update):
                self._process(job_id)
        except Exception as exc:
            # A full/read-only account disk can prevent even saving the failure state.
            with self.lock:
                self.failures[job_id] = media_failure_message(exc)
            self.app.logger.error('Episode upload state could not be saved upload=%s type=%s',
                                  job_id, type(exc).__name__)
        finally:
            with self.lock:
                self.active.discard(job_id)
                self.progress.pop(job_id, None)
                self.started.pop(job_id, None)

    def _process(self, job_id):
        job = db.session.get(EpisodeUpload, job_id)
        if job is None or job.state == 'complete':
            return
        source = self.input_path(job)
        category = f'episodes/uploads/{job.id}'
        output = resolve_path(category)
        # All files from an interrupted attempt belong to this isolated job.
        shutil.rmtree(output, ignore_errors=True)
        for folder in (upload_root() / 'generated_frames').glob(f'upload_{job.id}_*'):
            shutil.rmtree(folder, ignore_errors=True)
        new_files = []
        try:
            if not source.is_file() or source.stat().st_size != job.size:
                raise MediaError('The upload is incomplete.', code='incomplete_upload')
            job.state, job.error = 'processing', ''
            db.session.commit()
            output.mkdir(parents=True, exist_ok=True)
            with source.open('rb') as stream:
                relative, info = save_video(FileStorage(stream, filename=source.name), category, keep_embedded=True)
            new_files.append(relative)
            original = info.get('embedded_subtitles', {}).get('source_path')
            if original and original != relative:
                new_files.append(original)
            frames = []
            warning = ''
            try:
                frames = generate_frames(relative, f'upload_{job.id}')
                new_files.extend(frame['path'] for frame in frames)
            except MediaError:
                warning = 'Episode saved, but previews could not be generated. Try generating them from the episode edit page.'
            # Refresh after slow media work, then take a short write transaction.
            db.session.rollback()
            report('saving')
            job = db.session.get(EpisodeUpload, job_id)
            if job is None or db.session.get(TVShow, job.show_id) is None:
                raise MediaError('The series was removed during the upload.', code='show_removed')
            if Episode.query.filter_by(show_id=job.show_id, season_number=job.season_number, number=job.number).first():
                raise MediaError('This episode number is already used.', code='episode_conflict')
            season = Season.query.filter_by(show_id=job.show_id, number=job.season_number).first()
            if season is None:
                season = Season(show_id=job.show_id, number=job.season_number)
                db.session.add(season)
                db.session.flush()
            episode = Episode(show_id=job.show_id, season_id=season.id, season_number=season.number,
                              number=job.number, title=job.title, description='',
                              runtime=max(1, round(info['duration'])), video_path=relative,
                              published=job.published)
            db.session.add(episode)
            db.session.flush()
            stage_embedded(episode, relative, info, job.account_id, new_files, [])
            add_frames_to_db(episode, frames)
            job.state, job.episode_id, job.warning = 'complete', episode.id, warning
            db.session.commit()
        except Exception as exc:
            db.session.rollback()
            for path in new_files:
                delete_relative(path)
            shutil.rmtree(output, ignore_errors=True)
            job = db.session.get(EpisodeUpload, job_id)
            if job is not None:
                job.state = 'failed'
                if isinstance(exc, (MediaError, OSError)):
                    job.error = media_failure_message(exc)
                elif isinstance(exc, IntegrityError):
                    job.error = 'An episode number or season changed during processing. Check the series and retry.'
                else:
                    job.error = 'Video processing failed. Retry or check the server diagnostics.'
                self.app.logger.error('Episode upload failed upload=%s type=%s code=%s',
                                      job.id, type(exc).__name__, getattr(exc, 'code', 'processing'))
                db.session.commit()
            return
        # Once the episode and completion state commit together, this is disposable.
        try:
            source.unlink(missing_ok=True)
        except OSError:
            self.app.logger.warning('Could not remove completed episode upload staging file')
