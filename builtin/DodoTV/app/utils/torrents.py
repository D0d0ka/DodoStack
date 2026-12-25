"""Bounded, account-owned torrent staging. Media is saved by the normal forms."""
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath, PureWindowsPath
import re
import json
import os
import ipaddress
import shutil
from threading import Event, RLock, Thread
from time import monotonic
from uuid import uuid4

from werkzeug.datastructures import FileStorage

from .media import MediaError, VIDEO_EXTENSIONS, media_failure_message

TORRENT_BYTES = 4 * 1024 * 1024
MAX_FILES = 10000


def libtorrent():
    try:
        import libtorrent as lt
        return lt
    except ImportError:
        raise MediaError('Torrent support requires libtorrent built for this Python version. '
                         'Use Python 3.13 with the Dodo TV service requirements, or install a compatible '
                         'libtorrent build, then restart. See the Dodo TV guide.') from None


def magnet_uri(value):
    value = value.strip()
    if len(value) > 8192 or not value.startswith('magnet:?') or any(ord(c) < 32 for c in value):
        raise MediaError('Enter a valid magnet link.')
    try:
        params = libtorrent().parse_magnet_uri(value)
        # Do not let magnet web seeds or explicit peers turn this into a URL fetcher.
        params.url_seeds = []
        params.http_seeds = []
        params.peers = []
        return params
    except MediaError:
        raise
    except Exception:
        raise MediaError('Enter a valid magnet link.') from None


def video_files(info, max_size):
    """Validate the entire manifest before any payload can be written."""
    files = info.files()
    if not 0 < files.num_files() <= MAX_FILES:
        raise MediaError('The torrent has too many files or is empty.')
    videos = []
    for index in range(files.num_files()):
        name = files.file_path(index)
        path = PurePosixPath(name)
        flags = files.file_flags(index)
        if (not name or len(name) > 4096 or '\\' in name or ':' in name or '\x00' in name
                or path.is_absolute() or PureWindowsPath(name).drive
                or any(part in {'..', '.'} for part in name.split('/'))
                or (flags & files.flag_symlink) or files.symlink(index)):
            raise MediaError('The torrent contains an unsafe file path or link.')
        size = files.file_size(index)
        if size < 0:
            raise MediaError('The torrent contains an invalid file size.')
        extension = path.suffix.lower()
        # Padding is not user content. Other non-video files stay unselected.
        if not (flags & files.flag_pad_file) and extension in VIDEO_EXTENSIONS and 0 < size <= max_size:
            videos.append(dict(index=index, name=name, size=size))
    if not videos:
        raise MediaError('No supported video within the per-file upload size limit was found in this torrent.')
    return videos


