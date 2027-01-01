"""Erasure checks use disposable stores, source copies and loopback servers only."""
from contextlib import closing
import json
import http.client
import os
from pathlib import Path
import sqlite3
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import re
from threading import Condition, Event, Lock
from types import SimpleNamespace
import unittest
from urllib.parse import urlencode
from unittest.mock import patch

from dodo.auth import AccountStore, Identity
from dodo.account_deletion import AccountDeletion, DeletionError, plans, process_pending
from checks.workspace_fixture import copy_workspace
from dodo.services import discover_services
from dodo.servicestore import source_files


class AccountDeletionTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix='dodo-erasure-')
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name).resolve()
        self.accounts = AccountStore(self.root / 'instance/accounts.sqlite3', 'fixture-secret')
        self.owner, self.user, self.other = [self.register(name) for name in ('owner', 'member', 'other')]
        self.package = self.root / 'services/example'
        self.package.mkdir(parents=True)
        (self.package / 'logo.png').write_bytes(b'fixture')
        (self.package / 'service.json').write_text(json.dumps(dict(id='example', name='Example',
            description='Fixture', entrypoint='app:app', logo='logo.png',
            backup=dict(description='Fixture data', paths=[dict(path='instance', kind='directory')]))))
        (self.package / 'app.py').write_text('raise RuntimeError("Erasure must never import apps")')
        self.spec = dict(version=1, stores=[dict(path='instance/data.sqlite3', max_version=1,
            tables=['people', 'dodo_profile_links', 'posts', 'comments', 'rooms'],
            accounts=[], profile='people', json_accounts=[['rooms', 'state', 'players']],
            file_roots={'media': {'path': 'instance/media'}}, files=[['posts', '{file}', 'media']])])
        self.save_spec()
        self.database = self.package / 'instance/data.sqlite3'
        self.database.parent.mkdir()
        with closing(sqlite3.connect(self.database)) as db, db:
            db.executescript('''
                PRAGMA user_version=1;
                CREATE TABLE people(id INTEGER PRIMARY KEY, name TEXT);
                CREATE TABLE dodo_profile_links(account_id INTEGER PRIMARY KEY,
                    profile_id INTEGER REFERENCES people(id) ON DELETE SET NULL);
                CREATE TABLE posts(id INTEGER PRIMARY KEY, person INTEGER REFERENCES people(id), file TEXT, body TEXT);
                CREATE TABLE comments(id INTEGER PRIMARY KEY, post INTEGER REFERENCES posts(id),
                    person INTEGER REFERENCES people(id), body TEXT);
                CREATE TABLE rooms(id INTEGER PRIMARY KEY, state TEXT);
            ''')
            # Local IDs deliberately differ from shared account IDs.
            db.executemany('INSERT INTO people VALUES (?,?)', [(90, 'PRIVATE-MEMBER'), (2, 'Other')])
            db.executemany('INSERT INTO dodo_profile_links VALUES (?,?)', [(self.user['id'], 90), (self.other['id'], 2)])
            db.executemany('INSERT INTO posts VALUES (?,?,?,?)', [(1, 90, 'private.txt', 'PRIVATE-CONTENT'),
                (2, 2, 'other.txt', 'Other content')])
            db.executemany('INSERT INTO comments VALUES (?,?,?,?)', [(1, 1, 2, 'Reply on removed post'),
                (2, 2, 90, 'PRIVATE-REPLY'), (3, 2, 2, 'Keep')])
            db.execute('INSERT INTO rooms VALUES (1,?)', (json.dumps({'players': {str(self.user['id']): {'name': 'Private'}}}),))
        media = self.package / 'instance/media'
        media.mkdir()
        (media / 'private.txt').write_text('Private file')
        (media / 'other.txt').write_text('Other file')

    def register(self, name):
        return self.accounts.register(name, 'fixture-password', name + '@example.com',
            birth_date='2000-01-01', first_name='Test', last_name='User', dmail_local=name,
            approved=True, terms_version=self.accounts.current_terms()['id'])

    def save_spec(self):
        (self.package / 'account_deletion.json').write_text(json.dumps(self.spec))

    def queue(self):
        self.accounts.queue_deletion(self.user['id'], self.user['id'], current='fixture-password')

    def test_erases_shared_and_disabled_service_data_preserving_other_accounts(self):
        # A disabled package and its children still share one erasure operation.
        (self.root / 'instance/service-settings.json').write_text('{"disabled":["example"]}')
        with closing(self.accounts.connect()) as db, db:
            db.execute('INSERT INTO user_mail(sender_id,recipient_id,subject,body) VALUES (?,?,?,?)',
                (self.user['id'], self.other['id'], 'Private subject', 'Private mail'))
            db.execute('INSERT INTO user_mail(sender_id,recipient_id,subject,body) VALUES (?,?,?,?)',
                (self.owner['id'], self.other['id'], 'Keep', 'Keep'))
            db.execute('UPDATE terms_versions SET author_id=?', (self.user['id'],))
            db.execute('INSERT INTO federation_contacts VALUES (?,?)', (self.user['id'], 'peer@example.com'))
        previous = self.accounts.session_version(self.user['id'])
        self.queue()
        self.assertIsNone(self.accounts.account(self.user['id']))
        self.assertIsNone(self.accounts.authenticate('member', 'fixture-password'))
        self.assertFalse(self.accounts.is_current(dict(sub=self.user['id'], ver=previous)))
        process_pending(self.root, self.accounts, {})
        with closing(sqlite3.connect(self.database)) as db, db:
            self.assertEqual(db.execute('SELECT id FROM people').fetchall(), [(2,)])
            self.assertEqual(db.execute('SELECT id FROM posts').fetchall(), [(2,)])
            self.assertEqual(db.execute('SELECT id FROM comments').fetchall(), [(3,)])
            self.assertEqual(db.execute('SELECT count(*) FROM rooms').fetchone()[0], 0)
            self.assertEqual(db.execute('PRAGMA foreign_key_check').fetchall(), [])
        self.assertFalse((self.package / 'instance/media/private.txt').exists())
        self.assertTrue((self.package / 'instance/media/other.txt').exists())
        with closing(self.accounts.connect()) as db:
            for table, column in [('users', 'id'), ('terms_acceptances', 'user_id'),
                                  ('account_deletions', 'account_id'), ('federation_contacts', 'account_id')]:
                self.assertIsNone(db.execute(f'SELECT 1 FROM {table} WHERE {column}=?', (self.user['id'],)).fetchone())
            self.assertEqual(db.execute('SELECT subject FROM user_mail').fetchall()[0][0], 'Keep')
            self.assertIsNone(db.execute('SELECT author_id FROM terms_versions').fetchone()[0])
        self.assertGreater(self.register('replacement')['id'], self.other['id'])
        self.assertNotIn(b'PRIVATE-CONTENT', self.database.read_bytes())
        self.assertNotIn(b'PRIVATE-MEMBER', self.database.read_bytes())

    def test_failure_retains_request_and_retry_finishes_without_resurrecting_files(self):
        self.queue()
        with patch('dodo.account_deletion.erase_path', side_effect=OSError('private-path')):
            with self.assertLogs('dodo.account_deletion', level='ERROR'):
                process_pending(self.root, self.accounts, {})
        with closing(self.accounts.connect()) as db:
            self.assertEqual(db.execute('SELECT status FROM account_deletions').fetchone()[0], 'failed')
            self.assertIsNotNone(db.execute('SELECT 1 FROM users WHERE id=?', (self.user['id'],)).fetchone())
        reopened = AccountStore(self.accounts.path, 'fixture-secret')
        self.assertIsNone(reopened.account(self.user['id']))
        process_pending(self.root, reopened, {})
        with closing(reopened.connect()) as db:
            self.assertFalse(db.execute('SELECT 1 FROM account_deletions').fetchall())

    def test_unknown_service_or_schema_blocks_before_queuing_or_deleting(self):
        (self.package / 'account_deletion.json').unlink()
        with self.assertRaises(DeletionError):
            plans(self.root, self.user['id'], {})
        self.save_spec()
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute('CREATE TABLE unreviewed_private_data(value TEXT)')
        with self.assertRaises(DeletionError):
            plans(self.root, self.user['id'], {})
        self.assertIsNotNone(self.accounts.account(self.user['id']))
        self.assertTrue((self.package / 'instance/media/private.txt').exists())

    def test_shared_files_remain_and_unsafe_paths_block_all_changes(self):
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("UPDATE posts SET file='private.txt' WHERE id=2")
        self.queue()
        process_pending(self.root, self.accounts, {})
        self.assertTrue((self.package / 'instance/media/private.txt').exists())

    def test_path_escape_links_and_newer_schema_are_rejected(self):
        for value in ('../other.txt', '/absolute', 'folder\\file', 'C:secret'):
            with self.subTest(value=value), closing(sqlite3.connect(self.database)) as db, db:
                db.execute('UPDATE posts SET file=? WHERE id=1', (value,))
            with self.assertRaises((DeletionError, ValueError)):
                plans(self.root, self.user['id'], {})
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("UPDATE posts SET file='linked' WHERE id=1")
        (self.package / 'instance/media/linked').symlink_to(self.package / 'instance/media/other.txt')
        with self.assertRaises((DeletionError, ValueError)):
            plans(self.root, self.user['id'], {})
        (self.package / 'instance/media/linked').unlink()
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute('PRAGMA user_version=2')
        with self.assertRaises(DeletionError):
            plans(self.root, self.user['id'], {})

    def test_owner_password_confirmation_and_transactional_last_owner_guards(self):
        for actor, target, password in [(self.user, self.user, 'wrong'), (self.other, self.user, None),
                                        (self.owner, self.owner, 'fixture-password')]:
            with self.assertRaises((ValueError, PermissionError)):
                self.accounts.queue_deletion(actor['id'], target['id'], current=password)
        event = Event()
        updates = SimpleNamespace(operation=Lock(), requests=Condition(), restart=event.set,
                                  drain=lambda: None, maintenance=False)
        manager = AccountDeletion(self.root, self.accounts, updates, {})
        with self.assertRaises(DeletionError):
            manager.start(self.user['id'], self.user['id'], current='fixture-password')
        manager.start(self.user['id'], self.user['id'], current='fixture-password', confirmed=True)
        self.assertTrue(event.wait(5))
        self.assertTrue(updates.maintenance)
        self.assertIsNone(self.accounts.account(self.user['id']))


