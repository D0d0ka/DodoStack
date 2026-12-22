"""Wizard progress persists in isolated databases; service installs are mocked."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

from dodo.auth import AccountStore, Identity
from dodo.framework import Request
from dodo.setup_wizard import SetupWizard, STEPS, render


class WizardTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.accounts = AccountStore(Path(temp.name) / 'accounts.sqlite3', 'fixture')
        self.store = Mock()
        self.store.catalog.return_value = ({}, {})
        self.store.disabled.return_value = set()
        self.wizard = SetupWizard(self.accounts, self.store, {})
        self.identity = Identity(self.accounts, {}, 8000)
        self.identity.admin_tabs = {}
        self.identity.setup_wizard = self.wizard
        self.owner = dict(is_owner=True, approved=True, username='owner')

    def test_progress_visible_only_to_owner_and_disappears_permanently(self):
        self.assertIn('setup-wizard', self.identity.allowed_admin_tabs(self.owner))
        self.assertNotIn('setup-wizard', self.identity.allowed_admin_tabs(dict(is_owner=False, approved=True)))
        for step, _ in STEPS:
            self.wizard.record(step, 'done' if step == 'welcome' else 'skipped')
        self.assertTrue(self.wizard.snapshot()['complete'])
        reopened = SetupWizard(self.accounts, self.store, {})
        self.assertTrue(reopened.snapshot()['complete'])
        self.assertNotIn('setup-wizard', self.identity.allowed_admin_tabs(self.owner))

    def test_configuration_detected_and_completed_progress_survives_changes(self):
        self.wizard.config = dict(DODO_HOST='0.0.0.0', DODO_WORKSPACE_HOSTS='dodo.example.com', DODO_HTTPS='true')
        self.store.catalog.return_value = ({'todo': object()}, {})
        self.assertEqual(self.wizard.snapshot()['count'], 4)
        self.wizard.record('welcome', 'done')
        self.wizard.record('tour', 'skipped')
        self.wizard.config = {}
        self.store.catalog.return_value = ({}, {})
        self.assertTrue(self.wizard.snapshot()['complete'])

    def test_cannot_claim_unconfigured_recommendation_is_done(self):
        for step in ('network', 'domain', 'https', 'services'):
            with self.assertRaises(ValueError):
                self.wizard.record(step, 'done')
        with self.assertRaises(ValueError):
            self.wizard.record('../invalid', 'done')

    def test_owner_csrf_and_builtin_install_dispatch(self):
        request = Request('POST', '/admin/setup-wizard/install', {}, {}, {}, {self.identity.form_session: 'a' * 64})
        request.form = {'service': ['todo']}
        self.assertEqual(self.wizard.controls(request, self.identity, self.owner).status, 403)
        request.form['csrf'] = [self.identity.form_token(request)]
        self.assertEqual(self.wizard.controls(request, self.identity, dict(self.owner, is_owner=False)).status, 403)
        self.store.start_install.assert_not_called()
        result = self.wizard.controls(request, self.identity, self.owner)
        self.assertEqual(result.status, 303)
        self.assertEqual(result.headers['Location'], '/admin/servicestore/maintenance')
        self.store.start_install.assert_called_once_with('builtin', 'todo')

    def test_catalog_escaping_and_accessible_guides(self):
        service = Mock()
        service.name = '<script>alert(1)</script>'
        service.description = '<img src=x>'
        self.store.catalog.return_value = ({}, {'todo': service})
        html = render(self.wizard.snapshot(), {}, 'csrf', 'owner', '<error>')
        self.assertIn('&lt;script&gt;', html)
        self.assertNotIn('<img src=x>', html)
        self.assertIn('--configure-https', html)
        self.assertIn('Skip tour', html)
        self.assertIn('name="csrf"', html)
        self.assertIn('<progress', html)

    def test_reverse_proxy_https_is_recognized(self):
        self.wizard.config = dict(DODO_WORKSPACE_HOSTS='https://dodo.example.com:8000')
        self.assertTrue(self.wizard.snapshot()['detected']['https'])
