"""Small authenticated requests for resumable episode uploads."""
from datetime import timedelta
from pathlib import Path
import re
import os
import errno

from dodo.web import abort, admin_only, current_app, jsonify, request

from ..extensions import db
from ..models import Episode, EpisodeUpload, TVShow, utcnow
from ..utils.episode_uploads import CHUNK_BYTES
from ..utils.media import VIDEO_EXTENSIONS, media_failure_message


def register_upload_routes(bp):
    @bp.post('/uploads/progress')
    @admin_only
    def processing_progress_create():
        key = current_app.state['processing_progress'].create(request.shared_user['id'])
        return jsonify(id=key), 201

    @bp.get('/uploads/progress/<key>')
    @admin_only
    def processing_progress_status(key):
        return jsonify(current_app.state['processing_progress'].status(key, request.shared_user['id']))

    def manager():
        return current_app.state['episode_uploads']

    def owned_job(show_id, job_id):
        job = db.session.get(EpisodeUpload, job_id)
        if job is None or job.show_id != show_id or job.account_id != request.shared_user['id']:
            abort(404)
        return job

    @bp.post('/shows/<int:show_id>/uploads')
    @admin_only
    def episode_upload_create(show_id):
        if db.session.get(TVShow, show_id) is None:
            abort(404)
        data = request.get_json(silent=True) or {}
        try:
            job_id = data['id']
            if not isinstance(job_id, str) or not re.fullmatch(r'[a-f0-9]{32}', job_id):
                raise ValueError
            season, number, size = int(data['season']), int(data['number']), int(data['size'])
            title = data['title'].strip()
            extension = Path(data['filename']).suffix.lower()
            if not 0 <= season <= 99 or not 1 <= number <= 999 or not 1 <= len(title) <= 255:
                raise ValueError
            if extension not in VIDEO_EXTENSIONS or not 0 < size <= current_app.config['MAX_CONTENT_LENGTH']:
                raise ValueError
        except (KeyError, ValueError, TypeError, AttributeError, OverflowError):
            return jsonify(error='Check the season, episode, title, video format and per-file upload size.'), 400
        with manager().lock:
            manager().cleanup()
            existing = db.session.get(EpisodeUpload, job_id)
            if existing is not None:
                job = owned_job(show_id, job_id)
                if (job.season_number, job.number, job.title, job.size, job.extension, job.published) != (
                        season, number, title, size, extension, bool(data.get('publish'))):
                    return jsonify(error='This upload belongs to different episode details.'), 409
                return jsonify(manager().status(job))
            if Episode.query.filter_by(show_id=show_id, season_number=season, number=number).first():
                return jsonify(error='An episode with this season and number already exists.'), 409
            # Bound unfinished uploads without discarding resumable staging files.
            pending = EpisodeUpload.query.filter(EpisodeUpload.account_id == request.shared_user['id'],
                EpisodeUpload.state.in_(['receiving', 'queued', 'processing', 'failed']),
                EpisodeUpload.created_at > utcnow() - timedelta(days=2)).count()
            if pending >= 20:
                return jsonify(error='Too many unfinished uploads. Finish or discard an earlier upload first.'), 429
            job = EpisodeUpload(id=job_id, account_id=request.shared_user['id'], show_id=show_id,
                                season_number=season, number=number, title=title, extension=extension,
                                size=size, published=bool(data.get('publish')))
            db.session.add(job)
            db.session.commit()
            return jsonify(manager().status(job)), 201

    @bp.get('/shows/<int:show_id>/uploads/<job_id>')
    @admin_only
    def episode_upload_status(show_id, job_id):
        with manager().lock:
            job = owned_job(show_id, job_id)
            result = manager().status(job)
            return jsonify(result)

    @bp.route('/shows/<int:show_id>/uploads/<job_id>', methods=['PUT'])
    @admin_only
    def episode_upload_chunk(show_id, job_id):
        if request.content_length is None or not 0 < request.content_length <= CHUNK_BYTES:
            return jsonify(error='Send a video chunk of at most 1 MB.'), 413
        try:
            offset = int(request.headers.get('Upload-Offset', '-1'))
        except ValueError:
            return jsonify(error='Invalid upload offset.'), 400
        with manager().lock:
            job = owned_job(show_id, job_id)
            if job.state != 'receiving':
                return jsonify(error='This upload is no longer receiving data.'), 409
            status = manager().status(job)
            if offset != status['offset']:
                return jsonify(dict(status, error='Resume at the current server offset.')), 409
            if offset + request.content_length > job.size:
                return jsonify(error='The chunk exceeds the declared file size.'), 400
            path = manager().input_path(job)
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                # Roll back a partially written chunk if the connection breaks.
                with path.open('r+b' if path.exists() else 'w+b', buffering=0) as stream:
                    stream.seek(offset)
                    try:
                        remaining = request.content_length
                        while remaining:
                            chunk = request.stream.read(min(64 * 1024, remaining))
                            if not chunk:
                                raise OSError('Incomplete chunk')
                            pending = memoryview(chunk)
                            while pending:
                                written = stream.write(pending)
                                if not written:
                                    raise OSError(errno.ENOSPC, 'Chunk write failed')
                                pending = pending[written:]
                            remaining -= len(chunk)
                        stream.flush()
                        os.fsync(stream.fileno())
                    except Exception:
                        stream.truncate(offset)
                        raise
            except OSError as exc:
                return jsonify(error=media_failure_message(exc)), 503
            return jsonify(manager().status(job))

    @bp.post('/shows/<int:show_id>/uploads/<job_id>/process')
    @admin_only
    def episode_upload_process(show_id, job_id):
        with manager().lock:
            job = owned_job(show_id, job_id)
            if job.state == 'complete':
                return jsonify(manager().status(job))
            if manager().status(job)['offset'] != job.size:
                return jsonify(error='The video has not finished uploading.'), 409
            job.state, job.error = 'queued', ''
            db.session.commit()
            manager().start(job.id)
            return jsonify(manager().status(job)), 202

    @bp.route('/shows/<int:show_id>/uploads/<job_id>', methods=['DELETE'])
    @admin_only
    def episode_upload_discard(show_id, job_id):
        with manager().lock:
            job = owned_job(show_id, job_id)
            if job.state in {'queued', 'processing'}:
                return jsonify(error='Wait for video processing to finish first.'), 409
            manager().input_path(job).unlink(missing_ok=True)
            manager().failures.pop(job.id, None)
            manager().progress.pop(job.id, None)
            db.session.delete(job)
            db.session.commit()
            return jsonify(discarded=True)
