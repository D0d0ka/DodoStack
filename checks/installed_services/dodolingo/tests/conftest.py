"""Isolated DodoStack identity + WSGI fixtures; never open personal stores."""
from __future__ import annotations

import os
from pathlib import Path
import sys
import time

# A source checkout remains outside DodoStack. Only tests locate the sibling host.
HOST = Path(os.environ.get('DODO_STACK_ROOT', Path(__file__).resolve().parents[2] / 'DodoStack'))
sys.path.insert(0, str(HOST))

import pytest
from werkzeug.test import Client
from werkzeug.wrappers import Request, Response
from dodo.auth import AccountStore, Identity
from dodo.framework import Request as HostRequest

from app import create_app
from app.extensions import db
from app.seed import seed_database


class ServiceClient(Client):
    def __init__(self, application, identity):
        self.identity = identity
        super().__init__(application, Response)

    def register_account(self, username, email, password):
        accounts = self.identity.accounts
        account = accounts.register(username, password, email, birth_date='2000-01-01',
            first_name='Test', last_name='Learner', dmail_local=username,
            approved=True, terms_version=accounts.current_terms()['id'])
        self.sign_in(username, password)
        return account

    def sign_in(self, identity, password):
        account = self.identity.accounts.authenticate(identity, password)
        if account is None:
            raise ValueError('Invalid fixture credentials')
        token = self.identity.accounts.issue(dict(sub=account['id'], name=account['username'],
            aud='dodolingo', ver=self.identity.accounts.session_version(account['id']),
            exp=int(time.time()) + 600))
        self.set_cookie(self.identity.service_session, token)


@pytest.fixture()
def app(tmp_path):
    application = create_app('testing')
    accounts = AccountStore(tmp_path / 'accounts.sqlite3', 'isolated-shared-account-secret')
    identity = Identity(accounts, {'dodolingo': 'dodolingo.localhost'}, 80)
    identity.admin_tabs = {}

    def serve(environ, start_response):
        incoming = Request(environ)
        if incoming.path.startswith('/_auth/'):
            request = HostRequest(incoming.method, incoming.path, incoming.args.to_dict(flat=False),
                incoming.form.to_dict(flat=False), dict(incoming.headers), dict(incoming.cookies))
            result = identity.handle_service('dodolingo', request)
            if result:
                response = Response(result.body, status=result.status, headers=result.headers)
                for cookie in request.response_cookies:
                    response.headers.add('Set-Cookie', cookie)
                return response(environ, start_response)
        if incoming.path == '/static/account-menu.css':
            return Response((HOST / 'static/account-menu.css').read_bytes(), mimetype='text/css')(environ, start_response)
        user = identity.get_service_user('dodolingo', incoming.cookies.get(identity.service_session))
        return application.serve(environ, start_response, path=incoming.path,
                                 identity=identity, user=user, service='dodolingo')

    application.test_client = lambda: ServiceClient(serve, identity)
    application.test_identity = identity
    # Keep one unit-test transaction/session context, matching the old outer
    # Flask fixture. Real per-request teardown is exercised in the HTTP fixture.
    application.teardown.clear()
    with application.app_context():
        db.create_all()
        seed_database()
        yield application
        db.session.remove()
        db.drop_all()
        db.engine.dispose()


@pytest.fixture()
def client(app):
    return app.test_client()


@pytest.fixture()
def long_client(app):
    return app.test_client()
