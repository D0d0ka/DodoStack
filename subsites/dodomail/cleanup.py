"""Expire redeemed sign-in tickets and reclaim shared SQLite free pages."""
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from dodo.cleanup import database, main

BASE = Path(__file__).resolve().parent


def cleanup(context):
    # Mail lives in the shared account database. Never expire messages/accounts.
    with database(ROOT / 'instance' / 'accounts.sqlite3', context) as db:
        if db is None:
            return
        with context.progress('Expired sign-in tickets'):
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='redeemed_tickets'").fetchone():
                context.rows += db.execute('SELECT count(*) FROM redeemed_tickets WHERE expires < ?',
                                           (int(context.now),)).fetchone()[0]
                if context.apply:
                    db.execute('DELETE FROM redeemed_tickets WHERE expires < ?', (int(context.now),))


if __name__ == '__main__':
    raise SystemExit(main(cleanup, 'DodoMail cleanup'))
