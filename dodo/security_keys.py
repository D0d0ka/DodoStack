"""Workspace-scoped WebAuthn ceremonies, including CTAP1/U2F keys."""
from contextlib import closing
import json
import logging
import secrets
import sqlite3
import struct
import time

from cryptography.exceptions import InvalidSignature
from fido2.server import Fido2Server, reject_cross_origin
from fido2.webauthn import AttestedCredentialData, AuthenticationResponse, AuthenticatorData

from .framework import Response, redirect, safe
from . import pages

PREFIX = '/auth/security-key/'
MANAGE = '/account/security-keys/'
ERROR = 'Passkey verification failed or expired. Please start again.'
SIGN_IN_HELP = ('Passkey sign-in could not start. Enter your username, email address or DodoMail address and use a key '
    'registered at this workspace address. To register a key, sign in with your password and open '
    'Profile settings > Passkeys > Add passkey. If 2FA is enabled, sign in with your password first.')
log = logging.getLogger(__name__)


class SettingsError(ValueError):
    """Fixed, user-facing validation messages (never library exception text)."""

    def __init__(self, message, *, code='invalid_settings'):
        super().__init__(message)
        self.code = code


def initialize(db):
    db.execute('''CREATE TABLE IF NOT EXISTS security_keys (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        rp TEXT NOT NULL, credential BLOB NOT NULL UNIQUE,
        data BLOB NOT NULL, counter INTEGER NOT NULL DEFAULT 0, name TEXT NOT NULL)''')
    columns = {row['name'] for row in db.execute('PRAGMA table_info(security_keys)')}
    for name, declaration in {
        'kind': "TEXT NOT NULL DEFAULT 'security-key'",
        'created_at': "TEXT NOT NULL DEFAULT ''",
        'last_used_at': "TEXT NOT NULL DEFAULT ''",
        'backup_eligible': 'INTEGER NOT NULL DEFAULT -1',
        'backed_up': 'INTEGER NOT NULL DEFAULT 0',
    }.items():
        if name not in columns:
            db.execute(f'ALTER TABLE security_keys ADD COLUMN {name} {declaration}')
    db.execute('CREATE INDEX IF NOT EXISTS security_keys_user ON security_keys(user_id, rp)')
    db.execute('''CREATE TABLE IF NOT EXISTS security_key_settings (
        user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
        required INTEGER NOT NULL DEFAULT 0)''')


def required(accounts, user_id):
    with closing(accounts.connect()) as db:
        row = db.execute('SELECT required FROM security_key_settings WHERE user_id=?', (user_id,)).fetchone()
        return bool(row and row[0])


def keys(db, user_id, rp):
    return db.execute('SELECT * FROM security_keys WHERE user_id=? AND rp=?', (user_id, rp)).fetchall()


def server(identity):
    return Fido2Server({'id': identity.workspace_host, 'name': 'DodoStack'},
        verify_origin=lambda origin: origin == identity.workspace_url,
        verify_top_origin=reject_cross_origin)


def json_response(data, status=200):
    return Response(json.dumps(data).encode(), status,
                    {'Content-Type': 'application/json', 'Cache-Control': 'no-store'})


def pending(identity, request, user, service, target, state, version):
    token = identity.form_token(request)
    proof = identity.accounts.issue(dict(aud='security-key-password', sub=user['id'],
        ver=version, exp=int(time.time()) + 120,
        binding=token, origin=identity.workspace_url, service=service, path=target, state=state))
    return Response.html(pages.document('Verify passkey', f'''
{pages.header()}<main class="auth-layout"><section class="auth-card">
<h1>Verify your passkey</h1><p>Use your device, password manager or security key to finish signing in.</p>
<form id="security-key-login" method="post" action="{PREFIX}begin"><input type="hidden" name="csrf" value="{safe(token)}">
<input type="hidden" name="pending" value="{safe(proof)}">
{pages.passkey_signin_choice()}
<button class="button primary">Continue with passkey</button></form>
<p id="security-key-status" role="status"></p><a href="/login">Start again</a>
</section></main><script src="/static/security-keys.js" defer></script>'''))


def icon(kind):
    paths = {
        'passkey': '<rect x="3" y="4" width="18" height="13" rx="2"/><path d="M8 21h8m-4-4v4m-3-10 2 2 4-4"/>',
        'phone': '<rect x="6" y="2" width="12" height="20" rx="3"/><path d="M10 5h4m-3 14h2"/>',
        'security-key': '<circle cx="8" cy="9" r="5"/><path d="m12 13 8 8m-3-3 3-3m-6 0 3-3"/>',
    }
    return ('<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" '
            'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' + paths[kind] + '</svg>')


