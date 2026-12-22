"""Discover and run all service cleanup scripts without starting any services."""
from pathlib import Path
import subprocess
import sys
import signal

from dodo.cleanup import parser, Progress
from dodo.services import discover_services


def main(argv=None):
    args = parser('DodoStack cleanup: stop the workspace before --apply; default is a dry run.').parse_args(argv)
    try:
        return run_services(args)
    except KeyboardInterrupt:
        print('\nCleanup interrupted; remaining services were not started.', flush=True)
        return 130


def run_services(args):
    root = Path(__file__).resolve().parent.parent
    failed = False
    services = list(discover_services(root / 'services').values())
    progress = Progress('Services', len(services), heartbeat=False)
    for service in services:
        progress.label = f'Services: {service.name}'
        progress.render(force=True)
        script = service.directory / 'cleanup.py'
        print(f'\n{service.name}', flush=True)
        if not script.is_file():
            print('  Missing cleanup.py', flush=True)
            failed = True
            progress.advance()
            continue
        with subprocess.Popen([sys.executable, '-u', str(script), '--apply' if args.apply else '--dry-run'],
                              cwd=Path.cwd()) as process:
            try:
                code = process.wait()
            except KeyboardInterrupt:
                if process.poll() is None:
                    # Windows delivers console Ctrl+C to the child too; SIGINT
                    # is not supported by Popen.send_signal on that platform.
                    if sys.platform != 'win32':
                        process.send_signal(signal.SIGINT)
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.terminate()
                    try:
                        process.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait()
                progress.render('interrupted', force=True)
                print('\nCleanup interrupted; remaining services were not started.', flush=True)
                return 130
        if code in (130, -signal.SIGINT):
            progress.render('interrupted', force=True)
            return 130
        failed |= code != 0
        progress.advance()
    progress.render('done' if not failed else 'finished with errors', force=True)
    return int(failed)


if __name__ == '__main__':
    raise SystemExit(main())
