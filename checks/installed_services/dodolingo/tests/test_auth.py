"""Shared sign-in, session revocation, mapping and CSRF regression checks."""
from __future__ import annotations

import re
from sqlalchemy import select

from app.extensions import db
from app.identity import profiles
from app.models import User, UserProfile, UserCurrency
from .helpers import get_user, login, logout, register


def test_shared_account_creates_only_local_learning_profile(client):
    register(client)
    user = get_user()
    shared = client.identity.accounts.authenticate('learner', 'secret123')
    assert user.password_hash == ''
    assert user.email == f'{shared["id"]}@accounts.dodostack.invalid'
    assert user.profile.display_name == 'learner'
    assert user.currency.coins == 100
    assert db.session.execute(select(profiles.links.c.account_id).where(
        profiles.links.c.profile_id == user.id)).scalar_one() == shared['id']


def test_login_and_signup_delegate_to_workspace(client):
    for path in ['/login', '/auth/login']:
        response = client.get(path)
        assert response.status_code == 303
        assert response.headers['Location'].startswith('http://localhost/auth/authorize?')
    for path in ['/signup', '/auth/register']:
        assert client.get(path).headers['Location'].startswith('http://localhost/signup?')
    assert User.query.count() == 0
    assert client.post('/auth/register', data={'username': 'attacker'}).status_code == 405
    assert client.post('/auth/login', data={'identity': 'attacker'}).status_code == 405
    assert client.post('/auth/demo').status_code == 404


def test_protected_routes_require_shared_signin(client):
    for path in ['/', '/dashboard', '/courses', '/profile', '/practice', '/shop', '/leaderboard']:
        response = client.get(path)
        assert response.status_code == 303
        assert '/auth/authorize' in response.headers['Location']
    assert client.get('/api/practice/queue').status_code == 401


def test_logout_revokes_shared_session(client):
    register(client)
    old_session = client.get_cookie(client.identity.service_session).value
    assert logout(client).status_code == 303
    assert client.identity.get_service_user('dodolingo', old_session) is None
    assert client.get('/dashboard').status_code == 303
    login(client)
    assert client.get('/dashboard').status_code == 200


def test_local_cookies_cannot_authenticate(client):
    client.set_cookie('session', 'forged-local-session')
    client.set_cookie('remember_token', '1|forged')
    assert client.get('/dashboard').status_code == 303
    assert User.query.count() == 0


def test_shared_revocation_applies_on_next_request(client):
    account = client.register_account('learner', 'learner@example.com', 'secret123')
    assert client.get('/dashboard').status_code == 200
    client.identity.accounts.revoke_sessions(account['id'])
    assert client.get('/dashboard').status_code == 303
    assert client.get('/api/practice/queue').status_code == 401


def test_legacy_username_match_does_not_claim_progress(client):
    legacy = User(username='learner', email='old@example.com', password_hash='old-hash',
                  total_xp=900, profile=UserProfile(display_name='Legacy learner'), currency=UserCurrency())
    db.session.add(legacy)
    db.session.commit()
    register(client)
    assert User.query.count() == 2
    new_profile = User.query.filter(User.id != legacy.id).one()
    assert new_profile.total_xp == 0
    assert db.session.execute(select(profiles.links.c.profile_id)).scalar_one() == new_profile.id
    assert client.get('/u/learner').status_code == 404
    assert b'Legacy learner' not in client.get('/leaderboard').data


def test_account_menu_uses_shared_logout_and_workspace_url(client):
    register(client)
    body = client.get('/dashboard').text
    assert 'action="/_auth/logout"' in body
    assert 'http://localhost/account/profile' in body
    assert 'http://localhost/' in body
    assert '/static/account-menu.css' in body


def test_csrf_requires_service_session_bound_token(app, client):
    register(client)
    app.config['WTF_CSRF_ENABLED'] = True
    assert client.post('/settings/theme', json={'theme': 'dark'}).status_code == 400
    page = client.get('/settings')
    token = re.search(r'name="csrf-token" content="([^"]+)"', page.text).group(1)
    assert client.post('/settings/theme', json={'theme': 'dark'}, headers={'X-CSRFToken': token}).status_code == 200
    assert get_user().profile.theme == 'dark'
    # Copying another learner's UI token does not work with a different session.
    logout(client)
    register(client, username='other')
    assert client.post('/settings/theme', json={'theme': 'dark'}, headers={'X-CSRFToken': token}).status_code == 400