def settings(identity, user, token):
    with closing(identity.accounts.connect()) as db:
        rows = keys(db, user['id'], identity.workspace_host)
    enabled = required(identity.accounts, user['id'])
    items = []
    for row in rows:
        kind = row['kind'] if row['kind'] in {'passkey', 'phone', 'security-key'} else 'security-key'
        label = {'passkey': 'Passkey', 'phone': 'Phone or tablet', 'security-key': 'Security key'}[kind]
        last_used = ('Last used ' + row['last_used_at'] + ' UTC') if row['last_used_at'] else 'No recent sign-in recorded'
        backup = (' · Sync supported' if row['backup_eligible'] == 1 else '')
        last_with_2fa = enabled and len(rows) == 1
        items.append(f'''<li class="passkey-item">
<span class="passkey-icon">{icon(kind)}</span><div class="passkey-item-body">
<strong>{safe(row['name'])}</strong><span class="passkey-item-meta">{label}{backup} · {safe(last_used)}</span>
<details class="passkey-manage"><summary>Manage</summary>
<form method="post" action="{MANAGE}rename" class="passkey-fields" data-passkey-manage>
<input type="hidden" name="csrf" value="{safe(token)}"><input type="hidden" name="key" value="{row['id']}">
<label>Name<input name="name" value="{safe(row['name'])}" maxlength="60" required></label>
<label>Current password<input type="password" name="current" autocomplete="current-password" required></label>
<div class="passkey-actions"><button class="button" type="submit">Save name</button>
<button class="button passkey-remove" type="submit" formaction="{MANAGE}remove" formnovalidate
{('name="disable_2fa" value="yes"' if last_with_2fa else '')}>{'Remove and turn off 2FA' if last_with_2fa else 'Remove'}</button></div>
{('<p class="passkey-notice">This is your last key for this address. Removing it also turns off 2FA. Add another passkey first if you want to keep 2FA enabled.</p>' if last_with_2fa else '')}
<p class="passkey-feedback" data-passkey-feedback role="alert" aria-live="polite"></p>
</form></details></div><span class="passkey-tag">{label}</span></li>''')
    listing = ('<ul class="passkey-list">' + ''.join(items) + '</ul>') if items else (
        '<div class="passkey-empty">No passkeys yet. Add one below to make your next sign-in easier.</div>')
    choices = ''
    for kind, title, description in (
        ('passkey', 'Device or password manager', 'Touch ID, Face ID, Windows Hello, or your passkey provider.'),
        ('phone', 'Phone or tablet', 'Choose another device in the browser. Scan its QR code when offered.'),
        ('security-key', 'Physical security key', 'USB or NFC FIDO keys, including YubiKey, Titan and Flipper Zero.'),
    ):
        choices += f'''<label class="passkey-choice"><input type="radio" name="kind" value="{kind}"{' checked' if kind == 'passkey' else ''}>
<span class="passkey-choice-icon">{icon(kind)}</span><strong>{title}</strong><span>{description}</span></label>'''
    return f'''<section class="passkeys-panel" aria-labelledby="passkeys-heading">
<div class="passkeys-heading"><div><span class="passkeys-eyebrow">YOUR ACCOUNT, YOUR WAY</span>
<h2 id="passkeys-heading">Passkeys</h2><p>Sign in with a fingerprint, face, device PIN or security key.</p></div>
<span class="passkey-count">{len(rows)} saved</span></div>
<div class="passkeys-saved"><h3>Your passkeys &amp; security keys</h3>{listing}</div>
<div class="passkeys-add"><h3>Add a passkey</h3><p>Choose where to keep it. Your browser handles the secure setup.</p>
<form id="security-key-register" method="post" action="{MANAGE}begin">
<input type="hidden" name="csrf" value="{safe(token)}">
<fieldset class="passkey-choices"><legend class="visually-hidden">Where to save your passkey</legend>{choices}</fieldset>
<div class="passkey-fields"><label>Give it a name<input name="name" maxlength="60" placeholder="e.g. My laptop or backup key" required></label>
<label>Current password<input type="password" name="current" autocomplete="current-password" required></label></div>
<div class="passkey-actions"><button class="button primary" type="submit">Add passkey</button>
</div>
<p id="security-key-status" class="passkey-status" role="status" aria-live="polite"></p>
</form></div>
<div class="passkey-two-factor"><div><h3>Two-factor authentication <span class="passkey-tag{' active' if enabled else ''}">{'On' if enabled else 'Off'}</span></h3>
<p>{'Your password and a registered passkey or security key are required.' if enabled else 'Use a passkey instead of your password, or require both for every new sign-in.'}</p></div>
<details class="passkey-manage"><summary>{'Turn off' if enabled else 'Enable'} 2FA</summary>
<form method="post" action="{MANAGE}mode" class="passkey-fields" data-passkey-manage>
<input type="hidden" name="csrf" value="{safe(token)}"><input type="hidden" name="required" value="{'0' if enabled else '1'}">
<label>Current password<input type="password" name="current" autocomplete="current-password" required></label>
<button class="button" type="submit">{'Disable' if enabled else 'Enable'} 2FA</button>
<p class="passkey-feedback" data-passkey-feedback role="alert" aria-live="polite"></p></form></details></div>
<details class="passkey-help"><summary>Which option should I choose?</summary>
<p><strong>Everyday sign-in:</strong> save a passkey on your device or in a compatible password manager. Available providers depend on your browser and operating system.</p>
<p><strong>Another device:</strong> your browser can offer a phone or tablet via a QR code. This depends on browser/device support and may need Bluetooth and internet access.</p>
<p><strong>Backup:</strong> add a second device or a physical security key. Older U2F keys, including Flipper Zero, work too; enter your account name or email before using them.</p>
<p>Use HTTPS (or localhost) and the same workspace hostname. Register a spare method before enabling 2FA; resetting your password does not remove 2FA. Biometrics and private keys stay with your device or chosen provider.</p>
</details></section><script src="/static/security-keys.js" defer></script>'''


