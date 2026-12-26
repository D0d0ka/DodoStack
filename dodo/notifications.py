"""Opt-in Web Push for host-routed services. See .md/notifications.md for integration."""
import base64
from contextlib import closing
import hashlib
import heapq
import itertools
import ipaddress
import json
import logging
from pathlib import Path
from queue import Empty, Full, Queue
import re
from threading import BoundedSemaphore, Event, Thread
import time
from urllib.parse import urlsplit

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from .federation import PublicHTTPS

log = logging.getLogger(__name__)
PREFIX = '/_push/'
ASSETS = Path(__file__).with_name('notification_assets')
MAX_DEVICES = 10
TTL = 300
TEST_COOLDOWN = 60
PROJECT_CONTACT = 'https://github.com/D0d0ka/DodoStack'


def vapid_subject(workspace_url, configured=''):
    """Apple rejects localhost VAPID contacts, even for valid local subscriptions."""
    if configured:
        value = configured.strip()
    else:
        host = urlsplit(workspace_url).hostname or ''
        local = host == 'localhost' or host.endswith(('.localhost', '.local'))
        try:
            local = local or not ipaddress.ip_address(host).is_global
        except ValueError:
            pass
        value = PROJECT_CONTACT if local else workspace_url.rstrip('/')
    if len(value) > 512 or any(ord(char) < 33 or ord(char) > 126 for char in value):
        raise ValueError('Invalid Web Push contact.')
    if re.fullmatch(r'mailto:[^@\s]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,63}', value):
        return value
    parsed = urlsplit(value)
    if (parsed.scheme != 'https' or not parsed.hostname or parsed.username or parsed.password
            or parsed.fragment or parsed.hostname == 'localhost' or parsed.hostname.endswith(('.localhost', '.local'))):
        raise ValueError('Use a public HTTPS URL or mailto address for Web Push contact.')
    if parsed.port is not None and not 1 <= parsed.port <= 65535:
        raise ValueError('Invalid Web Push contact port.')
    return value


def encode(value):
    return base64.urlsafe_b64encode(value).rstrip(b'=').decode('ascii')


def decode(value, length):
    if not isinstance(value, str) or not re.fullmatch(r'[A-Za-z0-9_-]+={0,2}', value):
        raise ValueError('Invalid subscription key.')
    raw = base64.urlsafe_b64decode(value + '=' * (-len(value) % 4))
    if len(raw) != length:
        raise ValueError('Invalid subscription key.')
    return raw


def endpoint_url(value):
    if not isinstance(value, str) or len(value) > 2048 or any(ord(c) < 33 or ord(c) > 126 for c in value):
        raise ValueError('Invalid push endpoint.')
    parsed = urlsplit(value)
    if (parsed.scheme != 'https' or not parsed.hostname or parsed.username or parsed.password
            or parsed.fragment or parsed.port not in {None, 443}
            or not re.fullmatch(r'[a-zA-Z0-9.-]+', parsed.hostname)):
        raise ValueError('Use an HTTPS push endpoint on port 443.')
    return parsed


def subscription(value):
    if not isinstance(value, dict):
        raise ValueError('Invalid subscription.')
    endpoint = value.get('endpoint')
    endpoint_url(endpoint)
    keys = value.get('keys')
    if not isinstance(keys, dict):
        raise ValueError('Invalid subscription keys.')
    public = decode(keys.get('p256dh'), 65)
    ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), public)
    auth = decode(keys.get('auth'), 16)
    return {'endpoint': endpoint, 'keys': {'p256dh': encode(public), 'auth': encode(auth)}}


class PinnedSession:
    """pywebpush transport: public-IP-pinned TLS, no proxies or redirects."""
    def post(self, url, data=None, headers=None, timeout=None, **kwargs):
        from requests import Response
        destination = endpoint_url(url)
        connection = PublicHTTPS(destination.hostname, timeout=5)
        connection.deadline = time.monotonic() + 10
        try:
            connection.request('POST', destination.path + ('?' + destination.query if destination.query else ''),
                               body=data, headers=headers or {})
            reply = connection.getresponse()
            response = Response()
            response.status_code = reply.status
            # Do not retain provider response text (which can echo credentials).
            response._content = b''
            return response
        finally:
            connection.close()


