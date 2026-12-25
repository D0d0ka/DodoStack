"""Embedded Windows setup entrypoint. Uses Python and Git, without PowerShell."""
def windows_main():
    while True:
        answer = input('Do you want to set up DodoStack? [yes/No] ').strip().lower()
        if answer in {'y', 'yes'}:
            break
        if answer in {'', 'n', 'no'}:
            return 0
        print('Please answer yes or no.')
    if sys.version_info < (3, 11):
        raise ValueError('Install Python 3.11 or newer with venv, SSL and SQLite support.')
    import venv
    import ssl
    import sqlite3
    import shutil
    if not shutil.which('git'):
        raise ValueError('Install Git and run setup again.')
    subprocess.run(['git', '--version'], check=True)
    print(sys.version)
    current = Path.cwd()
    default = current if (current / '.git').exists() and (current / 'server.py').is_file() else current / 'DodoStack'
    print(f'Current directory: {current}')
    while True:
        destination = Path(input(f'Installation directory [{default}]: ').strip() or default).expanduser().resolve()
        while True:
            answer = input(f'Use {destination} as the installation directory? [yes/No] ').strip().lower()
            if answer in {'', 'n', 'no', 'y', 'yes'}:
                break
            print('Please answer yes or no.')
        if answer in {'y', 'yes'}:
            break
        print('Choose the installation directory again.')
    if (destination / '.git').exists() and (destination / 'server.py').is_file() and (destination / 'dodo/auth.py').is_file():
        print('Using the existing DodoStack checkout; local files will not be updated.')
    else:
        subprocess.run(['git', 'clone', '--', 'https://github.com/D0d0ka/DodoStack.git', str(destination)], check=True)
    install(destination, json.loads(zlib.decompress(base64.b64decode(BUNDLE))))
    return subprocess.call([sys.executable, 'setup/configure.py'], cwd=destination)


if __name__ == '__main__':
    try:
        raise SystemExit(windows_main())
    except (KeyboardInterrupt, EOFError):
        print('\nSetup interrupted.', file=sys.stderr)
        raise SystemExit(130)
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        print(f'Setup failed: {error}', file=sys.stderr)
        raise SystemExit(1)
