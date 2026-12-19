# DodoStack service template

Copy the contents of this folder into `services/your_package/`, or into the root
of a new Git repository. The template is a working private notebook. It uses
the shared DodoStack account ID, checks sign-in and CSRF, escapes rendered text,
and keeps its SQLite data in `instance/`. It does not initialize data on import.
`dodo.storage.SQLiteStore` handles transactions and ordered schema migrations;
`dodo.pagination.paginate` provides bounded pagination for larger lists.
See [the agent development guide](foragentsdevelopingaservice.md) for API examples
and the full implementation and verification workflow. These helpers require a
DodoStack host version that includes `dodo.storage` and `dodo.pagination`.

1. Change `id`, name, description, aliases and order in `service.json`. The ID is
   a unique lowercase hostname label; the directory is a Python package name.
2. Replace `static/logo.png` with your own PNG and update the page title and copy.
3. Implement routes in `app.py`. Use relative imports for additional modules.
   Use `current_user.id` for account ownership and `verify_form_token()` for
   browser mutations. Never trust an account ID submitted by the browser.
4. Add optional dependencies to `requirements.txt`. Keep credentials out of Git.
5. Declare every data/configuration root in the manifest's `backup.paths`.
   Paths are relative to the service; a leading `/` still means the service root.
   Keep `cleanup.py` read-only by default and independent of application imports.
6. For an admin tab, declare `admin_label`, register `app.admin_tab(...)`, and use
   `admin_only` / `can_admin` for that service. Do not use global admin status.

Run DodoStack with `.venv/bin/python server.py` from its root. A manual copy needs
a restart; an HTTPS Git install through Service Store installs requirements and
restarts automatically. GitHub repositories and other Git hosts need the manifest
at the repository root. Git installs derive package names from the manifest ID.

Verify signed-out access, CSRF failures, isolation between two accounts, service
disable/enable, and an offline backup/restore with temporary data before release.

DodoStack itself:

https://github.com/D0d0ka/DodoStack
