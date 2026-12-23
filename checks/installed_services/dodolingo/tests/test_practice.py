"""Review scheduling, content upgrades and private vocabulary boundaries."""
from datetime import timedelta

from app.extensions import db
from app.models import Course, Exercise, Lesson, UserVocabulary, VocabularyWord
from app.seed import seed_database
from app.utils import utcnow
from .helpers import complete_lesson, first_lesson, get_user, logout, register


def collect_words(client):
    register(client)
    complete_lesson(client, first_lesson().id)
    return UserVocabulary.query.order_by(UserVocabulary.id).all()


def test_practice_requires_signin(client):
    assert client.get('/practice').status_code == 303
    assert client.get('/api/practice/queue').status_code == 401
    assert client.post('/api/practice/1/answer', json={'answer': 'hello'}).status_code == 401


def test_notebook_empty_then_learned_words_and_safe_queue(client):
    register(client)
    assert 'A fresh page, just for you' in client.get('/practice').text
    complete_lesson(client, first_lesson().id)
    assert 'hola' in client.get('/practice').text
    queue = client.get('/api/practice/queue').json['cards']
    assert len(queue) == 4
    assert all('answer' not in card and 'romanization' not in card for card in queue)
    assert {card['prompt'] for card in queue} == {'hello', 'thank you', 'yes', 'no'}


def test_correct_review_schedules_and_cannot_be_replayed(client):
    card = collect_words(client)[0]
    user = get_user()
    user.currency.hearts = 0
    user.currency.hearts_updated_at = utcnow()
    db.session.commit()
    assert client.get('/practice').status_code == 200
    snapshot = (user.total_xp, user.currency.coins, user.currency.hearts, user.current_streak)
    response = client.post(f'/api/practice/{card.id}/answer', json={'answer': card.word.target.upper() + '!'})
    assert response.status_code == 200 and response.json['correct'] is True
    db.session.refresh(card)
    assert card.review_count == 1 and card.review_streak == 1
    assert utcnow() + timedelta(hours=23) < card.review_due_at < utcnow() + timedelta(hours=25)
    assert card.id not in {word['id'] for word in client.get('/api/practice/queue').json['cards']}
    assert client.post(f'/api/practice/{card.id}/answer', json={'answer': card.word.target}).status_code == 409
    assert snapshot == (user.total_xp, user.currency.coins, user.currency.hearts, user.current_streak)


def test_wrong_and_skipped_words_return_soon_and_reset_streak(client):
    cards = collect_words(client)
    for card, payload in [(cards[0], {'answer': 'incorrect'}), (cards[1], {'answer': '', 'skip': True})]:
        card.review_streak = 4
        db.session.commit()
        result = client.post(f'/api/practice/{card.id}/answer', json=payload)
        assert result.status_code == 200 and result.json['correct'] is False
        assert result.json['answer'] == card.word.target
        db.session.refresh(card)
        assert card.review_streak == 0
        assert utcnow() + timedelta(minutes=9) < card.review_due_at < utcnow() + timedelta(minutes=11)


def test_review_intervals_increase_and_cap(client):
    card = collect_words(client)[0]
    for expected in [1, 3, 7, 14, 30, 30]:
        card.review_due_at = utcnow() - timedelta(seconds=1)
        db.session.commit()
        result = client.post(f'/api/practice/{card.id}/answer', json={'answer': card.word.target})
        assert result.status_code == 200
        db.session.refresh(card)
        assert expected * 86400 - 10 < (card.review_due_at - utcnow()).total_seconds() <= expected * 86400
    assert card.review_count == 6 and card.review_streak == 5


def test_review_ownership_and_input_validation(client):
    card = collect_words(client)[0]
    for data in [{'answer': []}, {'answer': 'a' * 201}, {'answer': ''}, {'answer': 'hi', 'skip': 'yes'}]:
        assert client.post(f'/api/practice/{card.id}/answer', json=data).status_code == 400
    assert client.post(f'/api/practice/{card.id}/answer', json=[]).status_code == 400
    logout(client)
    register(client, username='other')
    assert client.get('/api/practice/queue').json['cards'] == []
    assert 'data-speak="hola"' not in client.get('/practice').text
    assert client.post(f'/api/practice/{card.id}/answer', json={'answer': card.word.target}).status_code == 404


def test_notebook_filters_and_unpublished_courses(client):
    cards = collect_words(client)
    course = cards[0].word.course
    assert client.get('/practice?q=not-a-word').status_code == 200
    assert 'No matching words yet' in client.get('/practice?q=not-a-word').text
    assert len(client.get(f'/api/practice/queue?course={course.id}').json['cards']) == 4
    assert client.get('/practice?course=nope').status_code == 400
    assert client.get('/practice?course=999999').status_code == 404
    course.is_published = False
    db.session.commit()
    assert client.get('/api/practice/queue').json['cards'] == []
    assert client.post(f'/api/practice/{cards[0].id}/answer', json={'answer': 'hola'}).status_code == 404
    assert client.get(f'/learn/{course.slug}/guide').status_code == 404


def test_new_content_and_incremental_seed_preserve_progress(client):
    cards = collect_words(client)
    course = cards[0].word.course
    old_lesson_id = first_lesson().id
    original_progress = get_user().total_xp
    assert Course.query.count() == 14
    assert course.lesson_count == 15
    assert len(course.vocabulary_words) == 60
    for unit in course.units:
        for lesson in unit.lessons:
            assert len(lesson.exercises) == 6
    # Simulate the original three-unit installation without touching personal data.
    for unit in list(course.units)[3:]:
        db.session.delete(unit)
    db.session.commit()
    db.session.expire_all()
    assert course.lesson_count == 9
    counts = (Course.query.count(), VocabularyWord.query.count())
    seed_database()
    db.session.expire_all()
    assert course.lesson_count == 15
    assert first_lesson().id == old_lesson_id
    assert UserVocabulary.query.count() == 4
    assert get_user().total_xp == original_progress
    after = (Lesson.query.count(), Exercise.query.count())
    seed_database()
    assert (Lesson.query.count(), Exercise.query.count()) == after
    assert (Course.query.count(), VocabularyWord.query.count()) == counts


def test_guide_has_real_phrases_and_no_enrollment_side_effect(client):
    register(client)
    course = Course.query.filter_by(slug='et-es').one()
    response = client.get(f'/learn/{course.slug}/guide')
    assert response.status_code == 200
    assert 'Food &amp; Little Adventures' in response.text
    assert 'Palun arve' in response.text and 'La cuenta, por favor' in response.text
    assert get_user().enrollments == []


def test_practice_csrf_is_required(app, client):
    card = collect_words(client)[0]
    app.config['WTF_CSRF_ENABLED'] = True
    response = client.post(f'/api/practice/{card.id}/answer', json={'answer': card.word.target})
    assert response.status_code == 400 and response.json['code'] == 'csrf'
    db.session.refresh(card)
    assert card.review_count == 0