class TorrentEngine:
    def __init__(self, metadata_timeout, download_timeout):
        self.lt = libtorrent()
        self.metadata_timeout = metadata_timeout
        self.download_timeout = download_timeout
        self.peers = []

    def remember_peers(self, handle, directory):
        # Carry discovered public endpoints across the otherwise independent sessions.
        peers = []
        for peer in handle.get_peer_info():
            host, port = peer.ip
            if ipaddress.ip_address(host).is_global and 0 < port < 65536:
                peers.append([host, port])
        self.peers = peers[:40] or self.peers
        path = directory / 'peers.json'
        path.write_text(json.dumps(self.peers), encoding='utf-8')
        os.chmod(path, 0o600)

    def discover(self, handle, directory):
        try:
            peers = json.loads((directory / 'peers.json').read_text())
        except (OSError, ValueError):
            peers = self.peers
        for endpoint in peers[:40]:
            try:
                host, port = endpoint
                if ipaddress.ip_address(host).is_global and type(port) is int and 0 < port < 65536:
                    handle.connect_peer((host, port))
            except (ValueError, TypeError, RuntimeError):
                continue
        handle.force_reannounce()
        handle.force_dht_announce()

    def session(self):
        return self.lt.session({
            'enable_lsd': False, 'enable_upnp': False, 'enable_natpmp': False,
            'connections_limit': 40, 'active_downloads': 1, 'active_seeds': 0,
            'max_metadata_size': TORRENT_BYTES, 'alert_queue_size': 100,
            'alert_mask': self.lt.alert.category_t.storage_notification | self.lt.alert.category_t.error_notification,
        })

    def archive(self, info, directory, index):
        path = directory / 'source.torrent'
        blob = self.lt.bencode(self.lt.create_torrent(info).generate())
        restored = self.lt.torrent_info(self.lt.bdecode(blob))
        if restored.info_hashes() != info.info_hashes():
            raise MediaError('Torrent identity could not be preserved.')
        path.write_bytes(blob)
        os.chmod(path, 0o600)

    def seed(self, directory, index):
        info = self.lt.torrent_info(str(directory / 'source.torrent'))
        video_files(info, 2**63 - 1)
        extension = Path(info.files().file_path(index)).suffix.lower()
        for i in range(info.num_files()):
            info.rename_file(i, f'file-{i}{extension if i == index else ".bin"}')
        params = self.lt.add_torrent_params()
        params.ti, params.save_path = info, str(directory)
        params.file_priorities = [4 if i == index else 0 for i in range(info.num_files())]
        params.flags |= self.lt.torrent_flags.upload_mode | self.lt.torrent_flags.override_web_seeds
        params.flags &= ~(self.lt.torrent_flags.auto_managed | self.lt.torrent_flags.paused)
        params.url_seeds, params.http_seeds = [], []
        session = self.session()
        handle = session.add_torrent(params)
        self.discover(handle, directory)
        return session, handle

    def inspect(self, source, blob, directory, cancel):
        if blob is not None:
            try:
                return self.lt.torrent_info(self.lt.bdecode(blob))
            except Exception:
                raise MediaError('The torrent file is invalid.') from None
        params = magnet_uri(source)
        params.save_path = str(directory)
        params.flags |= self.lt.torrent_flags.upload_mode | self.lt.torrent_flags.default_dont_download
        params.flags &= ~(self.lt.torrent_flags.auto_managed | self.lt.torrent_flags.paused)
        session = self.session()
        handle = session.add_torrent(params)
        try:
            deadline = monotonic() + self.metadata_timeout
            while not cancel.is_set():
                status = handle.status()
                if status.errc.value():
                    raise MediaError('Torrent metadata could not be retrieved. Check the link and try again.')
                if status.has_metadata:
                    self.remember_peers(handle, directory)
                    info = handle.torrent_file()
                    for index, tracker in enumerate(params.trackers):
                        tier = params.tracker_tiers[index] if index < len(params.tracker_tiers) else 0
                        info.add_tracker(tracker, tier)
                    return info
                if monotonic() >= deadline:
                    raise MediaError('Torrent metadata timed out. No peers may be available; try again later.')
                session.pop_alerts()
                cancel.wait(0.5)
            raise MediaError('Torrent import cancelled.')
        finally:
            session.pause()
            session.remove_torrent(handle)

    def download(self, info, index, directory, cancel, progress):
        # Internal filenames never use torrent-controlled directory names.
        extension = Path(info.files().file_path(index)).suffix.lower()
        size = info.files().file_size(index)
        for i in range(info.num_files()):
            info.rename_file(i, f'file-{i}{extension if i == index else ".bin"}')
        params = self.lt.add_torrent_params()
        params.ti = info
        params.save_path = str(directory)
        params.file_priorities = [4 if i == index else 0 for i in range(info.num_files())]
        params.flags &= ~(self.lt.torrent_flags.auto_managed | self.lt.torrent_flags.paused)
        # Ignore HTTP/web seeds; payload is obtained through BitTorrent peers.
        params.flags |= self.lt.torrent_flags.override_web_seeds
        params.url_seeds = []
        params.http_seeds = []
        session = self.session()
        handle = session.add_torrent(params)
        try:
            self.discover(handle, directory)
            deadline = monotonic() + self.download_timeout
            while not cancel.is_set():
                status = handle.status()
                if status.errc.value():
                    raise MediaError('Torrent download failed. Check peers and available disk space, then try again.')
                downloaded = min(size, handle.file_progress()[index])
                progress(downloaded, max(0, status.download_rate), max(0, status.num_peers))
                if downloaded >= size and status.is_finished:
                    self.remember_peers(handle, directory)
                    handle.pause()
                    session.pause()
                    # Completion includes verified pieces; flush files before normal media validation.
                    handle.flush_cache()
                    deadline = monotonic() + 30
                    while not cancel.is_set():
                        if any(isinstance(alert, self.lt.cache_flushed_alert) for alert in session.pop_alerts()):
                            break
                        if monotonic() >= deadline:
                            raise MediaError('Torrent storage flush timed out. Try importing again.')
                        cancel.wait(0.1)
                    if cancel.is_set():
                        raise MediaError('Torrent import cancelled.')
                    path = directory / f'file-{index}{extension}'
                    if not path.is_file() or path.is_symlink() or path.stat().st_size != size:
                        raise MediaError('The downloaded video is incomplete.')
                    return path
                if monotonic() >= deadline:
                    raise MediaError('Torrent download timed out. Try again when more peers are available.')
                session.pop_alerts()
                cancel.wait(0.5)
            raise MediaError('Torrent import cancelled.')
        finally:
            session.pause()
            session.remove_torrent(handle)


