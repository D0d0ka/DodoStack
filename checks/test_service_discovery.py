"""Manifest validation and isolated startup checks for discovered services."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from dodo.services import discover_services, ServiceConfigError, SERVICES


class ManifestTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='dodo-manifests-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def manifest(self, directory='example', **changes):
        folder = self.root / directory
        folder.mkdir(exist_ok=True)
        (folder / 'app.py').write_text('raise RuntimeError("Discovery must not import apps")\n')
        (folder / 'logo.png').write_bytes(b'fixture')
        data = dict(id=directory, name='Example', description='Example description',
                    entrypoint='app:app', logo='logo.png')
        data.update(changes)
        (folder / 'service.json').write_text(json.dumps(data))
        return data

    def test_discovery_metadata_order_and_no_imports(self):
        self.manifest('second', order=20)
        self.manifest('first', order=10, admin_label='Example administration', search_aliases=['sample'])
        (self.root / '__pycache__').mkdir()
        found = discover_services(self.root)
        self.assertEqual(list(found), ['first', 'second'])
        self.assertEqual(found['first'].admin_label, 'Example administration')
        self.assertEqual(found['first'].search_aliases, ('sample',))
        self.assertEqual(found['first'].logo, (self.root / 'first' / 'logo.png').resolve())

    def test_existing_manifests_preserve_service_ids(self):
        self.assertEqual(set(SERVICES), {'todo', 'doodle', 'dodobook', 'dodotv', 'dodokey', 'dodocalender', 'dodomail'})
        self.assertEqual(SERVICES['dodotv'].directory.name, 'DodoTV')
        self.assertEqual(SERVICES['dodotv'].commands['seed-tv-demo']['handler'], 'app.demo:seed_demo_command')

    def test_invalid_manifests_report_the_file(self):
        mutations = [dict(id='Invalid'), dict(id='stack'), dict(id='accounts'), dict(id='updates'),
                     dict(name=''), dict(entrypoint='../../outside:app'),
                     dict(entrypoint='missing:app'), dict(logo='../logo.png'),
                     dict(search_aliases='search'), dict(search_aliases=[False]),
                     dict(order=True), dict(admin_label=[]), dict(commands=[]),
                     dict(commands={'set-owner': {'handler': 'app:run', 'help': 'Conflict'}}),
                     dict(commands={'example': {'handler': 'missing:run', 'help': 'Missing'}}),
                     dict(unrecognized=True)]
        for mutation in mutations:
            with self.subTest(mutation=mutation):
                self.manifest(**mutation)
                with self.assertRaisesRegex(ServiceConfigError, 'service.json'):
                    discover_services(self.root)

    def test_duplicate_service_ids_and_commands_fail(self):
        self.manifest('first', id='same')
        self.manifest('second', id='same')
        with self.assertRaisesRegex(ServiceConfigError, 'duplicate service id'):
            discover_services(self.root)
        command = {'example': {'handler': 'app:run', 'help': 'Example'}}
        self.manifest('first', commands=command)
        self.manifest('second', commands=command)
        with self.assertRaisesRegex(ServiceConfigError, 'duplicate or invalid command'):
            discover_services(self.root)

    def test_empty_directory_and_broken_json(self):
        self.assertEqual(discover_services(self.root), {})
        self.manifest()
        (self.root / 'example' / 'service.json').write_text('{')
        with self.assertRaisesRegex(ServiceConfigError, 'valid JSON'):
            discover_services(self.root)


class StartupTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix='dodo-discovery-startup-')
        cls.root = Path(cls.temp.name)
        repo = Path(__file__).resolve().parents[1]
        names = subprocess.check_output(['git', 'ls-files', '--cached', '--others', '--exclude-standard', '-z'], cwd=repo).decode().split('\0')
        for name in filter(None, names):
            source = repo / name
            if source.is_file():
                target = cls.root / name
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, target)
        cls.env = {k: v for k, v in os.environ.items() if not k.startswith('DODO_')
                   and k not in {'DATABASE_URL', 'UPLOAD_FOLDER', 'PYTHONPATH'}}
        cls.env['DODO_SECRET_KEY'] = 'isolated-discovery-test-key'

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def run_python(self, code, *args):
        result = subprocess.run([sys.executable, *args] if args else [sys.executable, '-c', code],
                                cwd=self.root, env=self.env, capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def test_added_service_updates_routes_cards_permissions_search_and_cli(self):
        folder = self.root / 'subsites' / 'example'
        folder.mkdir()
        (folder / 'logo.png').write_bytes((self.root / 'assets' / 'server-icon.png').read_bytes())
        (folder / 'app.py').write_text('''from dodo.web import WebApplication, admin_only
app = WebApplication(__name__)
@app.get('/')
def home():
    return 'Discovered service'
@app.get('/manage')
@admin_only
def manage():
    return 'Discovered administration'
app.admin_tab('Example', '/manage', endpoints=('manage',))
def command():
    return 'Discovered command'
''')
        (folder / 'service.json').write_text(json.dumps(dict(
            id='example', name='Added service', description='Newly discovered description',
            entrypoint='app:app', logo='logo.png', admin_label='Example administration',
            search_aliases=['find-example'], commands={'example-command': {'handler': 'app:command', 'help': 'Example CLI'}},
        )))
        try:
            self.run_python('''
import server
from dodo import pages
from dodo.auth import ADMIN_PERMISSIONS
from subsites.doodle.app import SERVICE_SEARCH_ALIASES
assert 'example' in server.service_apps
assert server.HOST_ROUTES['example.localhost'][1] == 'example'
assert 'example' in server.admin_tabs
assert server.BRAND_FILES['example'].is_file()
assert ADMIN_PERMISSIONS['example'] == 'Example administration'
assert SERVICE_SEARCH_ALIASES['example'] == ('find-example',)
assert 'Newly discovered description' in pages.dashboard(None, {'example': None})
assert 'Added service' in pages.dashboard(None, {'example': None})
''')
            output = self.run_python(None, 'server.py', 'example-command')
            self.assertIn('Discovered command', output)
            self.assertIn('seed-tv-demo', self.run_python(None, 'server.py', '--help'))
        finally:
            shutil.rmtree(folder)

    def test_mail_does_not_start_an_absent_calendar(self):
        folder = self.root / 'subsites' / 'dodocalender'
        removed = self.root / 'calendar-removed'
        shutil.move(str(folder), removed)
        try:
            self.run_python("""
import sys
import server
assert 'dodomail' in server.service_apps
assert 'dodocalender' not in server.service_apps
assert 'subsites.dodocalender.app' not in sys.modules
""")
        finally:
            shutil.move(str(removed), folder)

    def test_removing_service_directories_does_not_start_their_apps(self):
        # Remove all real services in an isolated copy, including mail and calendar.
        removed = self.root / 'removed'
        removed.mkdir()
        for folder in list((self.root / 'subsites').iterdir()):
            if folder.is_dir() and (folder / 'service.json').exists():
                shutil.move(str(folder), removed / folder.name)
        try:
            self.run_python('''
import sys
import server
from dodo import pages
from dodo.auth import ADMIN_PERMISSIONS
assert server.service_apps == {}
assert pages.SERVICE_NAMES == {}
assert ADMIN_PERMISSIONS == {'accounts': 'Accounts'}
assert not any(name.startswith('subsites.') for name in sys.modules)
assert server.HOST_ROUTES['localhost'][1] is None
''')
        finally:
            for folder in removed.iterdir():
                shutil.move(str(folder), self.root / 'subsites' / folder.name)
            removed.rmdir()


if __name__ == '__main__':
    unittest.main()
