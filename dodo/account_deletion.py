"""Account erasure, performed before service imports in a fresh worker.

Services declare account_deletion.json beside service.json. No service code is
imported, including for disabled packages. Missing/unknown declarations fail
closed. Each store is retryable: files are removed before their referencing rows.
"""
from contextlib import closing
import json
import logging
import os
import re
import sqlite3
import stat
from string import Formatter
from threading import Thread

from dotenv import dotenv_values

from .data_backup import absolute_path, destination, reject_symlinks
from .file_access import directory, remove_tree
from .services import discover_services, disabled_services

log = logging.getLogger(__name__)


class DeletionError(ValueError):
    pass


def quoted(value):
    if not isinstance(value, str) or not re.fullmatch(r'[A-Za-z_][A-Za-z_0-9]*', value):
        raise DeletionError('Invalid account deletion declaration.')
    return '"' + value + '"'


def relative(value):
    if (not isinstance(value, str) or not value or '\\' in value or ':' in value
            or any(part in {'', '.', '..'} for part in value.split('/'))
            or any(ord(char) < 32 for char in value)):
        raise DeletionError('Unsafe account deletion path.')
    return value


def safe_path(root, value):
    path = root / relative(value)
    reject_symlinks(path)
    return path


def check_tree(path):
    reject_symlinks(path)
    try:
        info = path.lstat()
    except FileNotFoundError:
        return
    if stat.S_ISDIR(info.st_mode):
        for child in path.iterdir():
            check_tree(child)
    elif not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise DeletionError('Unsafe account deletion file.')


def erase_path(path):
    check_tree(path)
    if path.is_dir():
        remove_tree(path)
    elif path.exists():
        with directory(path.parent) as parent:
            parent.unlink(path.name)


def declaration(service, root):
    path = service.directory / 'account_deletion.json'
    if not path.exists():
        # Older installed built-ins use the host's versioned declaration. Schema
        # ceilings and table allowlists still reject incompatible installations.
        bundled = discover_services(root / 'builtin').get(service.id)
        if bundled:
            path = bundled.directory / 'account_deletion.json'
    try:
        with directory(path.parent) as parent:
            with os.fdopen(parent.open(path.name, os.O_RDONLY), 'rb') as stream:
                raw = stream.read(65537)
        if len(raw) > 65536:
            raise ValueError
        value = json.loads(raw)
        if (value.get('version') != 1 or not isinstance(value.get('stores'), list)
                or set(value) - {'version', 'stores', 'json_directories'}):
            raise ValueError
        return value
    except (OSError, ValueError, TypeError, AttributeError):
        raise DeletionError('Automatic account deletion is not supported by every installed service. '
                            'Ask the operator to update the services before trying again.') from None


