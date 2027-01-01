# Automatic account deletion

Profile settings includes **Delete account**. The account holder submits their
current password, an explicit permanent-deletion confirmation and the workspace
CSRF token. Browser account IDs cannot select another account. Approved owners
can start the same erasure flow from Accounts; ordinary account administrators
cannot delete accounts. The last approved owner must arrange another approved
owner first.

Preparation checks every installed parent package, including disabled packages.
It imports no service applications. A missing declaration, unsupported schema,
unsafe file, overlapping data location or undeclared storage blocks the request
before it closes the account. A package's child services share its declaration.

An accepted request is recorded in `account_deletions` in the shared account
database. The account is closed and its session revision changes in that same
transaction. Authentication and session checks reject queued accounts, including
after a failed deletion. Role changes and approval cannot reopen them.

The host drains requests and restarts through the existing supervisor. The new
worker processes the durable queue **before importing service applications**;
the previous worker and its background writers have exited. Service files are
removed before their referencing rows. Shared mail, credentials, profile picture,
terms acceptances, push subscriptions and the account are erased only after all
service erasures succeed. Shared account IDs remain non-reusable. SQLite secure
deletion and WAL truncation remove deleted records from live database pages;
this is not a guarantee of forensic erasure from SSDs or filesystem snapshots.

Calendar declarations also set `shared_mail_events` to the events table. Erasing
those events removes their invitations from other recipients' shared mailboxes
in the same attached-database transaction, preserving retry associations.

An interrupted or failed operation keeps the account closed and retains the
request. The Accounts view marks failed erasures. After repairing/updating the
relevant service, an owner can retry **Delete account**, or restart the server.
The user receives a queued notice, never a premature success notice. Detailed
errors use sanitized server diagnostics, never browser-visible storage paths.
The server must run through `python server.py` with its supervisor; an imported
application without a restart callback cannot accept deletion.

## Service declaration

Ship `account_deletion.json` beside `service.json`. The host reads bounded JSON
without importing even disabled services. An explicitly stateless service uses:

```json
{"version": 1, "stores": []}
```

A simple SQLite service with generated file names can use:

```json
{
  "version": 1,
  "stores": [{
    "path": "instance/notes.sqlite3",
    "max_version": 1,
    "tables": ["notes", "attachments"],
    "accounts": [["notes", "account_id"]],
    "file_roots": {"files": {"path": "instance/files"}},
    "files": [["attachments", "{storage_name}", "files"]]
  }]
}
```

`tables` is a complete allowlist, and `max_version` is the latest reviewed SQLite
`user_version`. Update both with schema migrations. Missing tables are tolerated
for earlier schemas; unreviewed tables and newer schemas fail closed. Tables
must have SQLite rowids. Account roots explicitly name columns holding **shared
account IDs**. Never infer ownership from usernames, email addresses or matching
local IDs.

For `dodo.orm.Profiles`, set `profile` to the local profile table. The engine maps
only through `dodo_profile_links`. Foreign-key children of selected rows are
deleted recursively, including another account's replies or reactions to content
that is being removed. Other unrelated account records are preserved.
Additional relationships without foreign keys use
`relations: [[child_table, child_column, parent_table, parent_column]]`.
An optional fifth element is a dictionary of equality predicates on the child,
for example `{"chat_type": "direct"}` for a polymorphic chat reference.

Each `files` entry names a selected table, a template of column values and a
declared file root. Empty/null template values are skipped. References retained
by other records protect shared files. Paths must be normalized relative paths,
without links, special files, hard links or traversal. Generated project or
attachment directories can be referenced by an ID template. The store and files
must lie inside that service's manifest backup locations; shared workspace and
cross-service overlaps are rejected. Optional `env` values on a store/file root
honor configured database/media paths and the host's environment precedence.

For bounded room state containing account-keyed players,
`json_accounts: [[table, json_column, players_key]]` selects whole rooms containing
that account, then removes their foreign-key children. This closes the affected
shared room rather than leaving the deleted player's name in persisted state.
For account-owned directories with a JSON ownership record, top-level
`json_directories` entries specify `path`, optional `env`, `index` and `account_key`.
The TV declaration uses this for retained torrent sharing data.

Older installed bundled packages can use the declaration shipped in `builtin/`
with the same service ID. Schema and storage validation still apply. Independent
services must ship their own declaration. The declarations for installed-only
services are installation source and must also be carried into their upstream
packages to survive replacement updates. A declaration is a trusted service
contract: the host cannot establish that an arbitrary third-party service has
truthfully declared every external system it uses.

## Scope outside live account-owned storage

The automatic operation erases data that services associate with the account;
it preserves shared, unattributed catalogs and published service installations.
It does not rewrite operator-managed `.bak` archives, remote backups, filesystem
snapshots, proxy logs, browser-only game state on other origins, downloaded
copies, independent recipients' servers or external providers. The terms and
deletion UI explicitly explain that these need separate operator/recipient
handling and a published retention schedule. Do not promise that deleting a
local account immediately removes every copy everywhere. Backup restores must
have completed deletion requests reapplied by the operator.

Verify with `.venv/bin/python -m unittest checks.test_account_deletion
checks.test_admin_accounts checks.test_profile_settings checks.test_terms -v`.
The erasure suite uses temporary stores, real bundled schemas, loopback HTTP and
a real supervisor restart; it never deletes personal data.
