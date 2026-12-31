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

Copy either opening into your coding agent, then write what you want underneath.
The development guide contains the installation and testing steps.

**Create a new service**

```text
Build the service described below for DodoStack.
Host: https://github.com/D0d0ka/DodoStack
Template: https://github.com/D0d0ka/DodoStack-service-template
Read and follow the development guide:
https://github.com/D0d0ka/DodoStack-service-template/blob/main/foragentsdevelopingaservice.md
Follow applicable AGENTS.md instructions. Use shared accounts, CSRF, account
isolation and a root service.json. Follow the guide to install a disposable local
DodoStack host and test the service with temporary data. Document installation,
configuration and testing; report results and any blocked steps.

What I want to build:
[Describe your service and requirements here.]
```

**Convert an existing application**

```text
Convert the application described below into a DodoStack service.
Host: https://github.com/D0d0ka/DodoStack
Template: https://github.com/D0d0ka/DodoStack-service-template
Read and follow the development guide:
https://github.com/D0d0ka/DodoStack-service-template/blob/main/foragentsdevelopingaservice.md
Follow applicable AGENTS.md instructions. Preserve existing features while using
DodoStack's shared accounts, CSRF, account isolation and a root service.json.
Plan safe ownership/data migration. Follow the guide to install a disposable
local DodoStack host and test with temporary data. Document installation,
configuration and testing; report results, incompatibilities and blocked steps.

The application and changes I want:
[Provide the source path or repository and describe your requirements here.]
```

---

[Installation & configuration](.md/TECHNICAL.md) ·
[Backups](.md/TECHNICAL.md#backup-and-restore) ·
[Service development](https://github.com/D0d0ka/DodoStack-service-template) ·
[WebSockets & games](dodo/realtime.md)
