"""Lesson engine, answer validation, XP and completion tests."""
from __future__ import annotations

from app.extensions import db
from app.models import Exercise, Lesson, LessonAttempt, UserProgress
from app.services import progress_service

from .helpers import (
    answer_lesson,
    complete_lesson,
    first_course,
    first_lesson,
    get_user,
    lesson_at,
    login,
    logout,
    register,
    start_lesson,
    wrong_answer_for,
)


def test_start_lesson_returns_public_exercises_only(client):
    register(client)
    lesson = first_lesson()
    response = start_lesson(client, lesson.id)
    assert response.status_code == 201
    data = response.get_json()
    assert data["total"] == 6
    assert len(data["exercises"]) == 6
    assert {item["type"] for item in data["exercises"]} == {
        "multiple_choice",
        "translation",
        "listening",
        "fill_blank",
        "word_order",
        "matching",
    }
    serialized = response.get_data(as_text=True)
    assert "correct_answer" not in serialized
    assert "is_correct" not in serialized
    for item in data["exercises"]:
        if item["type"] == "multiple_choice":
            assert all("is_correct" not in option for option in item["options"])
        assert "accepted" not in item


def test_correct_answers_award_xp_coins_and_streak(client):
    register(client)
    lesson = first_lesson()
    payload, responses, completion = complete_lesson(client, lesson.id)

    assert all(response.status_code == 200 for response in responses)
    assert all(response.get_json()["correct"] is True for response in responses)
    assert completion.status_code == 200
    summary = completion.get_json()["summary"]
    assert summary["perfect"] is True
    assert summary["base_xp"] == 20
    assert summary["bonus_xp"] == 10
    assert summary["lesson_coins"] == 10
    assert summary["streak"] == 1
    assert summary["next_lesson_id"] is not None

    user = get_user()
    assert user.total_xp == summary["xp_earned"]
    assert user.current_streak == 1
    # Two first-lesson achievements (First Flight + Flawless Flight) unlock.
    assert {item["code"] for item in summary["new_achievements"]} >= {
        "first_flight",
        "perfect_1",
    }
    assert user.currency.coins == 100 + summary["coins_earned"]

    progress = UserProgress.query.filter_by(lesson_id=lesson.id).first()
    assert progress.status == "completed"
    assert progress.best_accuracy == 100
    attempt = db.session.get(LessonAttempt, summary["attempt_id"])
    assert attempt.status == "completed"


def test_wrong_answer_loses_a_heart_and_reports_correct_answer(client):
    register(client)
    lesson = first_lesson()
    start = start_lesson(client, lesson.id)
    attempt_id = start.get_json()["attempt_id"]
    payload = start.get_json()["exercises"][0]
    exercise = db.session.get(Exercise, payload["id"])

    response = client.post(
        f"/api/attempts/{attempt_id}/answer",
        json={"exercise_id": exercise.id, "answer": wrong_answer_for(payload, exercise)},
    )
    assert response.status_code == 200
    result = response.get_json()
    assert result["correct"] is False
    assert result["hearts"] == 4
    assert result["correct_answer"]
    assert result["mistake_count"] == 1
    assert result["attempt_status"] == "in_progress"


def test_answer_validation_rejects_bad_payloads_and_repeats(client):
    register(client)
    lesson = first_lesson()
    start = start_lesson(client, lesson.id)
    payload = start.get_json()["exercises"][0]
    attempt_id = start.get_json()["attempt_id"]
    exercise = db.session.get(Exercise, payload["id"])

    blank = client.post(
        f"/api/attempts/{attempt_id}/answer",
        json={"exercise_id": exercise.id, "answer": ""},
    )
    assert blank.status_code == 400

    invalid_exercise = client.post(
        f"/api/attempts/{attempt_id}/answer",
        json={"exercise_id": 999999, "answer": "x"},
    )
    assert invalid_exercise.status_code == 400

    not_json = client.post(f"/api/attempts/{attempt_id}/answer", data="nope")
    assert not_json.status_code == 400

    first = client.post(
        f"/api/attempts/{attempt_id}/answer",
        json={"exercise_id": exercise.id, "answer": payload["options"][0]["id"]},
    )
    assert first.status_code == 200
    repeat = client.post(
        f"/api/attempts/{attempt_id}/answer",
        json={"exercise_id": exercise.id, "answer": payload["options"][0]["id"]},
    )
    assert repeat.status_code == 409
    assert repeat.get_json()["code"] == "already_answered"


