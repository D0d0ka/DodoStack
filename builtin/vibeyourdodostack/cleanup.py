"""Offline compaction; never initialize stores or expire development history."""
from pathlib import Path
import sys

for parent in Path(__file__).resolve().parents:
    if (parent / 'dodo' / 'cleanup.py').is_file():
        sys.path.insert(0, str(parent))
        break

from dodo.cleanup import compact_only, main


def cleanup(context):
    compact_only(Path(__file__).resolve().parent / 'instance' / 'vibe.sqlite3', context)


if __name__ == '__main__':
    raise SystemExit(main(cleanup, 'VibeYourDodoStack cleanup'))
