"""Shared account store and short-lived, audience-scoped service sessions."""
from __future__ import annotations

from contextlib import closing
from datetime import date
from pathlib import Path
from urllib.parse import quote, urlencode
import base64
import hashlib
import hmac
import json
import logging
import re
import secrets
import sqlite3
from threading import Lock
import time
import unicodedata

from email_validator import EmailNotValidError, validate_email

from .mail import RESERVED_ADDRESSES, initialize as initialize_mail, welcome

from .framework import Request, Response, cookie_name, redirect
from . import pages, security_keys
from .services import SERVICES
from .pagination import paginate

log = logging.getLogger(__name__)


def original_terms():
    """The versioned text shipped with this DodoStack checkout."""
    return (Path(__file__).resolve().parent.parent / '.md/termsandcontitions.md').read_text(encoding='utf-8')


def terms_digest(body):
    return hashlib.sha256(body.replace('\r\n', '\n').replace('\r', '\n').encode('utf-8')).hexdigest()


class AuthRateLimit:
    """Bound authentication work per peer and across the process."""
    window = 60

    def __init__(self, *, peer_limit=10, total_limit=120):
        self.peer_limit = peer_limit
        self.total_limit = total_limit
        self.lock = Lock()
        self.deadline = 0
        self.total = 0
        self.peers = {}

    def retry_after(self, peer):
        with self.lock:
            now = time.monotonic()
            if now >= self.deadline:
                self.deadline = now + self.window
                self.total = 0
                self.peers.clear()
            count = self.peers.get(peer, 0)
            if count >= self.peer_limit or self.total >= self.total_limit:
                return int(self.deadline - now) + 1
            self.peers[peer] = count + 1
            self.total += 1
            return 0


def local_path(path: str) -> str:
    if (not path.startswith("/") or path.startswith(("//", "/_auth/"))
            or "\\" in path or any(ord(char) < 32 for char in path)):
        return "/"
    return quote(path, safe="/%?&=;:+,~@!$'()*")


def normalized_email(value: str) -> str:
    try:
        return validate_email(value.strip(), check_deliverability=False).normalized
    except EmailNotValidError as error:
        raise ValueError("Enter a valid email address.") from error


# A failed lookup still performs the normal password work to reduce account
# enumeration through username, email and DodoMail sign-in timings.
_DUMMY_PASSWORD_HASH = 'pbkdf2_sha256$310000$AAAAAAAAAAAAAAAAAAAAAA$AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA'

DMAIL_LOCAL = r"[a-z0-9]+(?:[._-][a-z0-9]+)*"


def clean_name(value):
    name = " ".join(value.split())
    if len(name) > 60 or not any(char.isalpha() for char in name):
        raise ValueError("Enter both your first name and last name (up to 60 characters each).")
    return name


def name_local_part(first_name, last_name):
    parts = []
    for name in (first_name, last_name):
        ascii_name = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
        part = re.sub(r"[^a-z0-9]+", ".", ascii_name.lower()).strip(".")[:24].rstrip(".")
        parts.append(part or "user")
    return ".".join(parts)


class DmailAddressTaken(ValueError):
    pass


ADMIN_PERMISSIONS = {
    "accounts": "Accounts",
    **{key: service.admin_label for key, service in SERVICES.items()
       if service.admin_label and service.parent_id is None},
}


def can_admin(user, permission):
    definition = SERVICES.get(permission)
    if definition and definition.parent_id:
        permission = definition.parent_id
    return bool(user and user.get("approved") and (user.get("is_owner") or (
        user.get("is_admin") and permission in user.get("admin_permissions", []))))


