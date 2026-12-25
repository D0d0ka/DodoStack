"""Project-local Python setup, with no network, compiler or personal data."""
import hashlib
import importlib.util
import io
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location('setup_python_runtime', REPO / 'setup/python_runtime.py')
runtime = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(runtime)


class PythonRuntimeTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='dodo-python-')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()

    def test_declining_download_uses_external_python(self):
        with patch.dict(os.environ, {'DODO_PYTHON': ''}), patch('builtins.input', return_value='no'), \
                patch.object(runtime, 'validate', side_effect=lambda python, **kwargs: str(python)) as validate, patch.object(runtime, 'install') as install:
            self.assertEqual(runtime.choose(self.root), sys.executable)
        validate.assert_called_once_with(sys.executable)
        install.assert_not_called()
        self.assertEqual(list(self.root.iterdir()), [])

    def test_explicit_external_python_skips_download_prompt(self):
        with patch.dict(os.environ, {'DODO_PYTHON': sys.executable}), \
                patch('builtins.input') as prompt, patch.object(runtime, 'validate', side_effect=lambda python, **kwargs: str(python)):
            self.assertEqual(runtime.choose(self.root), str(Path(sys.executable).resolve()))
        prompt.assert_not_called()
        with patch.dict(os.environ, {'DODO_PYTHON': str(self.root / 'missing')}):
            with self.assertRaisesRegex(ValueError, 'DODO_PYTHON'):
                runtime.choose(self.root)

    def test_accepting_download_selects_local_python(self):
        with patch.dict(os.environ, {'DODO_PYTHON': ''}), patch('builtins.input', return_value='yes'), \
                patch.object(runtime, 'install', return_value='local-python') as install:
            self.assertEqual(runtime.choose(self.root), 'local-python')
        install.assert_called_once_with(self.root)

    def test_download_checks_hash_and_removes_incomplete_files(self):
        data = b'fixture-archive'
        destination = self.root / 'Python.tgz'
        with patch.object(runtime, 'urlopen', return_value=io.BytesIO(data)):
            runtime.download('Python.tgz', destination, hashlib.sha256(data).hexdigest())
        self.assertEqual(destination.read_bytes(), data)
        destination.unlink()
        with patch.object(runtime, 'urlopen', return_value=io.BytesIO(data)):
            with self.assertRaisesRegex(ValueError, 'checksum'):
                runtime.download('Python.tgz', destination, '0' * 64)
        self.assertFalse(destination.exists())

    @unittest.skipIf(os.name == 'nt', 'POSIX build path')
    def test_source_build_uses_absolute_project_prefix_and_ensurepip(self):
        def download(name, destination, checksum):
            self.assertEqual(name, 'Python-3.13.14.tgz')
            self.assertEqual(checksum, runtime.SOURCE_SHA256)
            with tarfile.open(destination, 'w:gz') as archive:
                member = tarfile.TarInfo('Python-3.13.14/configure')
                archive.addfile(member, io.BytesIO())
        with patch.object(runtime, 'download', side_effect=download), \
                patch.object(runtime, 'build_configuration', return_value=([], {})), \
                patch.object(runtime.shutil, 'which', return_value='fixture-tool'), \
                patch.object(runtime.subprocess, 'run') as run, \
                patch.object(runtime.os, 'cpu_count', return_value=3), \
                patch.object(runtime, 'validate', side_effect=lambda python, **kwargs: str(python)) as validate:
            self.assertEqual(runtime.install(self.root), str(self.root / 'python/bin/python3'))
        commands = [call.args[0] for call in run.call_args_list]
        self.assertEqual(commands, [['./configure', f'--prefix={self.root}/python', '--with-ensurepip=install'],
                                    ['make', '-j3'], ['make', 'install']])
        self.assertTrue(all(call.kwargs['cwd'].name == 'Python-3.13.14' for call in run.call_args_list))
        self.assertEqual(list((self.root / 'python-build').iterdir()), [])
        self.assertEqual(validate.call_count, 2)
        self.assertEqual(validate.call_args_list[0].args[0].name, 'python')
        validate.assert_called_with(self.root / 'python/bin/python3', exact=True)

    @unittest.skipIf(os.name == 'nt', 'POSIX build path')
    def test_unsafe_source_archive_never_builds(self):
        def download(name, destination, checksum):
            with tarfile.open(destination, 'w:gz') as archive:
                archive.addfile(tarfile.TarInfo('../outside'), io.BytesIO())
        with patch.object(runtime, 'download', side_effect=download), \
                patch.object(runtime, 'build_configuration', return_value=([], {})), \
                patch.object(runtime.shutil, 'which', return_value='fixture-tool'), \
                patch.object(runtime.subprocess, 'run') as run:
            with self.assertRaisesRegex(ValueError, 'Unsafe'):
                runtime.install(self.root)
        run.assert_not_called()
        self.assertFalse((self.root / 'outside').exists())

    def test_windows_uses_project_target_without_path_or_launcher_changes(self):
        with patch.object(runtime, 'os', SimpleNamespace(name='nt')), \
                patch.object(runtime.platform, 'machine', return_value='AMD64'), \
                patch.object(runtime, 'download') as download, \
                patch.object(runtime.subprocess, 'run', return_value=SimpleNamespace(returncode=0)) as run, \
                patch.object(runtime, 'validate', side_effect=lambda python, **kwargs: str(python)):
            self.assertEqual(runtime.install(self.root), str(self.root / 'python/python.exe'))
        self.assertEqual(download.call_args.args[0], 'python-3.13.14-amd64.exe')
        self.assertEqual(download.call_args.args[2], runtime.WINDOWS_SHA256['amd64'])
        command = run.call_args.args[0]
        self.assertIn(f'TargetDir={self.root / "python"}', command)
        for argument in ('InstallAllUsers=0', 'Include_launcher=0', 'PrependPath=0', 'Include_pip=1'):
            self.assertIn(argument, command)

    def test_existing_local_python_is_validated_without_reinstallation(self):
        python = self.root / 'python' / ('python.exe' if os.name == 'nt' else 'bin/python3')
        python.parent.mkdir(parents=True)
        python.write_bytes(b'fixture')
        with patch.object(runtime, 'validate', side_effect=lambda python, **kwargs: str(python)) as validate, patch.object(runtime, 'download') as download:
            self.assertEqual(runtime.install(self.root), str(python))
        validate.assert_called_once_with(python, exact=True)
        download.assert_not_called()
        python.unlink()
        with self.assertRaisesRegex(ValueError, 'already exists'):
            runtime.install(self.root)

    @unittest.skipIf(os.name == 'nt', 'POSIX shell launcher')
    def test_start_creates_venv_with_external_or_local_python(self):
        for external in (False, True):
            root = self.root / str(external)
            root.mkdir()
            shutil.copy2(REPO / 'start.sh', root / 'start.sh')
            (root / '.env.example').write_text('# fixture')
            python = root / ('external python' if external else 'python/bin/python3')
            python.parent.mkdir(parents=True, exist_ok=True)
            python.write_text('#!' + sys.executable + '\n' + '''import json, pathlib, sys
root = pathlib.Path.cwd()
with (root / 'calls').open('a') as log:
    log.write(json.dumps(sys.argv[1:]) + '\\n')
if sys.argv[1:3] == ['-m', 'venv']:
    target = root / '.venv/bin/python'
    target.parent.mkdir(parents=True)
    target.symlink_to(pathlib.Path(__file__).resolve())
''')
            python.chmod(0o700)
            env = {**os.environ, 'DODO_PYTHON': str(python) if external else ''}
            result = subprocess.run(['/bin/sh', str(root / 'start.sh')], cwd=self.root, env=env,
                                    capture_output=True, text=True, timeout=15)
            self.assertEqual(result.returncode, 0, result.stderr)
            calls = (root / 'calls').read_text()
            self.assertIn('["-m", "venv", ".venv"]', calls)
            self.assertLess(calls.index('["-m", "pip", "install", "--upgrade", "pip"]'),
                            calls.index('["-m", "pip", "install", "-r", "requirements.txt"]'))
            self.assertIn('["server.py"]', calls)
            # Reuse the environment without invoking the base interpreter again.
            (root / 'calls').unlink()
            result = subprocess.run(['/bin/sh', str(root / 'start.sh')], cwd=self.root,
                                    env={**env, 'DODO_PYTHON': str(root / 'missing-python')}, capture_output=True, text=True, timeout=15)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertNotIn('"venv"', (root / 'calls').read_text())

    @unittest.skipIf(os.name == 'nt', 'POSIX fake interpreter')
    def test_configure_creates_environment_with_explicit_external_interpreter(self):
        target = self.root / 'setup'
        target.mkdir()
        for name in ('configure.py', 'python_runtime.py'):
            shutil.copy2(REPO / 'setup' / name, target / name)
        python = self.root / 'external python'
        python.write_text('#!' + sys.executable + '\n' + '''import pathlib, sys
root = pathlib.Path.cwd()
if sys.argv[1:3] == ['-m', 'venv']:
    target = root / '.venv/bin/python'
    target.parent.mkdir(parents=True)
    target.symlink_to(pathlib.Path(__file__).resolve())
elif len(sys.argv) == 2 and sys.argv[1].endswith('configure.py'):
    (root / 'configured').write_text('external environment')
''')
        python.chmod(0o700)
        result = subprocess.run([sys.executable, str(target / 'configure.py')], cwd=self.root,
                                env={**os.environ, 'DODO_PYTHON': str(python)},
                                capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual((self.root / 'configured').read_text(), 'external environment')
        self.assertNotIn('Download and install', result.stdout)

    def test_macos_homebrew_dependencies_are_passed_to_configure(self):
        prefixes = {}
        for formula, header in (('openssl@3', 'openssl/ssl.h'), ('sqlite', 'sqlite3.h'), ('zlib', 'zlib.h'), ('pkgconf', '../bin/pkg-config')):
            prefix = self.root / ('brew libs ' + formula)
            path = prefix / 'include' / header
            path.parent.mkdir(parents=True)
            path.touch()
            prefixes[formula] = prefix
        def run(command, **kwargs):
            return SimpleNamespace(returncode=0, stdout=str(prefixes[command[-1]]) + '\n')
        with patch.object(runtime.platform, 'system', return_value='Darwin'), \
                patch.object(runtime, 'macos_tools', return_value='/fixture/brew'), \
                patch.object(runtime.subprocess, 'run', side_effect=run), \
                patch.dict(os.environ, {'DODO_OPENSSL_PREFIX': '', 'CPPFLAGS': '-DFIXTURE',
                                       'LDFLAGS': '-Wl,fixture', 'PKG_CONFIG_PATH': '/custom/pkgconfig'}):
            options, environment = runtime.build_configuration()
            self.assertIn(f'--with-openssl={prefixes["openssl@3"]}', options)
            self.assertIn('--with-openssl-rpath=auto', options)
            self.assertIn('-DFIXTURE', environment['CPPFLAGS'])
            self.assertIn('-Wl,fixture', environment['LDFLAGS'])
            self.assertIn(str(prefixes['sqlite'] / 'include'), environment['CPPFLAGS'])
            self.assertIn(str(prefixes['zlib'] / 'lib'), environment['LDFLAGS'])
            self.assertTrue(environment['PKG_CONFIG_PATH'].endswith('/custom/pkgconfig'))
            self.assertEqual(os.environ['CPPFLAGS'], '-DFIXTURE')

    def test_declining_macos_tools_prevents_download(self):
        with patch.dict(os.environ, {'DODO_OPENSSL_PREFIX': ''}), \
                patch.object(runtime.platform, 'system', return_value='Darwin'), \
                patch.object(runtime, 'macos_tools', side_effect=runtime.BackToPythonChoice('declined')), \
                patch.object(runtime, 'download') as download:
            with self.assertRaises(runtime.BackToPythonChoice):
                runtime.install(self.root)
        download.assert_not_called()
        self.assertFalse((self.root / 'python').exists())

    def test_missing_brew_formula_can_be_declined_without_installing(self):
        with patch('builtins.input', return_value='no'), \
                patch.object(runtime.subprocess, 'run', return_value=SimpleNamespace(returncode=1, stdout='')) as run:
            with self.assertRaises(runtime.BackToPythonChoice):
                runtime.macos_libraries('/fixture/brew')
        self.assertTrue(all(call.args[0][1] == '--prefix' for call in run.call_args_list))

    def test_custom_openssl_prefix_works_without_homebrew(self):
        header = self.root / 'include/openssl/ssl.h'
        header.parent.mkdir(parents=True)
        header.touch()
        with patch.dict(os.environ, {'DODO_OPENSSL_PREFIX': str(self.root)}), \
                patch.object(runtime.platform, 'system', return_value='Darwin'), \
                patch.object(runtime.shutil, 'which') as which:
            options, environment = runtime.build_configuration()
        self.assertIn(f'--with-openssl={self.root}', options)
        which.assert_not_called()

    def test_validation_reports_missing_ssl_without_raw_traceback(self):
        with patch.object(runtime.subprocess, 'run', return_value=SimpleNamespace(returncode=1)) as run:
            with self.assertRaisesRegex(ValueError, 'SSL.*move it aside'):
                runtime.validate(self.root / 'python/bin/python3', exact=True)
        self.assertTrue(run.call_args.kwargs['capture_output'])

    @unittest.skipIf(os.name == 'nt', 'POSIX build path')
    def test_missing_built_ssl_prevents_make_install(self):
        def download(name, destination, checksum):
            with tarfile.open(destination, 'w:gz') as archive:
                archive.addfile(tarfile.TarInfo('Python-3.13.14/configure'), io.BytesIO())
        with patch.object(runtime, 'build_configuration', return_value=([], {})), \
                patch.object(runtime, 'download', side_effect=download), \
                patch.object(runtime.shutil, 'which', return_value='fixture-tool'), \
                patch.object(runtime.subprocess, 'run') as run, \
                patch.object(runtime, 'validate', side_effect=ValueError('missing SSL')):
            with self.assertRaisesRegex(ValueError, 'missing SSL'):
                runtime.install(self.root)
        self.assertEqual(len(run.call_args_list), 2)
        self.assertFalse(any(call.args[0] == ['make', 'install'] for call in run.call_args_list))
        self.assertFalse((self.root / 'python').exists())

    def test_declining_prerequisites_returns_to_python_selection(self):
        with patch.dict(os.environ, {'DODO_PYTHON': ''}), \
                patch('builtins.input', side_effect=['yes', 'no']), \
                patch.object(runtime, 'install', side_effect=runtime.BackToPythonChoice('declined')) as install, \
                patch.object(runtime, 'validate', return_value=sys.executable):
            self.assertEqual(runtime.choose(self.root), sys.executable)
        install.assert_called_once()

    def test_only_missing_macos_packages_are_installed_and_rechecked(self):
        for formula, relative in (('openssl@3', 'include/openssl/ssl.h'), ('sqlite', 'include/sqlite3.h')):
            path = self.root / formula / relative
            path.parent.mkdir(parents=True)
            path.touch()
        def run(command, **kwargs):
            if command[1] == '--prefix':
                return SimpleNamespace(returncode=0, stdout=str(self.root / command[2]))
            self.assertEqual(command, ['/fixture/brew', 'install', 'zlib', 'pkgconf'])
            for formula, relative in (('zlib', 'include/zlib.h'), ('pkgconf', 'bin/pkg-config')):
                path = self.root / formula / relative
                path.parent.mkdir(parents=True)
                path.touch()
            return SimpleNamespace(returncode=0)
        with patch('builtins.input', return_value='yes'), patch.object(runtime.subprocess, 'run', side_effect=run) as run:
            prefixes = runtime.macos_libraries('/fixture/brew')
        self.assertEqual(len(prefixes), 4)
        self.assertEqual(len(run.call_args_list), 9)  # Four checks, install, four rechecks.

    def test_homebrew_installation_requires_consent_and_uses_official_script(self):
        with patch.object(runtime, 'find_brew', side_effect=[None, '/fixture/brew']), \
                patch('builtins.input', return_value='yes'), \
                patch.object(runtime, 'urlopen', return_value=io.BytesIO(b'# fixture installer')) as download, \
                patch.object(runtime.subprocess, 'run', return_value=SimpleNamespace(returncode=0)) as run:
            self.assertEqual(runtime.macos_tools(), '/fixture/brew')
        self.assertEqual(download.call_args.args[0], 'https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh')
        self.assertEqual(run.call_args.args[0][0], '/bin/bash')
        self.assertFalse(Path(run.call_args.args[0][1]).exists())
        with patch.object(runtime, 'find_brew', return_value=None), \
                patch('builtins.input', return_value='no'), patch.object(runtime, 'urlopen') as download, \
                patch.object(runtime.subprocess, 'run', return_value=SimpleNamespace(returncode=0)) as run:
            with self.assertRaises(runtime.BackToPythonChoice):
                runtime.macos_tools()
        download.assert_not_called()
        self.assertEqual(run.call_count, 1)  # Only the read-only xcode-select check.

    def test_command_line_tools_installation_waits_for_recheck(self):
        with patch.object(runtime, 'find_brew', return_value='/fixture/brew'), \
                patch('builtins.input', side_effect=['yes', '']), \
                patch.object(runtime.subprocess, 'run', side_effect=[SimpleNamespace(returncode=1),
                            SimpleNamespace(returncode=0), SimpleNamespace(returncode=0)]) as run:
            self.assertEqual(runtime.macos_tools(), '/fixture/brew')
        self.assertEqual([call.args[0] for call in run.call_args_list], [
            ['/usr/bin/xcode-select', '-p'], ['/usr/bin/xcode-select', '--install'], ['/usr/bin/xcode-select', '-p']])

    def test_command_line_tools_decline_or_back_never_continues_build(self):
        for answers in (['no'], ['yes', 'back']):
            with self.subTest(answers=answers), patch('builtins.input', side_effect=answers), \
                    patch.object(runtime.subprocess, 'run', return_value=SimpleNamespace(returncode=1)), \
                    patch.object(runtime, 'find_brew') as brew:
                if answers[0] == 'yes':
                    # The installer launch succeeds, while the initial tools check fails.
                    result = [SimpleNamespace(returncode=1), SimpleNamespace(returncode=0)]
                else:
                    result = [SimpleNamespace(returncode=1)]
                with patch.object(runtime.subprocess, 'run', side_effect=result):
                    with self.assertRaises(runtime.BackToPythonChoice):
                        runtime.macos_tools()
            brew.assert_not_called()
