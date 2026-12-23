"""Reusable test helpers for auth, lessons and shop flows."""
from __future__ import annotations

import itertools

from app.extensions import db
from app.models import Course, Exercise, User
from app.utils import answer_matches

PASSWORD = "secret123"


def register(
    client,
    username: str = "learner",
    email: str | None = None,
    password: str = PASSWORD,
    follow: bool = True,
):
    client.register_account(username, email or f"{username}@example.com", password)
    return client.get('/courses')


def login(client, identity: str = "learner", password: str = PASSWORD, follow: bool = True):
    client.sign_in(identity, password)
    return client.get('/dashboard')


def logout(client):
    token = client.get_cookie(client.identity.service_session).value
    csrf = client.identity.csrf_token(token, 'service-logout')
    return client.post('/_auth/logout', data={'csrf': csrf})


def first_course() -> Course:
    return Course.query.order_by(Course.id).first()


def first_lesson() -> Exercise:
    course = first_course()
    unit = sorted(course.units, key=lambda item: item.position)[0]
    return sorted(unit.lessons, key=lambda item: item.position)[0]


def lesson_at(course: Course, index: int = 0):
    lessons = [
        lesson
        for unit in sorted(course.units, key=lambda item: item.position)
        for lesson in sorted(unit.lessons, key=lambda item: item.position)
    ]
    return lessons[index]


def get_user(username: str = "learner") -> User:
    return User.query.filter_by(username=username).first()


def correct_answer_for(payload: dict, exercise: Exercise):
    """Build the exact payload a perfect student would send for an exercise."""
    kind = payload["type"]
    if kind == "multiple_choice":
        option = next(option for option in exercise.options if option.is_correct)
        return option.id
    if kind == "matching":
        lefts = [option for option in exercise.options if option.side == "left"]
        rights = [option for option in exercise.options if option.side == "right"]
        return [
            [left.id, next(right.id for right in rights if right.pair_key == left.pair_key)]
            for left in lefts
        ]
    if kind == "word_order":
        target = exercise.correct_answer
        length = len(target.split())
        options = list(exercise.options)
        for combination in itertools.permutations(options, length):
            candidate = " ".join(option.label for option in combination)
            if answer_matches(candidate, target):
                return [option.id for option in combination]
        raise AssertionError("Could not reconstruct the word-order answer")
    return exercise.accepted[0]


def wrong_answer_for(payload: dict, exercise: Exercise):
    kind = payload["type"]
    if kind == "multiple_choice":
        option = next(option for option in exercise.options if not option.is_correct)
        return option.id
    if kind == "matching":
        lefts = [option for option in exercise.options if option.side == "left"]
        rights = [option for option in exercise.options if option.side == "right"]
        pairs = [
            [left.id, next(right.id for right in rights if right.pair_key == left.pair_key)]
            for left in lefts
        ]
        # Swap the right-hand ids so every pair is wrong.
        pairs[0][1], pairs[1][1] = pairs[1][1], pairs[0][1]
        return pairs
    if kind == "word_order":
        # Reverse the correct order; single-token sentences fall back to a
        # distractor token if one exists.
        answer = correct_answer_for(payload, exercise)
        if isinstance(answer, list) and len(answer) > 1:
            return list(reversed(answer))
        option = next((item for item in exercise.options if item.id != answer), None)
        return [option.id] if option else answer
    return "definitely-not-the-answer"


def start_lesson(client, lesson_id: int):
    return client.post(f"/api/lessons/{lesson_id}/start", json={})


def answer_lesson(
    client,
    lesson_id: int,
    *,
    wrong_types: set[str] | None = None,
    stop_after: int | None = None,
):
    """Play a lesson. Returns (start_payload, answer_responses)."""
    wrong_types = wrong_types or set()
    start = start_lesson(client, lesson_id)
    assert start.status_code == 201, start.get_json()
    payload = start.get_json()
    attempt_id = payload["attempt_id"]
    responses = []
    for exercise_payload in payload["exercises"]:
        if stop_after is not None and len(responses) >= stop_after:
            break
        exercise = db.session.get(Exercise, exercise_payload["id"])
        wrong = exercise_payload["type"] in wrong_types
        answer = (
            wrong_answer_for(exercise_payload, exercise)
            if wrong
            else correct_answer_for(exercise_payload, exercise)
        )
        response = client.post(
            f"/api/attempts/{attempt_id}/answer",
            json={"exercise_id": exercise.id, "answer": answer},
        )
        responses.append(response)
    return payload, responses


def complete_lesson(client, lesson_id: int, **kwargs):
    payload, responses = answer_lesson(client, lesson_id, **kwargs)
    completion = client.post(f"/api/attempts/{payload['attempt_id']}/complete", json={})
    return payload, responses, completion
