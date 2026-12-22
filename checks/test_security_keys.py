"""Real ES256 signatures against temporary shared accounts; no device or personal data."""
from contextlib import closing
import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives import hashes
from fido2 import cbor
from fido2.cose import ES256
from fido2.utils import websafe_encode
from fido2.webauthn import Aaguid, AttestedCredentialData, AuthenticatorData

from dodo.auth import AccountStore, Identity
from dodo.framework import Request
from dodo import security_keys


class SecurityKeyTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.accounts = AccountStore(Path(self.temp.name) / 'accounts.db', 'test-secret')
        self.identity = Identity(self.accounts, {'test': 'test.localhost'}, 80)
        self.cookies = {self.identity.form_session: 'a' * 64}
        self.users = [self.accounts.register(name, 'fixture-password', name + '@example.com',
            birth_date='2000-01-01', first_name='Test', last_name='User', dmail_local=name, approved=True,
            terms_version=self.accounts.current_terms()['id']) for name in ('alice', 'bob')]
        self.private = ec.generate_private_key(ec.SECP256R1())
        self.credential_id = b'isolated-credential'

    def request(self, path, form=None):
        if self.identity.main_session not in self.cookies:
            self.cookies.setdefault(self.identity.form_session, 'a' * 64)
        request = Request('POST' if form is not None else 'GET', path, {},
            {k: [str(v)] for k, v in (form or {}).items()}, {}, dict(self.cookies))
        if form is not None:
            request.form.setdefault('csrf', [self.identity.form_token(request)])
        return request

    def call(self, path, form=None):
        request = self.request(path, form)
        result = self.identity.handle_main(request)
        for item in request.response_cookies:
            name, value = item.split(';', 1)[0].split('=', 1)
            if value:
                self.cookies[name] = value
            else:
                self.cookies.pop(name, None)
        return result

    def login(self, name='alice'):
        return self.call('/login', dict(username=name, password='fixture-password'))

    def begin(self, register=False, **extra):
        form = dict(current='fixture-password', name='Flipper Zero', username='alice')
        form.update(extra)
        result = self.call((security_keys.MANAGE if register else security_keys.PREFIX) + 'begin', form)
        self.assertEqual(result.status, 200, result.body)
        return json.loads(result.body)

    def response(self, begin, register=False, counter=1, origin='http://localhost', private=None,
                 presence=True, rp='localhost', cross_origin=False, u2f=False,
                 verified=False, backup_eligible=False, backed_up=False, user_handle=None):
        client = json.dumps(dict(type='webauthn.create' if register else 'webauthn.get',
            challenge=begin['options']['publicKey']['challenge'], origin=origin, crossOrigin=cross_origin)).encode()
        flags = AuthenticatorData.FLAG.UP if presence else 0
        if verified:
            flags |= AuthenticatorData.FLAG.UV
        if backup_eligible:
            flags |= AuthenticatorData.FLAG.BE
        if backed_up:
            flags |= AuthenticatorData.FLAG.BS
        credential = b''
        if register:
            flags |= AuthenticatorData.FLAG.AT
            credential = AttestedCredentialData.create(Aaguid.NONE, self.credential_id, ES256.from_cryptography_key(self.private.public_key()))
        auth = AuthenticatorData.create(hashlib.sha256(rp.encode()).digest(), flags, counter, credential)
        response = dict(clientDataJSON=websafe_encode(client))
        if register:
            statement = {}
            if u2f:
                from datetime import datetime, timedelta, timezone
                from cryptography import x509
                from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
                subject = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, 'Isolated U2F')])
                now = datetime.now(timezone.utc)
                cert = (x509.CertificateBuilder().subject_name(subject).issuer_name(subject)
                    .public_key(self.private.public_key()).serial_number(1)
                    .not_valid_before(now - timedelta(days=1)).not_valid_after(now + timedelta(days=1))
                    .sign(self.private, hashes.SHA256()))
                public = self.private.public_key().public_bytes(Encoding.X962, PublicFormat.UncompressedPoint)
                signed = b'\0' + auth.rp_id_hash + hashlib.sha256(client).digest() + self.credential_id + public
                statement = {'x5c': [cert.public_bytes(Encoding.DER)],
                             'sig': self.private.sign(signed, ec.ECDSA(hashes.SHA256()))}
            response['attestationObject'] = websafe_encode(cbor.encode(dict(
                fmt='fido-u2f' if u2f else 'none', authData=bytes(auth), attStmt=statement)))
        else:
            signature = (private or self.private).sign(bytes(auth) + hashlib.sha256(client).digest(), ec.ECDSA(hashes.SHA256()))
            response.update(authenticatorData=websafe_encode(auth), signature=websafe_encode(signature))
            if user_handle is not None:
                response['userHandle'] = websafe_encode(user_handle)
        return json.dumps(dict(id=websafe_encode(self.credential_id), rawId=websafe_encode(self.credential_id),
                              type='public-key', response=response))

    def finish(self, begin, register=False, **extra):
        return self.call((security_keys.MANAGE if register else security_keys.PREFIX) + 'finish',
            dict(ceremony=begin['ceremony'], credential=self.response(begin, register, **extra)))

    def register(self):
        self.login()
        begin = self.begin(True)
        self.assertEqual(self.finish(begin, True).status, 200)
        return begin

    def test_begin_explains_enrollment_without_exposing_account_or_key_state(self):
        def rejected(name):
            result = self.call(security_keys.PREFIX + 'begin', dict(username=name))
            self.assertEqual(result.status, 400)
            return json.loads(result.body)
        unknown = rejected('missing')
        no_key = rejected('alice')
        self.assertEqual(unknown, no_key)
        self.assertEqual(no_key['code'], 'sign_in_unavailable')
        self.assertIn('Add passkey', no_key['error'])
        self.register()
        with closing(self.accounts.connect()) as db, db:
            db.execute('INSERT INTO security_key_settings VALUES (?,1)', (self.users[0]['id'],))
        self.assertEqual(rejected('alice'), no_key)

    def test_expired_password_step_does_not_fall_back_to_key_only(self):
        self.register()
        result = self.call(security_keys.PREFIX + 'begin', dict(username='alice', pending='expired-proof'))
        self.assertEqual(result.status, 400)
        data = json.loads(result.body)
        self.assertEqual(data['code'], 'password_step_expired')
        self.assertIn('enter your password again', data['error'])

    def test_security_key_accepts_the_same_identifiers_as_password_login(self):
        self.register()
        for counter, identifier in enumerate(('alice', 'alice@example.com', 'alice@dmail',
                                              ' ALICE@EXAMPLE.COM ', 'ALICE@DMAIL'), start=2):
            with self.subTest(identifier=identifier):
                self.cookies.pop(self.identity.main_session, None)
                begin = self.begin(username=identifier)
                self.assertEqual(self.finish(begin, counter=counter).status, 200)
                self.assertEqual(self.identity.main_user(self.request('/'))['id'], self.users[0]['id'])
                self.assertEqual(self.accounts.authenticate(identifier, 'fixture-password')['id'], self.users[0]['id'])
        with closing(self.accounts.connect()) as db, db:
            db.execute('INSERT INTO security_key_settings VALUES (?,1)', (self.users[0]['id'],))
        for identifier in ('alice', 'alice@example.com', 'alice@dmail'):
            result = self.call(security_keys.PREFIX + 'begin', dict(username=identifier))
            self.assertEqual(result.status, 400)
            self.assertEqual(json.loads(result.body)['code'], 'sign_in_unavailable')

    def test_identifier_lookup_is_bounded_and_omits_personal_fields_and_hashes(self):
        result = self.accounts.sign_in_account('alice@example.com')
        self.assertEqual(set(result), {'id', 'username', 'ver'})
        for invalid in ('', ' ', 'a' * 255, 'invalid@', 'unknown@example.com', 'unknown@dmail'):
            self.assertIsNone(self.accounts.sign_in_account(invalid))

    def register_passkey(self, **extra):
        self.login()
        begin = self.begin(True, kind='passkey')
        result = self.finish(begin, True, verified=True, **extra)
        self.assertEqual(result.status, 200, result.body)
        return begin

    def test_passkey_and_phone_registration_require_residency_and_verification(self):
        self.login()
        for kind in ('passkey', 'phone'):
            begin = self.begin(True, kind=kind)
            selection = begin['options']['publicKey']['authenticatorSelection']
            self.assertEqual(selection['userVerification'], 'required')
            self.assertEqual(selection['residentKey'], 'required')
            self.assertNotIn('authenticatorAttachment', selection)
            if kind == 'phone':
                self.assertEqual(begin['options']['publicKey']['hints'], ['hybrid'])
            self.assertEqual(self.finish(begin, True).status, 400)
        self.register_passkey()
        self.assertEqual(self.finish(self.begin(), verified=False, counter=2).status, 400)
        self.assertEqual(self.finish(self.begin(), verified=True, counter=2).status, 200)
        with closing(self.accounts.connect()) as db:
            row = security_keys.keys(db, self.users[0]['id'], 'localhost')[0]
            self.assertEqual(row['kind'], 'passkey')
            self.assertTrue(row['created_at'])
            self.assertTrue(row['last_used_at'])

    def test_discoverable_passkey_without_identifier_and_wrong_user_handle(self):
        self.register_passkey()
        self.cookies.pop(self.identity.main_session)
        begin = self.begin(username='')
        options = begin['options']['publicKey']
        self.assertFalse(options.get('allowCredentials'))
        self.assertEqual(options['userVerification'], 'required')
        self.assertEqual(self.finish(begin, counter=2, verified=True, user_handle=b'wrong').status, 400)
        begin = self.begin(username='')
        self.assertEqual(self.finish(begin, counter=2, verified=True,
            user_handle=str(self.users[0]['id']).encode()).status, 200)
        self.assertEqual(self.identity.main_user(self.request('/'))['id'], self.users[0]['id'])
        self.assertEqual(self.finish(begin, counter=3, verified=True,
            user_handle=str(self.users[0]['id']).encode()).status, 400)

    def test_mixed_security_key_and_device_passkey_remain_usable(self):
        self.register()
        physical_id = self.credential_id
        self.credential_id = b'isolated-device-passkey'
        self.register_passkey()
        self.cookies.pop(self.identity.main_session)
        begin = self.begin()
        self.assertEqual({item['id'] for item in begin['options']['publicKey']['allowCredentials']},
                         {websafe_encode(physical_id), websafe_encode(self.credential_id)})
        self.assertEqual(self.finish(begin, verified=True, counter=2).status, 200)
        self.cookies.pop(self.identity.main_session)
        self.credential_id = physical_id
        self.assertEqual(self.finish(self.begin(), counter=2).status, 200)

    def test_device_choice_is_available_on_signed_out_login_only(self):
        login = self.call('/login').body.decode()
        self.assertIn('name="passkey_device"', login)
        self.assertIn('value="internal"', login)
        self.assertNotIn('name="passkey_device"', self.call('/signup').body.decode())

    def test_discoverable_passkey_cannot_bypass_two_factor(self):
        self.register_passkey()
        self.assertEqual(self.call(security_keys.MANAGE + 'mode',
            dict(current='fixture-password', required='1')).status, 303)
        self.cookies.pop(self.identity.main_session)
        result = self.finish(self.begin(username=''), verified=True, counter=2,
            user_handle=str(self.users[0]['id']).encode())
        self.assertEqual(result.status, 400)
        self.assertEqual(json.loads(result.body)['code'], 'password_required')
        self.assertNotIn(self.identity.main_session, self.cookies)

    def test_synced_passkey_counters_and_backup_flags(self):
        self.register_passkey(backup_eligible=True, counter=4)
        self.assertEqual(self.finish(self.begin(), verified=True, backup_eligible=True,
            backed_up=True, counter=0).status, 200)
        self.assertEqual(self.finish(self.begin(), verified=True, backup_eligible=True,
            backed_up=True, counter=0).status, 200)
        self.assertEqual(self.finish(self.begin(), verified=True, backup_eligible=False, counter=5).status, 400)
        self.assertEqual(self.finish(self.begin(), verified=False, backup_eligible=True, counter=0).status, 400)

    def test_rename_is_owned_password_verified_and_escaped(self):
        self.register()
        with closing(self.accounts.connect()) as db:
            key_id = security_keys.keys(db, self.users[0]['id'], 'localhost')[0]['id']
        self.assertEqual(self.call(security_keys.MANAGE + 'rename',
            dict(current='wrong', key=key_id, name='New')).status, 400)
        self.assertEqual(self.call(security_keys.MANAGE + 'rename',
            dict(current='fixture-password', key=key_id, name='<script>New</script>')).status, 303)
        html = security_keys.settings(self.identity, self.users[0], 'csrf')
        self.assertIn('&lt;script&gt;New&lt;/script&gt;', html)
        self.assertNotIn('<script>New</script>', html)
        self.login('bob')
        self.assertEqual(self.call(security_keys.MANAGE + 'rename',
            dict(current='fixture-password', key=key_id, name='Other')).status, 400)

    def test_existing_u2f_rows_migrate_without_reenrollment(self):
        self.register()
        with closing(self.accounts.connect()) as db, db:
            db.execute('ALTER TABLE security_keys RENAME TO old_keys')
            db.execute('''CREATE TABLE security_keys (id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                rp TEXT NOT NULL,credential BLOB NOT NULL UNIQUE,data BLOB NOT NULL,
                counter INTEGER NOT NULL DEFAULT 0,name TEXT NOT NULL)''')
            db.execute('INSERT INTO security_keys SELECT id,user_id,rp,credential,data,counter,name FROM old_keys')
            db.execute('DROP TABLE old_keys')
        self.accounts = AccountStore(self.accounts.path, 'test-secret')
        self.identity.accounts = self.accounts
        with closing(self.accounts.connect()) as db:
            row = security_keys.keys(db, self.users[0]['id'], 'localhost')[0]
            self.assertEqual(row['kind'], 'security-key')
        self.assertEqual(self.finish(self.begin(), counter=2).status, 200)

    def test_passwordless_real_signature_and_replay(self):
        self.register()
        self.cookies.pop(self.identity.main_session)
        begin = self.begin()
        self.assertEqual(self.finish(begin, counter=2).status, 200)
        self.assertIsNotNone(self.identity.main_user(self.request('/')))
        self.assertEqual(self.finish(begin, counter=3).status, 400)

    def test_wrong_origin_signature_counter_and_browser(self):
        self.register()
        self.assertEqual(self.finish(self.begin(), origin='https://evil.example').status, 400)
        self.assertEqual(self.finish(self.begin(), private=ec.generate_private_key(ec.SECP256R1())).status, 400)
        self.assertEqual(self.finish(self.begin(), counter=1).status, 400)
        begin = self.begin()
        self.cookies = {self.identity.form_session: 'b' * 64}
        self.assertEqual(self.finish(begin, counter=2).status, 400)

    def test_enforced_two_factor_and_disable(self):
        self.register()
        result = self.call(security_keys.MANAGE + 'mode', dict(current='fixture-password', required='1'))
        self.assertEqual(result.status, 303)
        self.cookies.pop(self.identity.main_session)
        result = self.login()
        self.assertEqual(result.status, 200)
        self.assertNotIn(self.identity.main_session, self.cookies)
        self.assertIn('name="passkey_device"', result.body.decode())
        self.assertIn('value="internal"', result.body.decode())
        import re
        pending = re.search(r'name="pending" value="([^"]+)"', result.body.decode()).group(1)
        self.assertEqual(self.call(security_keys.PREFIX + 'begin', dict(username='alice')).status, 400)
        begin = self.begin(pending=pending)
        self.assertEqual(self.finish(begin, counter=2).status, 200)
        old = self.cookies[self.identity.main_session]
        result = self.call(security_keys.MANAGE + 'remove', dict(current='fixture-password', key='1'))
        self.assertEqual(result.status, 400)
        self.assertEqual(self.call(security_keys.MANAGE + 'mode', dict(current='fixture-password', required='0')).status, 303)
        self.assertIsNone(self.identity.session_user(old, 'server'))
        self.assertFalse(security_keys.required(self.accounts, self.users[0]['id']))

    def test_management_access_csrf_isolation_and_password(self):
        self.assertEqual(self.call(security_keys.MANAGE + 'begin', {}).status, 401)
        self.register()
        self.assertEqual(self.call(security_keys.MANAGE + 'begin', dict(csrf='bad')).status, 403)
        self.assertEqual(self.call(security_keys.MANAGE + 'begin', dict(current='wrong')).status, 400)
        self.login('bob')
        self.assertEqual(self.call(security_keys.MANAGE + 'remove', dict(current='fixture-password', key='1')).status, 400)
        with closing(self.accounts.connect()) as db:
            self.assertEqual(len(security_keys.keys(db, self.users[0]['id'], 'localhost')), 1)
        self.assertEqual(self.call(security_keys.MANAGE + 'begin').status, 405)

    def test_remove_last_key_explicitly_disables_two_factor_and_revokes_old_proofs(self):
        self.register()
        self.call(security_keys.MANAGE + 'mode', dict(current='fixture-password', required='1'))
        old_session = self.cookies[self.identity.main_session]
        html = security_keys.settings(self.identity, self.users[0], 'csrf')
        self.assertIn('Remove and turn off 2FA', html)
        self.assertIn('formnovalidate', html)
        self.assertNotIn('No API keys or extra server setup.', html)
        with closing(self.accounts.connect()) as db:
            key_id = security_keys.keys(db, self.users[0]['id'], 'localhost')[0]['id']
        data = dict(key=key_id, name='', current='wrong', disable_2fa='yes')
        self.assertEqual(self.call(security_keys.MANAGE + 'remove', data).status, 400)
        self.assertTrue(security_keys.required(self.accounts, self.users[0]['id']))
        data['current'] = 'fixture-password'
        self.assertEqual(self.call(security_keys.MANAGE + 'remove', dict(data, csrf='bad')).status, 403)
        self.assertEqual(self.call(security_keys.MANAGE + 'remove', dict(data, disable_2fa='')).status, 400)
        self.assertTrue(security_keys.required(self.accounts, self.users[0]['id']))
        self.assertEqual(self.call(security_keys.MANAGE + 'remove', data).status, 303)
        self.assertFalse(security_keys.required(self.accounts, self.users[0]['id']))
        with closing(self.accounts.connect()) as db:
            self.assertEqual(security_keys.keys(db, self.users[0]['id'], 'localhost'), [])
        self.assertIsNone(self.identity.session_user(old_session, 'server'))
        self.assertIsNotNone(self.identity.main_user(self.request('/')))

    def test_remove_one_of_multiple_keys_preserves_two_factor(self):
        self.register()
        self.credential_id = b'spare-credential'
        begin = self.begin(True)
        self.assertEqual(self.finish(begin, True).status, 200)
        self.call(security_keys.MANAGE + 'mode', dict(current='fixture-password', required='1'))
        with closing(self.accounts.connect()) as db:
            key_id = security_keys.keys(db, self.users[0]['id'], 'localhost')[0]['id']
        self.assertEqual(self.call(security_keys.MANAGE + 'remove',
            dict(key=key_id, current='fixture-password', disable_2fa='yes')).status, 303)
        self.assertTrue(security_keys.required(self.accounts, self.users[0]['id']))
        with closing(self.accounts.connect()) as db:
            self.assertEqual(len(security_keys.keys(db, self.users[0]['id'], 'localhost')), 1)

    def test_remove_without_two_factor_and_reject_foreign_key(self):
        self.register()
        with closing(self.accounts.connect()) as db:
            key_id = security_keys.keys(db, self.users[0]['id'], 'localhost')[0]['id']
        self.login('bob')
        self.assertEqual(self.call(security_keys.MANAGE + 'remove',
            dict(key=key_id, current='fixture-password', disable_2fa='yes')).status, 400)
        self.login()
        begin = self.begin()
        self.assertEqual(self.call(security_keys.MANAGE + 'remove',
            dict(key=key_id, current='fixture-password')).status, 303)
        self.assertEqual(self.finish(begin, counter=2).status, 400)
        with closing(self.accounts.connect()) as db:
            self.assertEqual(security_keys.keys(db, self.users[0]['id'], 'localhost'), [])

    def test_u2f_registration_presence_rp_and_zero_counter(self):
        self.login()
        begin = self.begin(True)
        selection = begin['options']['publicKey']['authenticatorSelection']
        self.assertEqual(selection['userVerification'], 'discouraged')
        self.assertEqual(selection['residentKey'], 'discouraged')
        self.assertEqual(self.finish(begin, True, u2f=True, counter=0).status, 200)
        self.assertEqual(self.finish(self.begin(), counter=0).status, 200)
        self.assertEqual(self.finish(self.begin(), counter=0, presence=False).status, 400)
        self.assertEqual(self.finish(self.begin(), counter=0, rp='evil.example').status, 400)
        self.assertEqual(self.finish(self.begin(), counter=0, cross_origin=True).status, 400)

    def test_service_ticket_terms_and_action_binding(self):
        self.register()
        begin = self.begin(service='test', path='/private', state='d' * 64)
        self.assertEqual(self.finish(begin, True).status, 400)
        result = json.loads(self.finish(begin, counter=2).body)
        self.assertTrue(result['redirect'].startswith('http://test.localhost/_auth/callback?ticket='))
        with closing(self.accounts.connect()) as db, db:
            db.execute("INSERT INTO terms_versions(body) VALUES ('new terms')")
        result = json.loads(self.finish(self.begin(), counter=3).body)
        self.assertEqual(result['redirect'], '/terms/accept')

    def test_two_factor_activation_during_login_does_not_upgrade_old_proof(self):
        from unittest.mock import patch
        self.register()
        self.cookies.pop(self.identity.main_session)

        def activate(accounts, user_id):
            with closing(accounts.connect()) as db, db:
                db.execute('INSERT OR REPLACE INTO security_key_settings VALUES (?,1)', (user_id,))
                db.execute('UPDATE users SET session_version=session_version+1 WHERE id=?', (user_id,))
            return False  # The sign-in had already read the previous setting.

        with patch.object(security_keys, 'required', side_effect=activate):
            self.login()
        self.assertIsNone(self.identity.main_user(self.request('/')))
        with closing(self.accounts.connect()) as db, db:
            db.execute('DELETE FROM security_key_settings')
        self.cookies = {self.identity.form_session: 'a' * 64}
        with patch.object(security_keys, 'required', side_effect=activate):
            begin = self.begin()
        self.assertEqual(self.finish(begin, counter=2).status, 400)
        self.assertNotIn(self.identity.main_session, self.cookies)

    def test_expired_revoked_and_account_gates(self):
        self.register()
        begin = self.begin()
        proof = self.accounts.read_claims(begin['ceremony'], 'security-key-ceremony')
        proof['exp'] = 1
        begin['ceremony'] = self.accounts.issue(proof)
        self.assertEqual(self.finish(begin).status, 400)
        begin = self.begin()
        self.accounts.revoke_sessions(self.users[0]['id'])
        self.assertEqual(self.finish(begin).status, 400)
        with closing(self.accounts.connect()) as db, db:
            db.execute('UPDATE users SET approved=0 WHERE id=?', (self.users[0]['id'],))
        begin = self.begin()
        result = json.loads(self.finish(begin, counter=2).body)
        self.assertEqual(result['redirect'], '/account/pending')


class AuthRateLimitTests(unittest.TestCase):
    def test_password_defaults_and_separate_bounded_budgets(self):
        from unittest.mock import patch
        from dodo.auth import AuthRateLimit
        with patch('dodo.auth.time.monotonic', return_value=100) as now:
            password = AuthRateLimit()
            begin = AuthRateLimit(peer_limit=20, total_limit=24)
            finish = AuthRateLimit(peer_limit=20, total_limit=24)
            for _ in range(10):
                self.assertEqual(password.retry_after('peer'), 0)
            self.assertEqual(password.retry_after('peer'), 61)
            for _ in range(20):
                self.assertEqual(begin.retry_after('peer'), 0)
                self.assertEqual(finish.retry_after('peer'), 0)
            self.assertEqual(begin.retry_after('peer'), 61)
            for _ in range(4):
                self.assertEqual(begin.retry_after('other'), 0)
            self.assertEqual(begin.retry_after('new'), 61)
            now.return_value = 161
            self.assertEqual(password.retry_after('peer'), 0)
            self.assertEqual(begin.retry_after('peer'), 0)
            self.assertEqual(finish.retry_after('peer'), 0)


if __name__ == '__main__':
    unittest.main()