class StorePlan:
    def __init__(self, base, spec, account_id, config, allowed=()):
        self.base, self.spec, self.account_id = base, spec, account_id
        self.allowed = allowed
        relative(spec['path'])
        self.path = destination(base, dict(path=spec['path'], kind='sqlite', env=spec.get('env', '')), config)
        self.path = absolute_path(self.path)
        self.roots = {}
        for name, item in spec.get('file_roots', {}).items():
            relative(item['path'])
            self.roots[name] = absolute_path(destination(base,
                dict(path=item['path'], kind='directory', env=item.get('env', '')), config))
        reject_symlinks(self.path)
        for path in self.roots.values():
            reject_symlinks(path)
        self.present = self.path.exists()
        if self.present:
            info = self.path.lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise DeletionError('Unsafe account deletion database.')
        self.check_allowed(self.path)

    def check_allowed(self, path):
        if not any(path == candidate or (kind == 'directory' and path.is_relative_to(candidate))
                   for candidate, kind in self.allowed):
            raise DeletionError('Account deletion references data outside the service backup locations.')

    def selection(self, db):
        spec = self.spec
        if db.execute('PRAGMA user_version').fetchone()[0] > spec['max_version']:
            raise DeletionError('A service schema is newer than its account deletion declaration.')
        tables = {r[0] for r in db.execute("SELECT name FROM main.sqlite_master WHERE type='table' AND name NOT GLOB 'sqlite_*'")}
        if tables - set(spec['tables']):
            raise DeletionError('A service schema needs an updated account deletion declaration.')
        names = {name: '_account_erasure_' + str(index) for index, name in enumerate(sorted(tables))}
        for name, temporary in names.items():
            db.execute(f'CREATE TEMP TABLE {temporary}(id INTEGER PRIMARY KEY)')
            # WITHOUT ROWID tables must use a dedicated service implementation.
            db.execute(f'SELECT rowid FROM main.{quoted(name)} LIMIT 0')

        def select(table, column, value):
            if table in names:
                db.execute(f'INSERT OR IGNORE INTO {names[table]} SELECT rowid FROM main.{quoted(table)} '
                           f'WHERE {quoted(column)}=?', (value,))

        for table, column in spec.get('accounts', []):
            select(table, column, self.account_id)
        if profile := spec.get('profile'):
            if 'dodo_profile_links' in tables:
                if profile not in tables:
                    raise DeletionError('A service profile declaration needs updating.')
                for row in db.execute('SELECT profile_id FROM main.dodo_profile_links WHERE account_id=?', (self.account_id,)):
                    select(profile, 'id', row[0])
                select('dodo_profile_links', 'account_id', self.account_id)
        for table, column, key in spec.get('json_accounts', []):
            if table in tables:
                for row in db.execute(f'SELECT rowid,{quoted(column)} FROM main.{quoted(table)}'):
                    value = json.loads(row[1])
                    if str(self.account_id) in value.get(key, {}):
                        db.execute(f'INSERT OR IGNORE INTO {names[table]} VALUES (?)', (row[0],))
        edges = list(spec.get('relations', []))
        for child in tables:
            groups = {}
            for fk in db.execute(f'PRAGMA main.foreign_key_list({quoted(child)})'):
                groups.setdefault(fk[0], []).append(fk)
            for group in groups.values():
                if len(group) != 1 or not group[0][4]:
                    raise DeletionError('Unsupported service relationship in account deletion.')
                fk = group[0]
                edges.append((child, fk[3], fk[2], fk[4]))
        while True:
            changed = db.total_changes
            for edge in edges:
                child, child_column, parent, parent_column = edge[:4]
                conditions = edge[4] if len(edge) > 4 else {}
                if child not in tables or parent not in tables:
                    continue
                where = (' WHERE ' + ' AND '.join('c.' + quoted(key) + '=?' for key in conditions)) if conditions else ''
                db.execute(f'INSERT OR IGNORE INTO {names[child]} SELECT c.rowid FROM main.{quoted(child)} c '
                           f'JOIN main.{quoted(parent)} p ON c.{quoted(child_column)}=p.{quoted(parent_column)} '
                           f'JOIN {names[parent]} selected ON selected.id=p.rowid' + where, tuple(conditions.values()))
            if changed == db.total_changes:
                break
        return names

    def files(self, db, names):
        selected, retained = set(), set()
        for table, template, root in self.spec.get('files', []):
            if table not in names:
                continue
            fields = [field for _, field, _, _ in Formatter().parse(template) if field]
            columns = {row[1] for row in db.execute(f'PRAGMA main.table_info({quoted(table)})')}
            if not set(fields) <= columns:
                raise DeletionError('A service file declaration needs updating.')
            for row in db.execute(f'SELECT *,rowid AS _erasure_id FROM main.{quoted(table)}'):
                try:
                    if any(row[field] in (None, '') for field in fields):
                        continue
                    value = template.format_map(dict(row))
                except (KeyError, IndexError, ValueError):
                    raise DeletionError('A service file declaration needs updating.') from None
                if value in {'', 'None'}:
                    continue
                path = safe_path(self.roots[root], value)
                self.check_allowed(path)
                is_selected = db.execute(f'SELECT 1 FROM {names[table]} WHERE id=?', (row['_erasure_id'],)).fetchone()
                (selected if is_selected else retained).add(path)
        selected -= retained
        if any(other.is_relative_to(path) for path in selected for other in retained):
            raise DeletionError('Account deletion would affect another account file.')
        for path in selected:
            check_tree(path)
        return selected

    def run(self, *, dry_run=False, shared_path=None):
        if not self.present:
            return
        # rw URI avoids accidentally creating a missing database on a retry.
        with closing(sqlite3.connect(self.path.as_uri() + '?mode=rw', uri=True)) as db:
            db.row_factory = sqlite3.Row
            db.execute('PRAGMA secure_delete=ON')
            if self.spec.get('shared_mail_events') and not dry_run:
                if shared_path is None:
                    raise DeletionError('Calendar erasure requires the shared mailbox transaction.')
                db.execute('ATTACH DATABASE ? AS shared_mail', (str(shared_path),))
                db.execute('PRAGMA shared_mail.secure_delete=ON')
            db.execute('BEGIN IMMEDIATE' if not dry_run else 'BEGIN')
            try:
                names = self.selection(db)
                files = self.files(db, names)
                if not dry_run:
                    for path in sorted(files, key=lambda p: len(p.parts), reverse=True):
                        erase_path(path)
                    if (events := self.spec.get('shared_mail_events')) and events in names:
                        # Calendar invitations to OTHER recipients contain the
                        # deleted owner's event data. Commit across both stores
                        # so a retry never loses their event-ID association.
                        db.execute('DELETE FROM shared_mail.mail_messages WHERE sender=? AND event_id IN '
                                   f'(SELECT id FROM main.{quoted(events)} WHERE rowid IN (SELECT id FROM {names[events]}))',
                                   ('dodocalender',))
                    for table, temporary in names.items():
                        db.execute(f'DELETE FROM main.{quoted(table)} WHERE rowid IN (SELECT id FROM {temporary})')
                    if db.execute('PRAGMA foreign_key_check').fetchone():
                        raise DeletionError('A service has inconsistent data; account deletion will retry after repair.')
                    db.commit()
                    # Checkpoint WAL frames containing old values before reporting
                    # completion. SQL deletion alone leaves old pages recoverable.
                    if db.execute('PRAGMA wal_checkpoint(TRUNCATE)').fetchone()[0]:
                        raise DeletionError('A service database is still in use. Restart and try again.')
                else:
                    db.rollback()
            except BaseException:
                db.rollback()
                raise


