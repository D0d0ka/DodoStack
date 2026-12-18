"""Remove stale unreferenced TubeAudio files and compact its database."""
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from dodo.cleanup import database, main, references

BASE = Path(__file__).resolve().parent


def cleanup(context, base=BASE):
    with database(base / "instance" / "tubeaudio.sqlite3", context) as db:
        if db is None:
            return
        keep = references(db, {"downloads": ("file_name",)}, context)
        context.sweep(base / "instance" / "downloads", keep, (".",))
        staging = base / "instance" / "staging"
        if staging.exists():
            for path in sorted(staging.rglob("*")):
                if path.is_file():
                    context.remove(path)


if __name__ == "__main__":
    raise SystemExit(main(cleanup, "TubeAudio cleanup"))
