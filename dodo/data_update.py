"""Offline DodoStack fast-forward update using the shared update manager."""
import argparse
from pathlib import Path
import sys

from dodo.data_services import offline_manager
from dodo.updates import UpdateError


def main(argv=None):
    parser = argparse.ArgumentParser(prog=f'{Path(sys.argv[0]).name} update', description=(
        'Update DodoStack from SOURCE using a clean fast-forward and the existing '
        'data/configuration protections. Stop the workspace and every service first.'))
    parser.add_argument('--check', action='store_true', help='Check without installing the update.')
    args = parser.parse_args(argv)
    try:
        updates, completed = offline_manager()
        if not updates.source:
            raise UpdateError('Set SOURCE in .env to enable updates.')
        print('Offline update: the workspace and all services must be stopped.', flush=True)
        with updates.operation:
            updates.check_locked()
        state = updates.snapshot()
        print(state['message'])
        if state['blocked']:
            raise UpdateError(state['blocked'])
        if args.check or not state['available']:
            return 0
        updates.start_update(state['latest'])
        print(updates.snapshot()['message'])
        if completed:
            print('DodoStack updated. Start the workspace when ready.')
        return int(not completed)
    except (UpdateError, OSError, ValueError) as error:
        print(f'Update failed: {error}', file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print('\nUpdate interrupted. Inspect the checkout and Python environment before restarting.', file=sys.stderr)
        return 130
