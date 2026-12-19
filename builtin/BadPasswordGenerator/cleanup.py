"""Offline compaction only: never delete private notes or import the app."""
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from dodo.cleanup import compact_only, main

def cleanup(context):
    compact_only(Path(__file__).resolve().parent / 'instance' / 'notes.sqlite3', context)

if __name__ == '__main__':
    raise SystemExit(main(cleanup, 'Example Notes cleanup'))