def test_cannot_complete_before_answering_everything(client):
    register(client)
    lesson = first_lesson()
    payload, _ = answer_lesson(client, lesson.id, stop_after=2)
    response = client.post(f"/api/attempts/{payload['attempt_id']}/complete", json={})
    assert response.status_code == 400
    assert response.get_json()["code"] == "incomplete_lesson"


def test_completion_unlocks_the_next_lesson(client):
    register(client)
    course = first_course()
    first = lesson_at(course, 0)
    second = lesson_at(course, 1)

    _, _, completion = complete_lesson(client, first.id)
    assert completion.status_code == 200

    from .helpers import get_user as fetch_user

    states = progress_service.lesson_state_map(fetch_user(), course)
    assert states[first.id] == "completed"
    assert states[second.id] == "available"
    assert start_lesson(client, second.id).status_code == 201


def test_practice_replay_pays_reduced_rewards(client):
    register(client)
    lesson = first_lesson()
    _, _, first_completion = complete_lesson(client, lesson.id)
    first_summary = first_completion.get_json()["summary"]

    page = client.get(f"/lesson/{lesson.id}")
    assert page.status_code == 200
    assert "lesson-mode" in page.get_data(as_text=True)

    _, responses, second_completion = complete_lesson(client, lesson.id)
    assert all(response.get_json()["correct"] for response in responses)
    second_summary = second_completion.get_json()["summary"]
    assert second_summary["is_practice"] is True
    assert second_summary["base_xp"] < first_summary["base_xp"]
    assert second_summary["coins_earned"] <= 5
    assert second_summary["new_achievements"] == []


def test_progress_persists_across_sessions(client):
    register(client)
    lesson = first_lesson()
    _, _, completion = complete_lesson(client, lesson.id)
    assert completion.status_code == 200
    earned = completion.get_json()["summary"]["xp_earned"]

    logout(client)
    login(client)
    dashboard = client.get("/dashboard")
    assert dashboard.status_code == 200
    assert b"1" in dashboard.data  # streak and completed lesson counters render

    progress = UserProgress.query.filter_by(lesson_id=lesson.id).first()
    assert progress.status == "completed"
    user = get_user()
    assert user.total_xp == earned
    states = progress_service.lesson_state_map(user, first_course())
    assert states[lesson.id] == "completed"


def test_attempts_are_private_to_their_owner(client):
    register(client, username="alice", email="alice@example.com")
    start = start_lesson(client, first_lesson().id)
    attempt_id = start.get_json()["attempt_id"]
    exercise_id = start.get_json()["exercises"][0]["id"]

    logout(client)
    register(client, username="bob", email="bob@example.com")

    answer = client.post(
        f"/api/attempts/{attempt_id}/answer",
        json={"exercise_id": exercise_id, "answer": "x"},
    )
    assert answer.status_code == 403

    completion = client.post(f"/api/attempts/{attempt_id}/complete", json={})
    assert completion.status_code == 403


def test_lesson_requires_available_state(client):
    register(client)
    course = first_course()
    third = lesson_at(course, 2)
    response = start_lesson(client, third.id)
    assert response.status_code == 403
    assert response.get_json()["code"] == "locked"


def test_out_of_hearts_blocks_starting_a_lesson(client):
    register(client)
    user = get_user()
    user.currency.hearts = 0
    from app.extensions import db
    from app.utils import utcnow

    user.currency.hearts_updated_at = utcnow()
    db.session.commit()

    response = start_lesson(client, first_lesson().id)
    assert response.status_code == 409
    assert response.get_json()["code"] == "hearts_empty"
