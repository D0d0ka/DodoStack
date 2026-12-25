"""Optional project-local CPython; the bootstrap itself uses Python 3.11+."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tarfile
import tempfile
from urllib.request import urlopen

VERSION = '3.13.14'
BASE_URL = f'https://www.python.org/ftp/python/{VERSION}/'
SOURCE_SHA256 = '5ae535a36af0ebca6fca176ecb8197f5db9c1cb8c8f0cd12cdf1787046db1f41'
WINDOWS_SHA256 = {
    'amd64': 'c54d9b9bbb8a36e6489363ddd01139707fd781d72f1f9e90c7ec65d0061368e0',
    'arm64': '3090f98038f332ceeca0ba40d77b7a4d94a4a25b7107e6cf341547e91d983f18',
    'win32': '012f050539353e6521ac7976a6b63e232102977e1dfcc747ca7fb743357ae8d1',
}


def validate(python, *, exact=False):
    condition = 'sys.version_info[:3] == (3, 13, 14)' if exact else 'sys.version_info >= (3, 11)'
    script = 'import sys, ssl, sqlite3, venv, ensurepip; assert ' + condition
    result = subprocess.run([str(python), '-c', script], capture_output=True, text=True)
    if result.returncode:
        raise ValueError(
            f'Python at {python} is unusable: Python {VERSION if exact else "3.11+"} '
            'with SSL, SQLite, venv and ensurepip is required. '
            'Install the build dependencies and rebuild. If the project python/ directory '
            'already exists, move it aside before running setup again; an external '
            'interpreter can be selected with DODO_PYTHON.')
    return str(python)


def download(name, destination, checksum):
    digest = hashlib.sha256()
    print(f'Downloading {BASE_URL}{name}', flush=True)
    try:
        with urlopen(BASE_URL + name, timeout=60) as response, destination.open('xb') as output:
            total = 0
            while chunk := response.read(1024 * 1024):
                total += len(chunk)
                if total > 64 * 1024 * 1024:
                    raise ValueError('Python download exceeds 64 MiB.')
                digest.update(chunk)
                output.write(chunk)
        if digest.hexdigest() != checksum:
            raise ValueError('Python download checksum mismatch.')
    except BaseException:
        destination.unlink(missing_ok=True)
        raise


class BackToPythonChoice(Exception):
    """The user declined a prerequisite or wants to change the runtime choice."""


def confirm(prompt):
    while True:
        answer = input(prompt + ' [yes/No] ').strip().lower()
        if answer in {'y', 'yes'}:
            return True
        if answer in {'', 'n', 'no'}:
            return False
        print('Please answer yes or no.')


def find_brew():
    executable = shutil.which('brew')
    if executable:
        return executable
    # A newly installed Homebrew is not necessarily on this process's PATH.
    candidates = ('/opt/homebrew/bin/brew', '/usr/local/bin/brew')
    for candidate in candidates:
        if os.access(candidate, os.X_OK):
            return candidate
    return None


def macos_tools():
    while subprocess.run(['/usr/bin/xcode-select', '-p'], capture_output=True, text=True).returncode:
        if not confirm('Xcode Command Line Tools are missing. Open the Apple installer (xcode-select --install)?'):
            raise BackToPythonChoice('Command Line Tools installation declined.')
        subprocess.run(['/usr/bin/xcode-select', '--install'], check=True)
        answer = input('Finish the Apple installation, then press Enter to recheck (or type back): ').strip().lower()
        if answer == 'back':
            raise BackToPythonChoice('Returned from Command Line Tools installation.')
    brew = find_brew()
    if brew:
        return brew
    url = 'https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh'
    print(f'Homebrew is missing. Official installer: {url}')
    if not confirm('Download and run the Homebrew installer? It may request your macOS password'):
        raise BackToPythonChoice('Homebrew installation declined.')
    with tempfile.TemporaryDirectory(prefix='dodo-homebrew-') as temporary:
        script = Path(temporary) / 'install.sh'
        with urlopen(url, timeout=60) as response:
            content = response.read(1024 * 1024 + 1)
        if not content or len(content) > 1024 * 1024:
            raise ValueError('Invalid Homebrew installer download.')
        script.write_bytes(content)
        subprocess.run(['/bin/bash', str(script)], check=True)
    brew = find_brew()
    if not brew:
        raise ValueError('Homebrew was not found after installation. Check its installer output and retry.')
    return brew


def macos_libraries(brew):
    requirements = (('openssl@3', 'include/openssl/ssl.h'), ('sqlite', 'include/sqlite3.h'),
                    ('zlib', 'include/zlib.h'), ('pkgconf', 'bin/pkg-config'))
    while True:
        prefixes = []
        missing = []
        for formula, relative in requirements:
            result = subprocess.run([brew, '--prefix', formula], capture_output=True, text=True)
            location = result.stdout.strip()
            prefix = Path(location)
            if result.returncode or not prefix.is_absolute() or not (prefix / relative).is_file():
                missing.append(formula)
            else:
                prefixes.append(prefix)
        if not missing:
            return prefixes
        print('Missing macOS build dependencies: ' + ', '.join(missing))
        if not confirm('Install them with brew install ' + ' '.join(missing) + '?'):
            raise BackToPythonChoice('Dependency installation declined.')
        subprocess.run([brew, 'install', *missing], check=True)
        # Recheck real files: a successful package-manager exit is not enough.


def build_configuration():
    """Find keg-only macOS dependencies without changing the parent environment."""
    environment = os.environ.copy()
    options = []
    openssl = environment.get('DODO_OPENSSL_PREFIX')
    if openssl:
        prefix = Path(openssl).expanduser().resolve()
        if not (prefix / 'include/openssl/ssl.h').is_file():
            raise ValueError('DODO_OPENSSL_PREFIX must contain include/openssl/ssl.h.')
        options += [f'--with-openssl={prefix}', '--with-openssl-rpath=auto']
    if platform.system() != 'Darwin':
        return options, environment
    if openssl:
        # A custom toolchain owns its other dependency flags too.
        return options, environment
    brew = macos_tools()
    prefixes = macos_libraries(brew)
    environment['PATH'] = str(Path(brew).parent) + os.pathsep + environment.get('PATH', '')
    options += [f'--with-openssl={prefixes[0]}', '--with-openssl-rpath=auto']
    # pkg-config is optional: compiler/linker flags also support hosts without it.
    # Quote paths for configure/make while retaining the user's original flags.
    import shlex
    for variable, flag, directory in (('CPPFLAGS', '-I', 'include'), ('LDFLAGS', '-L', 'lib')):
        flags = ' '.join(flag + shlex.quote(str(prefix / directory)) for prefix in prefixes)
        environment[variable] = ' '.join(filter(None, (flags, environment.get(variable, ''))))
    paths = [str(prefix / 'lib/pkgconfig') for prefix in prefixes]
    environment['PKG_CONFIG_PATH'] = os.pathsep.join(paths + list(filter(None, [environment.get('PKG_CONFIG_PATH', '')])))
    return options, environment


def install(root):
    root = Path(root).resolve()
    prefix = root / 'python'
    python = prefix / ('python.exe' if os.name == 'nt' else 'bin/python3')
    if prefix.exists() or prefix.is_symlink():
        if prefix.is_symlink() or not python.is_file():
            raise ValueError('The python directory already exists without a usable Python. Move it aside before retrying.')
        return validate(python, exact=True)
    options, environment = ([], None) if os.name == 'nt' else build_configuration()
    build = root / 'python-build'
    if build.is_symlink():
        raise ValueError('python-build must not be a symbolic link.')
    build.mkdir(exist_ok=True)
    # Separate attempts never reuse unverified downloads or partially built source.
    with tempfile.TemporaryDirectory(prefix='build-', dir=build) as temporary:
        work = Path(temporary)
        if os.name == 'nt':
            machine = platform.machine().lower()
            architecture = {'amd64': 'amd64', 'x86_64': 'amd64', 'arm64': 'arm64',
                            'aarch64': 'arm64', 'x86': 'win32', 'i386': 'win32'}.get(machine)
            if architecture is None:
                raise ValueError('Unsupported Windows architecture; use an external Python.')
            suffix = '' if architecture == 'win32' else '-' + architecture
            name = f'python-{VERSION}{suffix}.exe'
            installer = work / name
            download(name, installer, WINDOWS_SHA256[architecture])
            result = subprocess.run([str(installer), '/quiet', 'InstallAllUsers=0', f'TargetDir={prefix}',
                                    'Include_launcher=0', 'InstallLauncherAllUsers=0', 'PrependPath=0',
                                    'Shortcuts=0', 'Include_test=0', 'Include_doc=0', 'Include_pip=1'])
            if result.returncode not in (0, 3010):
                raise subprocess.CalledProcessError(result.returncode, result.args)
        else:
            if not shutil.which('make') or not (shutil.which('cc') or shutil.which('gcc') or shutil.which('clang')):
                raise ValueError('Install make, a C compiler and Python build dependencies (including OpenSSL, SQLite and zlib headers), or use an external Python.')
            name = f'Python-{VERSION}.tgz'
            archive = work / name
            download(name, archive, SOURCE_SHA256)
            with tarfile.open(archive, 'r:gz') as source:
                # Also support Python 3.11 releases predating tarfile filters.
                members = source.getmembers()
                for member in members:
                    parts = member.name.split('/')
                    if (parts[0] != f'Python-{VERSION}' or '..' in parts
                            or not (member.isfile() or member.isdir())):
                        raise ValueError('Unsafe Python source archive.')
                extraction_options = {'filter': 'data'} if hasattr(tarfile, 'data_filter') else {}
                source.extractall(work, members=members, **extraction_options)
            source_dir = work / f'Python-{VERSION}'
            subprocess.run(['./configure', f'--prefix={prefix}', '--with-ensurepip=install', *options],
                           cwd=source_dir, env=environment, check=True)
            subprocess.run(['make', f'-j{os.cpu_count() or 1}'], cwd=source_dir, env=environment, check=True)
            # make may succeed with missing extension modules. Check before installing
            # so a missing _ssl cannot leave an apparently installed interpreter.
            built = source_dir / 'python.exe'
            if not built.is_file():
                built = source_dir / 'python'
            validate(built, exact=True)
            subprocess.run(['make', 'install'], cwd=source_dir, env=environment, check=True)
    return validate(python, exact=True)


def choose(root):
    external = os.environ.get('DODO_PYTHON')
    if external:
        resolved = shutil.which(external)
        if not resolved:
            raise ValueError('DODO_PYTHON must name an executable Python 3.11+ interpreter.')
        return validate(Path(resolved).resolve())
    while True:
        print(f'Optional: install Python {VERSION} inside {root}/python.\n'
              'POSIX builds require make, a C compiler, OpenSSL, SQLite and zlib development headers.\n'
              'Choose no to use the current external Python. Existing .venv environments are preserved.', flush=True)
        if not confirm(f'Download and install project-local Python {VERSION}?'):
            return validate(sys.executable)
        try:
            return install(root)
        except BackToPythonChoice as error:
            print(f'{error} Returning to the Python selection.')
        except (OSError, ValueError, subprocess.CalledProcessError) as error:
            print(f'Local Python setup failed: {error}\nReturning to the Python selection.')
