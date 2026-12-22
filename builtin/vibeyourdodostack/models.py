"""Durable job state. Credentials are separate mode-0600 server-side files."""
import json
import os
from pathlib import Path
import re
import secrets
import tempfile
import time

from dodo.storage import SQLiteStore
from dodo.file_access import directory as open_directory


class Problem(Exception):
    """Only fixed, public-safe descriptions belong in this exception."""


def identifier():
    return secrets.token_hex(16)


def text(value, maximum=200, *, empty=False):
    if not isinstance(value, str) or '\x00' in value or len(value) > maximum or (not empty and not value.strip()):
        raise Problem('Invalid or overlong text.')
    return value.strip()


def pack(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'))


SCHEMA = (
    "CREATE TABLE connections(id TEXT PRIMARY KEY,account_id INTEGER NOT NULL,name TEXT NOT NULL,"
    "provider TEXT NOT NULL,endpoint TEXT NOT NULL,secret_ref TEXT NOT NULL,models TEXT NOT NULL DEFAULT '[]')",
    "CREATE INDEX connections_owner ON connections(account_id)",
    "CREATE TABLE projects(id TEXT PRIMARY KEY,account_id INTEGER NOT NULL,name TEXT NOT NULL,"
    "instructions TEXT NOT NULL DEFAULT '',created REAL NOT NULL)",
    "CREATE INDEX projects_owner ON projects(account_id,created)",
    "CREATE TABLE chats(id TEXT PRIMARY KEY,project_id TEXT NOT NULL REFERENCES projects(id),"
    "name TEXT NOT NULL,created REAL NOT NULL)",
    "CREATE INDEX chats_project ON chats(project_id,created)",
    "CREATE TABLE runs(id TEXT PRIMARY KEY,chat_id TEXT NOT NULL REFERENCES chats(id),account_id INTEGER NOT NULL,"
    "connection_id TEXT NOT NULL REFERENCES connections(id),model TEXT NOT NULL,capabilities TEXT NOT NULL,"
    "session_version INTEGER NOT NULL,state TEXT NOT NULL,approval TEXT NOT NULL,code TEXT NOT NULL DEFAULT '',"
    "created REAL NOT NULL,heartbeat REAL NOT NULL)",
    "CREATE INDEX runs_chat ON runs(chat_id,created)",
    "CREATE TABLE messages(id INTEGER PRIMARY KEY,chat_id TEXT NOT NULL REFERENCES chats(id),"
    "run_id TEXT REFERENCES runs(id),body TEXT NOT NULL,created REAL NOT NULL)",
    "CREATE INDEX messages_chat ON messages(chat_id,id)",
    "CREATE TABLE calls(id TEXT PRIMARY KEY,run_id TEXT NOT NULL REFERENCES runs(id),"
    "provider_id TEXT NOT NULL,name TEXT NOT NULL,args TEXT NOT NULL,state TEXT NOT NULL,"
    "result TEXT NOT NULL DEFAULT '',guard TEXT NOT NULL,created REAL NOT NULL)",
    "CREATE INDEX calls_run ON calls(run_id,created)",
    "CREATE TABLE events(id INTEGER PRIMARY KEY,run_id TEXT NOT NULL REFERENCES runs(id),"
    "kind TEXT NOT NULL,body TEXT NOT NULL,created REAL NOT NULL)",
    "CREATE INDEX events_run ON events(run_id,id)",
    "CREATE TABLE attachments(id TEXT PRIMARY KEY,chat_id TEXT NOT NULL REFERENCES chats(id),"
    "name TEXT NOT NULL,mime TEXT NOT NULL,size INTEGER NOT NULL,created REAL NOT NULL)",
    "CREATE INDEX attachments_chat ON attachments(chat_id,created)",
    "CREATE UNIQUE INDEX one_active_run_per_chat ON runs(chat_id) "
    "WHERE state IN ('queued','running','waiting','pausing','cancelling')",
)

AUTH_SCHEMA = (
    'CREATE TABLE copilot_logins(id TEXT PRIMARY KEY,account_id INTEGER NOT NULL,session_version INTEGER NOT NULL,'
    'client_id TEXT NOT NULL,name TEXT NOT NULL,target_id TEXT NOT NULL,expected_ref TEXT NOT NULL,'
    'secret_ref TEXT NOT NULL,user_code TEXT NOT NULL,expires REAL NOT NULL,interval INTEGER NOT NULL,'
    'next_poll REAL NOT NULL,state TEXT NOT NULL,created REAL NOT NULL,connection_id TEXT NOT NULL DEFAULT \'\')',
    'CREATE INDEX copilot_logins_owner ON copilot_logins(account_id,created)',
    'CREATE TABLE connection_auth(connection_id TEXT PRIMARY KEY REFERENCES connections(id),expires REAL NOT NULL)',
)

CONNECTION_REMOVAL_SCHEMA = (
    'ALTER TABLE connections ADD COLUMN removed INTEGER NOT NULL DEFAULT 0',
)


class Repository:
    def __init__(self, instance):
        candidate = Path(instance).absolute()
        # Canonicalize trusted ancestors (e.g. macOS /var), but never follow a
        # substituted instance directory into somebody else's storage.
        self.instance = candidate.parent.resolve() / candidate.name
        self.store = SQLiteStore(self.instance / 'vibe.sqlite3', migrations=(SCHEMA, AUTH_SCHEMA, CONNECTION_REMOVAL_SCHEMA))

    def prepare(self):
        # Called at host binding, never as an import side effect.
        self.instance.mkdir(mode=0o700, parents=True, exist_ok=True)
        if self.instance.is_symlink():
            raise Problem('The service data directory must not be a symbolic link.')
        self.instance.chmod(0o700)
        with self.store.transaction():
            pass
        self.store.path.chmod(0o600)

    def recover(self):
        with self.store.transaction() as db:
            db.execute("UPDATE runs SET state='interrupted',code='server_restarted' "
                       "WHERE state IN ('queued','running','waiting','pausing','cancelling')")
            # A crash after a write but before its acknowledgement must never replay it.
            db.execute("UPDATE calls SET state='uncertain' WHERE state='executing'")
            db.execute("UPDATE calls SET state='pending' WHERE state='approved'")
            db.execute("UPDATE copilot_logins SET state='pending' WHERE state='polling'")

    def project(self, account, project_id):
        with self.store.transaction() as db:
            row = db.execute('SELECT * FROM projects WHERE id=? AND account_id=?', (project_id, account)).fetchone()
        if not row:
            raise Problem('Project not found.')
        return dict(row)

    def chat(self, account, chat_id):
        with self.store.transaction() as db:
            row = db.execute('SELECT chats.*,projects.account_id,projects.instructions FROM chats JOIN projects '
                             'ON projects.id=chats.project_id WHERE chats.id=? AND projects.account_id=?',
                             (chat_id, account)).fetchone()
        if not row:
            raise Problem('Conversation not found.')
        return dict(row)

    def run(self, account, run_id):
        with self.store.transaction() as db:
            row = db.execute('SELECT * FROM runs WHERE id=? AND account_id=?', (run_id, account)).fetchone()
        if not row:
            raise Problem('Job not found.')
        return dict(row)

    def connection(self, account, connection_id, *, secret=False):
        with self.store.transaction() as db:
            row = db.execute('SELECT * FROM connections WHERE id=? AND account_id=? AND removed=0', (connection_id, account)).fetchone()
        if not row:
            raise Problem('Connection not found.')
        result = dict(row)
        result['models'] = json.loads(result['models'])
        ref = result.pop('secret_ref')
        if secret:
            with self.store.transaction() as db:
                auth = db.execute('SELECT expires FROM connection_auth WHERE connection_id=?', (connection_id,)).fetchone()
            if auth and auth['expires'] and auth['expires'] <= time.time():
                raise Problem('GitHub authorization expired. Reconnect this Copilot connection through GitHub.')
            result['key'] = self.read_secret(ref)
        return result

    def save_secret(self, value):
        value = text(value, 4096, empty=True)
        if value and (len(value) < 8 or not value.isascii() or any(c.isspace() or c in '\\"' or ord(c) < 33 for c in value)):
            raise Problem('Use a provider credential of 8–4096 printable ASCII characters without spaces, quotes or backslashes.')
        directory = self.instance / 'credentials'
        directory.mkdir(mode=0o700, exist_ok=True)
        if directory.is_symlink():
            raise Problem('Invalid credential directory.')
        ref = identifier()
        with open_directory(directory) as folder:
            descriptor = folder.open(ref, os.O_WRONLY | os.O_CREAT | os.O_EXCL)
            with os.fdopen(descriptor, 'w', encoding='utf-8') as stream:
                stream.write(value)
        return ref

    def read_secret(self, ref):
        if not re.fullmatch('[a-f0-9]{32}', ref):
            raise Problem('Invalid credential reference.')
        directory = self.instance / 'credentials'
        if directory.is_symlink():
            raise Problem('Invalid credential directory.')
        with open_directory(directory) as folder:
            descriptor = folder.open(ref, os.O_RDONLY)
            with os.fdopen(descriptor, 'r', encoding='utf-8') as stream:
                return stream.read(4097)

    def redact(self, value):
        # Never pass configured credentials back to a model or browser, even if
        # an upstream error, user prompt or generated file happens to contain one.
        with self.store.transaction() as db:
            refs = [row[0] for row in db.execute("SELECT secret_ref FROM connections WHERE secret_ref!='' UNION SELECT secret_ref FROM copilot_logins WHERE secret_ref!=''")]
        for ref in refs:
            try:
                key = self.read_secret(ref)
            except FileNotFoundError:
                # Another request may have atomically rotated this reference
                # after the projection was read and removed the retired file.
                continue
            if key:
                value = value.replace(key, '[credential removed]')
        return value

    def remove_connection(self, account, connection_id):
        # Call under the engine and device-login locks. Keep a credential-free
        # tombstone for the foreign keys in completed jobs and their history.
        with self.store.transaction() as db:
            row = db.execute('SELECT secret_ref FROM connections WHERE id=? AND account_id=? AND removed=0',
                             (connection_id, account)).fetchone()
            if not row:
                raise Problem('Connection not found.')
            if db.execute("SELECT 1 FROM runs WHERE connection_id=? AND state IN "
                    "('queued','running','waiting','paused','interrupted','pausing','cancelling')", (connection_id,)).fetchone():
                raise Problem('Finish or cancel jobs using this connection before removing it.')
            refs = {row['secret_ref']}
            refs.update(item[0] for item in db.execute('SELECT secret_ref FROM copilot_logins WHERE account_id=? '
                'AND (target_id=? OR connection_id=?)', (account, connection_id, connection_id)))
            db.execute("UPDATE copilot_logins SET state='cancelled',secret_ref='',expected_ref='',user_code='' "
                'WHERE account_id=? AND (target_id=? OR connection_id=?)', (account, connection_id, connection_id))
            db.execute('DELETE FROM connection_auth WHERE connection_id=?', (connection_id,))
            db.execute("UPDATE connections SET removed=1,name='Removed connection',endpoint='',models='[]',secret_ref='' WHERE id=?", (connection_id,))
        for ref in filter(None, refs):
            (self.instance / 'credentials' / ref).unlink(missing_ok=True)

    def remove_workspace_item(self, account, *, project_id=None, chat_id=None):
        """Called under the engine lock; stage files so SQL failure can roll back."""
        project = self.project(account, project_id) if project_id else None
        chat = self.chat(account, chat_id) if chat_id else None
        selector = 'project_id=?' if project else 'id=?'
        target = project['id'] if project else chat['id']
        staged = []
        with tempfile.TemporaryDirectory(prefix='.deleting-', dir=self.instance) as temporary:
            try:
                with self.store.transaction() as db:
                    chats = [row[0] for row in db.execute(f'SELECT id FROM chats WHERE {selector}', (target,))]
                    for item in chats:
                        if db.execute("SELECT 1 FROM runs WHERE chat_id=? AND state IN "
                                "('queued','running','waiting','paused','interrupted','pausing','cancelling')", (item,)).fetchone():
                            raise Problem('Finish or cancel unfinished jobs before deleting this project or conversation.')
                    paths = []
                    if project:
                        paths.append(self.project_dir(target).parent)
                    for item in chats:
                        for row in db.execute('SELECT id FROM attachments WHERE chat_id=?', (item,)):
                            if not re.fullmatch('[a-f0-9]{32}', row[0]):
                                raise Problem('Invalid attachment reference.')
                            paths.append(self.instance / 'attachments' / row[0])
                            paths.append(self.instance / 'context' / row[0])
                    for path in paths:
                        if path.parent.is_symlink() or path.is_symlink():
                            raise Problem('Invalid workspace storage path.')
                        if path.exists():
                            destination = Path(temporary) / str(len(staged))
                            path.rename(destination)
                            staged.append((path, destination))
                    for item in chats:
                        db.execute('DELETE FROM messages WHERE chat_id=?', (item,))
                        for table in ('calls', 'events'):
                            db.execute(f'DELETE FROM {table} WHERE run_id IN (SELECT id FROM runs WHERE chat_id=?)', (item,))
                        db.execute('DELETE FROM runs WHERE chat_id=?', (item,))
                        db.execute('DELETE FROM attachments WHERE chat_id=?', (item,))
                        db.execute('DELETE FROM chats WHERE id=?', (item,))
                    if project:
                        db.execute('DELETE FROM projects WHERE id=? AND account_id=?', (target, account))
            except Exception:
                for path, destination in reversed(staged):
                    destination.rename(path)
                raise

    def message(self, db, chat_id, run_id, body):
        db.execute('INSERT INTO messages(chat_id,run_id,body,created) VALUES (?,?,?,?)',
                   (chat_id, run_id, pack(body), time.time()))

    def event(self, run_id, kind, body):
        safe = json.loads(self.redact(pack(body)))
        with self.store.transaction() as db:
            db.execute('INSERT INTO events(run_id,kind,body,created) VALUES (?,?,?,?)',
                       (run_id, kind, pack(safe), time.time()))

    def project_dir(self, project_id):
        if not re.fullmatch('[a-f0-9]{32}', project_id):
            raise Problem('Invalid project reference.')
        return self.instance / 'projects' / project_id / 'service'
