"""Reclaim SQLite free pages without expiring user data or starting Dodo Calender."""
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from dodo.cleanup import compact_only, main

BASE = Path(__file__).resolve().parent


def cleanup(context):
    # This service stores no disposable uploaded files. Retain all user records.
    compact_only(BASE / 'instance' / 'calendar.sqlite3', context)


if __name__ == '__main__':
    raise SystemExit(main(cleanup, 'Dodo Calender cleanup'))
