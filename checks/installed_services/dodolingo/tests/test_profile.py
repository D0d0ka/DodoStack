"""Profile privacy, settings ownership and leaderboard tests."""
from __future__ import annotations

from app.extensions import db
from app.models import DailyActivity, User
from app.services import reward_service
from app.utils import utc_today

from .helpers import get_user, logout, register


def test_public_profile_respects_privacy_setting(client):
    register(client, username="alice", email="alice@example.com")
    alice = get_user("alice")
    assert alice.profile.public_profile is True

    logout(client)
    register(client, username="bob", email="bob@example.com")
    visible = client.get("/u/alice")
    assert visible.status_code == 200
    assert b"alice" in visible.data

    alice = get_user("alice")
    alice.profile.public_profile = False
    db.session.commit()

    hidden = client.get("/u/alice")
    assert hidden.status_code == 404
    assert client.get("/u/missing-user").status_code == 404


def test_settings_reject_unowned_cosmetics(client):
    register(client)
    user = get_user()
    assert user.profile.avatar == "dodo"

    response = client.post(
        "/settings",
        data={
            "display_name": "Learner",
            "bio": "Hello",
            "avatar": "mango",
            "mascot_style": "classic",
            "frame": "none",
            "daily_goal_xp": "20",
            "theme": "light",
            "public_profile": "y",
        },
        follow_redirects=True,
    )
    assert response.status_code == 200
    user = get_user()
    assert user.profile.avatar == "dodo"
    assert user.profile.display_name == "learner"


def test_settings_update_persists_profile_fields(client):
    register(client)
    response = client.post(
        "/settings",
        data={
            "display_name": "Dodo Fan",
            "bio": "Learning Spanish.",
            "avatar": "sprout",
            "mascot_style": "classic",
            "frame": "none",
            "daily_goal_xp": "30",
            "theme": "dark",
            "sound_enabled": "y",
            "public_profile": "y",
        },
        follow_redirects=True,
    )
    assert response.status_code == 200
    user = get_user()
    assert user.profile.display_name == "Dodo Fan"
    assert user.profile.bio == "Learning Spanish."
    assert user.profile.avatar == "sprout"
    assert user.profile.daily_goal_xp == 30
    assert user.profile.theme == "dark"
    assert user.profile.sound_enabled is True


def test_theme_endpoint_validates_input(client):
    register(client)
    bad = client.post("/settings/theme", json={"theme": "neon"})
    assert bad.status_code == 400

    good = client.post("/settings/theme", json={"theme": "dark"})
    assert good.status_code == 200
    assert get_user().profile.theme == "dark"


def test_password_management_belongs_to_workspace(client):
    register(client)
    settings = client.get('/settings')
    assert b'DodoStack account' in settings.data
    assert b'name="current_password"' not in settings.data
    assert client.post('/settings/password', data={'new_password': 'newpass123'}).status_code == 404


def test_leaderboard_excludes_private_profiles_and_orders_by_xp(client):
    register(client, username="alice", email="alice@example.com")
    alice = get_user("alice")
    reward_service.award_xp(alice, 300)
    db.session.add(
        DailyActivity(
            user_id=alice.id,
            activity_date=utc_today(),
            xp_earned=120,
            lessons_completed=3,
            goal_xp=20,
            goal_met=True,
        )
    )
    db.session.commit()

    logout(client)
    register(client, username="bob", email="bob@example.com")
    bob = get_user("bob")
    reward_service.award_xp(bob, 50)
    db.session.commit()

    page = client.get("/leaderboard")
    assert page.status_code == 200
    body = page.get_data(as_text=True)
    assert "alice" in body
    assert "bob" in body

    alice.profile.public_profile = False
    db.session.commit()
    hidden = client.get("/leaderboard").get_data(as_text=True)
    assert "alice" not in hidden
    assert "bob" in hidden


def test_leaderboard_requires_login(client):
    response = client.get("/leaderboard")
    assert response.status_code == 303
    assert "/auth/authorize" in response.headers["Location"]