@dataclass
class TorrentJob:
    id: str
    account_id: int
    directory: Path
    created: float = field(default_factory=monotonic)
    state: str = 'metadata'
    files: list = field(default_factory=list)
    selected: int | None = None
    downloaded: int = 0
    rate: int = 0
    peers: int = 0
    error: str = ''
    path: Path | None = None
    cancel: Event = field(default_factory=Event)
    selection: Event = field(default_factory=Event)
    lock: RLock = field(default_factory=RLock)
    thread: Thread | None = None
    finished: bool = False


class TorrentManager:
    def __init__(self, app):
        self.app = app
        self.root = Path(app.config['UPLOAD_FOLDER']) / 'temp' / 'torrents'
        self.jobs = {}
        self.lock = RLock()
        self.engine_factory = TorrentEngine
        self.seed_root = Path(app.config['UPLOAD_FOLDER']) / 'torrent_seeds'
        self.seeds = {}
        self.sharing = {}

    def recover(self):
        if self.seed_root.exists():
            for directory in self.seed_root.iterdir():
                if not re.fullmatch(r'[a-f0-9]{32}', directory.name) or directory.is_symlink():
                    continue
                try:
                    record = json.loads((directory / 'sharing.json').read_text())
                    if type(record['account_id']) is not int or type(record['index']) is not int:
                        continue
                    self.seeds[directory.name] = record
                    if record.get('enabled'):
                        self.set_sharing(directory.name, record['account_id'], True)
                except Exception:
                    self.app.logger.warning('Could not restore a saved torrent sharing entry')
        # References are process-local. A restart invalidates unfinished imports.
        if self.root.exists():
            for path in self.root.iterdir():
                if re.fullmatch(r'[a-f0-9]{32}', path.name) and path.is_dir() and not path.is_symlink():
                    try:
                        shutil.rmtree(path)
                    except OSError:
                        self.app.logger.warning('Could not remove interrupted torrent staging directory')

    def cleanup(self):
        with self.lock:
            jobs = list(self.jobs.items())
        for key, job in jobs:
            if monotonic() - job.created > 24 * 3600:
                job.cancel.set()
                job.selection.set()
                if job.finished:
                    self._discard(job)

    def create(self, account_id, source, blob):
        if bool(source) == (blob is not None):
            raise MediaError('Choose a magnet link or one .torrent file.')
        if blob is not None and not 0 < len(blob) <= TORRENT_BYTES:
            raise MediaError('Upload a non-empty .torrent file of at most 4 MB.')
        engine = self.engine_factory(self.app.config['TORRENT_METADATA_TIMEOUT'],
                                     self.app.config['TORRENT_DOWNLOAD_TIMEOUT'])
        if source:
            magnet_uri(source)
        self.cleanup()
        with self.lock:
            if len(self.jobs) >= 4 or sum(j.account_id == account_id for j in self.jobs.values()) >= 2:
                raise MediaError('Too many torrent imports. Finish or discard an earlier import first.')
            key = uuid4().hex
            job = TorrentJob(key, account_id, self.root / key)
            job.directory.mkdir(parents=True)
            self.jobs[key] = job
            job.thread = Thread(target=self._run, args=(job, engine, source, blob),
                                name='dodotv-torrent', daemon=True)
            try:
                job.thread.start()
            except Exception:
                self.jobs.pop(key, None)
                shutil.rmtree(job.directory, ignore_errors=True)
                raise MediaError('The torrent worker could not start. Try again later.') from None
        return self.status(key, account_id)

    def owned(self, key, account_id):
        with self.lock:
            job = self.jobs.get(key)
        if job is None or job.account_id != account_id:
            from dodo.web import abort
            abort(404)
        return job

    def status(self, key, account_id):
        job = self.owned(key, account_id)
        with job.lock:
            selected = next((f for f in job.files if f['index'] == job.selected), None)
            return dict(id=key, state=job.state, files=job.files, selected=job.selected,
                        downloaded=job.downloaded, size=selected['size'] if selected else 0,
                        rate=job.rate, peers=job.peers, error=job.error)

    def select(self, key, account_id, index):
        job = self.owned(key, account_id)
        with job.lock:
            if job.state in {'downloading', 'ready'} and job.selected == index:
                return
            if job.state != 'selecting' or not any(f['index'] == index for f in job.files):
                raise MediaError('Choose a video from the torrent file list before downloading.')
            job.selected = index
            job.state = 'downloading'
            job.selection.set()

    def discard(self, key, account_id):
        job = self.owned(key, account_id)
        self._discard(job)

    def _discard(self, job):
        with job.lock:
            job.cancel.set()
            job.selection.set()
            job.state = 'cancelled'
            # The worker owns active session cleanup; never delete under a live writer.
            if job.finished:
                shutil.rmtree(job.directory, ignore_errors=True)
            finished = job.finished
        if finished:
            with self.lock:
                self.jobs.pop(job.id, None)

    def finish(self, key, account_id, *, seed=False):
        # Called after commit: an already discarded reference must not undo saved media.
        with self.lock:
            job = self.jobs.get(key)
        if job is not None and job.account_id == account_id:
            retained = True
            try:
                with job.lock:
                    if (job.directory / 'source.torrent').is_file():
                        record = dict(account_id=account_id, index=job.selected, enabled=False,
                                      name=next(f['name'] for f in job.files if f['index'] == job.selected))
                        self.seed_root.mkdir(parents=True, exist_ok=True)
                        destination = self.seed_root / key
                        # The download engine has closed its session before publishing ready.
                        job.directory.rename(destination)
                        with self.lock:
                            self.seeds[key] = record
                            self._save_sharing(key)
                        if seed:
                            self.set_sharing(key, account_id, True)
            except Exception:
                retained = False
                self.app.logger.warning('Could not retain or start torrent sharing job=%s', key)
            self._discard(job)
            return retained
        return True

    def _save_sharing(self, key):
        path = self.seed_root / key / 'sharing.json'
        temporary = path.with_suffix('.tmp')
        with temporary.open('w', encoding='utf-8') as stream:
            json.dump(self.seeds[key], stream)
        os.chmod(temporary, 0o600)
        os.replace(temporary, path)

    def set_sharing(self, key, account_id, enabled):
        from dodo.web import abort
        with self.lock:
            record = self.seeds.get(key)
            if record is None or record['account_id'] != account_id:
                abort(404)
            if enabled and key not in self.sharing and len(self.sharing) >= 16:
                raise MediaError('At most 16 torrents can be shared at once. Stop another torrent first.')
            previous = record['enabled']
            record['enabled'] = enabled
            try:
                self._save_sharing(key)
            except Exception:
                record['enabled'] = previous
                raise
            if enabled and key not in self.sharing:
                try:
                    engine = self.engine_factory(180, 21600)
                    self.sharing[key] = engine.seed(self.seed_root / key, record['index'])
                except Exception:
                    record['enabled'] = False
                    self._save_sharing(key)
                    raise
            if not enabled and key in self.sharing:
                session, handle = self.sharing.pop(key)
                session.pause()
                session.remove_torrent(handle)

    def shared_torrents(self, account_id):
        with self.lock:
            result = []
            for key, record in self.seeds.items():
                if record['account_id'] == account_id:
                    item = dict(record, id=key, active=key in self.sharing)
                    item.update(peers=0, known_peers=0, seeds=-1, leechers=-1, magnet='', info_hash='')
                    if item['active']:
                        status = self.sharing[key][1].status()
                        item.update(peers=status.num_peers, known_peers=status.list_peers,
                                    seeds=status.num_complete, leechers=status.num_incomplete)
                    try:
                        info = libtorrent().torrent_info(str(self.seed_root / key / 'source.torrent'))
                        item.update(magnet=libtorrent().make_magnet_uri(info),
                                    info_hash=str(info.info_hashes().v1) if info.info_hashes().has_v1() else str(info.info_hashes().v2))
                    except (MediaError, RuntimeError, OSError):
                        pass
                    result.append(item)
            return result

    def owned_seed(self, key, account_id):
        from dodo.web import abort
        record = self.seeds.get(key)
        if record is None or record['account_id'] != account_id:
            abort(404)
        return record

    def torrent_file(self, key, account_id):
        with self.lock:
            self.owned_seed(key, account_id)
            return (self.seed_root / key / 'source.torrent').read_bytes()

    def remove_seed(self, key, account_id):
        from dodo.file_access import remove_tree
        with self.lock:
            self.owned_seed(key, account_id)
            self.set_sharing(key, account_id, False)
            # set_sharing releases the last native session reference before deleting files.
            directory = self.seed_root / key
            if directory.is_symlink():
                raise MediaError('Invalid torrent storage directory.')
            remove_tree(directory)
            self.seeds.pop(key, None)

    @contextmanager
    def video(self, key, account_id):
        job = self.owned(key, account_id)
        with job.lock:
            if job.state != 'ready' or job.path is None:
                raise MediaError('Finish the torrent download before saving the video.')
            with job.path.open('rb') as stream:
                yield FileStorage(stream, filename=job.path.name)

    def _run(self, job, engine, source, blob):
        try:
            info = engine.inspect(source, blob, job.directory, job.cancel)
            files = video_files(info, self.app.config['MAX_CONTENT_LENGTH'])
            with job.lock:
                if job.cancel.is_set():
                    return
                job.files, job.state = files, 'selecting'
            if not job.selection.wait(1800):
                raise MediaError('File selection expired. Inspect the torrent again.')
            if job.cancel.is_set():
                return
            if hasattr(engine, 'archive'):
                engine.archive(info, job.directory, job.selected)
            def progress(downloaded, rate, peers):
                with job.lock:
                    job.downloaded, job.rate, job.peers = downloaded, rate, peers
            path = engine.download(info, job.selected, job.directory, job.cancel, progress)
            with job.lock:
                if not job.cancel.is_set():
                    job.path, job.state = path, 'ready'
        except Exception as exc:
            with job.lock:
                if not job.cancel.is_set():
                    job.state = 'failed'
                    job.error = str(exc) if isinstance(exc, MediaError) else media_failure_message(exc)
            if not isinstance(exc, MediaError):
                self.app.logger.error('Torrent import failed job=%s type=%s', job.id, type(exc).__name__)
        finally:
            with job.lock:
                job.finished = True
                if job.cancel.is_set() or job.state == 'failed':
                    shutil.rmtree(job.directory, ignore_errors=True)
                cancelled = job.cancel.is_set()
            if cancelled:
                with self.lock:
                    self.jobs.pop(job.id, None)


