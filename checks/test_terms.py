"""Terms enforcement with temporary account data; no personal stores."""
from contextlib import closing
from pathlib import Path
import tempfile
import re
from html import unescape
import time
import unittest
from unittest.mock import patch
from dodo.auth import AccountStore, Identity
from dodo.framework import Request


class TermsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = AccountStore(Path(self.temp.name) / 'accounts.sqlite3', 'test-key')
        self.identity = Identity(self.store, {'todo': 'todo.localhost'}, 8000)
        self.identity.admin_tabs = {}
        self.register('bootstrap', terms_version=self.store.current_terms()['id'])
        self.user = self.register('member')

    def register(self, name, **kwargs):
        return self.store.register(name, 'long-test-password', name+'@example.com',
            birth_date='2000-01-01', first_name='Test', last_name='User',
            dmail_local=name, approved=True, **kwargs)

    def request(self, path, method='GET', form=None, signed=True):
        token = self.store.issue({'sub': self.user['id'], 'name': self.user['username'],
            'aud': 'server', 'ver': self.store.session_version(self.user['id']), 'exp': int(time.time())+600})
        req = Request(method, path, {}, form or {}, {}, {self.identity.main_session: token} if signed else {})
        return req

    def test_markdown_display_and_safe_admin_source(self):
        from dodo import pages
        source = '# Title\n\n## Privacy\n\n**Strong** and *emphasis*.\n\n- First\n- Second\n\n<script>alert(1)</script>\n\n[Unsafe](javascript:alert(1))'
        terms = dict(id=1, body=source)
        for accepting in (False, True):
            html = pages.terms_page(terms, 'csrf', accepting=accepting)
            self.assertIn('<h1>Title</h1>', html)
            self.assertIn('<h2>Privacy</h2>', html)
            self.assertIn('<strong>Strong</strong>', html)
            self.assertIn('<li>First</li>', html)
            self.assertNotIn('<script>', html)
            self.assertNotIn('href="javascript:', html)
        editor = pages.terms_page(terms, 'csrf', admin=True)
        self.assertIn('# Title', editor)
        self.assertNotIn('<h1>Title</h1>', editor)
        self.assertNotIn('<script>', editor)

    def test_bundled_privacy_operator_and_deletion_notice(self):
        from dodo.auth import original_terms
        body = original_terms()
        for heading in ('Privacy Policy', 'Operator Information', 'Data Deletion'):
            self.assertIn('## ' + heading, body)
        for detail in ('disabled services', 'backup', 'Contact for support',
                       'retention periods', 'Profile settings', 'legal bases'):
            self.assertIn(detail, body)

    def test_load_original_is_a_draft_until_explicit_publication(self):
        from dodo.auth import original_terms
        self.store.set_owner('member')
        owner = self.store.account(self.user['id'])
        self.store.publish_terms(owner['id'], 'Instance-specific terms', self.store.current_terms()['id'])
        current = self.store.current_terms()
        self.store.accept_terms(owner['id'], current['id'])
        req = self.request('/admin/terms', 'POST')
        req.form = {'csrf': [self.identity.form_token(req)], 'action': ['original'], 'body': ['']}
        response = self.identity.terms_page(req, owner, admin=True)
        self.assertEqual(response.status, 200)
        self.assertIn(b'Original terms loaded into the editor', response.body)
        self.assertIn(b'Third-Party and Unofficial Services', response.body)
        self.assertIn(b'name="action" value="original" formnovalidate', response.body)
        self.assertIn(b'aria-label="DodoStack administration"', response.body)
        self.assertEqual(self.store.current_terms(), current)
        self.assertFalse(self.store.needs_terms(owner['id']))
        req.form = {'csrf': [self.identity.form_token(req)], 'body': [original_terms()],
                    'terms_version': [str(current['id'])]}
        response = self.identity.terms_page(req, owner, admin=True)
        self.assertEqual(response.headers['Location'], '/terms/accept')
        self.assertEqual(self.store.current_terms()['body'], original_terms())
        self.assertTrue(self.store.needs_terms(owner['id']))

    def test_original_action_keeps_owner_and_csrf_gates_and_handles_missing_file(self):
        current = self.store.current_terms()
        req = self.request('/admin/terms', 'POST', form={'action': ['original']})
        member = self.store.account(self.user['id'])
        self.assertEqual(self.identity.terms_page(req, member, admin=True).status, 403)
        self.assertEqual(self.identity.terms_page(req, None, admin=True).headers['Location'], '/login')
        self.store.set_owner('member')
        owner = self.store.account(self.user['id'])
        self.assertEqual(self.identity.terms_page(req, owner, admin=True).status, 403)
        req.form['csrf'] = [self.identity.form_token(req)]
        req.form['body'] = ['Unsaved <draft>']
        with patch('dodo.auth.original_terms', side_effect=OSError('private-file-path')):
            response = self.identity.terms_page(req, owner, admin=True)
        self.assertEqual(response.status, 200)
        self.assertIn(b'The original terms could not be loaded', response.body)
        self.assertIn(b'Unsaved &lt;draft&gt;', response.body)
        self.assertNotIn(b'private-file-path', response.body)
        self.assertEqual(self.store.current_terms(), current)
        for path in ('/terms', '/terms/accept'):
            response = self.identity.terms_page(self.request(path), owner)
            self.assertNotIn(b'Load original terms', response.body)

    def owner_request(self, action, **fields):
        self.store.set_owner('member')
        owner = self.store.account(self.user['id'])
        req = self.request('/admin/terms', 'POST')
        req.form = {key: [str(value)] for key, value in fields.items()}
        req.form.update(csrf=[self.identity.form_token(req)], action=[action])
        return self.identity.terms_page(req, owner, admin=True)

    def test_preview_uses_unsaved_markdown_and_preserves_revision_without_publishing(self):
        current = self.store.current_terms()
        body = '# Draft title\n\n**Draft bold** <script>alert(1)</script>\n\n[Unsafe](javascript:alert(1))'
        response = self.owner_request('preview', body=body, terms_version=current['id'])
        self.assertEqual(response.status, 200)
        self.assertIn(b'<h1>Draft title</h1>', response.body)
        self.assertIn(b'<strong>Draft bold</strong>', response.body)
        self.assertNotIn(b'<script>', response.body)
        self.assertNotIn(b'href="javascript:', response.body)
        self.assertIn(b'Draft preview', response.body)
        editor = re.search(rb'<textarea[^>]*>(.*?)</textarea>', response.body, re.S).group(1).decode()
        self.assertEqual(unescape(editor), body)
        self.assertEqual(self.store.current_terms(), current)
        self.store.publish_terms(self.user['id'], 'Another owner published this', current['id'])
        response = self.owner_request('preview', body=body, terms_version=current['id'])
        self.assertIn(('name="terms_version" value="' + str(current['id']) + '"').encode(), response.body)
        response = self.owner_request('publish', body=body, terms_version=current['id'])
        self.assertIn(b'The terms have changed', response.body)
        self.assertEqual(self.store.current_terms()['body'], 'Another owner published this')
        self.assertIn(b'Enter terms between', self.owner_request('preview', body='x' * 100001).body)
        self.assertIn(b'Draft preview', self.owner_request('preview', body='').body)

    def test_bundled_update_is_offered_to_owners_and_keep_persists_across_restart(self):
        from dodo.auth import original_terms
        original = original_terms()
        self.store.set_owner('member')
        self.store.publish_terms(self.user['id'], 'Custom instance terms', self.store.current_terms()['id'])
        current = self.store.current_terms()
        self.store.accept_terms(self.user['id'], current['id'])
        self.assertFalse(self.store.terms_source()['available'])
        with patch('dodo.auth.original_terms', return_value=original + '\nUpdated bundled terms.'):
            self.assertTrue(self.store.terms_source()['available'])
            restarted = AccountStore(self.store.path, 'test-key')
            self.assertTrue(restarted.terms_source()['available'])
            owner = self.store.account(self.user['id'])
            self.assertIn('terms', self.identity.allowed_admin_tabs(owner))
            self.assertIn(b'Terms update available', self.identity.handle_main(self.request('/')).body)
            editor = self.identity.terms_page(self.request('/admin/terms'), owner, admin=True)
            self.assertIn(b'Keep current terms', editor.body)
            self.assertEqual(editor.body.count(b'aria-label="Terms update available"'), 1)
            member = self.register('another', terms_version=current['id'])
            self.assertNotIn('terms', self.identity.allowed_admin_tabs(member))
            self.assertEqual(self.store.current_terms(), current)
            response = self.owner_request('keep', source_revision=self.store.terms_source()['digest'])
            self.assertIn(b'Current published terms kept', response.body)
            self.assertIn(b'Custom instance terms</textarea>', response.body)
            self.assertFalse(AccountStore(self.store.path, 'test-key').terms_source()['available'])
            self.assertEqual(self.store.current_terms(), current)
            self.assertFalse(self.store.needs_terms(self.user['id']))
        with patch('dodo.auth.original_terms', return_value=original + '\nA later update.'):
            self.assertTrue(self.store.terms_source()['available'])

    def test_bundled_update_publication_is_explicit_and_checks_source_revision(self):
        from dodo.auth import original_terms
        original = original_terms()
        current = self.store.current_terms()
        with patch('dodo.auth.original_terms', return_value=original + '\nNew terms.'):
            source = self.store.terms_source()
            response = self.owner_request('original', terms_version=current['id'])
            self.assertEqual(self.store.current_terms(), current)
            self.assertTrue(self.store.terms_source()['available'])
            response = self.owner_request('preview', body=source['body'], terms_version=current['id'],
                                          source_revision=source['digest'])
            self.assertTrue(self.store.terms_source()['available'])
            with patch('dodo.auth.original_terms', return_value=original + '\nNewer terms.'):
                for action in ('publish', 'keep'):
                    response = self.owner_request(action, body=source['body'], terms_version=current['id'],
                                                  source_revision=source['digest'])
                    self.assertIn(b'The bundled terms have changed', response.body)
                self.assertEqual(self.store.current_terms(), current)
            response = self.owner_request('publish', body=source['body'], terms_version=current['id'],
                                          source_revision=source['digest'])
            self.assertEqual(response.headers['Location'], '/terms/accept')
            self.assertEqual(self.store.current_terms()['body'], source['body'])
            self.assertFalse(self.store.terms_source()['available'])
            self.assertTrue(self.store.needs_terms(self.user['id']))

    def test_source_tracking_migration_preserves_custom_terms(self):
        from dodo.auth import original_terms
        original = original_terms()
        self.store.set_owner('member')
        self.store.publish_terms(self.user['id'], 'Keep my custom terms', self.store.current_terms()['id'])
        current = self.store.current_terms()
        with closing(self.store.connect()) as db, db:
            db.execute('DROP TABLE terms_source_state')
        self.store = AccountStore(self.store.path, 'test-key')
        self.assertFalse(self.store.terms_source()['available'])
        self.assertEqual(self.store.current_terms(), current)
        with patch('dodo.auth.original_terms', return_value=original + '\nUpdated.'):
            self.assertTrue(AccountStore(self.store.path, 'test-key').terms_source()['available'])
        with self.assertRaises(PermissionError):
            self.store.keep_current_terms(self.user['id'] + 100, 'ignored')
        for action in ('preview', 'keep'):
            req = self.request('/admin/terms', 'POST', form={'action': [action]})
            self.assertEqual(self.identity.terms_page(req, self.store.account(self.user['id']), admin=True).status, 403)

    def test_acceptance_instruction_is_prominent_and_links_to_agreement(self):
        response = self.identity.terms_page(self.request('/terms/accept'), self.store.account(self.user['id']))
        self.assertIn(b'class="terms-accept-notice"', response.body)
        self.assertIn(b'<strong>Please accept the current terms before continuing to DodoStack.</strong>', response.body)
        self.assertIn(b'href="#terms-agreement"', response.body)
        self.assertIn(b'id="terms-agreement"', response.body)

    def test_existing_account_and_live_service_session(self):
        req = self.request('/')
        self.assertEqual(self.identity.handle_main(req).headers['Location'], '/terms/accept')
        service = self.store.issue({'sub': self.user['id'], 'name': 'member', 'aud': 'todo',
            'ver': self.store.session_version(self.user['id']), 'exp': int(time.time())+600})
        self.assertIsNone(self.identity.get_service_user('todo', service))
        version = self.store.current_terms()['id']
        self.store.accept_terms(self.user['id'], version)
        self.assertIsNotNone(self.identity.get_service_user('todo', service))
        self.store.set_owner('member')
        self.store.publish_terms(self.user['id'], 'Changed terms', version)
        self.assertIsNone(self.identity.get_service_user('todo', service))
        with self.assertRaises(ValueError):
            self.store.accept_terms(self.user['id'], version)

    def test_acceptance_csrf_and_checkbox(self):
        req = self.request('/terms/accept', 'POST')
        self.assertEqual(self.identity.handle_main(req).status, 403)
        req.form = {'csrf': [self.identity.form_token(req)], 'terms_version': [str(self.store.current_terms()['id'])]}
        self.identity.handle_main(req)
        self.assertTrue(self.store.needs_terms(self.user['id']))
        req.form['accept_terms'] = ['yes']
        self.assertEqual(self.identity.handle_main(req).headers['Location'], '/')
        self.assertFalse(self.store.needs_terms(self.user['id']))
        self.assertEqual(self.identity.handle_main(self.request('/terms/accept', signed=False)).headers['Location'], '/login')

    def test_registration_atomic_and_admin_permissions(self):
        version = self.store.current_terms()['id']
        other = self.register('other', terms_version=version)
        self.assertFalse(self.store.needs_terms(other['id']))
        self.assertTrue(self.store.needs_terms(self.user['id']))
        with self.assertRaises(ValueError):
            self.register('stale', terms_version=0)
        with closing(self.store.connect()) as db:
            self.assertIsNone(db.execute("SELECT 1 FROM users WHERE username='stale'").fetchone())
        with self.assertRaises(PermissionError):
            self.store.publish_terms(self.user['id'], 'unauthorized', version)
        self.store.set_owner('member')
        self.store.publish_terms(self.user['id'], self.store.current_terms()['body'], version)
        self.assertEqual(self.store.current_terms()['id'], version)
        response = self.identity.terms_page(self.request('/admin/terms'), self.store.account(other['id']), admin=True)
        self.assertEqual(response.status, 403)

    def test_signup_requires_agreement_and_shows_version(self):
        response = self.identity.handle_main(self.request('/signup', signed=False))
        self.assertIn(b'name="accept_terms"', response.body)
        req = self.request('/signup', 'POST', signed=False)
        req.cookies[self.identity.form_session] = 'a' * 64
        req.form = {'csrf': [self.identity.form_token(req)], 'username': ['newuser']}
        response = self.identity.handle_main(req)
        self.assertIn(b'You must agree', response.body)


if __name__ == '__main__':
    unittest.main()
