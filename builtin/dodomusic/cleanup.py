"""Offline cleanup; keep records and every file referenced by a complete schema."""
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from dodo.cleanup import database, main, references

BASE = Path(__file__).resolve().parent


def cleanup(context, base=BASE):
    with database(base / 'instance/music.sqlite3', context) as db:
        if db is None:
            return
        if db.execute('PRAGMA user_version').fetchone()[0] not in {1, 2, 3, 4, 5, 6, 7, 8, 9}:
            raise ValueError('Unsupported Dodo Music schema')
        keep = references(db, {'tracks': ('audio', 'cover'), 'channels': ('cover',),
                               'playlists': ('cover',)}, context)
        states = {row['name'] for row in db.execute('PRAGMA table_info(import_jobs)')}
        if not {'id', 'state'} <= states:
            raise ValueError('Incomplete Dodo Music import schema')
        pending = db.execute("SELECT 1 FROM import_jobs WHERE state IN ('queued','running') LIMIT 1").fetchone()
        if pending:
            print('  Pending imports; media sweep deferred until imports finish.')
            return
        context.sweep(base / 'instance/media', keep, ('audio', 'covers', 'temp'))


if __name__ == '__main__':
    raise SystemExit(main(cleanup, 'Dodo Music cleanup'))