def handle(identity, request):
    manage = request.path.startswith(MANAGE)
    action = request.path.removeprefix(MANAGE if manage else PREFIX)
    if action not in ({'begin', 'finish', 'remove', 'mode', 'rename'} if manage else {'begin', 'finish'}):
        return Response.text('Not found', 404)
    if request.method != 'POST':
        return Response(b'', 405, {'Allow': 'POST'})
    accounts = identity.accounts
    user = identity.main_user(request)
    if manage:
        if not user:
            return Response.text('Sign in first.', 401)
        if destination := identity.account_destination(user):
            return redirect(destination)
        version = accounts.read_claims(request.cookies.get(identity.main_session), 'server')['ver']
    token = identity.form_token(request)
    if not identity.valid_form(request, token):
        return json_response({'error': 'Invalid security token. Reload the page.'}, 403)
    if not identity.secure and identity.workspace_host != 'localhost':
        return json_response({'error': 'Passkeys require HTTPS or localhost.', 'code': 'secure_origin_required'}, 400)
    wants_json = any(name.lower() == 'accept' and 'application/json' in value
                     for name, value in request.headers.items())

    def management_success():
        destination = '/account/profile#passkeys-heading'
        return json_response({'redirect': destination}) if wants_json else redirect(destination)

    def failure(message, status=400, *, code='verification_failed'):
        if manage and action in {'remove', 'mode', 'rename'} and not wants_json:
            return Response.html(pages.profile_page(token, accounts.profile(user['id']), message,
                min_password_length=accounts.min_password_length,
                security_keys_html=settings(identity, user, token)), status)
        return json_response({'error': message, 'code': code}, status)

    try:
        if action in {'remove', 'mode', 'rename'} or (manage and action == 'begin'):
            if not accounts.authenticate(user['username'], request.value('current')):
                raise SettingsError('The current password is incorrect.')
        if manage and action in {'remove', 'mode', 'rename'}:
            with closing(accounts.connect()) as db, db:
                db.execute('BEGIN IMMEDIATE')
                current = db.execute('SELECT session_version FROM users WHERE id=?', (user['id'],)).fetchone()
                if not current or current[0] != version:
                    raise ValueError(ERROR)
                rows = keys(db, user['id'], identity.workspace_host)
                if action == 'rename':
                    name = request.value('name').strip()
                    if not 1 <= len(name) <= 60:
                        raise SettingsError('Enter a name between 1 and 60 characters.')
                    if not db.execute('UPDATE security_keys SET name=? WHERE id=? AND user_id=? AND rp=?',
                            (name, request.value('key'), user['id'], identity.workspace_host)).rowcount:
                        raise SettingsError('That passkey is no longer available. Reload the page.')
                    return management_success()
                if action == 'remove':
                    target = db.execute('SELECT id FROM security_keys WHERE id=? AND user_id=? AND rp=?',
                        (request.value('key'), user['id'], identity.workspace_host)).fetchone()
                    if not target:
                        raise SettingsError('That passkey is no longer available. Reload the page.')
                    if required(accounts, user['id']) and len(rows) == 1:
                        if request.form.get('disable_2fa', [''])[0] != 'yes':
                            raise SettingsError('This is your last key. Reload the page and choose Remove and turn off 2FA, or add another passkey first.',
                                                code='last_key_requires_2fa_confirmation')
                        db.execute('UPDATE security_key_settings SET required=0 WHERE user_id=?', (user['id'],))
                    db.execute('DELETE FROM security_keys WHERE id=?', (target['id'],))
                else:
                    if request.value('required') not in {'0', '1'}:
                        raise SettingsError('Choose whether to enable or disable 2FA.')
                    enabled = request.value('required') == '1'
                    if enabled and not rows:
                        raise SettingsError('Register a key for this address first.')
                    db.execute('INSERT OR REPLACE INTO security_key_settings VALUES (?,?)', (user['id'], enabled))
                db.execute('UPDATE users SET session_version=session_version+1 WHERE id=?', (user['id'],))
            # Keep this verified session; revoke other sessions and outstanding ceremonies.
            identity.set_main_session(request, user, version=version + 1)
            return management_success()
        fido = server(identity)
        if action == 'begin':
            context = {}
            discoverable = (not manage and not request.value('pending')
                            and not request.value('username').strip())
            if discoverable:
                user, version = {'id': 0}, 0
            if not manage:
                proof = accounts.read_claims(request.value('pending'), 'security-key-password')
                if request.value('pending') and not proof:
                    raise SettingsError('The password verification step has expired. Return to Sign in and enter your password again.',
                                        code='password_step_expired')
                if proof:
                    if (proof['binding'] != token or proof['origin'] != identity.workspace_url
                            or not accounts.is_current(proof)):
                        raise SettingsError('The password verification step is no longer valid. Return to Sign in and enter your password again.',
                                            code='password_step_invalid')
                    version = proof['ver']
                    user = accounts.account(int(proof['sub']))
                    context = {key: proof[key] for key in ('service', 'path', 'state')}
                elif not discoverable:
                    row = accounts.sign_in_account(request.value('username'))
                    user = accounts.account(row['id']) if row else None
                    if not user or required(accounts, user['id']):
                        raise SettingsError(SIGN_IN_HELP, code='sign_in_unavailable')
                    version = row['ver']
                    context = {key: request.value(key) for key in ('service', 'path', 'state')}
                if discoverable:
                    context = {key: request.value(key) for key in ('service', 'path', 'state')}
            with closing(accounts.connect()) as db:
                rows = keys(db, user['id'], identity.workspace_host)
            credentials = [AttestedCredentialData(bytes(row['data'])) for row in rows]
            if manage:
                name = request.value('name').strip()
                if not 1 <= len(name) <= 60 or len(rows) >= 20:
                    raise SettingsError('Enter a key name (up to 60 characters); at most 20 keys are allowed.')
                kind = request.value('kind', 'security-key')
                if kind not in {'passkey', 'phone', 'security-key'}:
                    raise SettingsError('Choose a passkey type.')
                legacy = kind == 'security-key'
                options, state = fido.register_begin(
                    {'id': str(user['id']).encode(), 'name': user['username'], 'displayName': user['username']},
                    credentials=credentials, user_verification='discouraged' if legacy else 'required',
                    resident_key_requirement='discouraged' if legacy else 'required',
                    authenticator_attachment='cross-platform' if legacy else None,
                    hints=['security-key'] if legacy else (['hybrid'] if kind == 'phone' else None))
                context = {'name': name, 'kind': kind}
            else:
                if not credentials and not discoverable:
                    raise SettingsError(SIGN_IN_HELP, code='sign_in_unavailable')
                options, state = fido.authenticate_begin(None if discoverable else credentials,
                    user_verification='required' if discoverable else 'preferred')
            ceremony = accounts.issue(dict(aud='security-key-ceremony', sub=user['id'],
                ver=version, exp=int(time.time()) + 120,
                nonce=secrets.token_hex(24), binding=token, origin=identity.workspace_url,
                manage=manage, discoverable=discoverable, state=state, context=context))
            return json_response({'options': dict(options), 'ceremony': ceremony})
        proof = accounts.read_claims(request.value('ceremony'), 'security-key-ceremony')
        if (not proof or proof['binding'] != token or proof['origin'] != identity.workspace_url
                or proof['manage'] != manage
                or (not proof.get('discoverable') and not accounts.is_current(proof))
                or (manage and proof['sub'] != user['id'])
                or not accounts.redeem_ticket(proof['nonce'], proof['exp'])):
            raise ValueError(ERROR)
        raw = request.value('credential')
        if len(raw) > 65536:
            raise ValueError(ERROR)
        response = json.loads(raw)
        if not isinstance(response, dict):
            raise ValueError(ERROR)
        discoverable = proof.get('discoverable', False)
        user = accounts.account(int(proof['sub'])) if not discoverable else None
        with closing(accounts.connect()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            if discoverable:
                assertion = AuthenticationResponse.from_dict(response)
                candidate = db.execute('''SELECT k.user_id,u.session_version FROM security_keys k
                    JOIN users u ON u.id=k.user_id WHERE k.credential=? AND k.rp=?''',
                    (assertion.raw_id, identity.workspace_host)).fetchone()
                if not candidate:
                    raise ValueError(ERROR)
                user = accounts.account(candidate['user_id'])
                version = candidate['session_version']
            else:
                current = db.execute('SELECT session_version FROM users WHERE id=?', (user['id'],)).fetchone()
                if not current or current[0] != proof['ver']:
                    raise ValueError(ERROR)
                version = proof['ver']
            rows = keys(db, user['id'], identity.workspace_host)
            if manage:
                data = fido.register_complete(proof['state'], response)
                credential = data.credential_data
                if credential is None or len(rows) >= 20:
                    raise ValueError(ERROR)
                backup_eligible = bool(data.flags & AuthenticatorData.FLAG.BE)
                backed_up = bool(data.flags & AuthenticatorData.FLAG.BS)
                if backed_up and not backup_eligible:
                    raise ValueError(ERROR)
                db.execute('''INSERT INTO security_keys(user_id,rp,credential,data,counter,name,kind,created_at,backup_eligible,backed_up)
                    VALUES (?,?,?,?,?,?,?,strftime('%Y-%m-%d %H:%M','now'),?,?)''',
                    (user['id'], identity.workspace_host, credential.credential_id, bytes(credential), data.counter,
                     proof['context']['name'], proof['context']['kind'], backup_eligible, backed_up))
            else:
                data = fido.authenticate_complete(proof['state'],
                    [AttestedCredentialData(bytes(row['data'])) for row in rows], response)
                row = next(row for row in rows if bytes(row['credential']) == data.credential_id)
                assertion = AuthenticationResponse.from_dict(response)
                auth_data = assertion.response.authenticator_data
                if discoverable:
                    if assertion.response.user_handle != str(user['id']).encode():
                        raise ValueError(ERROR)
                    policy = db.execute('SELECT required FROM security_key_settings WHERE user_id=?', (user['id'],)).fetchone()
                    if policy and policy[0]:
                        raise SettingsError('Two-factor authentication is enabled. Enter your account and password first, then confirm with your passkey.',
                                            code='password_required')
                backup_eligible = bool(auth_data.flags & AuthenticatorData.FLAG.BE)
                backed_up = bool(auth_data.flags & AuthenticatorData.FLAG.BS)
                if ((row['backup_eligible'] >= 0 and backup_eligible != bool(row['backup_eligible']))
                        or (backed_up and not backup_eligible)
                        or (row['kind'] != 'security-key' and not auth_data.is_user_verified())):
                    raise ValueError(ERROR)
                counter = auth_data.counter
                # Synced authenticators need not share one monotonic counter.
                if not backup_eligible and (counter or row['counter']) and counter <= row['counter']:
                    raise ValueError(ERROR)
                db.execute("UPDATE security_keys SET counter=?,backup_eligible=?,backed_up=?,last_used_at=strftime('%Y-%m-%d %H:%M','now') WHERE id=?",
                           (max(counter, row['counter']), backup_eligible, backed_up, row['id']))
        if manage:
            return json_response({'redirect': '/account/profile#passkeys-heading'})
        context = proof['context']
        result = identity.complete_login(request, user, context['service'], context['path'], context['state'],
                                         version=version)
        return json_response({'redirect': result.headers['Location']})
    except SettingsError as error:
        log.info('Security-key request rejected reason=%s', error.code)
        return failure(str(error), code=error.code)
    except (ValueError, KeyError, TypeError, InvalidSignature, sqlite3.IntegrityError, StopIteration, struct.error, IndexError):
        log.info('Security-key verification rejected reason=verification_failed')
        return failure(ERROR)
