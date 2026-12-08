"""Service helper regressions use only temporary SQLite databases."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sqlite3
import tempfile
import unittest

from dodo.pagination import paginate
from dodo.storage import SQLiteStore, SchemaVersionError


SCHEMA = (('CREATE TABLE notes (id INTEGER PRIMARY KEY, account_id INTEGER NOT NULL, body TEXT)',),)


class StorageTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / 'instance' / 'notes.sqlite3'

    def test_lazy_creation_commit_rows_and_closed_connection(self):
        store = SQLiteStore(self.path, migrations=SCHEMA)
        self.assertFalse(self.path.parent.exists())
        with store.transaction() as db:
            db.execute('INSERT INTO notes VALUES (1, 10, ?)', ('private',))
        with self.assertRaises(sqlite3.ProgrammingError):
            db.execute('SELECT 1')
        with store.transaction() as db:
            self.assertEqual(db.execute('SELECT body FROM notes').fetchone()['body'], 'private')
            self.assertEqual(db.execute('PRAGMA foreign_keys').fetchone()[0], 1)

    def test_failed_transaction_rolls_back_data_and_ddl(self):
        store = SQLiteStore(self.path, migrations=SCHEMA)
        with self.assertRaisesRegex(RuntimeError, 'abort'):
            with store.transaction() as db:
                db.execute('INSERT INTO notes VALUES (1, 10, ?)', ('private',))
                db.execute('CREATE TABLE temporary_change (id INTEGER)')
                raise RuntimeError('abort')
        with store.transaction() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM notes').fetchone()[0], 0)
            self.assertIsNone(db.execute("SELECT name FROM sqlite_master WHERE name='temporary_change'").fetchone())

    def test_upgrade_preserves_data_and_runs_once(self):
        with SQLiteStore(self.path, migrations=SCHEMA).transaction() as db:
            db.execute("INSERT INTO notes VALUES (1, 10, 'keep')")
        store = SQLiteStore(self.path, migrations=(*SCHEMA, (
            'ALTER TABLE notes ADD COLUMN pinned INTEGER NOT NULL DEFAULT 0',
            'CREATE INDEX note_account ON notes(account_id)',
        )))
        for _ in range(2):
            with store.transaction() as db:
                self.assertEqual(tuple(db.execute('SELECT body, pinned FROM notes').fetchone()), ('keep', 0))
                self.assertEqual(db.execute('PRAGMA user_version').fetchone()[0], 2)

    def test_template_accepts_legacy_unversioned_notes(self):
        self.path.parent.mkdir(parents=True)
        db = sqlite3.connect(self.path)
        try:
            db.execute('CREATE TABLE notes (account_id INTEGER PRIMARY KEY, body TEXT NOT NULL)')
            db.execute("INSERT INTO notes VALUES (10, 'existing note')")
            db.commit()
        finally:
            db.close()
        template_schema = (('CREATE TABLE IF NOT EXISTS notes '
                            '(account_id INTEGER PRIMARY KEY, body TEXT NOT NULL)',),)
        with SQLiteStore(self.path, migrations=template_schema).transaction() as db:
            self.assertEqual(db.execute('SELECT body FROM notes WHERE account_id=10').fetchone()[0],
                             'existing note')
            self.assertEqual(db.execute('PRAGMA user_version').fetchone()[0], 1)

    def test_failed_migration_rolls_back_schema_and_version(self):
        with SQLiteStore(self.path, migrations=SCHEMA).transaction():
            pass
        broken = SQLiteStore(self.path, migrations=(*SCHEMA, (
            'ALTER TABLE notes ADD COLUMN pinned INTEGER', 'INVALID SQL',
        )))
        with self.assertRaises(sqlite3.OperationalError):
            with broken.transaction():
                self.fail('Broken migration must not reach caller')
        with SQLiteStore(self.path, migrations=SCHEMA).transaction() as db:
            self.assertEqual(db.execute('PRAGMA user_version').fetchone()[0], 1)
            self.assertNotIn('pinned', [row['name'] for row in db.execute('PRAGMA table_info(notes)')])

    def test_newer_schema_is_rejected_without_changes(self):
        with SQLiteStore(self.path, migrations=SCHEMA).transaction():
            pass
        with self.assertRaises(SchemaVersionError):
            with SQLiteStore(self.path).transaction():
                self.fail('Must reject a schema downgrade')
        with SQLiteStore(self.path, migrations=SCHEMA).transaction() as db:
            self.assertEqual(db.execute('PRAGMA user_version').fetchone()[0], 1)

    def test_foreign_keys_are_enforced(self):
        store = SQLiteStore(self.path, migrations=(*SCHEMA, (
            'CREATE TABLE children (note_id INTEGER REFERENCES notes(id))',
        )))
        with self.assertRaises(sqlite3.IntegrityError):
            with store.transaction() as db:
                db.execute('INSERT INTO children VALUES (999)')

    def test_concurrent_first_requests_migrate_once(self):
        store = SQLiteStore(self.path, migrations=SCHEMA)
        def write(account):
            with store.transaction() as db:
                db.execute('INSERT INTO notes VALUES (?, ?, ?)', (account, account, 'note'))
        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(write, range(1, 9)))
        with store.transaction() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM notes').fetchone()[0], 8)

    def test_migrations_reject_accidental_bare_sql_string(self):
        with self.assertRaises(TypeError):
            SQLiteStore(self.path, migrations=('CREATE TABLE notes (id INTEGER)',))


class PaginationTests(unittest.TestCase):
    def test_limits_and_last_page(self):
        page = paginate(105, page='999', per_page='10')
        self.assertEqual((page.page, page.pages, page.offset, page.per_page), (11, 11, 100, 10))
        self.assertTrue(page.has_previous)
        self.assertFalse(page.has_next)
        self.assertEqual(paginate(1000, per_page='999').per_page, 100)
        self.assertTrue(paginate(21).has_next)

    def test_empty_and_invalid_query_values(self):
        empty = paginate(0, page=999)
        self.assertEqual((empty.page, empty.pages, empty.offset), (1, 0, 0))
        self.assertFalse(empty.has_previous or empty.has_next)
        for value in (None, '', '0', '-1', '1.2', '９', '9' * 10000, True, 1.5, [], -3):
            with self.subTest(value=str(value)[:20]):
                result = paginate(100, page=value, per_page=value)
                self.assertEqual((result.page, result.per_page), (1, 20))

    def test_invalid_configuration(self):
        for total in (-1, True, '10'):
            with self.assertRaises(ValueError):
                paginate(total)
        for maximum in (0, -1, True, '10'):
            with self.assertRaises(ValueError):
                paginate(0, max_per_page=maximum)


if __name__ == '__main__':
    unittest.main()
