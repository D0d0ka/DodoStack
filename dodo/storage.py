"""Small SQLite stores for services; constructing a store performs no I/O."""
from contextlib import closing, contextmanager
from pathlib import Path
import sqlite3


class SchemaVersionError(RuntimeError):
    """The database schema is newer than the running service supports."""


class SQLiteStore:
    """One connection per transaction, with ordered SQL schema migrations.

    Each item in ``migrations`` is a sequence of individual SQL statements for
    one version, starting at 1. Append versions; never edit applied migrations.
    This helper owns PRAGMA user_version. Do not adopt an existing database
    without matching its schema/version history first.
    """

    def __init__(self, path, *, migrations=(), timeout=5):
        self.path = Path(path)
        migrations = tuple(migrations)
        if any(isinstance(statements, str) for statements in migrations):
            raise TypeError('Each migration must be a sequence of SQL statements')
        self.migrations = tuple(tuple(statements) for statements in migrations)
        if any(not isinstance(sql, str) or not sql.strip()
               for statements in self.migrations for sql in statements):
            raise TypeError('Migration statements must be nonempty SQL strings')
        self.timeout = timeout

    def _migrate(self, db):
        target = len(self.migrations)
        version = db.execute('PRAGMA user_version').fetchone()[0]
        if version == target:
            return
        # Re-read under the write lock: another request may have migrated first.
        with db:
            db.execute('BEGIN IMMEDIATE')
            version = db.execute('PRAGMA user_version').fetchone()[0]
            if version > target:
                raise SchemaVersionError('Database schema is newer than this service')
            for index in range(version, target):
                for statement in self.migrations[index]:
                    db.execute(statement)
                db.execute(f'PRAGMA user_version={index + 1}')

    @contextmanager
    def transaction(self):
        """Yield a Row-based connection; commit on success, roll back on error.

        Foreign keys are enabled. Schema setup commits before the caller's
        transaction. Keep ownership predicates in every service query. Do not
        call commit/rollback/executescript or change transaction/schema pragmas
        inside this context or migration SQL; they break transaction ownership.
        Connections must not escape the context or be shared between threads.
        """
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path, timeout=self.timeout)) as db:
            db.row_factory = sqlite3.Row
            db.execute('PRAGMA foreign_keys=ON')
            self._migrate(db)
            with db:
                # Explicit BEGIN also makes caller DDL transactional.
                db.execute('BEGIN')
                yield db
