"""Remove unreferenced DodoBook attachments, avatars and post media after 48 hours."""
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from dodo.cleanup import database, main, references

BASE = Path(__file__).resolve().parent
FIELDS = {'user': ('profile_pic',), 'group': ('image',),
          'post_image': ('filename',), 'post_file': ('file_path',),
          'direct_message': ('file_path',), 'group_message': ('file_path',)}


def cleanup(context, base=BASE):
    with database(base / 'instance' / 'dodobook.db', context) as db:
        if db is None:
            return
        keep = references(db, FIELDS, context)
        # Stored paths are relative to static/, including their uploads/ prefix.
        context.sweep(base / 'static', keep, [f'uploads/{category}' for category in (
            'usericons', 'chaticons', 'postpictures', 'postmedia', 'postfiles', 'chatfiles')])


if __name__ == '__main__':
    raise SystemExit(main(cleanup, 'DodoBook cleanup'))
