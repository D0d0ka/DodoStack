"""Consent to extract embedded text subtitles from a retained local video."""
import io
import subprocess
from collections.abc import Mapping
from tempfile import TemporaryDirectory
from pathlib import Path
from time import monotonic

from dodo.web import abort, admin_only, current_app, flash, jsonify, redirect, request, url_for
from werkzeug.datastructures import FileStorage

from ..extensions import db
from ..models import EmbeddedSubtitleSource, Episode, Movie, Subtitle, TrailerSubtitle, TVShow
from .media import MediaError, delete_relative, resolve_path, save_subtitle, upload_root


def discard_pending(owner, old_files, *, trailer=False):
    for source in list(owner.embedded_sources):
        if source.trailer != trailer or (isinstance(owner, TVShow) and source.episode_id):
            continue
        if source.source_path and source.source_path != source.video_path:
            old_files.append(source.source_path)
        db.session.delete(source)


def stage_embedded(owner, relative, info, account_id, new_files, old_files, *, trailer=False):
    """Keep the source and consent record in the video's existing transaction."""
    embedded = info.get('embedded_subtitles')
    if not embedded:
        discard_pending(owner, old_files, trailer=trailer)
        return
    source_path = embedded['source_path']
    if source_path and source_path != relative:
        new_files.append(source_path)
    discard_pending(owner, old_files, trailer=trailer)
    source = EmbeddedSubtitleSource(account_id=account_id, video_path=relative,
                                    source_path=source_path, tracks=embedded['tracks'], trailer=trailer)
    if isinstance(owner, Movie):
        source.movie = owner
    elif isinstance(owner, Episode):
        source.episode = owner
        source.show_id = owner.show_id
    else:
        source.show = owner
    db.session.add(source)


def pending_embedded(owner):
    if owner is None:
        return []
    return [s for s in owner.embedded_sources if s.account_id == request.shared_user['id']]


def source_owner(source):
    return source.movie or source.episode or source.show


def extract_tracks(source_path, tracks, new_files):
    """Explicit stream mapping, local protocols, bounded output and total runtime."""
    source = resolve_path(source_path)
    if source is None or not source.is_file():
        raise MediaError('The original video is missing. Upload it again to extract its subtitles.')
    result = []
    limit = current_app.config['MAX_SUBTITLE_MB'] * 1024 * 1024
    deadline = monotonic() + 120
    with TemporaryDirectory(prefix='embedded-subtitles-', dir=upload_root() / 'temp') as folder:
        for track in tracks:
            output = Path(folder) / 'track.vtt'
            output.unlink(missing_ok=True)
            command = [current_app.config.get('FFMPEG_BINARY', 'ffmpeg'),
                       '-nostdin', '-hide_banner', '-loglevel', 'error',
                       '-protocol_whitelist', 'file,pipe', '-i', str(source),
                       '-map', f"0:{int(track['index'])}", '-vn', '-an', '-c:s', 'webvtt',
                       '-fs', str(limit + 1), '-f', 'webvtt', str(output)]
            try:
                timeout = max(0.1, min(60, deadline - monotonic()))
                if monotonic() >= deadline:
                    raise MediaError('Subtitle extraction timed out. Try selecting fewer tracks.')
                completed = subprocess.run(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                           timeout=timeout)
            except subprocess.TimeoutExpired as exc:
                raise MediaError('Subtitle extraction timed out. Try selecting fewer tracks.') from exc
            except OSError as exc:
                raise MediaError('Could not extract subtitles. Check FFmpeg and available disk space.') from exc
            if completed.returncode or not output.is_file():
                raise MediaError('Could not extract a subtitle track. Try another track or upload a subtitle file.')
            if output.stat().st_size > limit:
                raise MediaError('An embedded subtitle track exceeds the subtitle size limit.')
            relative = save_subtitle(FileStorage(io.BytesIO(output.read_bytes()), filename='track.vtt'))
            new_files.append(relative)
            result.append(dict(language=track['language'], label=track['label'], file_path=relative,
                               is_default=track['default']))
    return result


def register_embedded_routes(bp):
    @bp.post('/embedded-subtitles/<source_id>')
    @admin_only
    def embedded_subtitles(source_id):
        source = db.session.get(EmbeddedSubtitleSource, source_id)
        if source is None or source.account_id != request.shared_user['id']:
            abort(404)
        owner = source_owner(source)
        if owner is None:
            abort(404)
        model = type(owner)
        owner_id = owner.id
        field = 'trailer_path' if source.trailer else 'video_path'
        video_path, original = source.video_path, source.source_path
        if getattr(owner, field) != video_path:
            abort(409)
        endpoint, key = ('admin.movie_edit', 'movie_id') if isinstance(owner, Movie) else (
            ('admin.episode_edit', 'episode_id') if isinstance(owner, Episode) else ('admin.show_edit', 'show_id'))
        destination = url_for(endpoint, **{key: owner.id})
        data = request.get_json(silent=True) if request.is_json else request.form
        data = data or {}
        if not isinstance(data, Mapping):
            abort(400)
        action = data.get('action')
        if not isinstance(action, str) or action not in {'extract', 'skip'}:
            abort(400)
        selected = data.get('tracks', []) if request.is_json else request.form.getlist('track')
        if not isinstance(selected, list) or len(selected) > 32:
            abort(400)
        if any(type(i) not in (int, str) or not str(i).isascii() or not str(i).isdigit()
               or len(str(i)) > 10 for i in selected):
            abort(400)
        indices = {int(i) for i in selected}
        tracks = [t for t in source.tracks if t['supported'] and t['index'] in indices]
        trailer = source.trailer
        # Close the read transaction while FFmpeg is working.
        db.session.rollback()
        new_files = []
        try:
            if action == 'extract' and not tracks:
                raise MediaError('Select at least one supported subtitle track.')
            imported = extract_tracks(original, tracks, new_files) if action == 'extract' else []
            # Claim once and recheck the video in the same write transaction. Concurrent
            # confirmations or replacements must never attach stale/duplicate subtitles.
            current_video = db.session.query(model.id).filter(model.id == owner_id,
                                                              getattr(model, field) == video_path).exists()
            claimed = EmbeddedSubtitleSource.query.filter(
                EmbeddedSubtitleSource.id == source_id, current_video).delete(synchronize_session=False)
            if claimed != 1:
                db.session.rollback()
                for path in new_files:
                    delete_relative(path)
                abort(409)
            owner = db.session.get(model, owner_id)
            existing = owner.trailer_subtitles if trailer else owner.subtitles
            has_default = any(t.is_default for t in existing)
            for track in imported:
                track['is_default'] = bool(track['is_default'] and not has_default)
                has_default |= track['is_default']
                existing.append((TrailerSubtitle if trailer else Subtitle)(**track))
            db.session.commit()
        except Exception as exc:
            db.session.rollback()
            for path in new_files:
                delete_relative(path)
            if not isinstance(exc, (MediaError, OSError)):
                raise
            message = str(exc) if isinstance(exc, MediaError) else 'Could not save subtitles. Check available disk space.'
            if request.is_json:
                return jsonify(error=message), 400
            flash(message, 'error')
            return redirect(destination)
        if original and original != video_path:
            delete_relative(original)
        message = f'{len(imported)} embedded subtitle track(s) added.' if imported else 'Embedded subtitles skipped.'
        if request.is_json:
            return jsonify(message=message)
        flash(message, 'success')
        return redirect(destination)
