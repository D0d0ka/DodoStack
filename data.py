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
        usage='%(prog)s {cleanup,create_backup,restore_backup,wipe,update,services} [options]',
        epilog='Use COMMAND --help for options. backup and restore are aliases.')
    parser.add_argument('command', choices=COMMANDS)
    args = parser.parse_args(argv[:1])
    # Lazy imports keep cleanup independent of backup dependencies.
    return importlib.import_module(COMMANDS[args.command]).main(argv[1:])


if __name__ == '__main__':
    raise SystemExit(main())
