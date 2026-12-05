"""Discover and run all service cleanup scripts without starting any services."""
from pathlib import Path
import subprocess
import sys

from dodo.cleanup import parser
from dodo.services import discover_services


def main():
    args = parser('DodoStack cleanup: stop the workspace before --apply; default is a dry run.').parse_args()
    root = Path(__file__).resolve().parent
    failed = False
    for service in discover_services(root / 'subsites').values():
        script = service.directory / 'cleanup.py'
        print(f'\n{service.name}', flush=True)
        if not script.is_file():
            print('  Missing cleanup.py', flush=True)
            failed = True
            continue
        result = subprocess.run([sys.executable, str(script), '--apply' if args.apply else '--dry-run'],
                                cwd=Path.cwd())
        failed |= result.returncode != 0
    return int(failed)


if __name__ == '__main__':
    raise SystemExit(main())
