"""GitHub's official device grant. Tokens/device secrets never reach the browser."""
import os
import re
from threading import Lock
import time

import requests

from .models import Problem, identifier, text

VERIFY_URL = 'https://github.com/login/device'
DEVICE_URL = 'https://github.com/login/device/code'
TOKEN_URL = 'https://github.com/login/oauth/access_token'


def post_github(url, fields):
    if url not in {DEVICE_URL, TOKEN_URL}:
        raise Problem('Unsupported GitHub authentication destination.')
    try:
        with requests.Session() as session:
            session.trust_env = False
            with session.post(url, data=fields, headers={'Accept': 'application/json', 'User-Agent': 'VibeYourDodoStack/1'},
                              allow_redirects=False, timeout=(10, 15), stream=True) as response:
                if response.status_code != 200:
                    raise Problem('GitHub authentication could not complete. Check the OAuth app and retry.')
                content = bytearray()
                for chunk in response.iter_content(8192):
                    content.extend(chunk)
                    if len(content) > 65536:
                        raise Problem('GitHub authentication response exceeded its limit.')
                import json
                result = json.loads(content)
                if not isinstance(result, dict):
                    raise ValueError()
                return result
    except (requests.RequestException, ValueError):
        raise Problem('GitHub authentication is unavailable. Check connectivity and retry.') from None