def plans(root, account_id, inherited):
    services = discover_services(root / 'services')
    config = dict(inherited)
    disabled = disabled_services(root)
    for service in services.values():
        if service.id not in disabled:
            for key, value in dotenv_values(service.directory / '.env').items():
                if value is not None:
                    config.setdefault(key, value)
    stores, files, destinations = [], [], []
    for service in services.values():
        spec = declaration(service, root)
        effective = dict(config)
        if service.id in disabled:
            for key, value in dotenv_values(service.directory / '.env').items():
                if value is not None:
                    effective.setdefault(key, value)
        allowed = []
        for item in (service.backup or {}).get('paths', []):
            target = absolute_path(destination(service.directory,
                dict(item, path=item['path'].removeprefix('/')), effective))
            reject_symlinks(target)
            if target == root or root.is_relative_to(target) or target.is_relative_to(root / 'instance'):
                raise DeletionError('Service account storage overlaps shared workspace data.')
            allowed.append((target, item['kind']))
            destinations.append((service.id, target))
        stores.extend(StorePlan(service.directory, item, account_id, effective, allowed) for item in spec['stores'])
        for item in spec.get('json_directories', []):
            base = absolute_path(destination(service.directory,
                dict(path=relative(item['path']), kind='directory', env=item.get('env', '')), effective))
            reject_symlinks(base)
            if not any(kind == 'directory' and base.is_relative_to(path) for path, kind in allowed):
                raise DeletionError('Account deletion references undeclared service files.')
            if base.exists():
                for child in base.iterdir():
                    check_tree(child)
                    index = safe_path(child, item['index'])
                    with directory(index.parent) as parent:
                        with os.fdopen(parent.open(index.name, os.O_RDONLY), 'rb') as stream:
                            raw = stream.read(65537)
                    if len(raw) > 65536:
                        raise DeletionError('Invalid service ownership record.')
                    if json.loads(raw).get(item['account_key']) == account_id:
                        files.append(child)
    for service, path in destinations:
        for other_service, other in destinations:
            if service != other_service and (path.is_relative_to(other) or other.is_relative_to(path)):
                raise DeletionError('Installed services have overlapping data locations.')
    # Every store must pass before any service is changed.
    for plan in stores:
        plan.run(dry_run=True)
    return stores, files


def process_pending(root, accounts, inherited):
    """Only call in a fresh supervised worker, before ANY service imports."""
    with closing(accounts.connect()) as db:
        pending = [row[0] for row in db.execute('SELECT account_id FROM account_deletions ORDER BY account_id')]
    for account_id in pending:
        try:
            stores, files = plans(root, account_id, inherited)
            for path in files:
                erase_path(path)
            for plan in stores:
                plan.run(shared_path=accounts.path)
            accounts.finish_deletion(account_id)
        except Exception:
            # Keep the account locked and the durable request for a later retry.
            log.exception('Account erasure failed; queued request retained')
            with closing(accounts.connect()) as db, db:
                db.execute("UPDATE account_deletions SET status='failed' WHERE account_id=?", (account_id,))


class AccountDeletion:
    def __init__(self, root, accounts, updates, inherited):
        self.root, self.accounts, self.updates, self.inherited = root, accounts, updates, inherited

    def start(self, actor_id, account_id, *, current=None, confirmed=False):
        if not confirmed:
            raise DeletionError('Confirm permanent deletion of your account and all service data.')
        if not self.updates.restart:
            raise DeletionError('Automatic deletion requires the supervised server. Start DodoStack with python server.py.')
        if not self.updates.operation.acquire(blocking=False):
            raise DeletionError('Another workspace operation is in progress. Try again shortly.')
        launched = False
        try:
            # Authorization is checked again inside the transaction that queues.
            self.accounts.authorize_deletion(actor_id, account_id, current=current)
            try:
                plans(self.root, account_id, self.inherited)
            except DeletionError:
                raise
            except (OSError, ValueError, sqlite3.Error, KeyError, TypeError):
                raise DeletionError('Account deletion could not be prepared. Ask the operator to check service deletion support.') from None
            self.accounts.queue_deletion(actor_id, account_id, current=current)
            with self.updates.requests:
                self.updates.maintenance = True
            Thread(target=self.restart, daemon=True, name='dodo-account-deletion').start()
            launched = True
        except (OSError, RuntimeError, sqlite3.Error, KeyError, TypeError):
            raise DeletionError('Account deletion could not be prepared. Ask the operator to check service deletion support.') from None
        finally:
            if not launched:
                self.updates.operation.release()

    def restart(self):
        try:
            self.updates.drain()
            self.updates.restart()
        except (Exception, SystemExit):
            log.exception('Account erasure restart failed; manual restart required')
        finally:
            # The request is already durable: never reopen service traffic after
            # a restart failure, and never describe it as completed deletion.
            self.updates.operation.release()
