<p align="center">
  <img src="assets/dodo.png" width="100" alt="DodoStack mascot">
</p>

<h1 align="center">DodoStack</h1>
<p align="center"><strong>Your services. Your server. One Dodo account.</strong></p>
<p align="center">A self-hosted home for your music, videos, conversations and everyday tools.</p>

<p align="center">
  <a href="#get-started">Get started</a> ·
  <a href=".md/TECHNICAL.md">Technical guide</a> ·
  <a href="https://github.com/D0d0ka/DodoStack-service-template">Build a service</a>
</p>

![DodoStack workspace showing mail, tasks, search, DodoBook and dodoYap chat, music, video, vault and calendar services](.github/screenshots/workspace.png)

## A little more Dodo in your day

Listen to your music, pick up a show, plan your week or catch up with friends.
DodoStack brings these services together behind one shared sign-in.
Choose what to install and manage it all from the workspace.

| Make it yours | Keep it together | Make something new |
| :--- | :--- | :--- |
| Install the services you want from the **Service Store**: built-ins, Git repositories or ZIP packages. | Manage accounts, permissions, updates and backups from one installation. | Start with the **service template**, or build with the supervised AI studio **VibeYourDodoStack**. |

## Meet the flock

- **Watch & listen** — Dodo TV for movies and shows; Dodo Music for channels and playlists.
- **Connect & share** — DodoBook for posts and chats, with its bundled dodoYap chat app; DodoMail for workspace mail and messages between paired DodoStack servers.
- **Find & organize** — Doodle search, DodoTodo tasks and Dodo Calender events.
- **Keep a vault** — DodoKey encrypts vault entries in your browser with a separate vault password.

Install only what you need. A fresh workspace starts with no active services.

## Take a look inside

| Dodo TV · Browse movies & shows | Dodo Music · Discover your next favorite |
| :---: | :---: |
| [![Dodo TV catalog with search filters and movie and series artwork](.github/screenshots/dodotv.png)](.github/screenshots/dodotv.png) | [![Dodo Music Explore page with its record illustration](.github/screenshots/dodomusic.png)](.github/screenshots/dodomusic.png) |

| DodoTodo · Plan the details | Doodle · Start searching |
| :---: | :---: |
| [![DodoTodo task editor with dates, priorities, recurrence and labels](.github/screenshots/dodotodo.png)](.github/screenshots/dodotodo.png) | [![Doodle search homepage](.github/screenshots/doodle.png)](.github/screenshots/doodle.png) |

## One place to manage it all

Owners install services, choose who can access them and manage workspace updates.
Service administration appears alongside the shared account and server settings.

| Service Store · Guides, visibility & activation | Dodo TV Studio · Catalog, activity & storage |
| :---: | :---: |
| [![Service Store cards showing service guides, activation and visibility choices](.github/screenshots/admin-store.png)](.github/screenshots/admin-store.png) | [![Dodo TV administration showing catalog totals, viewing activity and media storage](.github/screenshots/admin-dodotv.png)](.github/screenshots/admin-dodotv.png) |

## Get started

**Requires Python 3.11+ and Git. Available for Linux, macOS and Windows.**

Download and run the guided installer from your terminal. These commands save
the script first, then run it with interactive prompts.

**Linux / macOS**

```sh
curl -fL https://raw.githubusercontent.com/D0d0ka/DodoStack/HEAD/setup/setup.sh -o dodostack-setup.sh && sh dodostack-setup.sh
```

**Windows — Command Prompt (`cmd.exe`)**

```bat
curl.exe -fL https://raw.githubusercontent.com/D0d0ka/DodoStack/HEAD/setup/setup.bat -o dodostack-setup.bat && call dodostack-setup.bat
```

