---
name: dodostack-service-development
description: "Create, extend, or convert applications into DodoStack services using shared identity, manifest packaging, and isolated host verification. Use for service development and integration, rather than routine administration of a live installation."
---

# DodoStack service development

Deliver the user's requested service as an installable package. For conversion,
retain useful application behavior while replacing standalone authentication and
server startup with DodoStack integration. Keep the chosen service source and
development checkout separate from personal installation data.

The shared `name` and `description` in this file's YAML frontmatter provide
portable skill metadata. Agent-specific packages add installation and invocation
notes while preserving these complete instructions. `agents/openai.yaml` supplies
Codex UI labels only; other agents do not need that file. Resolve the source and
documentation paths below against the target DodoStack checkout, not the
directory where an agent installed this skill.

## Establish the target host and source

- Read the target checkout's `AGENTS.md` and applicable service instructions.
  Inspect its current APIs; do not assume the host is Flask or accepts a generic
  WSGI/ASGI app. Do not upgrade or change the host merely to avoid adapting a
  service to its supported APIs.
- Use [DodoStack](https://github.com/D0d0ka/DodoStack) as the host and the
  [service template](https://github.com/D0d0ka/DodoStack-service-template) as a
  working example. Read the template's
  [development guide](https://github.com/D0d0ka/DodoStack-service-template/blob/main/foragentsdevelopingaservice.md)
  for API examples, conversion details and backup/update verification. In an
  initialized host checkout it is available locally at
  `DodoStack-service-template/foragentsdevelopingaservice.md`.
- Inspect `dodo/services.py` for manifest validation, `dodo/web.py` and
  `dodo/auth.py` for routing/identity, and the template's `app.py` and templates.
  Read `dodo/storage.py` and `dodo/pagination.py` when using those helpers.
- Keep the deliverable in its source repository. `services/<package>/` is
  Git-ignored installation state; `builtin/` contains bundled installable source.
  Copy source into an isolated host for testing, excluding `.git`, secrets,
  databases, uploads, virtual environments, caches and `.DS_Store`.

## Package and integrate the service

- Put `service.json` at the service repository root. Start from the template:
  provide a stable lowercase DNS-label ID, name, description, relative
  `module:attribute` entrypoint and local PNG logo. The package directory must
  be a valid Python identifier. Check reserved IDs against `dodo/services.py`.
- Use relative imports. The host imports `services.<package>`; Git installs
  derive the package from the ID, replacing hyphens with underscores and
  prefixing a leading digit with `service_`. Do not hard-code that import path
  or require `.git` at runtime.
- Export a host `Application` or `WebApplication`; prefer
  `dodo.web.WebApplication(__name__)` for templates/forms/JSON. Do not start a
  separate listener or copy the `dodo` package into the service. Defer database,
  network and background-work initialization until the appropriate runtime path.
- Use shared sign-in and `require_login` for private handlers. Scope every
  record, attachment, export and job lookup to the shared account ID. The
  template's `current_user.id` is that ID; map custom service profiles back to
  the shared ID explicitly. Browser-supplied IDs do not establish ownership.
- Call `verify_form_token()` before browser mutations. Native forms include
  `csrf_token`; JavaScript can use `X-CSRFToken`. Keep GET/HEAD read-only and use
  server-side validation, parameterized SQL and template escaping.
- Use `workspace_url`, `account_menu()` and same-origin
  `/static/account-menu.css` for shared navigation. Use `url_for()` for service
  URLs and assets. Keep native forms on `strict-origin` referrer policy;
  `no-referrer` may cause rejected `Origin: null` submissions.
- For administration, declare `admin_label` and register `app.admin_tab(...)`.
  `admin_only` requires both the workspace admin mount and the service
  permission. For privileged handlers on the service hostname, check
  `can_admin(request.shared_user, request.service)`. `on_service=True` does not
  remove the decorator's mount requirement. Never authorize by global `is_admin`.

## Preserve storage and existing application behavior

Use service-relative paths or `app.instance_path`. Declare all persistent
data/configuration roots in `backup.paths`; a leading `/` means the service
root, not the OS root. `kind` is `file`, `directory` or `sqlite`; optional `env`
names the environment variable for a configured location. Keep runtime data
separate from source and preserve existing path/kind/env mappings for updates.

Ship `account_deletion.json` beside the manifest for automatic shared-account
erasure, including when the package is disabled. Read the target host's
`.md/account-deletion.md`: explicitly map shared account IDs or profile links,
related rows and generated files, and keep the schema ceiling/table allowlist
aligned with migrations. A stateless service declares `{"version":1,"stores":[]}`.
Missing or incompatible declarations block account deletion; never claim that
deleting only the shared account erases service data or external backups.

`SQLiteStore` initializes lazily and owns transactions and ordered `user_version`
migrations. Append migrations instead of rewriting applied versions, match an
existing database's schema history before adopting the helper, and consume rows
before its connection closes. Do not manually commit/rollback or use
`executescript()` inside its transaction/migration. Pagination must filter both
the count and row queries by ownership. Keep `cleanup.py` independent of app
imports and read-only unless explicitly applying cleanup offline.

For conversion, inventory routes, dependencies, storage and background jobs.
Preserve useful business logic, describe incompatible features, and provide an
explicit mapping/migration plan from existing owners to shared account IDs.
Never infer ownership from matching usernames or test migration on personal data.
Source rollback does not roll back a database migration.

For optional capabilities, read only the applicable host documentation:
`dodo/websocket.md` and `dodo/realtime.md` for native WebSockets/game loops,
`.md/notifications.md` for opt-in Web Push, and `.md/TECHNICAL.md` for subservices,
administration and mail. Use `dodo.mail.deliver` without importing optional
service apps. Call `notifications.notify` only after service data commits and
follow its current opt-in and authorization gates.

## Install and verify in a disposable host

Use an existing isolated checkout or prepare one with Git and Python 3.11+.
POSIX example, in a new test directory:

```sh
git clone --recurse-submodules https://github.com/D0d0ka/DodoStack.git dodostack-test
cd dodostack-test
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
```

On Windows Command Prompt, use `py -3 -m venv .venv` with Python 3.11+ and replace
`.venv/bin/python` below with `.venv\Scripts\python.exe`. Reuse an existing test
venv. Run host commands from the test checkout root.

Choose a free test port and create a local-only root `.env`:

```dotenv
DODO_HOST=127.0.0.1
DODO_PORT=8017
DODO_LOCALHOST_ENABLED=true
DODO_HTTPS=false
```

8017 is an example, not a required port. Remove inherited test-process settings
that could select personal stores, another listener or real providers. Launch
variables override root `.env`, which overrides active service dotenv values;
the first loaded service value wins for overlapping service names.

Copy only the service source into `services/your_package/`. If it declares extra
dependencies, install them with the host's venv, then generate the first-account
code and launch the host:

```sh
# Only if the service has additional requirements:
.venv/bin/python -m pip install -r services/your_package/requirements.txt
.venv/bin/python -m dodo.start_code
.venv/bin/python server.py
```

Open `http://localhost:8017`, create a test owner using the printed code, and use
the service card at `http://<service-id>.localhost:8017` with the chosen port.
Register and approve another test member for isolation checks. Restart after
manual source/manifest edits. If startup recovery disables a failing service,
inspect `error_logs/server.log` and `error_logs/supervisor.log`, fix it, then
enable it through Service Store. Stop all fixture servers, including on failure.

Test normal workspace/service HTTP routes, signed-out access, two-account
isolation, invalid/missing CSRF, escaping/input limits, local assets, navigation
and any admin boundary. Cover fresh/repeated startup and schema migration.
Use temporary stores and mock external providers. Host regressions supplement
service-specific checks; they do not validate a newly renamed service on their
own:

```sh
.venv/bin/python -m unittest checks.test_service_helpers checks.test_service_template checks.test_service_discovery -v
```

For host-maintained regressions, use `checks/workspace_fixture.py` and keep checks
outside deployable service source. Run relevant access/store/update/backup
regressions when changing those contracts. Verify disable/enable and update
preservation where affected. Exercise offline round-trip backup/restore only in
a temporary installation with servers stopped, using DodoStack's `data.py`
commands. If testing is deferred or the environment blocks a step, respect that
constraint and report exactly what remains unverified.

## Deliver and distribute

Document installation, configuration, external executables, startup, test
commands and conversion/migration limits in the service README. Owners install
an HTTPS Git repository with root `service.json` or a source-only ZIP through
Admin → Service Store; the host handles dependencies and restart. ZIP installs
need a source selected later for updates. Services share the host environment
and permissions, so do not present installation as sandboxing untrusted code.

Report behavior, changed files, checks run/results and remaining limits. Commit,
publish, push, install into a personal host or modify personal data only within
the user's authorization. This skill does not itself authorize those actions.