def register_torrent_routes(bp):
    from dodo.web import admin_only, current_app, jsonify, request

    @bp.get('/torrents/<key>/file')
    @admin_only
    def torrent_file(key):
        from dodo.web import send_file
        from io import BytesIO
        blob = current_app.state['torrents'].torrent_file(key, request.shared_user['id'])
        response = send_file(BytesIO(blob), mimetype='application/x-bittorrent',
                             as_attachment=True, download_name=f'{key}.torrent', conditional=False)
        response.headers['Cache-Control'] = 'no-store'
        return response

    @bp.post('/torrents/<key>/remove')
    @admin_only
    def torrent_remove(key):
        from dodo.web import flash, redirect, url_for
        if request.form.get('confirm') != 'delete-originals':
            return jsonify(error='Confirm deletion of the original torrent data.'), 400
        try:
            current_app.state['torrents'].remove_seed(key, request.shared_user['id'])
            flash('Torrent and original data removed. The imported catalog video is unchanged.', 'success')
        except (MediaError, OSError):
            flash('Could not remove all torrent data. Sharing was stopped; retry removal.', 'error')
        return redirect(url_for('admin.media'))

    @bp.post('/torrents/<key>/sharing')
    @admin_only
    def torrent_sharing(key):
        from dodo.web import flash, redirect, url_for
        if request.form.get('enabled') not in {'true', 'false'}:
            return jsonify(error='Choose whether to start or stop sharing.'), 400
        try:
            current_app.state['torrents'].set_sharing(key, request.shared_user['id'], request.form.get('enabled') == 'true')
            flash('Torrent sharing updated.', 'success')
        except (MediaError, OSError):
            flash('Could not change torrent sharing. Check the torrent dependency and storage, then retry.', 'error')
        return redirect(url_for('admin.media'))

    @bp.post('/torrents')
    @admin_only
    def torrent_create():
        try:
            uploads = request.files.getlist('torrent_file')
            if len(uploads) > 1:
                raise MediaError('Choose a magnet link or one .torrent file.')
            upload = uploads[0] if uploads else None
            if upload and not upload.filename.lower().endswith('.torrent'):
                raise MediaError('Choose a .torrent file.')
            blob = upload.stream.read(TORRENT_BYTES + 1) if upload else None
            result = current_app.state['torrents'].create(
                request.shared_user['id'], (request.form.get('magnet') or '').strip(), blob)
            return jsonify(result), 202
        except MediaError as exc:
            return jsonify(error=str(exc)), 400
        except OSError as exc:
            return jsonify(error=media_failure_message(exc)), 503

    @bp.get('/torrents/<key>')
    @admin_only
    def torrent_status(key):
        return jsonify(current_app.state['torrents'].status(key, request.shared_user['id']))

    @bp.post('/torrents/<key>/select')
    @admin_only
    def torrent_select(key):
        data = request.get_json(silent=True) or {}
        index = data.get('index') if isinstance(data, dict) else None
        if type(index) is not int:
            return jsonify(error='Choose a video file.'), 400
        try:
            current_app.state['torrents'].select(key, request.shared_user['id'], index)
        except MediaError as exc:
            return jsonify(error=str(exc)), 400
        return jsonify(current_app.state['torrents'].status(key, request.shared_user['id'])), 202

    @bp.route('/torrents/<key>', methods=['DELETE'])
    @admin_only
    def torrent_discard(key):
        current_app.state['torrents'].discard(key, request.shared_user['id'])
        return jsonify(discarded=True)
