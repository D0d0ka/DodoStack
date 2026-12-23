"""Streak, level and progress calculation tests."""
from __future__ import annotations

from datetime import date, timedelta

from app.utils import level_from_xp, level_progress, streak_status


def test_streak_starts_on_first_activity():
    assert streak_status(None, date(2026, 1, 1)) == {
        "action": "start",
        "streak_delta": 0,
        "freezes_used": 0,
    }


def test_streak_is_kept_on_the_same_day():
    today = date(2026, 1, 1)
    status = streak_status(today, today)
    assert status["action"] == "keep"
    assert status["freezes_used"] == 0


def test_streak_extends_after_one_day():
    yesterday = date(2026, 1, 1)
    status = streak_status(yesterday, yesterday + timedelta(days=1))
    assert status["action"] == "extend"
    assert status["streak_delta"] == 1
    assert status["freezes_used"] == 0


def test_streak_uses_a_freeze_for_one_missed_day():
    last = date(2026, 1, 1)
    status = streak_status(last, last + timedelta(days=2), freezes=1)
    assert status["action"] == "freeze"
    assert status["streak_delta"] == 1
    assert status["freezes_used"] == 1


def test_streak_resets_without_enough_freezes():
    last = date(2026, 1, 1)
    assert streak_status(last, last + timedelta(days=3), freezes=1)["action"] == "reset"
    assert streak_status(last, last + timedelta(days=2), freezes=0)["action"] == "reset"


def test_streak_freeze_is_consumed_by_the_service(app):
    from app.extensions import db
    from app.models import UserCurrency
    from app.services import reward_service
    from app.utils import utc_today

    from .helpers import get_user, register

    client = app.test_client()
    register(client)
    user = get_user()
    user.current_streak = 4
    user.longest_streak = 4
    today = utc_today()
    yesterday = today - timedelta(days=2)
    user.last_activity_date = yesterday
    user.currency.streak_freezes = 1
    db.session.commit()

    status = reward_service.apply_streak(user)
    assert status["action"] == "freeze"
    assert user.current_streak == 5
    assert user.currency.streak_freezes == 0
    assert user.last_activity_date == today
    assert user.longest_streak == 5


def test_level_thresholds_are_stable():
    assert level_from_xp(0) == 1
    assert level_from_xp(99) == 1
    assert level_from_xp(100) == 2
    assert level_from_xp(300) == 3
    progress = level_progress(150)
    assert progress["level"] == 2
    assert progress["floor"] == 100
    assert progress["next"] == 300
    assert 0 <= progress["percent"] <= 100