No PowerShell is needed. If `curl` is unavailable, download
[setup.sh](https://raw.githubusercontent.com/D0d0ka/DodoStack/HEAD/setup/setup.sh)
or [setup.bat](https://raw.githubusercontent.com/D0d0ka/DodoStack/HEAD/setup/setup.bat)
manually, then run `sh setup.sh` or `setup.bat` respectively.

The guided installer offers a project-local Python 3.13.14 installation or uses
your existing Python, asks about network access and optional HTTPS, then prints a **first-account start code** and starts the server.

1. Open the workspace address printed by setup.
2. Create your owner account using the start code.
3. Follow the **Setup wizard** and install your first services.

Already cloned the repository? Run `sh setup/setup.sh` or `setup\setup.bat`.
For manual setup, domains, HTTPS and deployment limits, see the
[technical guide](.md/TECHNICAL.md#guided-setup-linux-macos-and-windows).

### Start an existing installation

From your DodoStack checkout, run:

```sh
# Linux / macOS
.venv/bin/python server.py
```

```bat
rem Windows — Command Prompt
.venv\Scripts\python.exe server.py
```

The server stays in the foreground; **Ctrl+C** stops it. The default local
workspace is [localhost:8000](http://localhost:8000); services use addresses such
as `todo.localhost:8000`. Setup can select another port, domains and HTTPS.
Dodo TV also needs **FFmpeg and FFprobe** for media processing.

## How it works

DodoStack runs the workspace and installed services in **one Python application
process**, sharing an HTTP(S) listener and a common sign-in. A separate supervisor
keeps the listener available during managed restarts and serves the maintenance page.

| Part | What it does |
| :--- | :--- |
| **Host & routing** | The workspace and service subdomains reach the same listener. The hostname selects the application. |
| **Shared identity** | Accounts, roles and service permissions come from DodoStack. Shared accounts and DodoMail live in a SQLite database. |
| **Service discovery** | At startup, the host reads `services/<package>/service.json` and loads active services. The Store installs bundled source from `builtin/` or trusted external sources. |
| **Local data** | Services keep their own databases and media. Manifest declarations tell the backup tools which data to include. |
| **Configuration** | The root `.env` controls the workspace; active services can supply their own `.env`. Owner changes through Admin → Environment use the maintenance/restart flow. |

Services share the Python environment and server permissions, so install trusted
code. Direct HTTPS and reverse proxies are supported; the bundled Python HTTP
listener is intended for trusted deployments. See
[network access](.md/TECHNICAL.md#access-from-another-device),
[HTTPS and deployment limits](.md/TECHNICAL.md#direct-https-on-port-8000) and
[backup & restore](.md/TECHNICAL.md#backup-and-restore) for the operational details.

## Build your own corner of the workspace

Add a service with its own interface and data, using DodoStack's shared accounts
and permissions. The [service template](https://github.com/D0d0ka/DodoStack-service-template)
gives you a working starting point.

Prefer building with an AI agent? Install
[VibeYourDodoStack](builtin/vibeyourdodostack/README.md) from the Service Store
to work on private projects, review changes and publish through the workspace.
You configure the model provider; provider access and charges depend on your choice.

### Start with another AI agent

Copy the prompt below into your coding agent and fill in the bracketed fields.
Use **Create** for a new service or **Convert** for an existing application.
The agent needs access to the application source and a DodoStack checkout.

```text
[Create a new DodoStack service / Convert this application into a DodoStack service].
Service name and stable ID: [name, lowercase DNS-label ID].
Features or existing application path: [requirements / source path].
Service source repository or output directory: [path].
DodoStack development checkout: [path, or create a separate test checkout].

Implement the working service, including documentation and isolated checks.
Read the target checkout's AGENTS.md and applicable service instructions first.
Read these sources before choosing APIs:
- https://github.com/D0d0ka/DodoStack
- https://github.com/D0d0ka/DodoStack-service-template
- https://github.com/D0d0ka/DodoStack-service-template/blob/main/foragentsdevelopingaservice.md
Consult dodo/services.py, dodo/web.py and dodo/auth.py in the target checkout.
If source access or command execution is unavailable, state what is blocked.

For a new service, adapt the template's working implementation. For a conversion,
preserve useful features and business logic, adapt routes/templates/storage to
DodoStack, and replace standalone login and server startup with host integration.
Explain any incompatible dependencies or features and provide a migration path
for existing data; never import, overwrite or delete personal data for testing.

Keep service.json at the service repository root, with a unique stable ID,
app:app entrypoint, name, description, local PNG logo and backup.paths for every
persistent data/configuration root. Use relative Python imports and host-provided
dodo.web.WebApplication; do not copy dodo into the service or run another listener.
Keep initialization lazy, dependencies compatible with the host, assets local,
and .env, keys, databases, uploads, caches and .DS_Store out of Git.
Use shared sign-in and current_user.id for every ownership check, require CSRF
on browser mutations, escape user content and validate input server-side.
Use service-specific can_admin/admin_only and declare admin_label if needed.
Include workspace navigation, the shared account menu, safe schema migrations
and standalone cleanup.py that is read-only by default. Keep runtime data
separate from source so updates and backup/restore preserve it.

Install and exercise the service in a separate disposable DodoStack workspace.
Never start tests against an existing personal installation. If no test host is
available, use Python 3.11+ and Git to prepare one (POSIX commands below):

  git clone --recurse-submodules https://github.com/D0d0ka/DodoStack.git dodostack-test
  cd dodostack-test
  python3 -m venv .venv
  .venv/bin/python -m pip install -r requirements.txt

Create a local-only .env with DODO_HOST=127.0.0.1, DODO_PORT=[free test port],
DODO_LOCALHOST_ENABLED=true and DODO_HTTPS=false. Keep inherited environment
variables from redirecting the test host to personal stores or external services.
Copy only the finished service source into services/<python_package>/ here;
exclude .git, virtual environments, secrets and runtime data. Keep the deliverable
in its source repository because services/ is Git-ignored. If requirements.txt
exists in the service, install it with:

  .venv/bin/python -m pip install -r services/<python_package>/requirements.txt

Generate the first-account code, then start the host from the test checkout root:

  .venv/bin/python -m dodo.start_code
  .venv/bin/python server.py

On Windows Command Prompt, create the venv with `py -3 -m venv .venv` using
Python 3.11+, and replace `.venv/bin/python` with `.venv\Scripts\python.exe`.
Open http://localhost:[port], create a test owner using the start code, then open
the service card at http://[service-id].localhost:[port]. Restart after manual
source or manifest changes. Stop every test server when finished.
For installation by users, document Admin > Service Store installation from an
HTTPS Git repository with service.json at its root, or a source-only ZIP upload;
the Store installs dependencies and restarts the host. Document required settings
and external executables. Do not publish or push unless explicitly requested.

Add and run service-specific isolated tests for normal HTTP routes, signed-out
access, two-account isolation, invalid/missing CSRF, validation/escaping, local
assets/navigation and any admin permissions. Check fresh/repeated startup and
schema upgrades; verify disable/enable, source updates and offline backup/restore
with temporary data where affected. Mock external providers and stop fixtures.
From the DodoStack root, also run these host/template regressions:

  .venv/bin/python -m unittest checks.test_service_helpers checks.test_service_template checks.test_service_discovery -v

These regressions do not replace tests for the new or converted service. Use
checks/workspace_fixture.py for isolated host fixtures and keep host-maintained
checks outside deployable service source. Use only DodoStack's data.py backup/
restore commands with all fixture servers stopped for offline round-trip checks.
Finish with a README covering installation, configuration, startup and testing,
and report implemented behavior, changed files, commands run, results and any
remaining limitations. Do not claim checks passed if they were not run.
```

---

[Installation & configuration](.md/TECHNICAL.md) ·
[Backups](.md/TECHNICAL.md#backup-and-restore) ·
[Service development](https://github.com/D0d0ka/DodoStack-service-template) ·
[WebSockets & games](dodo/realtime.md)
