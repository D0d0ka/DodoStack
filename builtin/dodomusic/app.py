"""Dodo Music: shared identity, private media and account-owned collections."""
from contextlib import contextmanager
from functools import wraps
from pathlib import Path, PurePosixPath
import sqlite3
import time
import math
import os

from werkzeug.utils import secure_filename

from dodo.auth import can_admin
from dodo.pagination import paginate
from dodo.web import (WebApplication, abort, current_user, redirect,
    render_template, request, require_login, send_file, url_for, verify_form_token)

from .folder_progress import FolderProgress, ProgressError
from .imports import ImportQueue, youtube_id
from .media import (AUDIO_EXTENSIONS, MAX_BYTES, MediaError, copy_limited, discard,
                    media_path, message, read_lyrics, save_audio, save_cover, staging, validate_lyrics)
from .models import music_store
from .push import install as install_notifications
from .visibility import FOLLOWED, VISIBLE

app = WebApplication(__name__)
app.config['YOUTUBE_IMPORT_ALL'] = os.environ.get('DODOMUSIC_YOUTUBE_IMPORT_ALL', 'false').strip().lower() in {'true', '1', 'yes', 'on'}
app.config['MAX_CONTENT_LENGTH'] = MAX_BYTES + 14 * 1024 * 1024
store = music_store(Path(app.instance_path) / 'music.sqlite3')
MEDIA = Path(app.instance_path) / 'media'
folder_progress = FolderProgress()
notify_new_track = install_notifications(app, store)
imports = ImportQueue(store, MEDIA, on_published=notify_new_track)
app.admin_tab('Dodo Music', '/imports', endpoints=('admin_imports', 'admin_enqueue', 'admin_retry'), assets=('static',))

TRACK_SELECT = "SELECT t.*,coalesce((SELECT group_concat(ac.name, ', ') FROM track_artists ta JOIN channels ac ON ac.id=ta.channel_id WHERE ta.track_id=t.id),c.name) AS artist FROM tracks t JOIN channels c ON c.id=t.channel_id "


@app.before_request
def protect_forms():
    if current_user.is_authenticated:
        verify_form_token()


@app.after_request
def headers(response):
    response.headers['Referrer-Policy'] = 'strict-origin'
    response.headers['X-Content-Type-Options'] = 'nosniff'
    return response


@app.context_processor
def common():
    return {'audio_extensions': sorted(AUDIO_EXTENSIONS), 'can_import': can_import(request.shared_user),
            'import_list_endpoint': 'admin_imports' if request.admin_mount else 'member_imports',
            'import_enqueue_endpoint': 'admin_enqueue' if request.admin_mount else 'member_enqueue',
            'import_retry_endpoint': 'admin_retry' if request.admin_mount else 'member_retry',
            'format_time': lambda seconds: f'{int(seconds) // 60}:{int(seconds) % 60:02d}'}