class AccountStore:
    def __init__(self, database: str | Path, secret: str, *, min_password_length=8):
        self.path = Path(database)
        self.secret = secret.encode()
        if not 1 <= min_password_length <= 255:
            raise ValueError("DODO_MIN_PASSWORD_LENGTH must be between 1 and 255.")
        self.min_password_length = min_password_length
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("""CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT NOT NULL COLLATE NOCASE UNIQUE,
                password_hash TEXT NOT NULL,
                session_version INTEGER NOT NULL,
                is_admin INTEGER NOT NULL DEFAULT 0,
                email TEXT NOT NULL,
                birth_date TEXT NOT NULL,
                real_name TEXT NOT NULL,
                dmail_address TEXT NOT NULL COLLATE NOCASE UNIQUE,
                approved INTEGER NOT NULL DEFAULT 1,
                password_reset_requested INTEGER NOT NULL DEFAULT 0,
                created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP)""")
            db.execute("CREATE UNIQUE INDEX IF NOT EXISTS users_email_unique ON users(lower(email))")
            db.execute("""CREATE TABLE IF NOT EXISTS redeemed_tickets (
                nonce TEXT PRIMARY KEY, expires INTEGER NOT NULL
            )""")
            db.execute("""CREATE TABLE IF NOT EXISTS start_code (
                id INTEGER PRIMARY KEY CHECK(id=1), digest TEXT NOT NULL
            )""")

            columns = {row["name"] for row in db.execute("PRAGMA table_info(users)")}
            if "about" not in columns:
                db.execute("ALTER TABLE users ADD COLUMN about TEXT NOT NULL DEFAULT ''")
            if "avatar" not in columns:
                db.execute("ALTER TABLE users ADD COLUMN avatar BLOB")
            if "is_owner" not in columns:
                db.execute("ALTER TABLE users ADD COLUMN is_owner INTEGER NOT NULL DEFAULT 0")
                db.execute("ALTER TABLE users ADD COLUMN admin_permissions TEXT NOT NULL DEFAULT '[]'")
                db.execute("UPDATE users SET admin_permissions=? WHERE is_admin=1",
                           (json.dumps(list(ADMIN_PERMISSIONS)),))
                db.execute("UPDATE users SET is_owner=1 WHERE id=(SELECT id FROM users "
                           "WHERE is_admin=1 AND approved=1 ORDER BY id LIMIT 1)")
            db.execute("CREATE TABLE IF NOT EXISTS account_migrations (name TEXT PRIMARY KEY)")
            if not db.execute("SELECT 1 FROM account_migrations WHERE name='first-account-owner'").fetchone():
                # Repair installations created before registration bootstrapped ownership.
                if not db.execute("SELECT 1 FROM users WHERE is_owner=1").fetchone():
                    db.execute("UPDATE users SET is_owner=1,is_admin=1,approved=1 "
                               "WHERE id=(SELECT min(id) FROM users)")
                db.execute("INSERT INTO account_migrations(name) VALUES ('first-account-owner')")
            db.execute("CREATE INDEX IF NOT EXISTS users_email_lower ON users(lower(email))")
            db.execute("""CREATE TABLE IF NOT EXISTS terms_versions (
                id INTEGER PRIMARY KEY AUTOINCREMENT, body TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, author_id INTEGER)""")
            db.execute("""CREATE TABLE IF NOT EXISTS terms_acceptances (
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                version_id INTEGER NOT NULL REFERENCES terms_versions(id),
                accepted_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY(user_id, version_id))""")
            if not db.execute("SELECT 1 FROM terms_versions").fetchone():
                body = original_terms()
                db.execute("INSERT INTO terms_versions(body) VALUES (?)", (body,))
            db.execute("""CREATE TABLE IF NOT EXISTS terms_source_state (
                id INTEGER PRIMARY KEY CHECK(id=1), digest TEXT NOT NULL)""")
            if not db.execute("SELECT 1 FROM terms_source_state WHERE id=1").fetchone():
                initial = db.execute("SELECT body FROM terms_versions ORDER BY id LIMIT 1").fetchone()[0]
                db.execute("INSERT INTO terms_source_state VALUES (1,?)", (terms_digest(initial),))
            db.execute("""CREATE TABLE IF NOT EXISTS account_action_requests (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                actor_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                target_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                action TEXT NOT NULL, password_hash TEXT NOT NULL DEFAULT '',
                target_version INTEGER NOT NULL, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(actor_id,target_id,action))""")
            request_columns = {row["name"] for row in db.execute("PRAGMA table_info(account_action_requests)")}
            if "reason" not in request_columns:
                db.execute("ALTER TABLE account_action_requests ADD COLUMN reason TEXT NOT NULL DEFAULT ''")
            initialize_mail(db)
            security_keys.initialize(db)
            db.execute("""CREATE TABLE IF NOT EXISTS account_deletions (
                account_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
                status TEXT NOT NULL DEFAULT 'queued',
                requested_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)""")

    def current_terms(self):
        with closing(self.connect()) as db:
            return dict(db.execute("SELECT * FROM terms_versions ORDER BY id DESC LIMIT 1").fetchone())

    def terms_source(self):
        """Detect bundled changes without publishing or modifying custom terms."""
        try:
            body = original_terms()
        except (OSError, UnicodeError):
            return None
        digest = terms_digest(body)
        with closing(self.connect()) as db:
            reviewed = db.execute('SELECT digest FROM terms_source_state WHERE id=1').fetchone()[0]
            current = db.execute('SELECT body FROM terms_versions ORDER BY id DESC LIMIT 1').fetchone()[0]
        return dict(body=body, digest=digest,
                    available=digest != reviewed and digest != terms_digest(current))

    def keep_current_terms(self, actor_id, source_revision):
        with closing(self.connect()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            actor = db.execute('SELECT is_owner,approved FROM users WHERE id=?', (actor_id,)).fetchone()
            if not actor or not actor['is_owner'] or not actor['approved']:
                raise PermissionError
            self._review_terms_source(db, source_revision)

    @staticmethod
    def _review_terms_source(db, source_revision):
        try:
            digest = terms_digest(original_terms())
        except (OSError, UnicodeError):
            raise ValueError('The original terms could not be loaded. Please try again later.') from None
        if source_revision != digest:
            raise ValueError('The bundled terms have changed. Reload and review them again.')
        db.execute('UPDATE terms_source_state SET digest=? WHERE id=1', (digest,))

    def needs_terms(self, user_id):
        with closing(self.connect()) as db:
            return not db.execute("SELECT 1 FROM terms_acceptances WHERE user_id=? AND version_id=(SELECT max(id) FROM terms_versions)", (user_id,)).fetchone()

    @staticmethod
    def record_acceptance(db, user_id, version):
        current = db.execute("SELECT max(id) FROM terms_versions").fetchone()[0]
        if str(current) != str(version):
            raise ValueError("The terms have changed. Please read and accept the current version.")
        db.execute("INSERT OR IGNORE INTO terms_acceptances(user_id,version_id) VALUES (?,?)", (user_id, current))

    def accept_terms(self, user_id, version):
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            self.record_acceptance(db, user_id, version)

    def publish_terms(self, actor_id, body, version, *, source_revision=None):
        if not body.strip() or len(body) > 100000:
            raise ValueError("Enter terms between 1 and 100,000 characters.")
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            actor = db.execute("SELECT * FROM users WHERE id=?", (actor_id,)).fetchone()
            if not actor or not actor["is_owner"] or not actor["approved"]:
                raise PermissionError
            current = db.execute("SELECT * FROM terms_versions ORDER BY id DESC LIMIT 1").fetchone()
            if str(current["id"]) != str(version):
                raise ValueError("The terms have changed. Reload before editing.")
            if source_revision is not None:
                self._review_terms_source(db, source_revision)
            if body != current["body"]:
                db.execute("INSERT INTO terms_versions(body,author_id) VALUES (?,?)", (body, actor_id))

    def redeem_ticket(self, nonce, expires):
        with closing(self.connect()) as db, db:
            db.execute("DELETE FROM redeemed_tickets WHERE expires < ?", (int(time.time()),))
            return db.execute("INSERT OR IGNORE INTO redeemed_tickets VALUES (?, ?)",
                              (nonce, expires)).rowcount == 1

    def connect(self):
        db = sqlite3.connect(self.path)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")
        db.execute("PRAGMA secure_delete = ON")
        return db

    @staticmethod
    def hash_password(password: str) -> str:
        salt = secrets.token_bytes(16)
        digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 310_000)
        return "pbkdf2_sha256$310000$%s$%s" % (
            base64.urlsafe_b64encode(salt).decode().rstrip("="),
            base64.urlsafe_b64encode(digest).decode().rstrip("="))

    @staticmethod
    def verify_password(password: str, encoded: str) -> bool:
        if not encoded.startswith("pbkdf2_sha256$"):
            return False
        try:
            _, rounds, salt, expected = encoded.split("$", 3)

            def decode(value):
                return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))

            actual = hashlib.pbkdf2_hmac("sha256", password.encode(), decode(salt), int(rounds))
            return hmac.compare_digest(actual, decode(expected))
        except (ValueError, TypeError):
            return False

    @staticmethod
    def _sign_in_lookup(identifier):
        identifier = identifier.strip()
        if not identifier or len(identifier) > 254:
            return None
        if identifier.lower().endswith("@dmail"):
            lookup = "dmail_address=?"
        elif "@" in identifier:
            try:
                identifier = normalized_email(identifier)
            except ValueError:
                return None
            lookup = "lower(email)=lower(?)"
        else:
            lookup = "username=?"
        return lookup, identifier

    def sign_in_account(self, identifier):
        """Resolve the same aliases for WebAuthn without reading password hashes."""
        query = self._sign_in_lookup(identifier)
        if query is None:
            return None
        lookup, identifier = query
        with closing(self.connect()) as db:
            row = db.execute("SELECT id,username,session_version AS ver FROM users WHERE " + lookup,
                             (identifier,)).fetchone()
        return dict(row) if row else None

    def authenticate(self, identifier: str, password: str):
        if not 1 <= len(password) <= 255:
            return None
        query = self._sign_in_lookup(identifier)
        if query is None:
            return None
        lookup, identifier = query
        with closing(self.connect()) as db, db:
            user = db.execute(
                "SELECT id, username, password_hash, session_version FROM users WHERE " + lookup +
                " AND id NOT IN (SELECT account_id FROM account_deletions)", (identifier,),
            ).fetchone()
        valid = self.verify_password(password, user["password_hash"] if user else _DUMMY_PASSWORD_HASH)
        if user and valid:
            return {"id": user["id"], "username": user["username"], "ver": user["session_version"]}
        return None

    def account_id_by_email(self, email: str):
        try:
            email = normalized_email(email)
        except ValueError:
            return None
        with closing(self.connect()) as db, db:
            row = db.execute("SELECT id FROM users WHERE lower(email)=lower(?)", (email,)).fetchone()
        return row["id"] if row else None

    @staticmethod
    def account_roles(row):
        return {**row, "is_admin": bool(row["is_admin"]), "is_owner": bool(row["is_owner"]),
                "approved": bool(row["approved"]), "admin_permissions": json.loads(row["admin_permissions"])}

    def account(self, user_id):
        with closing(self.connect()) as db, db:
            row = db.execute("SELECT id, username, email, is_admin, is_owner, admin_permissions, approved FROM users WHERE id=? "
                             "AND id NOT IN (SELECT account_id FROM account_deletions)", (user_id,)).fetchone()
        return self.account_roles(row) if row else None

    def set_admin(self, username, enabled):
        """Trusted local CLI/bootstrap operation; browser changes use set_role."""
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            user = db.execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()
            if not user:
                raise ValueError("Unknown DodoStack account.")
            self.require_not_deleting(db, user['id'])
            if not enabled:
                self.require_other_owner(db, user)
            owner = enabled and not db.execute("SELECT 1 FROM users WHERE is_owner=1 AND approved=1").fetchone()
            db.execute("UPDATE users SET is_admin=?, is_owner=?, admin_permissions=?, approved=CASE WHEN ? THEN 1 ELSE approved END WHERE id=?",
                       (enabled, bool(owner or (enabled and user["is_owner"])),
                        json.dumps(list(ADMIN_PERMISSIONS) if enabled else []), enabled, user["id"]))

    def set_owner(self, username):
        """Trusted local CLI operation for assigning or recovering ownership."""
        with closing(self.connect()) as db, db:
            user = db.execute('SELECT id FROM users WHERE username=?', (username,)).fetchone()
            if user:
                self.require_not_deleting(db, user['id'])
            if not db.execute(
                "UPDATE users SET is_owner=1, is_admin=1, approved=1, admin_permissions='[]' WHERE username=?",
                (username,),
            ).rowcount:
                raise ValueError("Unknown DodoStack account.")

    def set_role(self, actor_id, username, role, permissions):
        if role not in {"member", "admin", "owner"} or not set(permissions) <= ADMIN_PERMISSIONS.keys():
            raise ValueError("Choose a valid role and permissions.")
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if not db.execute("SELECT 1 FROM users WHERE id=? AND is_owner=1 AND approved=1", (actor_id,)).fetchone():
                raise PermissionError
            user = db.execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()
            if not user:
                raise ValueError("Unknown DodoStack account.")
            self.require_not_deleting(db, user['id'])
            if role != "owner":
                self.require_other_owner(db, user)
            db.execute("UPDATE users SET is_admin=?, is_owner=?, admin_permissions=?, approved=CASE WHEN ? THEN 1 ELSE approved END WHERE id=?",
                       (role != "member", role == "owner", json.dumps(sorted(set(permissions)) if role == "admin" else []),
                        role != "member", user["id"]))

    def admin_account_info(self, actor_id, account_id):
        with closing(self.connect()) as db:
            actor = db.execute("SELECT * FROM users WHERE id=?", (actor_id,)).fetchone()
            if not actor or not actor["approved"] or not actor["is_owner"]:
                raise PermissionError
            row = db.execute("SELECT id,username,email,real_name,birth_date,dmail_address,about,created_at "
                             "FROM users WHERE id=?", (account_id,)).fetchone()
            return dict(row) if row else None

    def admin_account_infos(self, owner_id, account_ids):
        with closing(self.connect()) as db:
            self.require_owner(db, owner_id)
            if not account_ids:
                return {}
            placeholders = ','.join('?' for _ in account_ids)
            return {row['id']: dict(row) for row in db.execute(
                "SELECT id,username,email,real_name,birth_date,dmail_address,about,created_at "
                f"FROM users WHERE id IN ({placeholders})", account_ids)}

    def set_pending_about(self, user_id, about):
        if len(about) > 4000 or "\x00" in about:
            raise ValueError("Please use at most 4000 characters without null characters.")
        with closing(self.connect()) as db, db:
            db.execute("UPDATE users SET about=? WHERE id=? AND approved=0", (about.strip(), user_id))

    def pending_about(self, user_id):
        with closing(self.connect()) as db:
            row = db.execute("SELECT about FROM users WHERE id=?", (user_id,)).fetchone()
            return row["about"] if row else ""

    def list_accounts(self):
        with closing(self.connect()) as db, db:
            return [self.account_roles(row) for row in db.execute(
                "SELECT id, username, is_admin, is_owner, admin_permissions, approved, password_reset_requested FROM users ORDER BY approved, username")]

    def account_page(self, *, search="", status="", role="", page=1):
        """Search public administration fields and fetch only one bounded page."""
        clauses, values = [], []
        if search:
            clauses.append("instr(lower(username), lower(?)) > 0")
            values.append(search[:128])
        statuses = {"pending": "approved=0", "approved": "approved=1",
                    "reset": "password_reset_requested=1"}
        roles = {"owner": "is_owner=1", "admin": "is_admin=1 AND is_owner=0",
                 "member": "is_admin=0 AND is_owner=0"}
        if status in statuses:
            clauses.append(statuses[status])
        if role in roles:
            clauses.append(roles[role])
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        with closing(self.connect()) as db, db:
            pagination = paginate(db.execute("SELECT count(*) FROM users" + where, values).fetchone()[0], page=page)
            rows = db.execute(
                "SELECT id, username, is_admin, is_owner, admin_permissions, approved, password_reset_requested, about, "
                "(SELECT status FROM account_deletions WHERE account_id=users.id) AS deletion_status "
                "FROM users" + where + " ORDER BY approved, password_reset_requested DESC, username, id LIMIT ? OFFSET ?",
                [*values, pagination.per_page, pagination.offset])
            return [self.account_roles(row) for row in rows], pagination

    @staticmethod
    def require_other_owner(db, user):
        if user["is_owner"] and user["approved"] and not db.execute(
            "SELECT 1 FROM users WHERE is_owner=1 AND approved=1 AND id<>? "
            "AND id NOT IN (SELECT account_id FROM account_deletions)", (user["id"],)
        ).fetchone():
            raise ValueError("Keep at least one approved owner.")

    @staticmethod
    def account_manager(db, actor_id, user):
        actor = db.execute("SELECT * FROM users WHERE id=?", (actor_id,)).fetchone()
        if not actor or not can_admin(AccountStore.account_roles(actor), "accounts"):
            raise PermissionError
        if (user["is_admin"] or user["is_owner"]) and not actor["is_owner"]:
            raise PermissionError

    @staticmethod
    def require_not_deleting(db, account_id):
        if db.execute('SELECT 1 FROM account_deletions WHERE account_id=?', (account_id,)).fetchone():
            raise ValueError('This account is awaiting permanent deletion.')

    def authorize_deletion(self, actor_id, account_id, *, current=None, db=None):
        if db is None:
            with closing(self.connect()) as connection:
                return self.authorize_deletion(actor_id, account_id, current=current, db=connection)
        user = db.execute('SELECT * FROM users WHERE id=?', (account_id,)).fetchone()
        if not user:
            raise ValueError('Unknown DodoStack account.')
        if actor_id == account_id and current is not None:
            if not 1 <= len(current) <= 255 or not self.verify_password(current, user['password_hash']):
                raise ValueError('The current password is incorrect.')
        else:
            self.require_owner(db, actor_id)
        self.require_other_owner(db, user)
        if actor_id == account_id and db.execute('SELECT 1 FROM account_deletions WHERE account_id=?', (account_id,)).fetchone():
            raise ValueError('Account deletion is already queued.')

    def queue_deletion(self, actor_id, account_id, *, current=None):
        with closing(self.connect()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            self.authorize_deletion(actor_id, account_id, current=current, db=db)
            db.execute("INSERT INTO account_deletions(account_id) VALUES (?) "
                       "ON CONFLICT(account_id) DO UPDATE SET status='queued'", (account_id,))
            db.execute('DELETE FROM account_action_requests WHERE actor_id=? OR target_id=?', (account_id, account_id))
            db.execute('UPDATE users SET approved=0,session_version=session_version+1 WHERE id=?', (account_id,))

    @staticmethod
    def erase_shared_account(db, account_id):
        user = db.execute('SELECT dmail_address FROM users WHERE id=?', (account_id,)).fetchone()
        if not user:
            return
        db.execute('DELETE FROM mail_messages WHERE recipient_id=?', (account_id,))
        db.execute('DELETE FROM user_mail WHERE sender_id=? OR recipient_id=?', (account_id, account_id))
        db.execute('UPDATE terms_versions SET author_id=NULL WHERE author_id=?', (account_id,))
        for direction in ('in', 'out'):
            for value in (str(account_id), user['dmail_address']):
                db.execute('DELETE FROM federation_limits WHERE scope IN (?,?,?)',
                    (direction + ':recipient:' + value, direction + ':sender:' + value,
                     direction + ':sender-day:' + value))
        db.execute('DELETE FROM users WHERE id=?', (account_id,))

    def finish_deletion(self, account_id):
        """Trusted offline completion after every service's erasure succeeds."""
        with closing(self.connect()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            if not db.execute('SELECT 1 FROM account_deletions WHERE account_id=?', (account_id,)).fetchone():
                raise ValueError('Account deletion was not queued.')
            self.erase_shared_account(db, account_id)

    def restrict_account(self, actor_id, account_id, *, delete, reason=""):
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if delete and not db.execute(
                "SELECT 1 FROM users WHERE id=? AND is_owner=1 AND approved=1", (actor_id,)
            ).fetchone():
                raise PermissionError
            user = db.execute("SELECT * FROM users WHERE id=?", (account_id,)).fetchone()
            if not user:
                raise ValueError("Unknown DodoStack account.")
            self.account_manager(db, actor_id, user)
            self.require_other_owner(db, user)
            if delete:
                self.erase_shared_account(db, account_id)
            elif user["approved"]:
                actor = db.execute("SELECT is_owner FROM users WHERE id=?", (actor_id,)).fetchone()
                if not actor["is_owner"]:
                    self.queue_account_action(db, actor_id, user, "pending", reason=reason)
                    return "requested"
                db.execute("UPDATE users SET approved=0, session_version=session_version+1 WHERE id=?", (account_id,))

    def manage_account(self, actor_id, username, *, password=None, reason=""):
        if password is not None:
            self.validate_password(password)
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            user = db.execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()
            if not user:
                raise ValueError("Unknown DodoStack account.")
            self.account_manager(db, actor_id, user)
            self.require_not_deleting(db, user['id'])
            if password is None:
                db.execute("UPDATE users SET approved=1 WHERE id=?", (user["id"],))
            else:
                actor = db.execute("SELECT is_owner FROM users WHERE id=?", (actor_id,)).fetchone()
                if not actor["is_owner"] and not user["password_reset_requested"]:
                    self.queue_account_action(db, actor_id, user, "password", self.hash_password(password), reason=reason)
                    return "requested"
                db.execute("UPDATE users SET password_hash=?, session_version=session_version+1, password_reset_requested=0 WHERE id=?",
                           (self.hash_password(password), user["id"]))

    @staticmethod
    def queue_account_action(db, actor_id, user, action, password_hash="", *, reason=""):
        if len(reason) > 2000 or "\x00" in reason:
            raise ValueError("Use at most 2000 characters for the reason, without null characters.")
        db.execute("""INSERT INTO account_action_requests(actor_id,target_id,action,password_hash,target_version,reason)
            VALUES (?,?,?,?,?,?) ON CONFLICT(actor_id,target_id,action) DO UPDATE SET
            password_hash=excluded.password_hash,target_version=excluded.target_version,
            created_at=CURRENT_TIMESTAMP,reason=excluded.reason""", (actor_id, user["id"], action, password_hash, user["session_version"], reason.strip()))

    @staticmethod
    def require_owner(db, actor_id):
        if not db.execute("SELECT 1 FROM users WHERE id=? AND approved=1 AND is_owner=1", (actor_id,)).fetchone():
            raise PermissionError

    def account_action_requests(self, owner_id):
        with closing(self.connect()) as db:
            self.require_owner(db, owner_id)
            return [dict(row) for row in db.execute("""SELECT r.id,r.action,r.created_at,r.reason,
                a.username AS actor,t.username AS target FROM account_action_requests r
                JOIN users a ON a.id=r.actor_id JOIN users t ON t.id=r.target_id ORDER BY r.id""")]

    def review_account_action(self, owner_id, request_id, decision):
        if decision not in {"approve", "reject"}:
            raise ValueError("Choose approve or reject.")
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            self.require_owner(db, owner_id)
            item = db.execute("SELECT * FROM account_action_requests WHERE id=?", (request_id,)).fetchone()
            if not item:
                raise ValueError("Request no longer available.")
            if decision == "approve":
                user = db.execute("SELECT * FROM users WHERE id=?", (item["target_id"],)).fetchone()
                self.account_manager(db, item["actor_id"], user)
                if user["session_version"] != item["target_version"]:
                    raise ValueError("Account changed. Reject this request and ask for a new one.")
                if item["action"] == "pending":
                    self.require_other_owner(db, user)
                    db.execute("UPDATE users SET approved=0,session_version=session_version+1 WHERE id=?", (user["id"],))
                elif item["action"] == "password":
                    db.execute("UPDATE users SET password_hash=?,session_version=session_version+1,password_reset_requested=0 WHERE id=?",
                               (item["password_hash"], user["id"]))
            db.execute("DELETE FROM account_action_requests WHERE id=?", (request_id,))

    def request_password_reset(self, username):
        with closing(self.connect()) as db, db:
            db.execute("UPDATE users SET password_reset_requested=1 WHERE username=?", (username,))

    def validate_password(self, password):
        if not self.min_password_length <= len(password) <= 255:
            raise ValueError(f"Use a password between {self.min_password_length} and 255 characters.")

    def reset_password(self, username, password):
        self.validate_password(password)
        with closing(self.connect()) as db, db:
            db.execute(
                "UPDATE users SET password_hash=?, session_version=session_version+1, password_reset_requested=0 WHERE username=?",
                (self.hash_password(password), username),
            )

    def session_version(self, user_id: int) -> int:
        with closing(self.connect()) as db, db:
            row = db.execute("SELECT session_version FROM users WHERE id=? AND id NOT IN "
                             "(SELECT account_id FROM account_deletions)", (user_id,)).fetchone()
        return int(row[0]) if row else -1

    def is_current(self, payload: dict) -> bool:
        try:
            version = self.session_version(int(payload["sub"]))
            return version >= 0 and payload.get("ver") == version
        except (ValueError, KeyError, TypeError):
            return False

    def revoke_sessions(self, user_id: int) -> None:
        with closing(self.connect()) as db, db:
            db.execute("UPDATE users SET session_version=session_version+1 WHERE id=?", (user_id,))

    def profile(self, user_id):
        """Private account details, read only for the account's own settings page."""
        with closing(self.connect()) as db, db:
            row = db.execute("SELECT username,email,real_name,birth_date,dmail_address FROM users WHERE id=?",
                             (user_id,)).fetchone()
        return dict(row) if row else None

    def set_profile(self, user_id, real_name, birth_date):
        name = " ".join(real_name.split())
        if not name or len(name) > 121 or not any(char.isalpha() for char in name):
            raise ValueError("Enter your full name (up to 121 characters).")
        try:
            if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", birth_date) or date.fromisoformat(birth_date) > date.today():
                raise ValueError
        except ValueError:
            raise ValueError("Enter a valid date of birth.") from None
        with closing(self.connect()) as db, db:
            db.execute("UPDATE users SET real_name=?,birth_date=? WHERE id=?", (name, birth_date, user_id))

    def avatar(self, user_id):
        with closing(self.connect()) as db:
            row = db.execute("SELECT avatar FROM users WHERE id=?", (user_id,)).fetchone()
        return row['avatar'] if row else None

    def set_avatar(self, user_id, data):
        from .avatars import normalize
        picture = normalize(data) if data is not None else None
        with closing(self.connect()) as db, db:
            db.execute("UPDATE users SET avatar=? WHERE id=?", (picture, user_id))

    def set_email(self, user_id: int, email: str):
        with closing(self.connect()) as db, db:
            db.execute("UPDATE users SET email=? WHERE id=?", (normalized_email(email), user_id))

    def approve(self, username: str):
        with closing(self.connect()) as db, db:
            db.execute("UPDATE users SET approved=1 WHERE username=?", (username,))

    def suggest_dmail(self, first_name, last_name):
        base = name_local_part(clean_name(first_name), clean_name(last_name))
        with closing(self.connect()) as db, db:
            candidate, number = base, 2
            while candidate + "@dmail" in RESERVED_ADDRESSES or db.execute(
                "SELECT 1 FROM users WHERE dmail_address=?", (candidate + "@dmail",),
            ).fetchone():
                candidate = f"{base}{number}"
                number += 1
        return candidate

    def needs_start_code(self):
        with closing(self.connect()) as db:
            return not db.execute("SELECT 1 FROM users LIMIT 1").fetchone()

    def new_start_code(self):
        """Trusted local CLI only. Rotate the first-account code atomically."""
        code = secrets.token_urlsafe(24)
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM users LIMIT 1").fetchone():
                raise ValueError("An account already exists; a start code is no longer needed.")
            db.execute("INSERT OR REPLACE INTO start_code(id,digest) VALUES (1,?)",
                       (hashlib.sha256(code.encode()).hexdigest(),))
        return code

    def register(self, username, password, email, *, birth_date, first_name, last_name, dmail_local, approved, terms_version=None, start_code=None):
        """Create an account. Browser callers must pass start_code (even if empty).

        None preserves trusted in-process provisioning, never a browser option.
        """
        self.validate_password(password)
        email = normalized_email(email)
        real_name = f"{clean_name(first_name)} {clean_name(last_name)}"
        try:
            if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", birth_date) or date.fromisoformat(birth_date) > date.today():
                raise ValueError
        except ValueError:
            raise ValueError("Enter a valid date of birth.") from None
        local = dmail_local.strip().lower()
        if not 1 <= len(local) <= 64 or not re.fullmatch(DMAIL_LOCAL, local):
            raise ValueError("Use up to 64 letters (a–z) or digits, separated by dots, underscores or hyphens.")
        address = local + "@dmail"
        password_hash = self.hash_password(password)
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            empty = not db.execute("SELECT 1 FROM users LIMIT 1").fetchone()
            if empty and start_code is not None:
                saved = db.execute("SELECT digest FROM start_code WHERE id=1").fetchone()
                supplied = hashlib.sha256(start_code.encode()).hexdigest()
                if saved is None or not hmac.compare_digest(saved['digest'], supplied):
                    raise ValueError("Enter the start code printed by setup/new_start_code.sh (Windows: setup/new_start_code.bat).")
            if address in RESERVED_ADDRESSES or db.execute(
                "SELECT 1 FROM users WHERE dmail_address=?", (address,),
            ).fetchone():
                raise DmailAddressTaken
            # Serialize this decision with insertion. Never bootstrap again after
            # accounts have been deleted: shared IDs and their sequence survive.
            first_account = not db.execute("SELECT 1 FROM sqlite_sequence WHERE name='users' AND seq>0").fetchone()
            approved = bool(approved or first_account)
            cursor = db.execute(
                """INSERT INTO users(username,password_hash,email,birth_date,real_name,dmail_address,
                    approved,session_version,is_owner,is_admin) VALUES (?,?,?,?,?,?,?,?,?,?)""",
                (username, password_hash, email, birth_date, real_name, address, approved, secrets.randbits(52),
                 first_account, first_account),
            )
            if terms_version is not None:
                self.record_acceptance(db, cursor.lastrowid, terms_version)
            welcome(db, cursor.lastrowid)
            if empty:
                db.execute("DELETE FROM start_code")
            return {"id": cursor.lastrowid, "username": username, "email": email, "approved": approved}

    def issue(self, payload: dict) -> str:
        encoded = base64.urlsafe_b64encode(json.dumps(payload, separators=(",", ":")).encode()).decode().rstrip("=")
        signature = hmac.new(self.secret, encoded.encode(), hashlib.sha256).hexdigest()
        return encoded + "." + signature

    def read(self, token: str | None, audience: str):
        payload = self.read_claims(token, audience)
        if payload is None:
            return None
        try:
            return {"id": int(payload["sub"]), "username": payload["name"]}
        except (ValueError, KeyError, TypeError):
            return None

    def read_claims(self, token: str | None, audience: str):
        if not token or "." not in token or not token.isascii():
            return None
        encoded, signature = token.rsplit(".", 1)
        expected = hmac.new(self.secret, encoded.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(signature, expected):
            return None
        try:
            payload = json.loads(base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4)))
            if payload["aud"] != audience or payload["exp"] < int(time.time()):
                return None
            return payload
        except (ValueError, KeyError, TypeError):
            return None


class Identity:
    def __init__(self, accounts: AccountStore, services: dict[str, str], port: int, *,
                 private=False, workspace_host="localhost", secure=False):
        self.accounts, self.services, self.port = accounts, services, port
        self.workspace_host = workspace_host
        self.secure = secure
        self.scheme = "https" if secure else "http"
        self.port_suffix = "" if port == (443 if secure else 80) else f":{port}"
        self.workspace_url = f"{self.scheme}://{workspace_host}{self.port_suffix}"
        self.private = private
        self.main_session = cookie_name("dodo_main_session", secure)
        self.service_session = cookie_name("dodo_session", secure)
        self.service_flow = cookie_name("dodo_signin_flow", secure)
        self.form_session = cookie_name("dodo_form", secure)

    def allowed_admin_tabs(self, user):
        tabs = {key: value for key, value in self.admin_tabs.items() if can_admin(user, key)}
        if user and user.get("approved") and user.get("is_owner"):
            source = self.accounts.terms_source()
            if source and source['available']:
                tabs['terms'] = ('Terms and Conditions · update available', '/admin/terms')
            tabs["updates"] = ("Updates", "/admin/updates")
            tabs["servicestore"] = ("Service Store", "/admin/servicestore")
            tabs['environment'] = ('Environment', '/admin/environment')
            tabs['connections'] = ('Server connections', '/admin/connections')
            wizard = getattr(self, 'setup_wizard', None)
            if wizard:
                state = wizard.snapshot(user['id'])
                if not state['complete']:
                    tabs['setup-wizard'] = (f"Setup wizard ({state['count']}/{state['total']})", '/admin/setup-wizard')
        return tabs

    def form_token(self, request):
        session = request.cookies.get(self.main_session)
        if session:
            return self.csrf_token(session, "workspace")
        session = request.cookies.get(self.form_session, "")
        if not re.fullmatch(r"[a-f0-9]{64}", session):
            session = secrets.token_hex(32)
            request.set_cookie(self.form_session, session, max_age=3600)
        return self.csrf_token(session, "anonymous")

    def csrf_token(self, session, purpose):
        return hmac.new(self.accounts.secret, f"csrf:{purpose}:{session}".encode(), hashlib.sha256).hexdigest()

    def service_account_menu(self, request, user, *, placement=""):
        token = self.csrf_token(request.cookies[self.service_session], "service-logout")
        return pages.account_menu(user["username"], token, workspace_url=self.workspace_url,
                                  logout="/_auth/logout", placement=placement)

    @staticmethod
    def valid_form(request, expected):
        supplied = request.form.get("csrf", [""])[0]
        return supplied.isascii() and hmac.compare_digest(expected, supplied)

    def sign_out_service(self, user):
        self.accounts.revoke_sessions(user["id"])
        return redirect(self.workspace_url + "/")

    def main_user(self, request: Request):
        return self.session_user(request.cookies.get(self.main_session), "server")

    def get_service_user(self, service: str, token: str | None):
        return self.session_user(token, service)

    def can_access_service(self, service, user):
        definition = SERVICES.get(service)
        return not (definition and definition.admin_only) or can_admin(user, service)

    def account_destination(self, user):
        if not user["approved"]:
            return "/account/pending"
        if self.accounts.needs_terms(user["id"]):
            return "/terms/accept"
        return None

    def session_user(self, token: str | None, audience: str):
        payload = self.accounts.read_claims(token, audience)
        if not payload or not self.accounts.is_current(payload):
            log.debug("Session rejected audience=%s reason=%s", audience,
                      "missing" if not token else "invalid_or_expired" if not payload else "revoked")
            return None
        user = self.accounts.account(int(payload["sub"]))
        if user and (audience == "server" or not self.account_destination(user)):
            log.debug("Session accepted audience=%s", audience)
            return user
        log.debug("Session rejected audience=%s reason=account_unavailable", audience)
        return None

    def issue_assertion(self, source_service: str, target_service: str, user: dict, claims: dict | None = None, ttl: int = 60):
        """Create a brief signed user assertion for a trusted service call."""
        if source_service not in self.services or target_service not in self.services:
            raise ValueError("Assertions can only be issued between registered services")
        return self.accounts.issue({"sub": user["id"], "name": user["username"], "ver": self.accounts.session_version(user["id"]), "aud": "assertion:" + target_service,
                                   "iss": source_service, "claims": claims or {},
                                   "exp": int(time.time()) + max(1, min(ttl, 300))})

    def verify_assertion(self, source_service: str, target_service: str, token: str):
        payload = self.accounts.read_claims(token, "assertion:" + target_service)
        if not payload or payload.get("iss") != source_service or not self.accounts.is_current(payload):
            return None
        user = self.accounts.account(int(payload["sub"]))
        if not user or self.account_destination(user):
            return None
        return {"user": {"id": user["id"], "username": user["username"]},
                "claims": payload.get("claims", {})}

    def service_url(self, service: str, path: str = "/"):
        host = self.services[service]
        return f"{self.scheme}://{host}{self.port_suffix}{path}"

    def authorize_redirect(self, service: str, request: Request):
        path = request.path
        if request.query:
            path += "?" + urlencode([(key, value) for key, values in request.query.items() for value in values])
        state = request.cookies.get(self.service_flow, "")
        if not re.fullmatch(r"[a-f0-9]{64}", state):
            state = secrets.token_hex(32)
            request.set_cookie(self.service_flow, state, max_age=900)
        challenge = self.csrf_token(state, "signin:" + self.services[service])
        query = urlencode({"service": service, "path": path, "state": challenge})
        response = redirect(f"{self.workspace_url}/auth/authorize?{query}")
        response.headers.update({"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})
        return response

    def handle_service(self, service: str, request: Request):
        if request.path == '/_auth/avatar':
            from .avatars import response
            user = self.get_service_user(service, request.cookies.get(self.service_session))
            return response(self, request, user, service=service)
        if request.path == "/_auth/logout":
            if request.method != "POST":
                return Response(b"", 405, {"Allow": "POST"})
            session = request.cookies.get(self.service_session, "")
            user = self.get_service_user(service, session)
            if not user:
                return Response.text("Sign in with an approved account.", 401)
            if not self.valid_form(request, self.csrf_token(session, "service-logout")):
                return Response.text("Invalid security token.", 403)
            request.delete_cookie(self.service_session)
            return self.sign_out_service(user)
        if request.path in {"/_auth/complete", "/_auth/callback"}:
            log.debug("Shared service authentication endpoint=%s service=%s", request.path, service)
            if request.method != "GET":
                response = Response.text("This address accepts GET.", 405)
                response.headers["Allow"] = "GET"
                return response
        if request.path == "/_auth/complete":
            if not self.get_service_user(service, request.cookies.get(self.service_session)):
                return self.sign_in_problem(
                    service, "Allow cookies for this service and try signing in again.", 403,
                )
            response = redirect(local_path(request.value("path", "/")))
        elif request.path == "/_auth/callback":
            ticket = self.accounts.read_claims(request.value("ticket"), "ticket:" + self.services[service])
            state = request.cookies.get(self.service_flow, "")
            challenge = self.csrf_token(state, "signin:" + self.services[service])
            if (not ticket or not self.accounts.is_current(ticket)
                    or not state or ticket.get("state") != challenge
                    or not ticket.get("nonce")
                    or not self.accounts.redeem_ticket(ticket["nonce"], ticket["exp"])):
                log.debug("Service sign-in ticket rejected service=%s", service)
                return self.sign_in_problem(
                    service, "This sign-in link has expired or was already used. Start again from the service.", 400,
                )
            user = self.accounts.account(int(ticket["sub"]))
            if not user or self.account_destination(user):
                return redirect(f"{self.workspace_url}/")
            if not self.can_access_service(service, user):
                return Response.text('Administrator access required.', 403)
            lifetime = 12 * 3600
            session = self.accounts.issue({
                "sub": ticket["sub"], "name": ticket["name"], "aud": service,
                "ver": ticket["ver"], "exp": int(time.time()) + lifetime,
            })
            request.set_cookie(self.service_session, session, max_age=lifetime)
            response = redirect("/_auth/complete?" + urlencode({"path": ticket["path"]}))
        else:
            return None
        response.headers.update({"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})
        return response

    def sign_in_problem(self, service: str, message: str, status: int):
        response = Response.html(pages.sign_in_problem(
            service, message, self.service_url(service), self.workspace_url,
        ), status)
        response.headers.update({"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})
        return response

    def handle_main(self, request: Request, *, api=False):
        if request.path.startswith((security_keys.PREFIX, security_keys.MANAGE)):
            return security_keys.handle(self, request)
        user = self.main_user(request)
        path = request.path
        if path == '/_auth/avatar':
            from .avatars import response
            return response(self, request, user)
        if path in {"/terms", "/terms/accept"}:
            return self.terms_page(request, user)
        if path in {"/signup", "/login"} and request.method not in {"GET", "HEAD", "POST"}:
            return Response(b"", 405, {"Allow": "GET, HEAD, POST"})
        if path == "/logout" and request.method != "POST":
            response = Response.text("Sign out using the workspace form.", 405)
            response.headers["Allow"] = "POST"
            return response
        token = ""
        if path in {"/login", "/signup", "/forgot-password", "/logout", "/auth/authorize", "/signup/address"}:
            token = self.form_token(request)
            if request.method == "POST" and not self.valid_form(request, token):
                log.debug("Rejected workspace form with an invalid security token")
                return Response.text("Invalid security token. Reload the form and try again.", 403)
        if user and path != "/logout":
            destination = self.account_destination(user)
            if destination and path != destination:
                return redirect(destination)
        if path == "/account/pending":
            if not user:
                return redirect("/login")
            if user["approved"]:
                return redirect("/")
            if request.method not in {"GET", "HEAD", "POST"}:
                return Response(b"", 405, {"Allow": "GET, HEAD, POST"})
            token = self.form_token(request)
            message = "Information saved." if request.query.get("saved") == ["1"] else ""
            about = self.accounts.pending_about(user["id"])
            status = 200
            if request.method == "POST":
                if not self.valid_form(request, token):
                    return Response.text("Invalid security token.", 403)
                about = request.value("about")
                try:
                    self.accounts.set_pending_about(user["id"], about)
                    return redirect("/account/pending?saved=1")
                except ValueError as error:
                    message, status = str(error), 400
            response = Response.html(pages.pending_page(token, user["username"], about, message), status)
            response.headers["Referrer-Policy"] = "strict-origin"
            response.headers["Cache-Control"] = "no-store"
            return response
        if path == "/auth/authorize":
            service, target = request.value("service"), request.value("path", "/")
            state = request.value("state")
            if service not in self.services:
                return pages.error_response(404, title="Unknown DodoStack service",
                                            detail="The requested service is not registered in this workspace.",
                                            api=api)
            if not target.startswith("/") or target.startswith("//"):
                target = "/"
            if user:
                return self._issue_ticket(service, user, target, state)
            return self.auth_form("login", service, target, token=token, state=state)
        if path == "/signup/address":
            if request.method != "POST":
                return Response(b"", 405, {"Allow": "POST"})
            try:
                suggestion = self.accounts.suggest_dmail(
                    request.form.get("first_name", [""])[0], request.form.get("last_name", [""])[0],
                )
            except ValueError as error:
                return Response.text(str(error), 400)
            response = Response.text(suggestion)
            response.headers["Cache-Control"] = "no-store"
            return response
        if path == "/forgot-password":
            submitted = request.method == "POST"
            if submitted:
                self.accounts.request_password_reset(request.value("username").strip())
            response = Response.html(pages.reset_request_page(submitted, token))
            response.headers["Cache-Control"] = "no-store"
            return response
        if path in {"/login", "/signup"}:
            mode = "signup" if path == "/signup" else "login"
            service, target = request.value("service"), request.value("path", "/")
            state = request.value("state")
            if request.method == "POST":
                fields = {key: request.form.get(key, [""])[0] for key in
                          ("username", "email", "password", "password_confirmation", "birth_date", "first_name", "last_name", "dmail_local")}
                username, password = fields["username"].strip(), fields["password"]
                if mode == "signup":
                    confirmation = fields["password_confirmation"]
                    if request.form.get("accept_terms", [""])[0] != "yes":
                        error = "You must agree to the Terms and Conditions."
                    elif not re.fullmatch(r"[A-Za-z0-9_]{3,24}", username):
                        error = "Choose a username with 3–24 letters, numbers, or underscores."
                    elif password != confirmation:
                        error = "Your passwords do not match."
                    else:
                        try:
                            user = self.accounts.register(
                                username, password, fields["email"], approved=not self.private,
                                birth_date=fields["birth_date"], first_name=fields["first_name"],
                                last_name=fields["last_name"],
                                dmail_local=fields["dmail_local"], terms_version=request.form.get("terms_version", [""])[0],
                                start_code=request.form.get("start_code", [""])[0].strip(),
                            )
                            user = self.accounts.account(user["id"])
                            error = None
                        except DmailAddressTaken:
                            fields["dmail_local"] = self.accounts.suggest_dmail(fields["first_name"], fields["last_name"])
                            error = "That DodoMail address is in use. Review the available address below and submit again."
                        except ValueError as exc:
                            error = str(exc)
                        except sqlite3.IntegrityError:
                            error = "That username or email is already in use."
                else:
                    authenticated = self.accounts.authenticate(username, password)
                    user = self.accounts.account(authenticated["id"]) if authenticated else None
                    error = None if user else "The sign-in details are incorrect."
                if not error:
                    log.debug("Shared account %s accepted", mode)
                    if mode == "login" and security_keys.required(self.accounts, user["id"]):
                        return security_keys.pending(self, request, user, service, target, state, authenticated["ver"])
                    response = self.complete_login(request, user, service, target, state,
                                                   version=authenticated["ver"] if mode == "login" else None)
                    wizard = getattr(self, 'setup_wizard', None)
                    if mode == 'signup' and not service and user.get('is_owner') and wizard and not wizard.snapshot(user['id'])['complete']:
                        response = redirect('/admin/setup-wizard')
                    return response
                log.debug("Shared account %s rejected", mode)
                return self.auth_form(mode, service, target, error=error, fields=fields, token=token, state=state)
            if user:
                return self._issue_ticket(service, user, target, state) if service in self.services else redirect("/")
            return self.auth_form(mode, service, target, token=token, state=state)
        if path == "/logout":
            if user:
                self.accounts.revoke_sessions(user["id"])
            request.delete_cookie(self.main_session)
            request.delete_cookie(self.form_session)
            return redirect("/")
        if path == "/":
            selected = request.value("service")
            if selected in self.services:
                return redirect(self.service_url(selected))
            response = Response.html(pages.dashboard(
                user, {key: self.service_url(key) if key in self.services else None
                       for key in pages.SERVICE_NAMES}, private=self.private,
                token=self.form_token(request) if user else "",
                terms_update=bool(user and user.get('approved') and user.get('is_owner')
                                  and (source := self.accounts.terms_source()) and source['available']),
            ))
            response.headers["Cache-Control"] = "no-store"
            return response
        return Response.text("Not found", 404)

    def terms_page(self, request, user, *, admin=False):
        if request.method not in {"GET", "HEAD", "POST"}:
            return Response(b"", 405, {"Allow": "GET, HEAD, POST"})
        accepting = request.path == "/terms/accept"
        if (accepting or admin) and not user:
            return redirect("/login")
        if admin and not (user.get("is_owner") and user.get("approved")):
            return Response.text("Owner access required.", 403)
        if accepting and not user["approved"]:
            return redirect("/account/pending")
        token = self.form_token(request)
        error = message = ""
        draft = preview = None
        source = self.accounts.terms_source() if admin else None
        source_revision = source['digest'] if source else ''
        terms = self.accounts.current_terms()
        editor_version = terms['id']
        if request.method == "POST":
            if not accepting and not admin:
                return Response(b"", 405, {"Allow": "GET, HEAD"})
            if not self.valid_form(request, token):
                return Response.text("Invalid security token.", 403)
            try:
                if admin:
                    action = request.value('action', 'publish')
                    draft = request.value('body')
                    editor_version = request.value('terms_version') or terms['id']
                    source_revision = request.value('source_revision') or source_revision
                    if action == 'original':
                        if not source:
                            raise ValueError('The original terms could not be loaded. Try again after restoring the bundled terms file.')
                        draft = source['body']
                        source_revision = source['digest']
                        message = 'Original terms loaded into the editor. Review them and choose Publish terms to apply them.'
                    elif action == 'preview':
                        if len(draft) > 100000:
                            raise ValueError('Enter terms between 1 and 100,000 characters.')
                        preview = draft
                    elif action == 'keep':
                        draft = None
                        self.accounts.keep_current_terms(user['id'], request.value('source_revision'))
                        source = self.accounts.terms_source()
                        message = 'Current published terms kept. No new acceptance is required.'
                    elif action == 'publish':
                        self.accounts.publish_terms(user['id'], draft, request.value('terms_version'),
                            source_revision=source_revision if request.value('source_revision') else None)
                        return redirect('/terms/accept')
                    else:
                        raise ValueError('Choose a valid terms action.')
                else:
                    if request.form.get("accept_terms", [""])[0] != "yes":
                        raise ValueError("You must agree to the Terms and Conditions.")
                    self.accounts.accept_terms(user["id"], request.value("terms_version"))
                    return redirect("/")
            except ValueError as exc:
                error = str(exc)
            except PermissionError:
                return Response.text("Administrator access required.", 403)
        if draft is not None:
            terms = dict(terms, body=draft, id=editor_version)
        response = Response.html(pages.terms_page(
            terms, token, accepting=accepting, admin=admin, error=error, message=message,
            tabs=self.allowed_admin_tabs(user) if admin else None,
            username=user["username"] if admin else "", preview=preview,
            source_revision=source_revision, source_update=bool(source and source['available'])))
        response.headers.update({"Cache-Control": "no-store", "Referrer-Policy": "strict-origin"})
        return response

    def auth_form(self, mode, service, target, **values):
        response = Response.html(pages.auth_page(
            mode, service=service, target=target, private=self.private,
            min_password_length=self.accounts.min_password_length, terms_version=self.accounts.current_terms()["id"], **values,
            needs_start_code=mode == 'signup' and self.accounts.needs_start_code(),
        ))
        response.headers["Cache-Control"] = "no-store"
        return response

    def set_main_session(self, request, user, *, version=None):
        lifetime = 30 * 86400
        request.set_cookie(self.main_session, self.accounts.issue({
            "sub": user["id"], "name": user["username"], "aud": "server",
            "ver": self.accounts.session_version(user["id"]) if version is None else version,
            "exp": int(time.time()) + lifetime}), max_age=lifetime)
        request.delete_cookie(self.form_session)

    def complete_login(self, request, user, service, target, state, *, version=None):
        self.set_main_session(request, user, version=version)
        if destination := self.account_destination(user):
            return redirect(destination)
        if service in self.services:
            return self._issue_ticket(service, user, target, state, version=version)
        return redirect("/")

    def _issue_ticket(self, service, user, target, state, *, version=None):
        if not self.can_access_service(service, user):
            return Response.text('Administrator access required.', 403)
        target = local_path(target)
        if not re.fullmatch(r"[a-f0-9]{64}", state):
            return redirect(self.service_url(service, target), 303)
        ticket = self.accounts.issue({
            "sub": user["id"], "name": user["username"],
            "ver": self.accounts.session_version(user["id"]) if version is None else version,
            "aud": "ticket:" + self.services[service], "exp": int(time.time()) + 120,
            "nonce": secrets.token_hex(24),
            "path": target,
            "state": state,
        })
        response = redirect(self.service_url(service, "/_auth/callback?ticket=" + quote(ticket)))
        response.headers.update({"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})
        return response
