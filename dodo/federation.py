"""Owner-paired, versioned server transport. No public discovery or open relay."""
from contextlib import closing
import hashlib
import http.client
import ipaddress
import re
import secrets
import socket
import ssl
import time
from threading import BoundedSemaphore, Timer
from urllib.parse import urlencode, urlsplit


PATH = '/_federation/v1/mail'
MAX_WIRE = 160000
TOKEN = re.compile(r'[A-Za-z0-9_-]{43}')
OUTBOUND = BoundedSemaphore(4)
LOCAL_TEST = False
LOCAL = r'[a-z0-9]+(?:[._-][a-z0-9]+)*'


class FederationError(ValueError):
    pass


def configure_local_test(value):
    """Set once from the host's root configuration, before loading service dotenvs."""
    global LOCAL_TEST
    value = value.strip().lower()
    if value not in {'true', 'false', '1', '0', 'yes', 'no', 'on', 'off'}:
        raise FederationError('DODO_FEDERATION_LOCAL_TEST expects true or false.')
    LOCAL_TEST = value in {'true', '1', 'yes', 'on'}


def is_local(value):
    return value.partition(':')[0] == 'localhost'


def workspace_authority(identity):
    return authority(urlsplit(identity.workspace_url).netloc)


def workspace_transport_allowed(identity, remote_addr, host):
    """HTTP exception requires an actual loopback socket and the exact local Host."""
    try:
        destination = workspace_authority(identity)
        if is_local(destination):
            return (LOCAL_TEST and not identity.secure
                    and ipaddress.ip_address(remote_addr).is_loopback
                    and authority(host) == destination)
        return identity.secure
    except ValueError:
        return False


