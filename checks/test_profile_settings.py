"""Shared profile settings use temporary accounts and a loopback HTTP server."""
import os
from io import BytesIO
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from PIL import Image, PngImagePlugin

from dodo.auth import AccountStore, Identity
from dodo.avatars import normalize, EMPTY_PNG
from dodo.framework import Request
from dodo import pages

from checks.workspace_fixture import copy_workspace


class ProfileSettingsTests(unittest.TestCase):
    def test_picture_validation_and_metadata(self):
        picture = BytesIO()
        metadata = PngImagePlugin.PngInfo()
        metadata.add_text('private-location', 'never retain this')
        Image.new('RGBA', (400, 200), (0, 100, 0, 128)).save(picture, format='PNG', pnginfo=metadata)
        result = Image.open(BytesIO(normalize(picture.getvalue())))
        self.assertEqual(result.size, (256, 256))
        self.assertEqual(result.info, {})
        self.assertEqual(Image.open(BytesIO(EMPTY_PNG)).getpixel((0, 0)), (0, 0, 0, 0))
        for invalid in (b'', b'<svg xmlns="http://www.w3.org/2000/svg"/>', b'x' * 800_001):
            with self.assertRaises(ValueError):
                normalize(invalid)
        large = BytesIO()
        Image.new('RGB', (2001, 2000)).save(large, format='PNG')
        with self.assertRaisesRegex(ValueError, '4 million'):
            normalize(large.getvalue())
        for kind in ('JPEG', 'WEBP'):
            picture = BytesIO()
            Image.new('RGB', (20, 40)).save(picture, format=kind)
            self.assertEqual(Image.open(BytesIO(normalize(picture.getvalue()))).format, 'PNG')

    def test_shared_picture_service_gates_persistence_and_deletion(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / 'accounts.sqlite3'
            store = AccountStore(path, 'fixture-key')
            owner = store.register('owner', 'fixture-password', 'owner@example.com',
                birth_date='2000-01-01', first_name='Owner', last_name='User', dmail_local='owner',
                approved=True, terms_version=store.current_terms()['id'])
            user = store.register('sample', 'fixture-password', 'sample@example.com',
                birth_date='2000-01-01', first_name='Sample', last_name='User', dmail_local='sample',
                approved=True, terms_version=store.current_terms()['id'])
            picture = BytesIO()
            Image.new('RGB', (30, 30), 'blue').save(picture, format='PNG')
            store.set_avatar(user['id'], picture.getvalue())
            expected = store.avatar(user['id'])
            store = AccountStore(path, 'fixture-key')
            self.assertEqual(store.avatar(user['id']), expected)
            identity = Identity(store, {'fixture': 'fixture.localhost'}, 8000)
            token = store.issue(dict(sub=user['id'], aud='fixture',
                ver=store.session_version(user['id']), exp=2_000_000_000))
            request = Request('GET', '/_auth/avatar', {}, {}, {}, {identity.service_session: token})
            self.assertEqual(identity.handle_service('fixture', request).body, expected)
            request.query['account_id'] = ['999']
            self.assertEqual(identity.handle_service('fixture', request).body, expected)
            self.assertEqual(identity.handle_service('different', request).status, 401)
            identity.can_access_service = lambda service, user: False
            self.assertEqual(identity.handle_service('fixture', request).status, 403)
            identity.can_access_service = lambda service, user: True
            store.revoke_sessions(user['id'])
            self.assertEqual(identity.handle_service('fixture', request).status, 401)
            store.restrict_account(owner['id'], user['id'], delete=True)
            self.assertIsNone(store.avatar(user['id']))

    def test_initials_and_accessible_username(self):
        menu = pages.account_menu('The_biggest_DODO_admin', 'csrf')
        self.assertIn('<span aria-hidden="true">TA</span>', menu)
        self.assertIn('aria-label="Account menu: The_biggest_DODO_admin"', menu)
        self.assertIn('>The_biggest_DODO_admin</strong>', menu)
        self.assertIn('>ÕK</span>', pages.account_menu('Õie-Karu', 'csrf'))
        self.assertNotIn('<script>', pages.account_menu('<script>', 'csrf'))

    def test_profile_http_routes(self):
        repo = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory(prefix='dodo-profile-') as temporary:
            root = Path(temporary)
            copy_workspace(repo, root, activate=False)
            (root / '.env').write_text('DODO_SECRET_KEY=isolated-profile-key\nSOURCE=\n')
            env = {k: v for k, v in os.environ.items()
                   if not k.startswith(('DODO_', '_DODO_')) and k not in {'SOURCE', 'PYTHONPATH'}}
            result = subprocess.run([sys.executable, '-m', 'checks.profile_http_fixture'], cwd=root,
                                    env=env, capture_output=True, text=True, timeout=60)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
