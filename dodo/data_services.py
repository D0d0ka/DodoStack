"""Offline CLI for the same validated installer/updater used by Service Store."""
import argparse
import os
from pathlib import Path
import sys

from dotenv import dotenv_values

from dodo.servicestore import ServiceStore, StoreError, UntrustedService, UntrustedUpdates
from dodo.services import ServiceConfigError
from dodo.updates import UpdateManager, UpdateError

ROOT = Path(__file__).resolve().parent.parent


def offline_manager(root=None):
    root = Path(root) if root is not None else ROOT
    config = {**dotenv_values(root / '.env'), **os.environ}
    updates = UpdateManager(root, source=config.get('SOURCE') or '')
    updates.offline = True
    completed = []
    # Offline commands never start a server; the callback records successful work.
    updates.restart = lambda: completed.append(True)
    return updates, completed


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] == 'help':
        argv = [*argv[1:], '--help']
    parser = argparse.ArgumentParser(
        prog=f'{Path(sys.argv[0]).name} services',
        description='Manage installed services offline. Stop the workspace and every service first.')
    commands = parser.add_subparsers(dest='command')
    commands.add_parser('list', help='List installed and available built-in services.')
    commands.add_parser('check', help='Check all installed services for updates.')
    install = commands.add_parser('install', aliases=['load', 'download'],
                                  help='Install a built-in ID or HTTPS Git repository.')
    install.add_argument('source')
    install.add_argument('--allow-untrusted', action='store_true',
                         help='Explicitly accept a publisher outside the configured trust list.')
    update = commands.add_parser('update', help='Update one service or all installed services.')
    update.add_argument('service', nargs='?', default='all')
    update.add_argument('--allow-untrusted', action='store_true')
    remove = commands.add_parser('remove', aliases=['delete'],
                                 help='Delete service source and all service-local data.')
    remove.add_argument('service')
    remove.add_argument('--confirm-delete', action='store_true', required=True,
                        help='Confirm irreversible deletion of the service directory and its data.')
    for action in ('enable', 'disable'):
        item = commands.add_parser(action)
        item.add_argument('service')
    source = commands.add_parser('source', help='Bind an installed service to a verified update source.')
    source.add_argument('service')
    source.add_argument('source', help='builtin or an HTTPS repository URL')
    args = parser.parse_args(argv)
    try:
        updates, completed = offline_manager()
        store = ServiceStore(ROOT, updates)
        if args.command in (None, 'list'):
            installed, builtins = store.catalog()
            disabled = store.disabled()
            for service_id in sorted(set(installed) | set(builtins)):
                status = ('disabled' if service_id in disabled else 'installed') if service_id in installed else 'available'
                service = installed.get(service_id) or builtins[service_id]
                print(f'{service_id}\t{status}\t{service.name}')
            return 0
        print('Offline service management: the workspace and all services must be stopped.', flush=True)
        if args.command == 'source':
            store.set_source(args.service, 'builtin' if args.source == 'builtin' else 'git',
                             args.service if args.source == 'builtin' else args.source)
            print('Source saved and checked.')
            return 0
        if args.command in ('check', 'update'):
            if not store.check():
                raise StoreError('Another service operation is in progress.')
            checks = store.snapshot()['checks']
            for service_id, check in sorted(checks.items()):
                print(f'{service_id}: {check.get("message", "Not checked")}')
                if check.get('blocked'):
                    print(f'  {check["blocked"]}')
            if args.command == 'check':
                return int(any(check.get('status') == 'error' for check in checks.values()))
            if args.service == 'all':
                # Do not silently report success when some checks failed or are blocked.
                blocked = any(check.get('status') == 'error' or check.get('blocked')
                              or check.get('status') not in {'current', 'available'} for check in checks.values())
                plan = store.update_all_plan()
                if not plan['operations']:
                    return int(blocked)
                store.start_update_all(plan['versions'], plan['digest'], confirmed=args.allow_untrusted)
                print(store.snapshot()['message'])
                remaining = any(store.snapshot()['checks'].get(key, {}).get('status') != 'current'
                                for key in plan['versions'])
                return int(blocked or remaining or not completed)
            if args.service not in checks:
                raise StoreError('Choose an installed service.')
            check = checks[args.service]
            if check.get('blocked'):
                raise StoreError(check['blocked'])
            if check.get('status') == 'current':
                return 0
            store.start_update(args.service, check.get('latest', ''), confirmed=args.allow_untrusted)
        elif args.command in ('install', 'load', 'download'):
            store.start_install('git' if args.source.startswith('https://') else 'builtin',
                                args.source, confirmed=args.allow_untrusted)
        elif args.command in ('remove', 'delete'):
            store.start_remove(args.service, confirmed=args.confirm_delete)
        elif args.command in ('enable', 'disable'):
            store.start_activation(args.service, args.command == 'enable')
        print(store.snapshot()['message'])
        if completed:
            print('Operation completed. Start DodoStack when ready.')
        return int(not completed)
    except (UntrustedService, UntrustedUpdates) as error:
        print(f'{error} Review the publisher and use --allow-untrusted to explicitly accept it.', file=sys.stderr)
        return 1
    except (StoreError, UpdateError, ServiceConfigError, OSError, ValueError) as error:
        print(f'Service operation failed: {error}', file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print('\nInterrupted. Inspect the installation before restarting DodoStack.', file=sys.stderr)
        return 130