def authority(value):
    value = value.strip().lower()
    if len(value) > 259 or not re.fullmatch(r'[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?(?::[0-9]{1,5})?', value):
        raise FederationError('Enter a public DNS hostname with an optional port.')
    host, _, port = value.partition(':')
    if port and not 1 <= int(port) <= 65535:
        raise FederationError('Enter a valid server port.')
    if host == 'localhost' and LOCAL_TEST:
        return f'localhost:{int(port or 80)}'
    if '.' not in host or any(not re.fullmatch(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?', p) for p in host.split('.')):
        raise FederationError('Enter a public DNS hostname.')
    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        raise FederationError('Use a public DNS hostname, not an IP address.')
    return host if not port or int(port) == 443 else f'{host}:{int(port)}'


def address(value):
    parts = value.strip().lower().split('@')
    if len(parts) != 2 or not re.fullmatch(LOCAL, parts[0]) or len(parts[0]) > 64:
        raise FederationError('Enter a full external DodoMail address.')
    if parts[0] in {'support', 'dodoanouncements'}:
        raise FederationError('Reserved mailboxes do not accept external mail.')
    return parts[0] + '@' + authority(parts[1])


def initialize(db):
    db.execute('''CREATE TABLE IF NOT EXISTS federation_peers (
        authority TEXT PRIMARY KEY, local_authority TEXT NOT NULL,
        incoming_hash TEXT NOT NULL UNIQUE, outgoing_token TEXT NOT NULL DEFAULT '',
        enabled INTEGER NOT NULL DEFAULT 0, mail_enabled INTEGER NOT NULL DEFAULT 1)''')
    db.execute('''CREATE TABLE IF NOT EXISTS federation_contacts (
        account_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        address TEXT NOT NULL, PRIMARY KEY(account_id,address))''')
    db.execute('''CREATE TABLE IF NOT EXISTS federation_limits (
        scope TEXT NOT NULL, bucket INTEGER NOT NULL, count INTEGER NOT NULL,
        PRIMARY KEY(scope,bucket))''')
    columns = {r[1] for r in db.execute('PRAGMA table_info(user_mail)')}
    for name in ('external_sender', 'external_recipient', 'external_peer', 'external_id', 'delivery_status', 'external_created', 'external_attempted'):
        if name not in columns:
            db.execute(f"ALTER TABLE user_mail ADD COLUMN {name} TEXT NOT NULL DEFAULT ''")
    db.execute("CREATE UNIQUE INDEX IF NOT EXISTS external_mail_id ON user_mail(external_peer,external_id) WHERE external_id != ''")


def pair(db, remote, local):
    remote, local = authority(remote), authority(local)
    if is_local(remote) != is_local(local):
        raise FederationError('Local test connections must use localhost on both servers.')
    if remote == local:
        raise FederationError('Choose a different server.')
    if db.execute('SELECT count(*) FROM federation_peers').fetchone()[0] >= 50:
        raise FederationError('The 50-server connection limit has been reached.')
    token = secrets.token_urlsafe(32)
    db.execute('INSERT INTO federation_peers(authority,local_authority,incoming_hash) VALUES (?,?,?)',
               (remote, local, hashlib.sha256(token.encode()).hexdigest()))
    return token


def contact(db, account_id, value, allow):
    value = address(value)
    if not allow:
        db.execute('DELETE FROM federation_contacts WHERE account_id=? AND address=?', (account_id,value))
        return
    peer = value.split('@')[1]
    if not db.execute('SELECT 1 FROM federation_peers WHERE authority=? AND enabled=1 AND mail_enabled=1', (peer,)).fetchone():
        raise FederationError('The owner must first enable this server connection.')
    if db.execute('SELECT count(*) FROM federation_contacts WHERE account_id=?', (account_id,)).fetchone()[0] >= 100:
        raise FederationError('The 100-contact limit has been reached.')
    db.execute('INSERT OR IGNORE INTO federation_contacts VALUES (?,?)', (account_id,value))


def quota(db, scopes):
    now = int(time.time())
    db.execute('DELETE FROM federation_limits WHERE bucket < ?', (now // 60 - 2880,))
    keys = [(scope, now // period * (period // 60), limit) for scope, period, limit in scopes]
    for scope, bucket, limit in keys:
        row = db.execute('SELECT count FROM federation_limits WHERE scope=? AND bucket=?', (scope,bucket)).fetchone()
        if row and row[0] >= limit:
            raise FederationError('Mail limit reached. Try again later.')
    for scope, bucket, _ in keys:
        db.execute('''INSERT INTO federation_limits VALUES (?,?,1)
            ON CONFLICT(scope,bucket) DO UPDATE SET count=count+1''', (scope,bucket))


def mail_quota(db, direction, peer, sender, recipient):
    quota(db, [(direction+':global',60,120), (direction+':peer:'+peer,60,30),
               (direction+':sender:'+sender,60,5), (direction+':sender-day:'+sender,86400,100),
               (direction+':recipient:'+str(recipient),86400,100),
               (direction+':global-day',86400,2000)])


def fields(subject, body):
    if not isinstance(subject,str) or not isinstance(body,str) or not 1 <= len(subject.strip()) <= 200 or not 1 <= len(body.strip()) <= 12000:
        raise FederationError('Enter a subject of up to 200 characters and a message of up to 12,000 characters.')


def storage(db, account_id):
    if db.execute("SELECT count(*) FROM user_mail WHERE (recipient_id=? OR sender_id=?) AND external_id != '' AND delivery_status != 'discarded'", (account_id,account_id)).fetchone()[0] >= 1000:
        raise FederationError('External mail storage limit reached (1,000 messages).')


def receive(accounts, form, authorization, destination):
    """Called only after workspace transport checks and pre-body admission limits."""
    if len(authorization) > 60:
        return 401
    token = authorization.removeprefix('Bearer ')
    if not authorization.startswith('Bearer ') or not TOKEN.fullmatch(token):
        return 401
    with closing(accounts.connect()) as db, db:
        db.execute('BEGIN IMMEDIATE')
        peer = db.execute('SELECT * FROM federation_peers WHERE incoming_hash=? AND enabled=1 AND mail_enabled=1',
                          (hashlib.sha256(token.encode()).hexdigest(),)).fetchone()
        if not peer or peer['local_authority'] != destination:
            return 403
        try:
            if set(form) != {'id','sender','recipient','subject','body','created'} or any(len(v)!=1 for v in form.values()):
                return 400
            data = {k:v[0] for k,v in form.items()}
            if not re.fullmatch(r'[a-f0-9]{32}', data['id']):
                return 400
            if not re.fullmatch(r'[0-9]{10}',data['created']) or not 0 <= time.time()-int(data['created'])+60 <= 604860:
                return 400
            sender, recipient = address(data['sender']), address(data['recipient'])
            if sender.split('@')[1] != peer['authority'] or recipient.split('@')[1] != destination:
                return 403
            fields(data['subject'],data['body'])
            # Keep receipts even when users discard mail, so retries cannot redeliver.
            if db.execute('SELECT 1 FROM user_mail WHERE external_peer=? AND external_id=?', (peer['authority'],data['id'])).fetchone():
                return 200
            user = db.execute('SELECT id FROM users WHERE dmail_address=? AND approved=1', (recipient.split('@')[0]+'@dmail',)).fetchone()
            if not user or not db.execute('SELECT 1 FROM federation_contacts WHERE account_id=? AND address=?', (user['id'],sender)).fetchone():
                return 403
            db.execute("DELETE FROM user_mail WHERE delivery_status='discarded' AND CAST(external_created AS INTEGER) < ?", (int(time.time())-604800,))
            storage(db,user['id'])
            mail_quota(db,'in',peer['authority'],sender,user['id'])
            db.execute('''INSERT INTO user_mail(recipient_id,subject,body,external_sender,external_recipient,external_peer,external_id,external_created,delivery_status)
                VALUES (?,?,?,?,?,?,?,?,'received')''', (user['id'],data['subject'],data['body'],sender,recipient,peer['authority'],data['id'],data['created']))
        except FederationError:
            return 429
    return 200


class PublicHTTPS(http.client.HTTPSConnection):
    def connect(self):
        deadline = getattr(self, 'deadline', time.monotonic() + 10)
        candidates = socket.getaddrinfo(self.host,self.port,type=socket.SOCK_STREAM)
        if not candidates or any(not ipaddress.ip_address(item[4][0]).is_global for item in candidates):
            raise FederationError('Server must resolve exclusively to public IP addresses.')
        if time.monotonic() >= deadline:
            raise TimeoutError()
        # Connect to the checked address, retain DNS name for SNI and certificate validation.
        family, kind, proto, _, endpoint = candidates[0]
        raw = socket.socket(family,kind,proto)
        raw.settimeout(min(5, max(0.001, deadline - time.monotonic())))
        self.sock = raw
        try:
            raw.connect(endpoint)
            self.sock = self._context.wrap_socket(raw,server_hostname=self.host)
            if time.monotonic() >= deadline:
                self.sock.close()
                raise TimeoutError()
        except BaseException:
            raw.close()
            raise


class LoopbackHTTP(http.client.HTTPConnection):
    """Local tests connect directly to IPv4 loopback; localhost DNS is never trusted."""
    def connect(self):
        if not LOCAL_TEST or self.host != 'localhost':
            raise FederationError('Local federation testing is disabled.')
        deadline = getattr(self, 'deadline', time.monotonic() + 10)
        if time.monotonic() >= deadline:
            raise TimeoutError()
        raw = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        raw.settimeout(min(5, max(0.001, deadline - time.monotonic())))
        self.sock = raw
        try:
            raw.connect(('127.0.0.1', self.port))
        except BaseException:
            raw.close()
            raise


def transmit(peer, data):
    try:
        destination = authority(peer['authority'])
    except FederationError:
        return False
    host, _, port = destination.partition(':')
    if is_local(destination):
        client = LoopbackHTTP(host, int(port), timeout=5)
    else:
        client = PublicHTTPS(host,int(port or 443),timeout=5,context=ssl.create_default_context())
    client.deadline = time.monotonic() + 10
    def expire():
        sock = client.sock
        if sock:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            client.close()
    timer = Timer(10,expire)
    timer.daemon = True
    timer.start()
    try:
        client.request('POST',PATH,body=urlencode(data).encode(),headers={
            'Content-Type':'application/x-www-form-urlencoded', 'Accept':'application/json',
            'Authorization':'Bearer '+peer['outgoing_token']})
        response = client.getresponse()
        # Never follow redirects, or expose remote error bodies.
        return response.status == 200
    except (OSError,ValueError,http.client.HTTPException):
        return False
    finally:
        timer.cancel()
        client.close()


def send(accounts, account_id, recipient=None, subject=None, body=None, *, retry_id=None):
    with closing(accounts.connect()) as db, db:
        db.execute('BEGIN IMMEDIATE')
        user = db.execute('SELECT * FROM users WHERE id=? AND approved=1', (account_id,)).fetchone()
        if not user:
            raise FederationError('The sending account is unavailable.')
        if retry_id is not None:
            row = db.execute("SELECT * FROM user_mail WHERE id=? AND sender_id=? AND (delivery_status='failed' OR (delivery_status='sending' AND CAST(external_attempted AS INTEGER) < ?))", (retry_id,account_id,int(time.time())-30)).fetchone()
            if not row:
                raise FederationError('This message cannot be retried.')
            recipient, subject, body = row['external_recipient'],row['subject'],row['body']
        recipient = address(recipient)
        fields(subject,body)
        peer = db.execute('SELECT * FROM federation_peers WHERE authority=? AND enabled=1 AND mail_enabled=1', (recipient.split('@')[1],)).fetchone()
        if not peer or not TOKEN.fullmatch(peer['outgoing_token']):
            raise FederationError('This server connection is unavailable.')
        if not db.execute('SELECT 1 FROM federation_contacts WHERE account_id=? AND address=?', (account_id,recipient)).fetchone():
            raise FederationError('Allow this external contact before sending mail.')
        sender = user['dmail_address'].split('@')[0]+'@'+peer['local_authority']
        if retry_id is not None and row['external_sender'] != sender:
            raise FederationError('The server address has changed; compose a new message.')
        mail_quota(db,'out',peer['authority'],str(account_id),recipient)
        created = str(int(time.time())) if retry_id is None else row['external_created']
        if int(time.time())-int(created) > 604800:
            raise FederationError('This message is over seven days old; compose a new message.')
        if retry_id is None:
            storage(db,account_id)
            message_id = secrets.token_hex(16)
            retry_id = db.execute('''INSERT INTO user_mail(sender_id,subject,body,external_sender,external_recipient,external_peer,external_id,external_created,external_attempted,delivery_status)
                VALUES (?,?,?,?,?,?,?,?,?,'sending')''', (account_id,subject,body,sender,recipient,peer['local_authority'],message_id,created,str(int(time.time())))).lastrowid
        else:
            message_id = row['external_id']
            db.execute("UPDATE user_mail SET delivery_status='sending',external_attempted=? WHERE id=?", (str(int(time.time())),retry_id))
        peer = dict(peer)
    delivered = False
    if OUTBOUND.acquire(blocking=False):
        try:
            delivered = transmit(peer,dict(id=message_id,sender=sender,recipient=recipient,subject=subject,body=body,created=created))
        finally:
            OUTBOUND.release()
    with closing(accounts.connect()) as db, db:
        db.execute("UPDATE user_mail SET delivery_status=? WHERE id=? AND sender_id=? AND delivery_status='sending'", ('sent' if delivered else 'failed',retry_id,account_id))
    return delivered