class DeviceLogin:
    def __init__(self, repository):
        self.repo = repository
        self.lock = Lock()

    @staticmethod
    def configured_client():
        return os.environ.get('VIBE_COPILOT_OAUTH_CLIENT_ID', '').strip()

    @staticmethod
    def public(row):
        return {'id': row['id'], 'state': row['state'], 'verification_uri': VERIFY_URL,
                'user_code': row['user_code'] if row['state'] in {'pending', 'polling'} else '',
                'expires_at': row['expires'], 'interval': row['interval'], 'connection_id': row['connection_id']}

    def row(self, account_id, flow_id):
        with self.repo.store.transaction() as db:
            row = db.execute('SELECT * FROM copilot_logins WHERE id=? AND account_id=?', (flow_id, account_id)).fetchone()
        if not row:
            raise Problem('GitHub sign-in not found.')
        return dict(row)

    def pending(self, account_id):
        with self.repo.store.transaction() as db:
            row = db.execute("SELECT * FROM copilot_logins WHERE account_id=? AND state IN ('pending','polling') "
                             'AND expires>? ORDER BY created DESC LIMIT 1', (account_id, time.time())).fetchone()
        return self.public(row) if row else None

    def editable(self, account_id, connection_id):
        connection = self.repo.connection(account_id, connection_id)
        if connection['provider'] != 'copilot':
            raise Problem('Choose a Copilot connection to reconnect.')
        with self.repo.store.transaction() as db:
            row = db.execute('SELECT secret_ref FROM connections WHERE id=? AND account_id=?', (connection_id, account_id)).fetchone()
            busy = db.execute("SELECT 1 FROM runs WHERE connection_id=? AND state IN "
                "('queued','running','waiting','paused','interrupted','pausing','cancelling')", (connection_id,)).fetchone()
        if busy:
            raise Problem('Finish or cancel jobs using this connection before reconnecting it.')
        return row['secret_ref']

    def begin(self, account_id, session_version, name, client_id='', target_id=''):
        client_id = text(client_id or self.configured_client(), 100, empty=True)
        if not re.fullmatch('[A-Za-z0-9._-]{8,100}', client_id):
            raise Problem('Set your GitHub OAuth app Client ID and enable device flow in that app. No client secret is needed.')
        name = self.repo.redact(text(name, 100))
        if not self.lock.acquire(blocking=False):
            raise Problem('Another GitHub authentication request is running. Try again shortly.')
        try:
            expected = self.editable(account_id, target_id) if target_id else ''
            now = time.time()
            with self.repo.store.transaction() as db:
                count = db.execute('SELECT count(*) FROM copilot_logins WHERE account_id=? AND created>?', (account_id, now - 900)).fetchone()[0]
                if count >= 5:
                    raise Problem('Too many GitHub sign-in attempts. Wait fifteen minutes before trying again.')
                stale = [dict(row) for row in db.execute("SELECT * FROM copilot_logins WHERE account_id=? AND state IN ('pending','polling')", (account_id,))]
            for row in stale:
                self.terminate(row, 'cancelled')
            result = post_github(DEVICE_URL, {'client_id': client_id, 'scope': 'read:user'})
            try:
                device_code = text(result['device_code'], 4096)
                user_code = text(result['user_code'], 32)
                expires_in, interval = int(result['expires_in']), int(result.get('interval', 5))
                if (result.get('verification_uri') != VERIFY_URL or not re.fullmatch('[A-Z0-9-]{4,32}', user_code)
                        or not 1 <= expires_in <= 900 or not 1 <= interval <= 300):
                    raise ValueError()
            except (KeyError, ValueError, TypeError, Problem):
                raise Problem('GitHub did not return valid device sign-in details. Check that device flow is enabled.') from None
            ref = self.repo.save_secret(device_code)
            flow_id = identifier()
            try:
                with self.repo.store.transaction() as db:
                    db.execute('INSERT INTO copilot_logins(id,account_id,session_version,client_id,name,target_id,expected_ref,'
                        'secret_ref,user_code,expires,interval,next_poll,state,created) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                        (flow_id, account_id, session_version, client_id, name, target_id, expected, ref, user_code,
                         now + expires_in, max(5, interval), now + max(5, interval), 'pending', now))
            except Exception:
                (self.repo.instance / 'credentials' / ref).unlink(missing_ok=True)
                raise
            return self.public(self.row(account_id, flow_id))
        finally:
            self.lock.release()

    def terminate(self, row, state):
        with self.repo.store.transaction() as db:
            db.execute("UPDATE copilot_logins SET state=?,secret_ref='',user_code='' WHERE id=? AND account_id=?",
                       (state, row['id'], row['account_id']))
        if row['secret_ref']:
            (self.repo.instance / 'credentials' / row['secret_ref']).unlink(missing_ok=True)
        return self.public(self.row(row['account_id'], row['id']))

    def cancel(self, account_id, flow_id):
        with self.lock:
            row = self.row(account_id, flow_id)
            return self.terminate(row, 'cancelled') if row['state'] in {'pending', 'polling'} else self.public(row)

    def poll(self, account_id, session_version, flow_id, *, authorized=lambda: True):
        if not self.lock.acquire(blocking=False):
            return self.public(self.row(account_id, flow_id))
        try:
            row = self.row(account_id, flow_id)
            now = time.time()
            if row['state'] not in {'pending', 'polling'}:
                return self.public(row)
            if row['session_version'] != session_version:
                return self.terminate(row, 'session_expired')
            if row['expires'] <= now:
                return self.terminate(row, 'expired')
            if row['next_poll'] > now:
                return self.public(row)
            with self.repo.store.transaction() as db:
                db.execute("UPDATE copilot_logins SET state='polling',next_poll=? WHERE id=?", (now + row['interval'], flow_id))
            try:
                result = post_github(TOKEN_URL, {'client_id': row['client_id'],
                    'device_code': self.repo.read_secret(row['secret_ref']),
                    'grant_type': 'urn:ietf:params:oauth:grant-type:device_code'})
            except Problem:
                with self.repo.store.transaction() as db:
                    db.execute("UPDATE copilot_logins SET state='pending' WHERE id=?", (flow_id,))
                raise
            if not authorized():
                return self.terminate(row, 'session_expired')
            if row['expires'] <= time.time():
                return self.terminate(row, 'expired')
            if result.get('error') == 'authorization_pending':
                with self.repo.store.transaction() as db:
                    db.execute("UPDATE copilot_logins SET state='pending' WHERE id=?", (flow_id,))
            elif result.get('error') == 'slow_down':
                interval = row['interval'] + 5
                if type(result.get('interval')) is int:
                    interval = max(interval, result['interval'])
                with self.repo.store.transaction() as db:
                    db.execute("UPDATE copilot_logins SET state='pending',interval=?,next_poll=? WHERE id=?", (interval, time.time() + interval, flow_id))
            elif result.get('access_token'):
                if result.get('token_type', '').lower() != 'bearer':
                    return self.terminate(row, 'failed')
                ref = self.repo.save_secret(result['access_token'])
                connection_id = row['target_id'] or identifier()
                old_ref = ''
                try:
                    if row['target_id']:
                        old_ref = self.editable(account_id, connection_id)
                        if old_ref != row['expected_ref']:
                            raise Problem('The connection changed during GitHub sign-in. Start a new sign-in.')
                    expires = int(result.get('expires_in', 0))
                    if not 0 <= expires <= 365 * 86400:
                        raise Problem('GitHub returned an invalid token expiry.')
                    with self.repo.store.transaction() as db:
                        if old_ref:
                            changed = db.execute("UPDATE connections SET name=?,secret_ref=?,models='[]' WHERE id=? AND account_id=? AND secret_ref=? AND removed=0",
                                       (row['name'], ref, connection_id, account_id, row['expected_ref'])).rowcount
                            if not changed:
                                raise Problem('The connection changed during GitHub sign-in. Start a new sign-in.')
                        else:
                            if db.execute('SELECT count(*) FROM connections WHERE account_id=? AND removed=0', (account_id,)).fetchone()[0] >= 100:
                                raise Problem('Connection limit reached.')
                            db.execute('INSERT INTO connections(id,account_id,name,provider,endpoint,secret_ref) VALUES (?,?,?,?,?,?)',
                                       (connection_id, account_id, row['name'], 'copilot', '', ref))
                        db.execute('INSERT INTO connection_auth(connection_id,expires) VALUES (?,?) '
                            'ON CONFLICT(connection_id) DO UPDATE SET expires=excluded.expires', (connection_id, time.time() + expires if expires else 0))
                        db.execute("UPDATE copilot_logins SET state='connected',connection_id=?,secret_ref='',user_code='' WHERE id=?",
                                   (connection_id, flow_id))
                except Exception:
                    (self.repo.instance / 'credentials' / ref).unlink(missing_ok=True)
                    self.terminate(row, 'failed')
                    raise
                (self.repo.instance / 'credentials' / row['secret_ref']).unlink(missing_ok=True)
                if old_ref:
                    (self.repo.instance / 'credentials' / old_ref).unlink(missing_ok=True)
            else:
                return self.terminate(row, 'denied' if result.get('error') == 'access_denied' else 'expired' if result.get('error') == 'expired_token' else 'failed')
            return self.public(self.row(account_id, flow_id))
        finally:
            self.lock.release()