def form_errors(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        try:
            return view(*args, **kwargs)
        except MediaError as error:
            return render_template('error.html', error=message(error.code)), 400
        except (OSError, sqlite3.Error):
            return render_template('error.html', error=message('storage')), 503
    return wrapped


@contextmanager
def files():
    created = []
    try:
        yield created
    except BaseException:
        discard(MEDIA, created)
        raise


def field(name, maximum, *, default='', required=False):
    value = request.form.get(name, default).strip()
    if len(value) > maximum or (required and not value) or '\x00' in value:
        abort(400)
    return value


def visibility(default='private', *, allow_followers=False):
    value = request.form.get('visibility', default)
    if value not in ({'public', 'private', 'followers'} if allow_followers else {'public', 'private'}):
        abort(400)
    return value


def uploaded_cover(created, old=None):
    image = request.files.get('cover')
    return save_cover(image.stream, MEDIA, created) if image and image.filename else old


def get_track(db, track_id, *, own=False):
    where = 't.owner_id=?' if own else VISIBLE
    track = db.execute(TRACK_SELECT + f'WHERE t.id=? AND {where}', (track_id, current_user.id)).fetchone()
    if not track:
        abort(404)
    return track


def get_playlist(db, playlist_id, *, own=False):
    where = 'owner_id=?' if own else "(visibility='public' OR owner_id=?)"
    row = db.execute(f'SELECT * FROM playlists WHERE id=? AND {where}', (playlist_id, current_user.id)).fetchone()
    if not row:
        abort(404)
    return row


def rating_counts(db,track_id):
    row=db.execute('SELECT coalesce(sum(value=1),0) AS likes,coalesce(sum(value=-1),0) AS dislikes FROM reactions WHERE track_id=?',(track_id,)).fetchone()
    return dict(row)


def packed(track):
    return dict(id=track['id'], title=track['title'], artist=track['artist'], duration=track['duration'],
        url=url_for('audio', track_id=track['id']), cover=url_for('track_cover', track_id=track['id']),
        href=url_for('track', track_id=track['id']), folder_upload=bool(track['folder_playlist_id']))


def page_tracks(db, where, args, *, join='', order='t.id DESC'):
    total = db.execute('SELECT count(*) FROM tracks t JOIN channels c ON c.id=t.channel_id ' + join + ' WHERE ' + where, args).fetchone()[0]
    paging = paginate(total, page=request.args.get('page'), per_page=24, max_per_page=24)
    rows = db.execute(TRACK_SELECT + join + ' WHERE ' + where + ' ORDER BY ' + order + ' LIMIT ? OFFSET ?',
                      (*args, paging.per_page, paging.offset)).fetchall()
    return rows, paging


@app.get('/')
@require_login
def index():
    if not request.args:
        return feed()
    library = request.args.get('view') == 'library'
    query = request.args.get('q', '').strip()
    if len(query) > 200:
        abort(400)
    where, args = ('t.owner_id=?', [current_user.id]) if library else (VISIBLE, [current_user.id])
    if query:
        where += " AND (t.title LIKE ? ESCAPE '\\' OR c.name LIKE ? ESCAPE '\\' OR EXISTS (SELECT 1 FROM track_artists ta JOIN channels ac ON ac.id=ta.channel_id WHERE ta.track_id=t.id AND ac.name LIKE ? ESCAPE '\\'))"
        pattern = '%' + query.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_') + '%'
        args += [pattern, pattern, pattern]
    with store.transaction() as db:
        tracks, paging = page_tracks(db, where, args)
        lists = db.execute("SELECT * FROM playlists WHERE (visibility='public' OR owner_id=?) AND instr(lower(title),lower(?))>0 ORDER BY id DESC LIMIT 24", (current_user.id,query)).fetchall() if query else []
        channels = db.execute("SELECT channels.*, (SELECT count(*) FROM tracks t WHERE t.visibility='public' AND (t.channel_id=channels.id OR EXISTS (SELECT 1 FROM track_artists a WHERE a.track_id=t.id AND a.channel_id=channels.id))) AS public_tracks FROM channels WHERE instr(lower(name),lower(?))>0 ORDER BY id DESC LIMIT 24", (query,)).fetchall() if query else []
    return render_template('index.html', tracks=tracks, paging=paging, playlists=lists,
        query=query, library=library, channels=channels, page_data=[packed(t) for t in tracks])


@app.get('/channel')
@require_login
def my_channel():
    with store.transaction() as db:
        channel = db.execute('SELECT * FROM channels WHERE owner_id=?', (current_user.id,)).fetchone()
    return redirect(url_for('channel', channel_id=channel['id']), 303) if channel else render_template('channel_form.html', channel=None)


@app.get('/channel/<int:channel_id>')
@require_login
def channel(channel_id):
    with store.transaction() as db:
        row = db.execute('SELECT * FROM channels WHERE id=?', (channel_id,)).fetchone()
        if not row:
            abort(404)
        tracks, paging = page_tracks(db, '(t.channel_id=? OR EXISTS (SELECT 1 FROM track_artists a WHERE a.track_id=t.id AND a.channel_id=?)) AND ' + VISIBLE, [channel_id, channel_id, current_user.id])
        lists = db.execute("SELECT * FROM playlists WHERE owner_id=? AND visibility='public' ORDER BY id DESC LIMIT 100",(row['owner_id'],)).fetchall()
        following = db.execute('SELECT 1 FROM channel_follows WHERE account_id=? AND channel_id=?',
                               (current_user.id, channel_id)).fetchone() is not None
        follower_count = db.execute('SELECT count(*) FROM channel_follows WHERE channel_id=?', (channel_id,)).fetchone()[0]
    return render_template('channel.html', channel=row, following=following, follower_count=follower_count, playlists=lists, tracks=tracks, paging=paging, page_data=[packed(t) for t in tracks])


@app.get('/following')
@require_login
def following_channels():
    with store.transaction() as db:
        total = db.execute('SELECT count(*) FROM channel_follows WHERE account_id=?', (current_user.id,)).fetchone()[0]
        paging = paginate(total, page=request.args.get('page'), per_page=24, max_per_page=24)
        channels = db.execute('''SELECT c.*,
            (SELECT count(*) FROM channel_follows cf WHERE cf.channel_id=c.id) AS follower_count
            FROM channels c JOIN channel_follows f ON f.channel_id=c.id
            WHERE f.account_id=? ORDER BY c.name COLLATE NOCASE,c.id LIMIT ? OFFSET ?''',
            (current_user.id, paging.per_page, paging.offset)).fetchall()
    return render_template('following.html', channels=channels, paging=paging)


@app.post('/channel/<int:channel_id>/follow')
@require_login
@form_errors
def channel_follow(channel_id):
    following = request.form.get('following')
    if following not in {'0', '1'}:
        abort(400)
    with store.transaction() as db:
        row = db.execute('SELECT owner_id FROM channels WHERE id=?', (channel_id,)).fetchone()
        if not row:
            abort(404)
        if row['owner_id'] == current_user.id:
            abort(400)
        if following == '1':
            db.execute('INSERT OR IGNORE INTO channel_follows(account_id,channel_id) VALUES (?,?)',
                       (current_user.id, channel_id))
        else:
            db.execute('DELETE FROM channel_follows WHERE account_id=? AND channel_id=?',
                       (current_user.id, channel_id))
    return redirect(url_for('channel', channel_id=channel_id), 303)


@app.get('/channel/edit')
@require_login
def channel_edit():
    with store.transaction() as db:
        row = db.execute('SELECT * FROM channels WHERE owner_id=?', (current_user.id,)).fetchone()
    return render_template('channel_form.html', channel=row)


@app.post('/channel/save')
@require_login
@form_errors
def channel_save():
    name, description = field('name', 120, required=True), field('description', 2000)
    with files() as created:
        cover = uploaded_cover(created)
        with store.transaction() as db:
            old = db.execute('SELECT * FROM channels WHERE owner_id=?', (current_user.id,)).fetchone()
            if old:
                db.execute('UPDATE channels SET name=?,description=?,cover=coalesce(?,cover) WHERE owner_id=?',
                           (name, description, cover, current_user.id))
                channel_id = old['id']
            else:
                channel_id = db.execute('INSERT INTO channels(owner_id,name,description,cover) VALUES (?,?,?,?)',
                                       (current_user.id, name, description, cover)).lastrowid
    if old and cover:
        discard(MEDIA, [old['cover']] if old['cover'] else [])
    return redirect(url_for('channel', channel_id=channel_id), 303)


@app.get('/upload')
@require_login
def upload():
    return render_template('track_form.html', track=None)


@app.post('/api/folder-upload')
@require_login
def folder_upload_begin():
    total = field('total', 3, required=True)
    if not total.isascii() or not total.isdigit() or not 1 <= int(total) <= 200:
        abort(400)
    try:
        return {'id': folder_progress.create(current_user.id, int(total))}
    except ProgressError as error:
        abort(error.status)


@app.get('/api/folder-upload/<upload_id>')
@require_login
def folder_upload_status(upload_id):
    try:
        return folder_progress.snapshot(current_user.id, upload_id)
    except ProgressError as error:
        abort(error.status)


@app.post('/upload/folder')
@require_login
@form_errors
def upload_folder():
    try:
        with folder_progress.processing(current_user.id, request.headers.get('X-Folder-Upload')) as report:
            return save_folder(report)
    except ProgressError as error:
        abort(error.status)


def save_folder(report):
    uploads = request.files.getlist('folder_audio')
    if not uploads or len(uploads) > 500:
        raise MediaError('invalid_folder')
    audio_files = []
    root = None
    for upload in uploads:
        path = PurePosixPath((upload.filename or '').replace('\\', '/'))
        if path.is_absolute() or len(path.parts) < 2 or '..' in path.parts or any(
                any(ord(char) < 32 for char in part) for part in path.parts):
            raise MediaError('invalid_folder')
        if root is None:
            root = path.parts[0]
        if root != path.parts[0]:
            raise MediaError('invalid_folder')
        if (path.suffix.lower() in AUDIO_EXTENSIONS
                and not path.name.startswith('._')
                and '__MACOSX' not in path.parts):
            audio_files.append((path, upload))
    if not audio_files or len(audio_files) > 200 or len(root) > 200:
        raise MediaError('invalid_folder')
    report(total=len(audio_files))
    with files() as created:
        converted = []
        total = 0
        with staging(MEDIA) as folder:
            for index, (path, upload) in enumerate(sorted(audio_files, key=lambda pair: str(pair[0]).casefold())):
                source = folder / (str(index) + path.suffix.lower())
                copy_limited(upload.stream, source, MAX_BYTES - total)
                total += source.stat().st_size
                audio, duration = save_audio(source, MEDIA, created)
                converted.append((path.stem[:200], audio, duration))
                source.unlink()
                report(completed=len(converted))
        report(state='saving')
        with store.transaction() as db:
            db.execute('INSERT INTO channels(owner_id,name) VALUES (?,?) ON CONFLICT(owner_id) DO NOTHING',
                       (current_user.id, current_user.username[:120]))
            channel_id = db.execute('SELECT id FROM channels WHERE owner_id=?', (current_user.id,)).fetchone()[0]
            playlist_id = db.execute("INSERT INTO playlists(owner_id,title,visibility,folder_upload) VALUES (?,?,'private',1)",
                                     (current_user.id, root)).lastrowid
            for position, (title, audio, duration) in enumerate(converted):
                track_id = db.execute("INSERT INTO tracks(owner_id,channel_id,title,visibility,audio,duration,folder_playlist_id) VALUES (?,?,?,'private',?,?,?)",
                    (current_user.id, channel_id, title, audio, duration, playlist_id)).lastrowid
                db.execute('INSERT INTO playlist_tracks VALUES (?,?,?)', (playlist_id, track_id, position))
    return redirect(url_for('playlist', playlist_id=playlist_id), 303)


@app.get('/track/<int:track_id>')
@require_login
def track(track_id):
    with store.transaction() as db:
        row = get_track(db, track_id)
        lists = db.execute('SELECT * FROM playlists WHERE owner_id=? AND folder_upload=0 ORDER BY title,id LIMIT 200', (current_user.id,)).fetchall()
        artists = db.execute('SELECT c.* FROM channels c JOIN track_artists a ON a.channel_id=c.id WHERE a.track_id=? ORDER BY c.id',(track_id,)).fetchall()
        reaction = db.execute('SELECT value FROM reactions WHERE account_id=? AND track_id=?',(current_user.id,track_id)).fetchone()
        counts = rating_counts(db,track_id)
    return render_template('track.html', track=row, artists=artists, counts=counts, reaction=reaction[0] if reaction else 0, playlists=lists, page_data=[packed(row)])


@app.get('/track/<int:track_id>/edit')
@require_login
def track_edit(track_id):
    with store.transaction() as db:
        row = get_track(db, track_id, own=True)
    if row['folder_playlist_id'] is not None:
        abort(403)
    return render_template('track_form.html', track=row)


@app.post('/track/save')
@require_login
@form_errors
def track_save():
    title, description = field('title', 200, required=True), field('description', 4000)
    raw_id = request.form.get('id', '')
    if raw_id and (not raw_id.isascii() or not raw_id.isdigit() or len(raw_id) > 18):
        abort(400)
    track_id = int(raw_id) if raw_id else None
    with store.transaction() as db:
        old = get_track(db, track_id, own=True) if track_id else None
    if old and old['folder_playlist_id'] is not None:
        abort(403)
    access = visibility(('followers' if old['followers_only'] else old['visibility']) if old else 'public', allow_followers=True)
    followers_only = int(access == 'followers')
    stored_access = 'private' if followers_only else access
    allow_download = int(bool(old and old['source_id']) or request.form.get('download_enabled') == '1')
    lyrics = old['lyrics'] if old else ''
    lyrics_upload = request.files.get('lyrics')
    if lyrics_upload and lyrics_upload.filename:
        lyrics = read_lyrics(lyrics_upload.stream, lyrics_upload.filename)
    elif request.form.get('remove_lyrics') == '1':
        lyrics = ''
    elif 'lyrics_text' in request.form:
        lyrics = validate_lyrics(request.form['lyrics_text'])
    with files() as created:
        cover = uploaded_cover(created, old['cover'] if old else None)
        upload = request.files.get('audio')
        audio, duration = (old['audio'], old['duration']) if old else (None, None)
        if upload and upload.filename:
            if Path(upload.filename).suffix.lower() not in AUDIO_EXTENSIONS:
                raise MediaError()
            with staging(MEDIA) as folder:
                source = folder / ('input' + Path(upload.filename).suffix.lower())
                copy_limited(upload.stream, source, MAX_BYTES)
                audio, duration = save_audio(source, MEDIA, created)
        if not audio:
            raise MediaError()
        with store.transaction() as db:
            if followers_only:
                db.execute('INSERT INTO channels(owner_id,name) VALUES (?,?) ON CONFLICT(owner_id) DO NOTHING',
                           (current_user.id, current_user.username[:120]))
            if old:
                get_track(db, track_id, own=True)
                db.execute('UPDATE tracks SET title=?,description=?,visibility=?,followers_only=?,audio=?,cover=?,duration=?,download_enabled=?,lyrics=? WHERE id=? AND owner_id=?',
                           (title, description, stored_access, followers_only, audio, cover, duration, allow_download, lyrics, track_id, current_user.id))
            else:
                db.execute('INSERT INTO channels(owner_id,name) VALUES (?,?) ON CONFLICT(owner_id) DO NOTHING',
                           (current_user.id, current_user.username[:120]))
                channel_id = db.execute('SELECT id FROM channels WHERE owner_id=?', (current_user.id,)).fetchone()[0]
                track_id = db.execute('INSERT INTO tracks(owner_id,channel_id,title,description,visibility,followers_only,audio,cover,duration,download_enabled,lyrics) '
                    'VALUES (?,?,?,?,?,?,?,?,?,?,?)', (current_user.id, channel_id, title, description, stored_access, followers_only, audio, cover, duration, allow_download, lyrics)).lastrowid
    if old:
        discard(MEDIA, [old[key] for key, new in [('audio', audio), ('cover', cover)] if old[key] and old[key] != new])
    else:
        notify_new_track(track_id)
    return redirect(url_for('track', track_id=track_id), 303)


@app.post('/track/<int:track_id>/delete')
@require_login
@form_errors
def track_delete(track_id):
    with store.transaction() as db:
        row = get_track(db, track_id, own=True)
        db.execute('DELETE FROM tracks WHERE id=? AND owner_id=?', (track_id, current_user.id))
    discard(MEDIA, [p for p in (row['audio'], row['cover']) if p])
    if row['folder_playlist_id'] is not None:
        return redirect(url_for('playlist', playlist_id=row['folder_playlist_id']), 303)
    return redirect(url_for('index', view='library'), 303)


@app.get('/playlists')
@require_login
def playlists():
    mine = True
    where = "(owner_id=? OR (visibility='public' AND id IN (SELECT playlist_id FROM saved_playlists WHERE account_id=?)))"
    with store.transaction() as db:
        total = db.execute('SELECT count(*) FROM playlists WHERE ' + where, (current_user.id,current_user.id)).fetchone()[0]
        paging = paginate(total, page=request.args.get('page'), per_page=24, max_per_page=24)
        rows = db.execute('SELECT * FROM playlists WHERE ' + where + ' ORDER BY id DESC LIMIT ? OFFSET ?',
                          (current_user.id, current_user.id, paging.per_page, paging.offset)).fetchall()
    return render_template('playlists.html', playlists=rows, paging=paging, library=mine)


@app.get('/playlist/new')
@require_login
def playlist_new():
    return render_template('playlist_form.html', playlist=None)


@app.get('/playlist/<int:playlist_id>')
@require_login
def playlist(playlist_id):
    with store.transaction() as db:
        row = get_playlist(db, playlist_id)
        tracks, paging = page_tracks(db, 'pt.playlist_id=? AND ' + VISIBLE, [playlist_id, current_user.id],
            join=' JOIN playlist_tracks pt ON pt.track_id=t.id ', order='pt.position,t.id')
    return render_template('playlist.html', playlist=row, tracks=tracks, paging=paging,
        page_data=[packed(t) for t in tracks], queue_url=url_for('playlist_queue', playlist_id=playlist_id))


@app.get('/api/playlist/<int:playlist_id>/queue')
@require_login
def playlist_queue(playlist_id):
    with store.transaction() as db:
        get_playlist(db, playlist_id)
        tracks = db.execute(TRACK_SELECT + ' JOIN playlist_tracks pt ON pt.track_id=t.id '
            'WHERE pt.playlist_id=? AND ' + VISIBLE + ' ORDER BY pt.position,t.id LIMIT 2000',
            (playlist_id, current_user.id)).fetchall()
    return {'tracks': [packed(t) for t in tracks]}


@app.get('/playlist/<int:playlist_id>/edit')
@require_login
def playlist_edit(playlist_id):
    with store.transaction() as db:
        row = get_playlist(db, playlist_id, own=True)
    if row['folder_upload']:
        abort(403)
    return render_template('playlist_form.html', playlist=row)


@app.post('/playlist/save')
@require_login
@form_errors
def playlist_save():
    title, description, access = field('title', 200, required=True), field('description', 4000), visibility()
    raw_id = request.form.get('id', '')
    if raw_id and (not raw_id.isascii() or not raw_id.isdigit() or len(raw_id) > 18):
        abort(400)
    playlist_id = int(raw_id) if raw_id else None
    with store.transaction() as db:
        old = get_playlist(db, playlist_id, own=True) if playlist_id else None
    if old and old['folder_upload']:
        abort(403)
    with files() as created:
        cover = uploaded_cover(created, old['cover'] if old else None)
        with store.transaction() as db:
            if old:
                get_playlist(db, playlist_id, own=True)
                db.execute('UPDATE playlists SET title=?,description=?,visibility=?,cover=? WHERE id=? AND owner_id=?',
                           (title, description, access, cover, playlist_id, current_user.id))
            else:
                playlist_id = db.execute('INSERT INTO playlists(owner_id,title,description,visibility,cover) VALUES (?,?,?,?,?)',
                    (current_user.id, title, description, access, cover)).lastrowid
    if old and old['cover'] and old['cover'] != cover:
        discard(MEDIA, [old['cover']])
    return redirect(url_for('playlist', playlist_id=playlist_id), 303)


@app.post('/playlist/<int:playlist_id>/delete')
@require_login
@form_errors
def playlist_delete(playlist_id):
    with store.transaction() as db:
        row = get_playlist(db, playlist_id, own=True)
        media = [p for track in db.execute('SELECT audio,cover FROM tracks WHERE folder_playlist_id=?', (playlist_id,)) for p in track if p]
        db.execute('DELETE FROM playlists WHERE id=? AND owner_id=?', (playlist_id, current_user.id))
    discard(MEDIA, media + ([row['cover']] if row['cover'] else []))
    return redirect(url_for('playlists', view='library'), 303)


@app.post('/playlist/<int:playlist_id>/track/<int:track_id>/<action>')
@require_login
@form_errors
def playlist_track(playlist_id, track_id, action):
    if action not in {'add', 'remove', 'up', 'down'}:
        abort(404)
    with store.transaction() as db:
        row = get_playlist(db, playlist_id, own=True)
        if row['folder_upload']:
            abort(403)
        if action == 'add':
            track = get_track(db, track_id)
            if track['folder_playlist_id'] is not None:
                abort(403)
            count = db.execute('SELECT count(*) FROM playlist_tracks WHERE playlist_id=?', (playlist_id,)).fetchone()[0]
            if count >= 2000:
                abort(400)
            db.execute('INSERT INTO playlist_tracks(playlist_id,track_id,position) '
                       'SELECT ?,?,coalesce(max(position),0)+1 FROM playlist_tracks WHERE playlist_id=? '
                       'ON CONFLICT(playlist_id,track_id) DO NOTHING', (playlist_id, track_id, playlist_id))
        elif action == 'remove':
            db.execute('DELETE FROM playlist_tracks WHERE playlist_id=? AND track_id=?', (playlist_id, track_id))
        else:
            items = db.execute('SELECT track_id FROM playlist_tracks WHERE playlist_id=? ORDER BY position,track_id', (playlist_id,)).fetchall()
            ids = [r[0] for r in items]
            if track_id not in ids:
                abort(404)
            start = ids.index(track_id)
            end = start + (-1 if action == 'up' else 1)
            if 0 <= end < len(ids):
                ids[start], ids[end] = ids[end], ids[start]
                db.executemany('UPDATE playlist_tracks SET position=? WHERE playlist_id=? AND track_id=?',
                               [(i, playlist_id, track) for i, track in enumerate(ids)])
    return redirect(url_for('playlist', playlist_id=playlist_id), 303)


@app.post('/track/<int:track_id>/playlist')
@require_login
def add_to_playlist(track_id):
    value = field('playlist_id', 18, required=True)
    if not value.isascii() or not value.isdigit():
        abort(400)
    return playlist_track(int(value), track_id, 'add')


def private_file(relative, mimetype):
    path = media_path(MEDIA, relative) if relative else Path(app.static_folder) / 'logo.png'
    if not path.is_file():
        abort(404)
    response = send_file(path, mimetype=mimetype if relative else 'image/png', conditional=True, etag=False, max_age=0)
    response.headers['Cache-Control'] = 'no-store'
    response.headers['Vary'] = 'Cookie'
    return response


@app.get('/media/track/<int:track_id>/audio')
@require_login
@form_errors
def audio(track_id):
    with store.transaction() as db:
        row = get_track(db, track_id)
    return private_file(row['audio'], 'audio/mp4')


@app.get('/media/track/<int:track_id>/cover')
@require_login
@form_errors
def track_cover(track_id):
    with store.transaction() as db:
        row = get_track(db, track_id)
    return private_file(row['cover'], 'image/jpeg')


@app.get('/media/playlist/<int:playlist_id>/cover')
@require_login
@form_errors
def playlist_cover(playlist_id):
    with store.transaction() as db:
        row = get_playlist(db, playlist_id)
    return private_file(row['cover'], 'image/jpeg')


@app.get('/media/channel/<int:channel_id>/cover')
@require_login
@form_errors
def channel_cover(channel_id):
    with store.transaction() as db:
        row = db.execute('SELECT cover FROM channels WHERE id=?', (channel_id,)).fetchone()
        if not row:
            abort(404)
    return private_file(row['cover'], 'image/jpeg')


def can_import(user):
    return bool(user and user.get('approved') and (
        app.config['YOUTUBE_IMPORT_ALL'] or can_admin(user, 'dodomusic')))


def import_allowed(view):
    @require_login
    @wraps(view)
    def wrapped(*args, **kwargs):
        if not can_import(request.shared_user):
            abort(403)
        return view(*args, **kwargs)
    return wrapped


def wake_imports():
    accounts = request.identity.accounts
    imports.wake(lambda account_id: can_import(accounts.account(account_id)))


@app.route('/youtube-imports', endpoint='member_imports')
@app.get('/imports')
@import_allowed
def admin_imports():
    wake_imports()
    with store.transaction() as db:
        jobs = db.execute(
            "SELECT j.*,t.id AS visible_track_id,t.title,coalesce("
            "(SELECT group_concat(ac.name, ', ') FROM track_artists ta "
            "JOIN channels ac ON ac.id=ta.channel_id WHERE ta.track_id=t.id),c.name) AS artist "
            "FROM import_jobs j LEFT JOIN tracks t ON t.id=j.track_id AND " + VISIBLE +
            " LEFT JOIN channels c ON c.id=t.channel_id " +
            ('' if can_admin(request.shared_user, 'dodomusic') else 'WHERE j.owner_id=? ') +
            'ORDER BY j.id DESC LIMIT 100',
            (current_user.id,) + (() if can_admin(request.shared_user, 'dodomusic')
                                   else (current_user.id,))).fetchall()
    return render_template('imports.html', jobs=jobs, message=message,
        states={'queued': 'Queued', 'running': 'Downloading and processing', 'done': 'Done', 'failed': 'Failed'})


@app.route('/youtube-imports', methods=('POST',), endpoint='member_enqueue')
@app.post('/imports')
@import_allowed
@form_errors
def admin_enqueue():
    video_id, access = youtube_id(field('url', 2048, required=True)), visibility('public', allow_followers=True)
    with store.transaction() as db:
        if db.execute('SELECT 1 FROM tracks WHERE source_id=?', (video_id,)).fetchone():
            raise MediaError('duplicate')
        if db.execute("SELECT count(*) FROM import_jobs WHERE state IN ('queued','running')").fetchone()[0] >= 20:
            abort(429)
        if not db.execute("SELECT 1 FROM import_jobs WHERE video_id=? AND state IN ('queued','running')", (video_id,)).fetchone():
            if access == 'followers':
                db.execute('INSERT INTO channels(owner_id,name) VALUES (?,?) ON CONFLICT(owner_id) DO NOTHING',
                           (current_user.id, current_user.username[:120]))
            db.execute('INSERT INTO import_jobs(owner_id,video_id,visibility,followers_only) VALUES (?,?,?,?)',
                       (current_user.id, video_id, 'private' if access == 'followers' else access, int(access == 'followers')))
    wake_imports()
    return redirect(url_for('admin_imports' if request.admin_mount else 'member_imports'), 303)


@app.route('/youtube-imports/<int:job_id>/retry', methods=('POST',), endpoint='member_retry')
@app.post('/imports/<int:job_id>/retry')
@import_allowed
@form_errors
def admin_retry(job_id):
    with store.transaction() as db:
        job = db.execute("SELECT * FROM import_jobs WHERE id=? AND state='failed'", (job_id,)).fetchone()
        if not job or (not can_admin(request.shared_user, 'dodomusic') and job['owner_id'] != current_user.id):
            abort(404)
        if db.execute("SELECT count(*) FROM import_jobs WHERE state IN ('queued','running')").fetchone()[0] >= 20:
            abort(429)
        if job['followers_only']:
            db.execute('INSERT INTO channels(owner_id,name) VALUES (?,?) ON CONFLICT(owner_id) DO NOTHING',
                       (current_user.id, current_user.username[:120]))
        db.execute("UPDATE import_jobs SET state='queued',code='',owner_id=? WHERE id=?", (current_user.id, job_id))
    wake_imports()
    return redirect(url_for('admin_imports' if request.admin_mount else 'member_imports'), 303)


@app.post('/track/<int:track_id>/reaction')
@require_login
def react(track_id):
    value = request.form.get('value')
    if value not in {'-1','0','1'}: abort(400)
    with store.transaction() as db:
        track = get_track(db,track_id)
        if track['folder_playlist_id'] is not None:
            abort(403)
        db.execute('DELETE FROM reactions WHERE account_id=? AND track_id=?',(current_user.id,track_id))
        if value != '0': db.execute('INSERT INTO reactions VALUES (?,?,?)',(current_user.id,track_id,int(value)))
    if request.headers.get('Accept') == 'application/json':
        with store.transaction() as db:
            counts=rating_counts(db,track_id)
        return {'value':int(value),**counts}
    return redirect(url_for('track',track_id=track_id),303)


@app.post('/playlist/<int:playlist_id>/bookmark')
@require_login
def bookmark(playlist_id):
    with store.transaction() as db:
        row=get_playlist(db,playlist_id)
        if request.form.get('action') == 'remove':
            db.execute('DELETE FROM saved_playlists WHERE account_id=? AND playlist_id=?',(current_user.id,playlist_id))
        elif row['visibility']=='public':
            db.execute('INSERT OR IGNORE INTO saved_playlists VALUES (?,?)',(current_user.id,playlist_id))
        else: abort(404)
    return redirect(url_for('playlists'),303)


@app.post('/api/progress/<int:track_id>')
@require_login
def progress(track_id):
    try: position=float(request.form.get('position','0'))
    except (ValueError,TypeError): abort(400)
    if not math.isfinite(position) or position<0: abort(400)
    with store.transaction() as db:
        track=get_track(db,track_id)
        db.execute('INSERT INTO listening VALUES (?,?,?,?) ON CONFLICT(account_id,track_id) DO UPDATE SET position=excluded.position,updated=excluded.updated',
            (current_user.id,track_id,min(position,track['duration']),time.time()))
    return {'ok':True}


@app.get('/api/resume')
@require_login
def resume():
    with store.transaction() as db:
        rows=db.execute(TRACK_SELECT+' JOIN listening l ON l.track_id=t.id WHERE l.account_id=? AND '+VISIBLE+' ORDER BY l.updated DESC LIMIT 1',(current_user.id,current_user.id)).fetchall()
        if not rows:return {'track':None}
        track=packed(rows[0])
        position=db.execute('SELECT position FROM listening WHERE account_id=? AND track_id=?',(current_user.id,rows[0]['id'])).fetchone()[0]
    return {'track':track,'position':position}


@app.get('/api/next/<int:track_id>')
@require_login
def next_track(track_id):
    with store.transaction() as db:
        current=get_track(db,track_id)
        rows=db.execute(TRACK_SELECT+" WHERE "+VISIBLE+" AND t.folder_playlist_id IS NULL AND t.id!=? AND NOT EXISTS (SELECT 1 FROM reactions r WHERE r.account_id=? AND r.track_id=t.id AND r.value=-1) ORDER BY (t.channel_id=?) DESC, coalesce((SELECT updated FROM listening l WHERE l.account_id=? AND l.track_id=t.id),0),t.id DESC LIMIT 1",
            (current_user.id,track_id,current_user.id,current['channel_id'],current_user.id)).fetchall()
    return {'track':packed(rows[0]) if rows else None}


@app.get('/feed')
@require_login
def feed():
    account=current_user.id
    with store.transaction() as db:
        def select(extra='', parameters=(), order='t.id DESC', limit=12, exclude_dislikes=True):
            return db.execute(TRACK_SELECT+" WHERE "+VISIBLE+" AND t.folder_playlist_id IS NULL "+(" AND NOT EXISTS (SELECT 1 FROM reactions r WHERE r.account_id=? AND r.track_id=t.id AND r.value=-1) " if exclude_dislikes else " ")+extra+' ORDER BY '+order+' LIMIT ?',
                ((account,account) if exclude_dislikes else (account,))+(*parameters,limit)).fetchall()
        recent=select('AND EXISTS (SELECT 1 FROM listening l WHERE l.account_id=? AND l.track_id=t.id)',(account,),
            order='(SELECT updated FROM listening l WHERE l.account_id='+str(int(account))+' AND l.track_id=t.id) DESC',exclude_dislikes=False)
        popular=select('AND EXISTS (SELECT 1 FROM play_events e WHERE e.account_id=? AND e.track_id=t.id AND e.played_at>=?)',(account,time.time()-30*86400),
            order='(SELECT count(*) FROM play_events e WHERE e.account_id='+str(int(account))+' AND e.track_id=t.id AND e.played_at>='+str(time.time()-30*86400)+') DESC,t.id DESC',exclude_dislikes=False)
        random_tracks=select(order='random()',limit=12)
        has_following = db.execute('SELECT 1 FROM channel_follows WHERE account_id=? LIMIT 1', (account,)).fetchone() is not None
        followed_tracks = select('AND ' + FOLLOWED, (account,)) if has_following else []
        # Score only visible, non-disliked playlist entries using this account's listening.
        playlists=db.execute("""WITH affinity AS (
            SELECT t.id,1+count(DISTINCT l.track_id) AS score FROM tracks t
            LEFT JOIN listening l ON l.account_id=? AND (l.track_id=t.id OR EXISTS (
              SELECT 1 FROM track_artists a JOIN track_artists b ON a.channel_id=b.channel_id WHERE a.track_id=t.id AND b.track_id=l.track_id)
              OR l.track_id IN (SELECT id FROM tracks WHERE channel_id=t.channel_id))
            WHERE """ + VISIBLE + """ AND t.folder_playlist_id IS NULL AND NOT EXISTS (SELECT 1 FROM reactions r WHERE r.account_id=? AND r.track_id=t.id AND r.value=-1)
            GROUP BY t.id
        ) SELECT p.*,sum(a.score) AS relevance FROM playlists p JOIN playlist_tracks pt ON pt.playlist_id=p.id
          JOIN affinity a ON a.id=pt.track_id WHERE p.folder_upload=0 AND (p.visibility='public' OR p.owner_id=?)
          GROUP BY p.id HAVING max(a.score)>1 ORDER BY relevance DESC,p.id DESC LIMIT 8""",(account,account,account,account)).fetchall()
    sections=[('Last listened','Your recent listens · always from the beginning',recent),('Most listened','Your most played tracks in the last 30 days',popular),('Try these','A fresh random selection on every visit',random_tracks)]
    if has_following:
        sections.insert(0, ('Following', 'Latest tracks from channels you follow', followed_tracks))
    tracks={t['id']:t for _,_,rows in sections for t in rows}
    return render_template('feed.html',sections=sections,playlists=playlists,page_data=[packed(t) for t in tracks.values()])


@app.get('/api/progress/<int:track_id>')
@require_login
def track_position(track_id):
    with store.transaction() as db:
        get_track(db,track_id)
        row=db.execute('SELECT position FROM listening WHERE account_id=? AND track_id=?',(current_user.id,track_id)).fetchone()
    return {'position':row[0] if row else 0}


@app.get('/api/reaction/<int:track_id>')
@require_login
def reaction_state(track_id):
    with store.transaction() as db:
        get_track(db,track_id)
        row=db.execute('SELECT value FROM reactions WHERE account_id=? AND track_id=?',(current_user.id,track_id)).fetchone()
        counts=rating_counts(db,track_id)
    return {'value':row[0] if row else 0,**counts}


@app.get('/liked')
@require_login
def liked_music():
    with store.transaction() as db:
        tracks,paging=page_tracks(db,VISIBLE+' AND EXISTS (SELECT 1 FROM reactions r WHERE r.account_id=? AND r.track_id=t.id AND r.value=1)',[current_user.id,current_user.id])
    return render_template('liked.html',tracks=tracks,paging=paging,page_data=[packed(t) for t in tracks],queue_url=url_for('liked_queue'))


@app.get('/api/liked/queue')
@require_login
def liked_queue():
    with store.transaction() as db:
        tracks=db.execute(TRACK_SELECT+' WHERE '+VISIBLE+' AND EXISTS (SELECT 1 FROM reactions r WHERE r.account_id=? AND r.track_id=t.id AND r.value=1) ORDER BY t.id DESC LIMIT 2000',(current_user.id,current_user.id)).fetchall()
    return {'tracks':[packed(t) for t in tracks]}


@app.get('/track/<int:track_id>/download')
@require_login
@form_errors
def download_track(track_id):
    with store.transaction() as db:
        track=get_track(db,track_id)
    if not track['download_enabled'] and not track['source_id']:
        abort(404)
    path=media_path(MEDIA,track['audio'])
    if not path.is_file(): abort(404)
    response=send_file(path,mimetype='audio/mp4',as_attachment=True,
        download_name=(secure_filename(track['title']) or 'track')+'.m4a',conditional=True,etag=False,max_age=0)
    response.headers['Cache-Control']='no-store'
    response.headers['Vary']='Cookie'
    return response


@app.post('/api/listen/<int:track_id>')
@require_login
def record_listen(track_id):
    token=request.form.get('token','')
    if len(token)!=32 or any(c not in '0123456789abcdef' for c in token): abort(400)
    try: seconds=float(request.form.get('seconds','0'))
    except (ValueError,TypeError): abort(400)
    with store.transaction() as db:
        track=get_track(db,track_id)
        if not math.isfinite(seconds) or seconds<min(30,track['duration']/2) or seconds>21600: abort(400)
        db.execute('INSERT OR IGNORE INTO play_events VALUES (?,?,?,?)',(current_user.id,track_id,token,time.time()))
    return {'ok':True}


@app.get('/api/my-playlists')
@require_login
def my_playlists_api():
    with store.transaction() as db:
        rows=db.execute('SELECT id,title FROM playlists WHERE owner_id=? AND folder_upload=0 ORDER BY title,id LIMIT 200',(current_user.id,)).fetchall()
    return {'playlists':[dict(row) for row in rows]}


def catalog_search(query, account_id, limit=12):
    """Search visible tracks without borrowing the calling service's profile."""
    with store.transaction() as db:
        rows = db.execute(TRACK_SELECT +
            "WHERE t.folder_playlist_id IS NULL AND " + VISIBLE + " "
            "AND (instr(lower(t.title),lower(?))>0 OR instr(lower(c.name),lower(?))>0 "
            "OR EXISTS (SELECT 1 FROM track_artists ta JOIN channels ac ON ac.id=ta.channel_id "
            "WHERE ta.track_id=t.id AND instr(lower(ac.name),lower(?))>0)) "
            "ORDER BY t.title,t.id LIMIT ?", (account_id, query, query, query, limit)).fetchall()
        return [dict(title=row['title'], snippet=row['artist'],
                     path=f"/track/{row['id']}", kind='music', id=row['id'], has_cover=bool(row['cover'])) for row in rows]


app.catalog_search = catalog_search


def linked_media(kind, content_id, account_id, action='stream'):
    if kind != 'track':
        abort(404)
    with store.transaction() as db:
        row = db.execute("SELECT t.audio,t.title,t.cover FROM tracks t WHERE t.id=? AND t.folder_playlist_id IS NULL AND " + VISIBLE,
                         (content_id, account_id)).fetchone()
    if not row:
        abort(404)
    if action == 'metadata':
        return dict(title=row['title'], has_cover=bool(row['cover']))
    if action == 'cover' and not row['cover']:
        abort(404)
    try:
        return private_file(row['cover'], 'image/jpeg') if action == 'cover' else private_file(row['audio'], 'audio/mp4')
    except MediaError:
        abort(404)


app.linked_media = linked_media
