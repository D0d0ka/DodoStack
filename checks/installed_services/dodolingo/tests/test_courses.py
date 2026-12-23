"""Course catalog, enrollment and learning-path access tests."""
from __future__ import annotations

from app.models import Course, CourseEnrollment
from app.services import progress_service

from .helpers import first_course, first_lesson, lesson_at, register

def test_catalog_lists_published_courses(client):
    register(client)
    response = client.get("/courses")
    assert response.status_code == 200
    body = response.get_data(as_text=True)
    assert "Choose your next adventure" in body
    assert "Spanish" in body
    assert "French" in body


def test_enrollment_creates_records_and_opens_path(client):
    register(client)
    course = first_course()
    response = client.post(
        f"/courses/{course.id}/enroll", follow_redirects=False
    )
    assert response.status_code == 302
    assert response.headers["Location"].endswith(f"/learn/{course.slug}")

    enrollment = CourseEnrollment.query.filter_by(course_id=course.id).first()
    assert enrollment is not None
    assert enrollment.lessons_completed == 0

    path = client.get(f"/learn/{course.slug}")
    assert path.status_code == 200
    assert course.target_language.name in path.get_data(as_text=True)


def test_first_lesson_is_available_and_later_lessons_locked(client):
    register(client)
    course = first_course()
    client.get(f"/learn/{course.slug}")

    states = progress_service.lesson_state_map(
        CourseEnrollment.query.first().user, course
    )
    ordered = [lesson_at(course, index).id for index in range(3)]
    assert states[ordered[0]] == "available"
    assert states[ordered[1]] == "locked"
    assert states[ordered[2]] == "locked"

    locked_page = client.get(f"/lesson/{ordered[1]}", follow_redirects=False)
    assert locked_page.status_code == 302
    assert f"/learn/{course.slug}" in locked_page.headers["Location"]


def test_unknown_course_and_lesson_return_404(client):
    register(client)
    assert client.get("/learn/not-a-course").status_code == 404
    assert client.get("/lesson/999999").status_code == 404


def test_enrollments_are_scoped_to_the_signed_in_user(client):
    """One learner's enrollment and progress never leak into another's account."""
    register(client, username="alice", email="alice@example.com")
    course = first_course()
    client.get(f"/learn/{course.slug}")
    alice_enrollment = CourseEnrollment.query.one()
    assert alice_enrollment.user.username == "alice"

    from .helpers import get_user, logout, register as register_again

    alice = get_user("alice")
    logout(client)
    register_again(client, username="bob", email="bob@example.com")
    bob = get_user("bob")

    # Alice's enrollment still exists, but it is not Bob's enrollment.
    assert CourseEnrollment.query.count() == 1
    assert progress_service.get_enrollment(bob, course) is None
    assert progress_service.course_summary(bob, course)["completed"] == 0

    client.get(f"/learn/{course.slug}")
    assert CourseEnrollment.query.count() == 2
    owners = {row.user.username for row in CourseEnrollment.query.all()}
    assert owners == {"alice", "bob"}
    assert progress_service.get_enrollment(alice, course).user_id == alice.id
    assert progress_service.get_enrollment(bob, course).user_id == bob.id
