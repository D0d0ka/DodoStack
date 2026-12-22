"""Local first-account code command; never imports or starts the server."""
from pathlib import Path
import sqlite3
import sys

from dodo.auth import AccountStore


def main():
    root = Path(__file__).resolve().parents[1]
    instance = root / 'instance'
    instance.mkdir(mode=0o700, exist_ok=True)
    try:
        # This command issues no sessions and does not need the signing secret.
        store = AccountStore(instance / 'accounts.sqlite3', 'local-start-code-command')
        code = store.new_start_code()
        store.path.chmod(0o600)
    except (OSError, ValueError, sqlite3.Error) as error:
        print(f'Cannot create start code: {error}', file=sys.stderr)
        return 1
    print(f'\nStart code: {code}\n\nUse this for the first account at /signup. Keep it private.\n'
          'Generating another code invalidates this one.', flush=True)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
