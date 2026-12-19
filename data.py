"""Offline DodoStack data commands. Never start or import service applications."""
import argparse
import importlib
import sys


COMMANDS = {
    'cleanup': 'dodo.data_cleanup',
    'create_backup': 'dodo.data_backup',
    'backup': 'dodo.data_backup',
    'restore_backup': 'dodo.data_restore',
    'restore': 'dodo.data_restore',
    'wipe': 'dodo.data_wipe',
    'update': 'dodo.data_update',
    'services': 'dodo.data_services',
}


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    parser = argparse.ArgumentParser(
        description='Offline data management. Stop the workspace and all services first.',
        usage='%(prog)s {help,cleanup,create_backup,restore_backup,wipe,update,services} [options]',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog='''Commands:
  help [COMMAND ...]  Show general or command-specific help.
  cleanup             Preview cleanup; --apply removes disposable data.
  create_backup       Back up data and configuration (alias: backup).
  restore_backup      Restore a backup (alias: restore).
  wipe                Delete data; --service ID selects one service, --dodostack deletes the installation too.
  update              Update DodoStack from SOURCE; --check only checks.
  services            List, install, update, enable, disable or remove services.

Examples:
  data.py help services install
  data.py services help remove
  data.py cleanup --help''')
    parser.add_argument('command', choices=[*COMMANDS, 'help'])
    if not argv or argv == ['help']:
        parser.print_help()
        return 0
    if argv[0] == 'help':
        argv = [*argv[1:], '--help']
    args = parser.parse_args(argv[:1])
    # Lazy imports keep cleanup independent of backup dependencies.
    return importlib.import_module(COMMANDS[args.command]).main(argv[1:])


if __name__ == '__main__':
    raise SystemExit(main())