class DeletionIntegrationTests(unittest.TestCase):
    def test_present_installed_only_declarations_against_fresh_source_schemas(self):
        repo = Path(__file__).resolve().parents[1]
        installed = discover_services(repo / 'services')
        selected = {name: service for name, service in installed.items()
                    if service.directory.name in {'dodo_service', 'minecraft', 'dodo_island', 'peaktube',
                                                 'youtubetomp3', 'virtualpcrepair', 'dodolingo'}
                    and (service.directory / 'account_deletion.json').is_file()}
        if not selected:
            self.skipTest('Installed-only account deletion declarations are absent')
        with tempfile.TemporaryDirectory(prefix='dodo-erasure-installed-source-') as temporary:
            root = Path(temporary).resolve()
            copy_workspace(repo, root, activate=False)
            for service in selected.values():
                for source in source_files(service):
                    target = root / 'services' / service.directory.name / source.relative_to(service.directory)
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(source, target)
            script = '''
from importlib import import_module
from pathlib import Path
import shutil
from dodo.services import discover_services
from dodo.account_deletion import plans
root = Path.cwd()
for service in discover_services(root / 'services').values():
    try:
        if service.id == 'dodolingo':
            app = import_module('services.dodolingo.service').app
            db = import_module('services.dodolingo.app.extensions').db
            with app.app_context():
                db.create_all()
                db.session.remove()
                db.engine.dispose()
        elif service.id != 'virtualpcrepair':
            module = import_module('services.' + service.directory.name + '.app')
            with module.store.transaction():
                pass
    except ModuleNotFoundError as error:
        print('SKIP optional service dependency:', service.id, error.name)
        shutil.rmtree(service.directory)
plans(root, 2, {})
print('Installed-only declarations match fresh isolated schemas')
'''
            env = {key: value for key, value in os.environ.items()
                   if not key.startswith(('DODO_', '_DODO_')) and key not in
                   {'SOURCE', 'PYTHONPATH', 'DATABASE_URL', 'UPLOAD_FOLDER', 'DODOLINGO_DATABASE_URL'}}
            result = subprocess.run([sys.executable, '-c', script], cwd=root, env=env,
                                    capture_output=True, text=True, timeout=60)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            if 'SKIP' in result.stdout:
                print(result.stdout.strip())

    def test_real_supervisor_erases_before_loading_services_and_reopens_workspace(self):
        repo = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory(prefix='dodo-erasure-supervisor-') as temporary:
            root = Path(temporary).resolve()
            copy_workspace(repo, root, activate=False)
            shutil.copytree(root / 'builtin/todo', root / 'services/todo')
            with socket.socket() as reservation:
                reservation.bind(('127.0.0.1', 0))
                port = reservation.getsockname()[1]
            (root / '.env').write_text(f'DODO_SECRET_KEY=erasure-supervisor-key\nSOURCE=\nDODO_HOST=127.0.0.1\nDODO_PORT={port}\n')
            accounts = AccountStore(root / 'instance/accounts.sqlite3', 'erasure-supervisor-key')
            users = [accounts.register(name, 'fixture-password', name + '@example.com',
                birth_date='2000-01-01', first_name='Test', last_name='User', dmail_local=name,
                approved=True, terms_version=accounts.current_terms()['id']) for name in ('owner', 'member')]
            identity = Identity(accounts, {}, port)
            token = accounts.issue(dict(sub=users[1]['id'], name='member', aud='server',
                ver=accounts.session_version(users[1]['id']), exp=int(time.time()) + 600))
            database = root / 'services/todo/instance/todos.sqlite3'
            database.parent.mkdir()
            with closing(sqlite3.connect(database)) as db, db:
                db.execute('CREATE TABLE todos(id INTEGER PRIMARY KEY, title TEXT, user_id INTEGER)')
                db.execute('INSERT INTO todos VALUES (1,?,?)', ('Private fixture', users[1]['id']))
            env = {key: value for key, value in os.environ.items()
                   if not key.startswith(('DODO_', '_DODO_')) and key not in {'SOURCE', 'PYTHONPATH', 'DATABASE_URL', 'UPLOAD_FOLDER'}}

            def call(path, form=None):
                connection = http.client.HTTPConnection('127.0.0.1', port, timeout=3)
                try:
                    connection.request('POST' if form else 'GET', path,
                        body=urlencode(form) if form else None,
                        headers={'Host': f'localhost:{port}', 'Origin': f'http://localhost:{port}',
                                 'Cookie': identity.main_session + '=' + token,
                                 'Content-Type': 'application/x-www-form-urlencoded'})
                    response = connection.getresponse()
                    return response.status, response.read().decode(), dict(response.getheaders())
                finally:
                    connection.close()

            with tempfile.TemporaryFile() as logs:
                process = subprocess.Popen([sys.executable, 'server.py'], cwd=root, env=env, stdout=logs, stderr=logs)
                try:
                    deadline = time.monotonic() + 30
                    while time.monotonic() < deadline:
                        try:
                            status, body, _ = call('/account/profile')
                            if status == 200 and 'Profile settings' in body:
                                break
                        except OSError:
                            pass
                        if process.poll() is not None:
                            break
                        time.sleep(.05)
                    else:
                        body = ''
                    if process.poll() is not None or 'Profile settings' not in body:
                        logs.seek(0)
                        self.fail(logs.read().decode())
                    csrf = re.search(r'name="csrf" value="([^"]+)"', body).group(1)
                    status, body, _ = call('/account/delete', dict(csrf=csrf, current='fixture-password', confirm_delete='yes'))
                    self.assertEqual(status, 200, body)
                    deadline = time.monotonic() + 30
                    while time.monotonic() < deadline:
                        try:
                            if call('/account/profile')[2].get('Location') == '/login':
                                with closing(accounts.connect()) as db:
                                    if not db.execute('SELECT 1 FROM users WHERE id=?', (users[1]['id'],)).fetchone():
                                        break
                        except OSError:
                            pass
                        time.sleep(.05)
                    else:
                        logs.seek(0)
                        self.fail(logs.read().decode())
                    with closing(sqlite3.connect(database)) as db, db:
                        self.assertEqual(db.execute('SELECT count(*) FROM todos').fetchone()[0], 0)
                    self.assertIsNotNone(accounts.account(users[0]['id']))
                    self.assertIsNone(process.poll())
                finally:
                    process.terminate()
                    try:
                        process.wait(timeout=15)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait(timeout=5)

    def test_real_bundled_schemas_and_http_gates(self):
        repo = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory(prefix='dodo-erasure-source-') as temporary:
            root = Path(temporary)
            copy_workspace(repo, root)
            (root / '.env').write_text('DODO_SECRET_KEY=isolated-erasure-key\nSOURCE=\n')
            env = {key: value for key, value in os.environ.items()
                   if not key.startswith(('DODO_', '_DODO_')) and key not in {'SOURCE', 'PYTHONPATH', 'DATABASE_URL', 'UPLOAD_FOLDER'}}
            result = subprocess.run([sys.executable, '-m', 'checks.account_deletion_fixture'],
                cwd=root, env=env, capture_output=True, text=True, timeout=90)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
