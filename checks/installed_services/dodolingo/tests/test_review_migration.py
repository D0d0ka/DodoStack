"""Exercise the additive review migration against an existing on-disk database."""
from app.database import upgrade_schema as upgrade
from sqlalchemy import text

from app import create_app
from app.extensions import db
from app.models import UserVocabulary
from app.seed import seed_database
from app.models import User, UserProfile, UserCurrency


def test_review_migration_preserves_existing_vocabulary(tmp_path, monkeypatch):
    # Configure the temporary engine before the factory binds SQLAlchemy.
    from config import TestingConfig
    monkeypatch.setattr(TestingConfig, 'SQLALCHEMY_DATABASE_URI', f'sqlite:///{tmp_path / "migration.db"}')
    app = create_app('testing')
    with app.app_context():
        upgrade('1b85490435e3')
        seed_database()
        user = User(username='legacy', email='legacy@example.com', password_hash='legacy-hash',
                    profile=UserProfile(display_name='Legacy'), currency=UserCurrency())
        db.session.add(user)
        db.session.commit()
        db.session.execute(text('INSERT INTO user_vocabulary (user_id, word_id, learned_at) VALUES (:user, 1, CURRENT_TIMESTAMP)'), {'user': user.id})
        db.session.commit()
        upgrade()
        card = UserVocabulary.query.one()
        assert card.user_id == user.id and card.word_id == 1
        assert card.review_due_at is not None
        assert card.review_count == 0 and card.review_streak == 0
        upgrade()  # A repeated startup applies no duplicate migration.
        assert UserVocabulary.query.count() == 1
        db.session.remove()
        db.engine.dispose()