def send_webpush(info, payload, private_key, subject):
    from pywebpush import webpush
    from py_vapid import Vapid
    # py-vapid's contact regex rejects valid HTTPS paths/ports. Validate the URI
    # ourselves; its VAPID signing, audience and expiry handling stay in place.
    subject = vapid_subject('', subject)
    vapid = Vapid.from_string(private_key)
    vapid.conf['no-strict'] = True
    return webpush(subscription_info=info, data=json.dumps(payload),
                   vapid_private_key=vapid, vapid_claims={'sub': subject},
                   ttl=TTL, timeout=5, requests_session=PinnedSession())


class PushNotifications:
    """Shared storage and a bounded best-effort sender; no network on request threads."""
    def __init__(self, accounts, resolve_identity, *, sender=send_webpush, subject=''):
        self.accounts, self.resolve_identity, self.sender = accounts, resolve_identity, sender
        self.subject = vapid_subject('', subject) if subject else ''
        self.queue = Queue(maxsize=256)
        self.slots = BoundedSemaphore(256)
        self.stopped = Event()
        self.thread = None
        with closing(accounts.connect()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            db.execute('''CREATE TABLE IF NOT EXISTS push_keys (
                id INTEGER PRIMARY KEY CHECK(id=1), private_key TEXT NOT NULL)''')
            db.execute('''CREATE TABLE IF NOT EXISTS push_subscriptions (
                endpoint TEXT PRIMARY KEY, account_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                service TEXT NOT NULL, origin TEXT NOT NULL, subscription TEXT NOT NULL,
                session_version INTEGER NOT NULL, created INTEGER NOT NULL,
                visible_until INTEGER NOT NULL DEFAULT 0)''')
            columns = {row[1] for row in db.execute('PRAGMA table_info(push_subscriptions)')}
            for name, declaration in (('last_result', "TEXT NOT NULL DEFAULT 'never'"),
                                      ('last_attempt', 'INTEGER NOT NULL DEFAULT 0'),
                                      ('last_test', 'INTEGER NOT NULL DEFAULT 0')):
                if name not in columns:
                    db.execute(f'ALTER TABLE push_subscriptions ADD COLUMN {name} {declaration}')
            db.execute('CREATE INDEX IF NOT EXISTS push_recipient ON push_subscriptions(account_id,service,origin)')
            row = db.execute('SELECT private_key FROM push_keys WHERE id=1').fetchone()
            if row is None:
                key = ec.generate_private_key(ec.SECP256R1())
                private = encode(key.private_bytes(serialization.Encoding.DER,
                    serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
                db.execute('INSERT INTO push_keys VALUES (1,?)', (private,))
            else:
                private = row[0]
        self.private_key = private
        key = serialization.load_der_private_key(base64.urlsafe_b64decode(private + '=' * (-len(private) % 4)), None)
        self.public_key = encode(key.public_key().public_bytes(serialization.Encoding.X962,
                                                             serialization.PublicFormat.UncompressedPoint))

    def start(self):
        if self.thread is None:
            self.thread = Thread(target=self._run, name='dodo-push', daemon=True)
            self.thread.start()

    def stop(self):
        self.stopped.set()
        if self.thread:
            self.thread.join(timeout=1)

    def save(self, account_id, service, origin, info):
        info = subscription(info)
        with closing(self.accounts.connect()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            version = self.accounts.session_version(account_id)
            db.execute('DELETE FROM push_subscriptions WHERE account_id=? AND session_version!=?',
                       (account_id, version))
            count = db.execute('SELECT count(*) FROM push_subscriptions WHERE account_id=? AND service=? '
                               'AND endpoint!=?', (account_id, service, info['endpoint'])).fetchone()[0]
            if count >= MAX_DEVICES:
                raise ValueError('Too many notification devices. Disable another device first.')
            # Only an explicit user enable action may transfer a browser to another account.
            db.execute('INSERT OR REPLACE INTO push_subscriptions '
                       '(endpoint,account_id,service,origin,subscription,session_version,created) VALUES (?,?,?,?,?,?,?)',
                       (info['endpoint'], account_id, service, origin, json.dumps(info),
                        version, int(time.time())))

    def remove(self, account_id, service, origin, endpoint):
        with closing(self.accounts.connect()) as db, db:
            db.execute('DELETE FROM push_subscriptions WHERE account_id=? AND service=? AND origin=? AND endpoint=?',
                       (account_id, service, origin, endpoint))

    def enabled(self, account_id, service, origin, endpoint):
        with closing(self.accounts.connect()) as db:
            row = db.execute('SELECT session_version FROM push_subscriptions WHERE account_id=? AND service=? '
                             'AND origin=? AND endpoint=?', (account_id, service, origin, endpoint)).fetchone()
        return bool(row and row[0] == self.accounts.session_version(account_id))

    def presence(self, account_id, service, origin, endpoint, active):
        with closing(self.accounts.connect()) as db, db:
            db.execute('UPDATE push_subscriptions SET visible_until=? WHERE account_id=? AND service=? '
                       'AND origin=? AND endpoint=?',
                       (int(time.time()) + 20 if active else 0, account_id, service, origin, endpoint))

    def status(self, account_id, service, origin, endpoint):
        with closing(self.accounts.connect()) as db:
            row = db.execute('SELECT session_version,last_result,last_attempt,last_test FROM push_subscriptions '
                             'WHERE account_id=? AND service=? AND origin=? AND endpoint=?',
                             (account_id, service, origin, endpoint)).fetchone()
        enabled = bool(row and row['session_version'] == self.accounts.session_version(account_id))
        return {'enabled': enabled, 'last_result': row['last_result'] if enabled else 'never',
                'last_attempt': row['last_attempt'] if enabled else 0}

    def test(self, account_id, service, origin, endpoint):
        """Send only to the requesting account's current opted-in browser."""
        if not self.slots.acquire(blocking=False):
            return 'queue_full'
        queued = False
        try:
            with closing(self.accounts.connect()) as db, db:
                db.execute('BEGIN IMMEDIATE')
                row = db.execute('SELECT session_version,last_test FROM push_subscriptions '
                                 'WHERE account_id=? AND service=? AND origin=? AND endpoint=?',
                                 (account_id, service, origin, endpoint)).fetchone()
                if not row or row['session_version'] != self.accounts.session_version(account_id):
                    return 'disabled'
                now = int(time.time())
                if now - row['last_test'] < TEST_COOLDOWN:
                    return 'cooldown'
                db.execute("UPDATE push_subscriptions SET last_test=?,last_result='queued',last_attempt=? "
                           'WHERE endpoint=?', (now, now, endpoint))
            payload = {'title': 'DodoStack', 'body': 'This is your test notification.', 'url': '/', 'data': {},
                       'test': True, '_target': hashlib.sha256(endpoint.encode()).hexdigest(), '_origin': origin}
            self.queue.put_nowait((now, account_id, service, payload, None))
            queued = True
            return 'queued'
        finally:
            if not queued:
                self.slots.release()

    def record_result(self, row, result):
        with closing(self.accounts.connect()) as db, db:
            db.execute('UPDATE push_subscriptions SET last_result=?,last_attempt=? '
                       'WHERE endpoint=? AND account_id=? AND session_version=? AND subscription=?',
                       (result, int(time.time()), row['endpoint'], row['account_id'],
                        row['session_version'], row['subscription']))

    def notify(self, service, account_ids, *, title, body, url='/', data=None, authorize=None):
        """Trusted service API. Call after committing; use generic, non-private text."""
        if not url.startswith('/') or url.startswith('//') or '\\' in url or len(url) > 512:
            raise ValueError('Notification links must be local paths.')
        payload = {'title': str(title)[:80], 'body': str(body)[:160], 'url': url, 'data': data or {}}
        if len(json.dumps(payload).encode()) > 2000:
            raise ValueError('Notification payload is too large.')
        # Batch filtering avoids filling the queue with a large group's opted-out
        # members, and bounds both SQL parameters and in-memory recipient lists.
        recipients = iter(account_ids)
        seen = set()
        with closing(self.accounts.connect()) as db:
            while batch := list(itertools.islice(recipients, 200)):
                batch = [int(value) for value in batch]
                placeholders = ','.join('?' for _ in batch)
                subscribed = {row[0] for row in db.execute(
                    'SELECT DISTINCT account_id FROM push_subscriptions WHERE service=? '
                    f'AND account_id IN ({placeholders})', (service, *batch))}
                for recipient in batch:
                    if recipient not in subscribed or recipient in seen:
                        continue
                    if not self.slots.acquire(blocking=False):
                        log.warning('Push queue full; notification omitted')
                        return
                    seen.add(recipient)
                    try:
                        self.queue.put_nowait((int(time.time()), recipient, service, payload, authorize))
                    except Full:
                        self.slots.release()
                        log.warning('Push queue full; notification omitted')
                        return

    def _run(self):
        pending = []
        sequence = itertools.count()
        while not self.stopped.is_set():
            queued = False
            if pending and pending[0][0] <= time.time():
                _, _, job, completed = heapq.heappop(pending)
            else:
                try:
                    job = self.queue.get(timeout=min(0.5, max(0.001, pending[0][0] - time.time())) if pending else 0.5)
                    queued = True
                    completed = set()
                except Empty:
                    continue
            retry_at = None
            try:
                retry_at = self.deliver(*job, completed=completed)
            except Exception:
                log.exception('Push delivery failed')
            finally:
                if queued:
                    self.queue.task_done()
                if retry_at is not None:
                    heapq.heappush(pending, (retry_at, next(sequence), job, completed))
                else:
                    self.slots.release()

    def deliver(self, created, account_id, service, payload, authorize=None, *, completed=None):
        if time.time() - created > TTL:
            return
        if authorize is not None and not authorize(account_id, payload['data']):
            return
        completed = completed if completed is not None else set()
        retry_at = None
        with closing(self.accounts.connect()) as db:
            rows = db.execute('SELECT * FROM push_subscriptions WHERE account_id=? AND service=?',
                              (account_id, service)).fetchall()
        for row in rows:
            device = hashlib.sha256(row['endpoint'].encode()).hexdigest()
            if payload.get('test') and (payload.get('_target') != device or payload.get('_origin') != row['origin']):
                continue
            if row['endpoint'] in completed:
                continue
            if not payload.get('test') and row['visible_until'] > time.time():
                # Defer instead of losing a push if a focused browser crashes or
                # closes without a final visibility update. Other devices proceed.
                due = min(row['visible_until'] + 0.1, created + TTL + 1)
                retry_at = min(retry_at, due) if retry_at is not None else due
                continue
            completed.add(row['endpoint'])
            identity = self.resolve_identity(service, row['origin'])
            user = self.accounts.account(account_id)
            if (not identity or not user or identity.account_destination(user)
                    or not identity.can_access_service(service, user)
                    or row['session_version'] != self.accounts.session_version(account_id)
                    or not self.enabled(account_id, service, row['origin'], row['endpoint'])):
                continue
            message = dict({key: value for key, value in payload.items() if not key.startswith('_')},
                           account=account_id, version=row['session_version'], device=device, created=created)
            try:
                self.record_result(row, 'sending')
                subject = vapid_subject(identity.workspace_url, self.subject)
                self.sender(json.loads(row['subscription']), message, self.private_key, subject)
                self.record_result(row, 'sent')
            except Exception as error:
                response = getattr(error, 'response', None)
                status = getattr(response, 'status_code', None)
                code = f'provider_{status}' if isinstance(status, int) and 100 <= status <= 599 else 'send_error'
                if status in {404, 410}:
                    self.remove(account_id, service, row['origin'], row['endpoint'])
                else:
                    self.record_result(row, code)
                # Only a fixed code/status; provider exceptions may contain credentials.
                log.error('Push provider delivery failed code=%s', code)
        return retry_at


def install(app, *, services, authorize=None):
    """Add shared routes/assets to a WebApplication; host injects its push manager."""
    from .web import abort, jsonify, request, send_from_directory, verify_form_token

    def permitted(account_id, data):
        # Called on both request and sender threads. No request/profile globals
        # are available to service callbacks on the background thread.
        with app.app_context():
            return authorize is None or bool(authorize(account_id, data))

    app.state.setdefault('notification_authorizers', {}).update({service: permitted for service in services})

    def context():
        if request.admin_mount or request.service not in services:
            abort(404)
        manager = app.state.get('notifications')
        user = request.shared_user
        if not user or request.identity.account_destination(user):
            abort(401)
        if not request.identity.can_access_service(request.service, user):
            abort(403)
        if manager is None:
            abort(503)
        origin = request.identity.service_url(request.service).rstrip('/')
        return manager, user, origin

    @app.route(PREFIX + 'worker.js', endpoint='push_worker')
    def worker():
        context()
        response = send_from_directory(ASSETS, 'worker.js')
        response.headers['Content-Type'] = 'text/javascript; charset=utf-8'
        response.headers['Service-Worker-Allowed'] = '/'
        response.headers['Cache-Control'] = 'no-store'
        return response

    @app.route(PREFIX + 'client.js', endpoint='push_client')
    def client():
        context()
        response = send_from_directory(ASSETS, 'client.js')
        response.headers['Content-Type'] = 'text/javascript; charset=utf-8'
        return response

    @app.route(PREFIX + 'status', endpoint='push_status')
    def status():
        manager, user, origin = context()
        return jsonify(public_key=manager.public_key, account=user['id'],
                       version=manager.accounts.session_version(user['id']))

    @app.route(PREFIX + 'subscription', methods=['POST'], endpoint='push_subscription')
    def manage():
        verify_form_token()
        manager, user, origin = context()
        if request.content_length is None or request.content_length > 8192:
            abort(413)
        value = request.get_json(silent=True)
        if not isinstance(value, dict):
            abort(400)
        try:
            action = value.get('action')
            if action == 'enable':
                manager.save(user['id'], request.service, origin, value.get('subscription'))
                return jsonify(enabled=True)
            endpoint = value.get('endpoint', '')
            endpoint_url(endpoint)
            if action == 'disable':
                manager.remove(user['id'], request.service, origin, endpoint)
                return jsonify(enabled=False)
            if action == 'status':
                return jsonify(manager.status(user['id'], request.service, origin, endpoint))
            if action == 'test':
                result = manager.test(user['id'], request.service, origin, endpoint)
                status = {'queued': 202, 'cooldown': 429, 'disabled': 403, 'queue_full': 503}[result]
                return jsonify(result=result), status
            if action == 'presence' and isinstance(value.get('active'), bool):
                manager.presence(user['id'], request.service, origin, endpoint, value['active'])
                return jsonify(ok=True)
        except (ValueError, TypeError):
            return jsonify(error='Invalid subscription or device limit reached.'), 400
        abort(400)

    @app.route(PREFIX + 'check', endpoint='push_check')
    def check():
        manager, user, origin = context()
        device = request.args.get('device', '')
        with closing(manager.accounts.connect()) as db:
            rows = db.execute('SELECT endpoint,session_version FROM push_subscriptions '
                              'WHERE account_id=? AND service=? AND origin=?',
                              (user['id'], request.service, origin)).fetchall()
        enabled = any(hashlib.sha256(row['endpoint'].encode()).hexdigest() == device
                      and row['session_version'] == manager.accounts.session_version(user['id']) for row in rows)
        allowed = enabled and (request.args.get('test') == 'yes' or authorize is None
                               or bool(authorize(user['id'], request.args.to_dict())))
        return jsonify(allowed=allowed, account=user['id'], version=manager.accounts.session_version(user['id']))


def notify(app, service, account_ids, **message):
    """Enqueue after the service transaction; delivery failures never undo a message."""
    manager = app.state.get('notifications')
    if manager is not None:
        try:
            manager.notify(service, account_ids,
                authorize=app.state.get('notification_authorizers', {}).get(service), **message)
        except Exception:
            log.exception('Could not enqueue push notification')
