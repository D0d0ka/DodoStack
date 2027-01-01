# DodoStack technical guide

[← Back to the overview](../README.md)

Installation, configuration, administration and service development reference.

## Find what you need

- **Get running:** [Guided setup](#guided-setup-linux-macos-and-windows) · [Run locally](#run-locally)
- **Configure access:** [Server settings](#sign-in-and-server-settings) · [HTTPS](#direct-https-on-port-8000) · [Cloudflare Tunnel](#cloudflare-tunnel)
- **Manage the workspace:** [Administrators](#administrators) · [Environment](#environment-settings) · [Service Store](#service-store) · [Updates](#updates)
- **Maintain your data:** [Backup and restore](#backup-and-restore) · [Cleanup](#cleanup) · [Wipe data](#wipe-data)
- **Use the CLI:** [Offline updates and service management](#offline-updates-and-service-management)
- **Extend DodoStack:** [Service development](#add-a-service-and-admin-tab) · [AI service studio](#vibeyourdodostack-service-studio) · [Multiplayer](#multiplayer-and-3d-games)
- **Connect and sign in:** [Server pairing and mail](#dodomail-and-calendar-invitations) · [Passkeys](#passkeys-and-security-keys)

---

DodoStack starts the workspace and active services in one Python application
process, with a separate supervisor for managed restarts and startup recovery.
Users sign in with one DodoStack account. Each service keeps its own application data.

## Guided setup (Linux, macOS and Windows)

Save [setup/setup.sh](../setup/setup.sh) anywhere and run `sh setup.sh` on Linux/macOS.
On Windows, save [setup/setup.bat](../setup/setup.bat) and run
`setup.bat` in Command Prompt. If you already
have this checkout, use `sh setup/setup.sh` or
`setup\setup.bat` from its root.
The standalone script checks Python 3.11+ and Git, confirms the installation
directory (rejecting it returns to directory entry), clones DodoStack, offers Python 3.13.14 in `python/`, creates `.venv`
and installs the requirements. The initial setup launcher still requires an existing
Python 3.11+ with SSL, SQLite and venv support. Declining the download uses that
interpreter. On Linux/macOS, the optional installation downloads the official
source archive, checks its pinned SHA-256, and runs `configure`, parallel `make`
and `make install` with the project-local prefix and ensurepip enabled. Install
make, a C compiler and development headers for OpenSSL, SQLite and zlib first
(for example, the corresponding development packages from your OS). On macOS,
setup checks Xcode Command Line Tools and offers to open Apple's installer when
missing. Finish that installation before continuing, or type `back` to return to
the Python choice. If Homebrew is absent, setup offers to download and run its
[official installer](https://brew.sh/), which can request your macOS password.
It then lists missing `openssl@3`, `sqlite`, `zlib` and `pkgconf` packages and asks
before running `brew install` for those packages only. Declining any prerequisite
returns to the Python choice, where you can select the external interpreter.
Setup rechecks dependencies after installation and locates these keg-only
libraries with `brew --prefix`, sets compiler/linker/pkg-config paths and passes
`--with-openssl` and `--with-openssl-rpath=auto` to configure. Custom toolchains may
set `DODO_OPENSSL_PREFIX` and their own `CPPFLAGS`, `LDFLAGS`, `PKG_CONFIG_PATH`.
The built interpreter must pass SSL/SQLite/venv/ensurepip checks before `make install`.
On Windows,
it downloads the matching official installer, checks SHA-256 and installs into
`python/` without changing PATH or requiring an all-users installation. Downloads
and temporary builds stay under `python-build/`; temporary files are removed after
each attempt. Both directories are Git-ignored. If installation fails after
creating `python/`, move the incomplete directory aside before retrying.

To choose an external interpreter explicitly, set `DODO_PYTHON` to an executable
name or absolute path before running setup or start, for example:

```sh
DODO_PYTHON=/usr/bin/python3 sh setup/setup.sh
DODO_PYTHON=/usr/bin/python3 sh start.sh
```

```bat
set "DODO_PYTHON=C:\Python313\python.exe"
setup\setup.bat
```

An existing `.venv` is always reused. Without one, the start scripts use
`DODO_PYTHON`, then `python/`, then an external Python found on PATH. The setup
prompt is shown only when creating a new `.venv` and no `DODO_PYTHON` was supplied.
To change the interpreter of an existing installation, stop DodoStack and move
`.venv` aside before rerunning setup; user data and `.env` stay in place.
Each standalone script contains its own bundled setup helper and first-account
code support; the cloned repository does not need to contain `setup/configure.py`.
It also recognizes an existing checkout left by an interrupted setup. To update
the embedded payload after editing installer sources, run
`.venv/bin/python setup/build_installers.py`.
It then offers a `.bak` restore or asks for network access, an available server
port, a domain (for network access), optional HTTPS and minimum password length.
It prints a first-account start code and runs the server in the foreground;
Ctrl+C stops it. Existing configuration is never overwritten by fresh setup.
Only declining the initial DodoStack installation question exits normally.
Declining a directory confirmation returns to directory entry; declining certificate
terms returns to HTTPS choices. Other optional yes/no choices retain their meaning
(for example, no HTTPS continues with HTTP). Invalid answers are asked again.
Ctrl+C or end-of-input still interrupts setup.
The server port and enabling HTTPS are separate questions; selecting HTTPS never
changes the chosen port.

After the first owner signs up, **Admin → Setup wizard** shows a dynamic
completed/total count for seven steps: workspace, network access, domains, HTTPS,
2FA for your own owner account, initial service installation and a skippable tour.
Existing settings count automatically. You may defer recommendations and install
services directly through the wizard using the normal Service Store. Installation
progress survives restarts and is shared by owners; 2FA completion and deferral
are account-scoped, so another owner's setting does not complete your step.
Once all seven steps are completed or deferred for you, the tab disappears.
Existing installations also get this optional tab.
To add HTTPS later, stop DodoStack and run
`.venv/bin/python setup/configure.py --configure-https` (Windows: use
`.venv\Scripts\python.exe`). It keeps the existing server port.

HTTPS can use **any chosen server port, including 8000**. The default certificate
validation uses lego and a DNS TXT record, so only port 8000 needs to be reachable
if that is your server port; no port 80/443 or forwarding is required. Add the TXT
records shown by lego at your DNS provider, then continue. DNS validation can also
issue a wildcard certificate for service subdomains. The alternative HTTP validation
requires public port 80 during issuance and renewal. The installer downloads
lego 4.26.0 and verifies the published checksum. See the
[lego DNS manual provider](https://go-acme.github.io/lego/dns/manual/) for TXT-record details.

For DuckDNS domains, choose validation option **3 (DuckDNS)**. Setup asks for your
DuckDNS account token with hidden input and automatically updates the validation
TXT records. It saves the token in Git-ignored `instance/setup-duckdns-token`
(mode 0600 on POSIX; on Windows, protect the installation directory with your
account's filesystem permissions). Lego receives `DUCKDNS_TOKEN_FILE` only in its
child environment; the token is not stored in `.env`, command arguments or
`instance/setup-https.json`. Keep the token file private, including in backups.
See the [lego DuckDNS provider](https://go-acme.github.io/lego/dns/duckdns/).

DuckDNS certificates renew automatically while DodoStack is running through
`start.sh`, `start.bat` or `.venv/bin/python server.py`. The supervised server
checks one minute after startup and then hourly. When fewer than 30 days remain,
it uses the saved token to renew, validates the certificate and key in a temporary
directory, then briefly enters maintenance and restarts to load the new files.
It shares the update/configuration operation lock and waits for active requests
before installing the certificate. Failed attempts retry after 24 hours, including
across restarts; fixed error messages appear in `error_logs/server.log` without
provider output or token values. Keep the server running for automatic renewal;
when it is stopped, checks resume on the next launch. Existing setup-managed
DuckDNS certificates use this flow after starting the updated server.

For manual DNS/HTTP validation, renew setup-managed certificates periodically with
`.venv/bin/python setup/configure.py --renew-https` (Windows:
`.\.venv\Scripts\python.exe setup\configure.py --renew-https`) and restart DodoStack.
Manual DNS validation may require a new TXT record. This command also remains
available for DuckDNS. To replace a missing or rotated token, run
`setup/configure.py --configure-https` with the `.venv` Python and choose DuckDNS
again. No operating-system scheduled task is installed.

Restoring skips fresh configuration and preserves accounts. Bundled service source
is installed before data restoration. Backups contain no source for external services;
install those from their trusted sources before restoring. Configured data/TLS paths
are moved inside the new installation. Only restore trusted backups.

## Run locally

From the DodoStack directory, using Python 3.11+ on Linux/macOS:

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m dodo.start_code
.venv/bin/python server.py
```

On Windows Command Prompt, create the environment with `py -3 -m venv .venv`
using Python 3.11+, then replace `.venv/bin/python` above with
`.venv\Scripts\python.exe`. Reuse an existing `.venv` rather than recreating it.
Generate the start code only when preparing the first account; it is not needed
for normal restarts. For an isolated service-development checkout, follow the
[agent test-host setup](https://github.com/D0d0ka/DodoStack-service-template/blob/main/foragentsdevelopingaservice.md#7-install-a-test-host-run-and-distribute-the-service).

A fresh workspace starts with no active services. While no accounts exist, workspace
and service pages redirect to signup, which hides the sign-in link. After registration,
normal navigation returns. The first account requires the start code printed by setup and automatically becomes
an approved owner. Create it and open **Admin → Service Store**
to install the services you want. The service addresses below become available after installation.

| Page | Address |
| --- | --- |
| Workspace | [localhost:8000](http://localhost:8000) |
| Todo | [todo.localhost:8000](http://todo.localhost:8000) |
| Doodle | [doodle.localhost:8000](http://doodle.localhost:8000) |
| DodoBook | [dodobook.localhost:8000](http://dodobook.localhost:8000) |
| Dodo Books | [dodobooks.localhost:8000](http://dodobooks.localhost:8000) |
| Dodo TV | [dodotv.localhost:8000](http://dodotv.localhost:8000) |
| DodoKey | [dodokey.localhost:8000](http://dodokey.localhost:8000) |
| Dodo Calender | [dodocalender.localhost:8000](http://dodocalender.localhost:8000) |
| DodoMail | [dodomail.localhost:8000](http://dodomail.localhost:8000) |
| Administration | [localhost:8000/admin](http://localhost:8000/admin) |

Dodo TV uses FFmpeg and FFprobe for video uploads, validation, and preview frames. Doodle's optional AI answers require a local Ollama instance. Set `DODO_PORT` to change the port.

Dodo Books is a separate e-book/document library from the DodoBook social service.
Install it from the Service Store to upload private or member-visible public books
(up to 64 MiB each). It detects embedded book metadata and covers, and provides
browser reading for EPUB, PDF and supported text/document/comic formats, with
download fallback for unsupported variants. Owners and members with the Dodo Books library permission can upload
and remove public books in administration, without access to members' private books.
See the [Dodo Books guide](../builtin/dodobooks/README.md) for supported formats.

## VibeYourDodoStack service studio

Install **VibeYourDodoStack** from **Admin → Service Store** to build services
with a supervised AI agent. It has only an administration tab; no public card or
service hostname. Projects contain multiple private conversations, source files
and attachments. Connect OpenAI, Anthropic, Gemini, OpenRouter, GroqCloud,
OpenCode Zen, local/cloud Ollama or the
automatically managed official Copilot integration. File changes and isolated checks need
your approval. Other members see maintenance while your agent works; your control
view remains available. Owners can review and publish source through Store's
existing install/update, rollback and restart flow.

See [setup and usage](../builtin/vibeyourdodostack/README.md) for credentials, optional
container/runtime setup, limitations, and isolated verification. No paid inference
or local personal stores are used by its tests.

## Push notifications

Services can add opt-in, closed-tab Web Push using the shared
[`dodo.notifications` module](notifications.md). dodoYap uses it for private
and group messages, with controls in its profile menu and user settings.

## Multiplayer and 3D games

DodoStack can host a small browser game's accounts, local WebGL assets and saved
data. It is not a 3D engine or a dedicated game server. The bundled HTTP runtime
supports authenticated [WebSocket routes](../dodo/websocket.md) via `@app.websocket()`
on the existing listener, including WSS, shared identity, initial CSRF, same-origin
checks, bounded messages/connections and maintenance draining. For small single-process prototypes,
[`SimulationRoom`](../dodo/realtime.py) provides bounded, thread-safe, request-driven
fixed simulation steps in memory, sequenced controls and snapshot acknowledgements,
without writing every movement to SQLite. Room state is ephemeral; services still
enforce membership, shared login, CSRF and authoritative game rules.

Read the [game integration guide](../dodo/realtime.md) for a route example, client
prediction/interpolation, rendering independently of network requests, limits and
verification. A 3D client needs its own local WebGL renderer; faster HTTP polling
alone does not turn a grid/raycasting prototype into a smooth 3D game. Continuous
worlds or larger competitive games require a separately designed server integration.

## Sign-in and server settings

All services require a DodoStack account. Sign in with your username, email address, or DodoMail address. The root `.env` configures DodoStack. Copy `.env.example` if needed, and restart after changing settings.

- `DODO_MIN_PASSWORD_LENGTH` sets the minimum length for new and changed passwords. The default is 8.
- `DODO_PRIVATE=true` requires workspace approval for new accounts. Approve them in **Admin → Accounts**.
- Server errors are saved automatically in `error_logs/server.log`; supervisor errors use `error_logs/supervisor.log`. Each log rotates at 5 MiB and retains three older files. The directory is private (0700), files are 0600 and excluded from Git. Records include time, a fixed error description, exception type, source locations and the request ID where available; exception messages, request bodies and credentials are omitted. Match `X-Request-ID` with the log to investigate a failed request. If logging storage is unavailable, stderr reports a fixed warning and the server continues.
- `DODO_DEBUG=true` enables detailed diagnostics on stderr after a restart. The default is `false`; error files retain source locations in both modes.

### Debugging requests

Every HTTP response carries an `X-Request-ID` that matches the server log. Error pages also show it on screen. Debug mode adds startup timings, host and route matching, authentication decisions, and exception stack frames to the HTTP status and duration logs. Request payloads, cookies, raw paths, query values, and exception messages stay out of the request logs.

### Access from another device

Set the listening address and the workspace addresses in the server's root `.env`:

```dotenv
DODO_HOST=0.0.0.0
DODO_PORT=8000
DODO_WORKSPACE_HOSTS=dodoai,192.168.0.11=dodostack.home.arpa
```

Set `DODO_LOCALHOST_ENABLED=false` to disable access through `localhost`, `127.0.0.1`, `0.0.0.0` and the service addresses under `.localhost`. It defaults to `true`. With localhost disabled, use an address registered in `DODO_WORKSPACE_HOSTS`. This setting controls hostname routing; `DODO_HOST` still controls the listener, including connections from a local reverse proxy. Restart after changing it.

Restart with `.venv/bin/python server.py`. In this example, the workspace opens at `http://dodoai:8000`, `http://192.168.0.11:8000`, and `http://dodostack.home.arpa:8000`. The domain after `=` is automatically registered as a workspace on the same browser-facing port. Both the IP and domain workspaces link to the same services. Those services use the domain workspace for sign-in.

Configure DNS or the client device's hosts file so that the service domain and its service subdomains resolve to the server. For example, on the LAN you can add this hosts-file entry:

```text
192.168.0.11 dodostack.home.arpa todo.dodostack.home.arpa doodle.dodostack.home.arpa dodobook.dodostack.home.arpa dodotv.dodostack.home.arpa dodokey.dodostack.home.arpa dodocalender.dodostack.home.arpa dodomail.dodostack.home.arpa
```

For `dodoai`, point those service names under `dodoai` to the Pi's Tailscale IP. The workspace name resolving on Tailscale does not itself create DNS records for its service names. DodoKey supports HTTP on these service names and still encrypts vault data in the browser. Use HTTP only over a trusted connection because a network attacker can modify the page or intercept the sign-in session.

### Direct HTTPS on port 8000

Keep `DODO_HTTPS=false` for HTTP. To serve HTTPS directly, obtain a certificate covering your workspace and all service hostnames, then set the following in the root `.env` on the server:

```dotenv
DODO_HOST=0.0.0.0
DODO_PORT=8000
DODO_WORKSPACE_HOSTS=dodoai.duckdns.org
DODO_HTTPS=true
DODO_TLS_CERT_FILE=/path/to/fullchain.pem
DODO_TLS_KEY_FILE=/path/to/privkey.pem
```

For DuckDNS, a certificate for both `dodoai.duckdns.org` and `*.dodoai.duckdns.org` covers the workspace and its services. Setup's DuckDNS validation option manages issuance and saves the token for renewal as described above. If you use an external ACME client instead, keep its token and private key outside the checkout and grant the DodoStack process read access to the certificate and key. Restart DodoStack after renewing the certificate. To reach it from the internet, point the names to the public address and forward TCP port 8000 to the server. Open `https://dodoai.duckdns.org:8000`. Register any additional hostnames only if the certificate covers them. A browser that has cached HSTS may continue to require HTTPS for up to a day after switching the same hostname back to HTTP.

Direct TLS encrypts the connection. The bundled listener uses Python's `http.server`, which Python advises against exposing in production. It has connection limits and timeouts, and can still be exhausted by untrusted traffic. Keep HTTP deployments on a trusted network.

### Cloudflare Tunnel

When `cloudflared` and DodoStack run on the same server, `cloudflared tunnel --url http://127.0.0.1:8123` can forward public HTTPS to local HTTP. Add the public address printed by `cloudflared` to the root `.env`, then restart DodoStack. Keep the original browser Host header when forwarding to DodoStack.

```dotenv
DODO_HOST=127.0.0.1
DODO_PORT=8123
DODO_HTTPS=false
DODO_WORKSPACE_HOSTS=https://example.trycloudflare.com
```

The `https://` prefix selects HTTPS for public URLs, origin checks and secure cookies for that workspace. Quick Tunnel hostnames also select HTTPS automatically when entered without the prefix. Other entries without a scheme continue to use `DODO_HTTPS`. When `cloudflared` prints a new Quick Tunnel address, replace the old entry and restart DodoStack while leaving the current tunnel running. Open a fresh sign-in page to receive cookies for the current host.

A Quick Tunnel has one temporary hostname, so it exposes the workspace and workspace admin routes. The service cards show descriptions there. For clickable service cards and all registered services, use a named tunnel with a domain you control, register `https://your-domain`, and route that domain and each service hostname to the same local HTTP listener.

## DodoKey password vault

Open DodoKey from **Your services** and set a separate vault password of at least 12 characters. Add, edit, generate, copy, and delete saved logins from the vault. Your browser encrypts the vault before saving it to DodoStack and locks it after five minutes of inactivity. Keep your vault password safe because resetting your DodoStack account password cannot recover the vault.

## Administrators

On an empty installation, run `sh setup/new_start_code.sh` (Windows:
`setup\new_start_code.bat`) to print a start code.
Running it again invalidates the previous code. Once an account exists, codes are no
longer needed and cannot be generated. Start the workspace with
`.venv/bin/python server.py`, select **Create account** and enter the code.
The first successfully registered account automatically becomes an approved owner,
including in private mode. Later accounts follow the normal approval rules and are
members. This decision is atomic when people register simultaneously. An upgrade
repairs an existing ownerless installation once by promoting its oldest account.
Owners can then manage roles and permissions through **Admin → Accounts**.
The Accounts tab includes username search, status and role filters, and pages of
20 accounts. Expand **Manage account** for password, approval and permission
actions. Account administrators can manage members' approval and passwords;
only approved owners can delete accounts or edit **Terms and Conditions**.

For trusted local recovery of an existing account's ownership:

```bash
.venv/bin/python server.py set-owner YOUR_USERNAME
```

The workspace **Admin** tabs manage shared accounts, Doodle, DodoBook, and Dodo TV. In DodoBook, open **Moderation** from the user menu. DodoBook administrators can manage other members' DodoBook roles and delete posts and comments. Moderators can delete posts and comments they can see. DodoBook roles apply within DodoBook. DodoBook uses the shared email address and keeps its username, bio, and picture in the service profile.

## Environment settings

Approved owners can open **Admin → Environment** (`/admin/environment`) to edit
the workspace `.env` or any installed service's `.env`, including disabled services.
The editor shows the existing file and, when available, a separate `.env.example`.
Saving creates missing files and replaces changed files atomically with mode `0600`.
It checks dotenv syntax, workspace listener settings and concurrent edits before
saving. Secrets are visible only to owners; file contents are never stored in
status messages or logs.

A changed file starts maintenance, waits for current requests to finish, saves,
and restarts DodoStack and its services. Visitors see the existing automatically
refreshing **Maintenance break** page. Saving unchanged contents does not restart.
Start the installation with `.venv/bin/python server.py` to enable this workflow.
The supervisor reloads workspace settings on every restart, including listener
address/port and TLS settings. Active service `.env` files load before importing
their apps. Shell/process variables take priority over workspace `.env`, which
takes priority over service files. Services share a process: when service variable
names overlap, the first loaded value wins. Disabled service files are not loaded.
After changing the public address, port or HTTPS mode, open DodoStack at its new address.
Changing a database or upload path does not move existing data. If configuration
prevents startup, maintenance remains active; fix the `.env` locally and restart.

Run isolated configuration, access-control and real restart checks with
`.venv/bin/python -m unittest checks.test_environment -v`.

## Service Store

Only approved owners can use **Admin → Service Store** (`/admin/servicestore`).
Installed cards also offer **Remove service**. Expand it, confirm permanent
deletion and choose **Delete service** to remove the service's installation
directory and all data inside it. This works for disabled services too. Shared
accounts, shared DodoMail and externally configured data are preserved. Removal
drains requests in maintenance, clears installation/update/activation records and
restarts DodoStack. Built-in source remains available for a fresh installation.
If removal reports a failure requiring repair, keep the workspace stopped and
inspect the retained `.service-install-remove-*` directory before restarting.
`builtin/` contains the bundled service source; only manifests under `services/`
are loaded at startup. The store copies a selected built-in service into `services/`
without its local databases, uploads, credentials or runtime configuration.
Existing local data remains where it is; installing a service starts with fresh service data.

To install from GitHub, GitLab, Codeberg or another Git host, enter the repository's
HTTPS clone URL. Credentials in URLs, SSH/local paths and query parameters are not
accepted. The repository must contain one DodoStack `service.json` at its root,
with entrypoint modules and its PNG logo inside the repository. The default branch
is cloned without submodules. Git installs use the manifest ID as the Python package
name, replacing hyphens with underscores and prefixing `service_` for a leading digit.
Use relative imports within the service. Only install trusted repositories: their
code and dependency build steps execute with the server's permissions.

Start the workspace with `.venv/bin/python server.py` to enable installation.
If a service fails while loading its application or binding its host integration,
the supervisor automatically disables that service and starts the workspace again.
Service Store shows an error with the service name and a reference to
`error_logs/server.log` and `error_logs/supervisor.log`; source and personal data are preserved. Fix the service
and enable it again to retry. This also covers a worker exiting or timing out
during the marked startup step; later request/background errors are logged normally.

You can also choose **Install from ZIP**, select a local `.zip` and acknowledge
that you trust its code and dependency build steps. The archive must contain
`service.json` and the service files at its root or inside one top-level folder.
Uploads are limited to 64 MiB, 10,000 entries and 256 MiB expanded (64 MiB per file).
Links, special files, encrypted entries and unsafe or duplicate paths are rejected.
The installer excludes local configuration and personal data using the same rules
as built-in installs, validates the service and installs dependencies before restarting.
To update a ZIP installation, open **Update from ZIP** on its installed card,
select the replacement archive and confirm that you trust it. The replacement
must have the same service ID and preserve existing declared backup data paths.
Updates preserve service data and activation settings, remove obsolete managed
source files and restart through the normal update flow with rollback on failure.
ZIP installations have no automatic update checks; set a Git or built-in source
on the installed card to enable those checks.

The store validates manifests and Python syntax, rejects conflicting IDs/CLI commands
and existing destination directories, and stages the source before activation.
If the service has `requirements.txt`, it runs pip with the same Python environment.
Dependencies are installed from the service directory; bundled services may include
`-r ../../requirements.txt`. Keep third-party requirement paths valid at that location.

Installation shares a lock with workspace updates. Starting an installation immediately
redirects to the HTTP 503 maintenance page, including while downloading and validating.
Active requests finish before pip runs or source is activated. The maintenance page
returns to the store after restart or a failed download/validation. Dependency resolution runs
first with pip `--dry-run`; failures at this stage also leave maintenance immediately.
If actual pip installation fails after potentially changing the shared environment, DodoStack
restarts the restored installation once. A failure notice is preserved in the store. A service that fails
during its marked startup step is automatically disabled; repair it and enable it again in the store.
Installation never replaces an existing service or removes its records.

The store shows built-in services and every repository listed in
`builtin/servicestore.json`. Put each URL and trusted GitHub account on its own line:

```json
{
  "repositories": [
    "https://github.com/YOUR_ACCOUNT/YOUR_SERVICE.git",
    "https://codeberg.org/YOUR_ACCOUNT/ANOTHER_SERVICE.git"
  ],
  "trusted_github_accounts": [
    "YOUR_ACCOUNT"
  ]
}
```

The shipped lists are empty until you select publishers and repositories. Catalog
entries do not automatically become trusted. Trust matches the exact account on
`github.com` (case-insensitive), with its standard HTTPS port and a root repository
URL. Git redirects are disabled. Repositories from other accounts or Git hosts show
a warning and require explicit acknowledgment before any download/install starts.
The trusted badge expresses your configured publisher trust, not a security guarantee.

Use **Disable** on an installed card to stop loading a service and hide its workspace
card, search metadata, hostname, admin permission and CLI commands. **Enable** restores
it. Both actions require an owner and CSRF, enter maintenance and restart. Service
files and user data remain untouched. Activation settings live in
`instance/service-settings.json`, so backups preserve them. Backups and cleanup still
discover disabled services and retain their data.

Service Store checks every installed service on startup and then hourly, including
disabled services. Use **Check for updates** to check immediately. The cards show
**Update available**, the installed/latest revision and check errors; the **Updates**
filter lists services with changes. Use **Update** next to the installed service’s
**Disable/Enable** button to apply the reviewed version. `DODO_SERVICE_UPDATE_CHECK_SECONDS` sets the
interval (minimum 60 seconds). Checks run in the background without maintenance,
dependency installation or changes to running service files.

Built-in installs record a SHA-256 source fingerprint and compare it with the current
`builtin/` copy. Git installs record their repository URL and installed commit, then
compare it with the repository's default-branch HEAD. Changes to personal data,
uploads, local configuration and caches are excluded from source comparisons.
Checks share the workspace update/install lock and retry shortly if it is busy.

For older Git installs without a saved repository URL, expand **Update source** on
the installed card, choose **Git repository**, and save its HTTPS URL. Unknown
installed commits are verified by comparing a temporary checkout with the installed
source; the code is never imported and requirements are never run. A mismatch is
shown as a source difference with the original commit unknown. Older built-in
installs are compared directly with their matching built-in source, with the same
warning if their original version was not recorded. Network failures are shown per
service and do not prevent other checks.

Installation sources/revisions live in `instance/service-installations.json`; check
results and timestamps live in `instance/service-updates.json`. Both are included
in the shared instance backup. Source selection and manual checks require an owner
and CSRF. Run isolated local-Git update checks with
`.venv/bin/python -m unittest checks.test_service_updates -v`.

### Develop or convert a service

To author a service, start from [`DodoStack-service-template/`](https://github.com/D0d0ka/DodoStack-service-template). It includes a working
account-isolated notebook, manifest, PNG, local styles, optional requirements and
offline cleanup. Copy it into `services/<package>/` or the root of a Git repository.

The [agent development guide](https://github.com/D0d0ka/DodoStack-service-template/blob/main/foragentsdevelopingaservice.md)
covers the host APIs and isolated verification. `dodo.storage.SQLiteStore` offers
lazy SQLite initialization, ordered `user_version` migrations, foreign keys, and
transactions that close their connections and roll back on failure. Append SQL
migration versions rather than editing applied ones; reconcile existing schema
histories before adopting the helper. `dodo.pagination.paginate` normalizes page
parameters, caps page size, and supplies SQL limit/offset metadata. Both count
and row queries must still filter by the shared account ID. Run helper and
template checks with `.venv/bin/python -m unittest checks.test_service_helpers
checks.test_service_template -v`.

For another coding agent, choose the new-service or conversion opening in the
[README](../README.md#start-with-another-ai-agent) or the
[template README](https://github.com/D0d0ka/DodoStack-service-template#start-with-another-ai-agent).
Copy the opening, then append your actual request: describe the features you want
or provide the existing application's source path/repository and required changes.
Include preferred source/test checkout locations when relevant. Each opening
invokes the reusable skill or directs the agent to read it. The skill covers the
host/template references, integration rules and isolated setup; the development
guide provides detailed API examples and conversion instructions.

Follow the guide's
[test-host setup](https://github.com/D0d0ka/DodoStack-service-template/blob/main/foragentsdevelopingaservice.md#7-install-a-test-host-run-and-distribute-the-service)
for a separate local checkout, Python virtual environment, loopback configuration,
source-only service installation and first-account start code. It covers POSIX
and Windows commands. Use synthetic accounts and temporary stores, mock external
providers and stop every fixture server after testing. The host/template checks
above supplement service-specific HTTP, CSRF, two-account and persistence checks.

When converting an application, retain its useful behavior while adapting routes,
templates and storage to DodoStack's host APIs and shared identity. Document an
explicit ownership/data migration plan and any incompatible features; exercise it
only with synthetic data. Keep the deliverable in its own repository, with
`service.json` at the root and secrets/runtime data excluded. Document owner
installation through Service Store from HTTPS Git or a source-only ZIP, required
settings and executables, and exact startup/test commands. Have the agent show
the changes and verification results before committing or publishing.

`services/` is Git-ignored. Cleanup and backups discover installed services only;
install the required service IDs before restoring a service-data backup.
Run the isolated Git/install/restart checks with
`.venv/bin/python -m unittest discover -s checks -p test_servicestore.py -v`.

### Install the agent skill

The versioned [DodoStack service development skill](../skills/dodostack-service-development/SKILL.md)
is in `skills/dodostack-service-development/` in this repository. It handles new
services, extending services and converting standalone applications; it does not
activate services or operate a personal installation automatically.

For Codex:

1. Use a DodoStack checkout, or clone
   `https://github.com/D0d0ka/DodoStack.git`. The skill folder itself contains
   everything needed to load its instructions; host/template source is consulted
   when carrying out service development.
2. Copy the whole `skills/dodostack-service-development/` folder into
   `$CODEX_HOME/skills/dodostack-service-development/`. The default destination is
   `~/.codex/skills/dodostack-service-development/` on POSIX or
   `%USERPROFILE%\.codex\skills\dodostack-service-development\` on Windows.
   If that destination already exists, inspect it before replacing a customized
   skill. Installing a copy does not make it track future repository updates.
3. Start a new agent session so the skill is discovered, then invoke
   `$dodostack-service-development` followed by your request. Normal automatic
   selection is also available when the agent supports it.

### Separate packages for other agents

Each agent below has its own complete `SKILL.md` package, including installation
and invocation notes. Copy the `dodostack-service-development/` directory from
that package into either the personal or project skill directory listed below.
The paths are parent directories: keep the final skill directory name unchanged.
These are separate, reviewable files rather than aliases to the Codex package;
they do not require a neighboring checkout after copying.

| Agent | Separate package | Personal skills | Project skills | Invocation |
| --- | --- | --- | --- | --- |
| Claude Code | [Claude package](../skills/agent-packages/claude-code/dodostack-service-development/SKILL.md) | `~/.claude/skills/` | `.claude/skills/` | `/dodostack-service-development` |
| OpenCode | [OpenCode package](../skills/agent-packages/opencode/dodostack-service-development/SKILL.md) | `~/.config/opencode/skills/` | `.opencode/skills/` | `@dodostack-service-development` |
| Google Antigravity | [Antigravity package](../skills/agent-packages/antigravity/dodostack-service-development/SKILL.md) | `~/.gemini/config/skills/` | `.agents/skills/` | `/dodostack-service-development` |
| Kimi Code | [Kimi package](../skills/agent-packages/kimi-code/dodostack-service-development/SKILL.md) | `~/.kimi-code/skills/` | `.kimi-code/skills/` | `/skill:dodostack-service-development` |
| ZCode | [ZCode package](../skills/agent-packages/zcode/dodostack-service-development/SKILL.md) | `~/.zcode/skills/` | `.zcode/skills/` | `$dodostack-service-development` |
| Cline | [Cline package](../skills/agent-packages/cline/dodostack-service-development/SKILL.md) | `~/.cline/skills/` | `.cline/skills/` | `/dodostack-service-development` |
| GitHub Copilot | [Copilot package](../skills/agent-packages/github-copilot/dodostack-service-development/SKILL.md) | `~/.copilot/skills/` | `.github/skills/` | Ask Copilot to use the skill |

Kimi Code's personal skill directory follows `$KIMI_CODE_HOME/skills/` when that
environment variable is set. For all agents, inspect an existing same-name skill
before replacing it and use the agent's discovery/settings view to verify it is
available. These package layouts follow the linked documentation; they do not
install agents, enable features or configure model providers automatically.

ZCode is Z.ai's GLM-oriented coding agent. GLM is also usable through other
agents: when using it inside Claude Code or OpenCode, choose that application's
package rather than a model-specific format. See the [ZCode agent guide](https://zcode.z.ai/en/docs/agents).
The other authoritative references are the [Claude Code skill guide](https://code.claude.com/docs/en/skills),
[OpenCode skill guide](https://opencode.ai/docs/skills/),
[Antigravity skill guide](https://antigravity.google/docs/skills/),
[Kimi Code skill guide](https://www.kimi.com/code/docs/en/kimi-code-cli/customization/skills),
[ZCode skill guide](https://zcode.z.ai/en/docs/skill),
[Cline skill guide](https://docs.cline.bot/customization/skills) and
[GitHub Copilot skill guide](https://docs.github.com/en/copilot/how-tos/copilot-on-github/customize-copilot/customize-cloud-agent/add-skills).
These instructions refer to coding agents, not uploading to a Claude.ai account.

The supported per-skill entrypoint remains `SKILL.md` with YAML frontmatter.
`agents/openai.yaml` is optional Codex UI metadata; the separate agent packages
use their documented native skill format instead of invented YAML adapters.

Maintain the common instructions in `skills/dodostack-service-development/SKILL.md`
and target installation details in `skills/build_agent_packages.py`. Regenerate
and check all standalone copies from the DodoStack root:

```sh
.venv/bin/python skills/build_agent_packages.py
.venv/bin/python skills/build_agent_packages.py --check
```

The generator updates only repository package files and does not install or
configure any agent. `--check` is read-only and fails if a package is missing or
stale. Do not edit generated copies by hand; regenerate after changes to the
canonical skill. Existing installed copies are not updated automatically.

For agents without skill support, provide the `SKILL.md` content or the README's
linked prompt opening and have the agent read it directly. The README openings
use the skill's plain name so they do not depend on one agent's invocation prefix.
No Codex-specific tool or connector is required to follow the development
instructions. Reading this skill is separate from installing a service into
DodoStack; service installation follows the Service Store or disposable test-host
workflow described above.

## Updates

Set `SOURCE=https://github.com/D0d0ka/DodoStack.git` in the root `.env`.
The escaped spelling `https\://` is also accepted. DodoStack logs its current
Git commit on startup, checks SOURCE's default branch immediately, and checks
again every hour. `DODO_UPDATE_CHECK_SECONDS` changes this interval (minimum
60 seconds). Checks fetch Git metadata without changing the running code;
network failures do not prevent startup.

Owners can open **Admin → Updates** (`/admin/updates`) to see the running
commit, latest commit and last check, check again, or **Install update and
restart**. Installation rechecks the selected commit and only permits a
fast-forward from a clean Git checkout. Commit or move local code changes
first; divergent histories require manual reconciliation. The updater protects
ignored configuration, local data and `.venv`. `.env`, keys, databases and
uploads remain local.

Start with `.venv/bin/python server.py` to enable updates with automatic
restart. The parent process retains the listening socket while the application
restarts, including when TLS is enabled. During installation and startup,
workspace and service requests receive a self-contained **Maintenance break**
page with HTTP 503 and `Retry-After`; API requests receive JSON. Browser pages
retry automatically. Existing requests are allowed up to five minutes to finish
before installation; a timeout cancels the update. Every actual workspace update
upgrades pip in the running Python environment before checking and installing
changed requirements. Setup also upgrades pip; ordinary `start.sh` / `start.bat`
launches do not. Changed `requirements.txt` is installed with the running Python environment before restart. Git, access
to SOURCE and package downloads, and write access to the checkout and `.venv`
are required.

Failed installation attempts are logged without raw Git/pip output. Source
changes are rolled back when possible. A failed dependency installation can
still require repairing the Python environment. If the updated application
cannot start, the parent keeps the maintenance page available and logs the
failure; repair the installation from the terminal and restart DodoStack.
Once pip upgrading has started, failures in pip upgrading, dependency preflight or
installation trigger a restart of the restored installation; startup readiness
checks still apply. Workspace update failures remain visible on the updates page after
restart and automatic checks. An incomplete rollback or failed recovery restart requires
manual repair and keeps maintenance active.
Updates never publish changed terms automatically to an initialized account
database; use **Admin → Terms and Conditions** for that.

Run the isolated update and restart checks with
`.venv/bin/python -m unittest discover -s checks -p test_updates.py -v`.
They use temporary Git repositories and local HTTP listeners, without GitHub
requests or personal databases.

## Offline updates and service management

Stop DodoStack and every standalone service before changing the installation
through the CLI. These commands do not start a server. They use the same source
validation, publisher trust rules, pinned revisions and data protections as the
administration pages. DodoStack updates require `SOURCE` in `.env`, a clean Git
checkout and a fast-forward history. Service updates preserve local data and
reject unreviewed local source changes.

```bash
# Show general or command-specific help.
.venv/bin/python data.py help
.venv/bin/python data.py help services install
.venv/bin/python data.py services help remove

# Check or update DodoStack itself.
.venv/bin/python data.py update --check
.venv/bin/python data.py update

# List installed services and available built-ins; check service updates.
.venv/bin/python data.py services list
.venv/bin/python data.py services check

# Install a built-in ID or an HTTPS Git repository.
.venv/bin/python data.py services install dodokey
.venv/bin/python data.py services install https://github.com/owner/service.git

# Update one service or all installed services, including disabled ones.
.venv/bin/python data.py services update dodokey
.venv/bin/python data.py services update

# Change activation without deleting any data.
.venv/bin/python data.py services disable dodokey
.venv/bin/python data.py services enable dodokey

# Permanently delete a service and all data inside its installation directory.
.venv/bin/python data.py services remove dodokey --confirm-delete
```

`services install` also accepts `load` and `download`; `services remove` also
accepts `delete`. Git install/update requires `--allow-untrusted` for publishers
outside the configured trust list; this explicitly accepts the publisher and
does not promise safety. Bind an older installation's update source with
`data.py services source SERVICE builtin` or
`data.py services source SERVICE https://github.com/owner/service.git`.
Shared mail/accounts and externally configured data remain after removing a
service. Back up needed data before removal. Failed operations return a nonzero
status; repair any reported dependency or partial-removal failure before starting
the workspace. To refresh built-in service source from upstream, update DodoStack
first and then run `data.py services update`.

## Local databases

DodoStack creates databases from the current schema. The shared account, DodoBook, Doodle, and Dodo TV databases are initialized on startup. Todo, DodoKey, and Dodo Calender initialize their databases on first use. DodoMail shares the account database so registration and delivery of the welcome message commit together.

To reset local data, stop the server and remove the application databases listed below along with any matching SQLite `-wal`, `-shm`, or `-journal` files. Check for a configured local Dodo TV database path if you set `DATABASE_URL`. Preserve `.env`, `instance/server.key`, the Dodo TV signing key, and other configuration. Restart the server and follow the first-account steps above.

| Database | Path relative to the project root |
| --- | --- |
| Shared accounts and DodoMail | `instance/accounts.sqlite3` |
| Todo | `services/todo/instance/todos.sqlite3` |
| Doodle | `services/doodle/doodle.db` |
| DodoBook | `services/dodobook/instance/dodobook.db` |
| Dodo Books | `services/dodobooks/instance/books.sqlite3` (files in `instance/books/` beside it) |
| Dodo TV | `services/DodoTV/instance/dodotv.db` |
| DodoKey | `services/dodokey/instance/vaults.sqlite3` |
| Dodo Calender | `services/dodocalender/instance/calendar.sqlite3` |

## Backup and restore

Stop the workspace and every standalone service before backing up or restoring.
Run these commands from the repository root using `.venv`:

```bash
# Create backup.bak with ZIP DEFLATE compression level 9 (the defaults).
.venv/bin/python data.py create_backup

# Choose another output file and compression level (0–9).
.venv/bin/python data.py create_backup --ziplevel 5 --output /path/to/dodostack.bak

# Restore backup.bak, or specify another backup file.
.venv/bin/python data.py restore_backup
.venv/bin/python data.py restore_backup /path/to/dodostack.bak
```

Both commands show progress on stderr. Packing and extraction display file
counts and the active file's transferred MiB and percentage. Scanning and
database checks show activity and elapsed time; SQLite snapshot copies show
page progress when SQLite reports a total. If a backed-up service is unavailable,
restore prints a skip notice and restores the shared workspace and available
services. Skipped service data stays in the backup and is not extracted; install
the service before a later restore if you need that data. Setup prepares available
bundled service source as before and skips unavailable external services. Archive
path/type validation still applies to skipped data. Restore also shows data-root
installation and rollback progress. Terminals update the current line;
redirected output receives periodic progress lines.

The `.bak` file is a ZIP archive containing the data declared in each service's
`service.json`: databases, uploaded media and attachments, local configuration,
and signing keys. Shared `instance/`, the root `.env`, and configured TLS
certificate/key files are included centrally. DodoMail data is included through
the shared account database. DodoTV backups also include incomplete upload
staging files and honor `DATABASE_URL` and `UPLOAD_FOLDER`. Source code and the
Python environment are not included; prepare the checkout and install its
dependencies before restoring onto another installation.

The ZIP's `__dodostack_backup__.json` index uses format version 2. Shared
workspace paths stay in `roots`; service data is grouped under `services` by
the manifest's stable `id`, with paths relative to that service. For example,
the service portion of the index contains entries like:

```json
"services": {
  "dodocalender": {
    "/.env": {"kind": "file", "present": true},
    "/instance": {"kind": "directory", "present": true}
  }
}
```

Service ZIP members use `services/<id>/...`, independently of the installation's
directory layout. Restore maps each ID to the currently discovered service
directory and checks its declared backup paths. Renaming a service package
directory therefore does not change where its archived data belongs, provided
its manifest ID stays the same. Legacy version 1 archives are also accepted
when their workspace-relative paths match the current installation.

SQLite databases are saved as standalone snapshots, including committed WAL
data, without copying SQLite sidecars. Keep the output archive outside all
backed-up data directories. A failed backup leaves the previous output archive
unchanged. Backups contain secrets and are not encrypted; the output file is
created with owner-only permissions (`0600`). Symbolic links and special files
are rejected.

Restore validates the archive and stages its contents before replacing data.
Each data root present in the backup replaces its current contents, including
removing files added there since the backup; absent roots remain unchanged.
Stale SQLite sidecars are removed when replacing an individual database.
Replacement errors trigger rollback. Use a trusted backup and restart the
workspace after a successful restore.

Restore uses the installation's configured destinations. If TLS paths are missing
and the backup includes the root `.env`, restore recovers those settings using
safe paths inside this checkout. Separate certificate/key entries go into
`.setup-tls/`; certificates already backed up inside a restored data directory
keep their location there (including `instance/lego/` for managed DuckDNS renewal).
Restore rewrites only the missing TLS settings in the staged `.env`, so the files
and their configuration are installed or rolled back together. No certificate
issuance or DuckDNS token entry is needed for a restore.

Explicit TLS destinations and custom DodoTV paths retain the destination checks:
if archived `.env` files would redirect the application elsewhere, restore stops.
Configure those destinations before restoring, or set the relevant environment
variables explicitly and keep them configured when starting the workspace.

Every discovered service must declare a `backup` object for the backup commands
to run. Its `description` explains what is retained; `paths` lists files or
directories relative to the **service directory**, with `kind` set to `file`,
`directory`, or `sqlite`. An optional `env` names a path override; for `sqlite`,
the override is a file-based SQLite URL. A single leading `/` denotes the service
root: `/.env` in `services/doodle/service.json` means `services/doodle/.env`,
not the operating system's `/.env`. Paths without the leading slash are also
service-relative; `..` and empty path segments are rejected. Shared workspace
data is included centrally and does not need a service-local path. For example:

```json
"backup": {
  "description": "User records, local configuration and uploaded files.",
  "paths": [
    {"path": "/instance", "kind": "directory"},
    {"path": "/uploads", "kind": "directory"},
    {"path": "/.env", "kind": "file"}
  ]
}
```

## Cleanup

Run `.venv/bin/python data.py cleanup` from the repository root to preview cleanup
for all services. Stop the workspace and standalone services, then run
`.venv/bin/python data.py cleanup --apply` to remove old unreferenced uploads and
expired upload metadata, and reclaim unused SQLite space. Individual services
also provide `cleanup.py`. Unreferenced files have a 48-hour grace period;
database-referenced media and active DodoTV jobs are preserved.

Each service displays progress bars for its cleanup phases, and the root
runner displays the number of services completed. File checks show counts
and percentages. SQLite `VACUUM` shows an animated activity bar and elapsed
time, since SQLite does not provide a reliable completion percentage for it.
Progress is written to stderr; redirected output receives periodic lines.

Use `Ctrl+C` to interrupt cleanup. SQLite rolls back interrupted database
operations; files already collected remain deleted. The root runner forwards
the interruption to its child and stops before starting another service.
An interrupted run returns exit code 130 and can be run again. Leave SQLite's
`-journal`, `-wal` and `-shm` files alone so it can recover normally. Already
running cleanup processes pick up these progress indicators on the next run.

## Wipe data

Stop the workspace and every standalone service before wiping. These commands
permanently delete data; there is no undo. `.bak` files are preserved. If backups
are inside a directory to be deleted, wipe first asks where to move them. A blank
answer cancels the wipe before deletion. Use `--backup-dir DIRECTORY` to supply
the destination without a prompt. It must be outside every deletion path; backups
are moved into a private, unique subdirectory without overwriting existing files.
If preservation fails, deletion does not start (already moved backups stay at the
printed destination). `--dry-run` lists backups to preserve without prompting or
moving files.

```bash
# Delete saved data, retaining the installation and installed service source.
.venv/bin/python data.py wipe

# Also delete the entire DodoStack installation directory, including .venv and Git.
.venv/bin/python data.py wipe --dodostack

# Reset only one installed service, preserving its source and all shared data.
.venv/bin/python data.py wipe --service dodotv
.venv/bin/python data.py wipe --service dodotv --dry-run

# Preview either deletion plan without changing files.
.venv/bin/python data.py wipe --dry-run
.venv/bin/python data.py wipe --dodostack --dry-run
```

Wipe uses the backup manifest paths for all installed services, including disabled
ones, plus shared `instance/`, `.env` and configured TLS files. Root `backup.bak`
remains in place unless `--dodostack` requires moving it out of the installation.
It removes accounts, databases, media, keys and configuration, including configured
external database/upload paths and SQLite sidecars. Other backup archives and
undeclared files outside those paths must be removed separately. With
`--dodostack`, all files inside the installation except preserved `.bak` files
are also removed. Declared path symlinks are rejected before deletion; links inside deleted directories are
removed without following them. A failure or interruption may leave a partial
wipe. Restarting a retained installation creates fresh stores and signing keys.

`--service ID` selects only the named installed service's manifest backup paths,
including its local `.env`, keys, media and configured external data paths. Disabled
services are supported. The service remains installed with its activation state
unchanged. Shared accounts, shared DodoMail messages, workspace configuration/TLS,
other services and `backup.bak` remain. Thus wiping DodoMail's declared local data
does not erase messages stored in the shared account database. Overlapping shared
or other-service destinations are rejected before deletion. `--service` cannot be
combined with `--dodostack`.

## DodoMail and calendar invitations

Owners can connect servers through **Administration → Server connections**
(`/admin/connections`). Open this page through the configured public HTTPS
workspace. On each server, add the other server's **workspace** hostname and
optional HTTPS port. Exchange the receive keys privately, paste the other
server's key and enable DodoMail on both sides. Each receive key is displayed
only when created; saved send keys are never displayed. Disable a connection
immediately to stop traffic, or revoke and replace a receive key if it leaks.
Pairing is limited to 50 servers and does not enable other integrations.

For local testing, use **two separate DodoStack directories with independent
`instance/` data and signing keys**. Install DodoMail in both. In each root `.env`,
set:

```dotenv
DODO_HOST=127.0.0.1
DODO_HTTPS=false
DODO_LOCALHOST_ENABLED=true
DODO_FEDERATION_LOCAL_TEST=true
DODO_PORT=8000
```

Use `DODO_PORT=8001` in the second directory. Start each instance from its own
root with `.venv/bin/python server.py`. Open `http://localhost:8000` and
`http://localhost:8001` in **separate browser profiles or different browsers**:
cookies for the same hostname are shared across ports, so two ordinary tabs in
one profile would overwrite each other's sign-in cookies.

On the first owner's **Server connections** page add `localhost:8001`; on the
second add `localhost:8000`. Exchange the receive keys and enable both sides.
All contacts on the connected server are now allowed automatically. Compose
messages to addresses such as `kaur@localhost:8001` or `mari@localhost:8000`,
matching the actual users' local DodoMail names. `kaur@dmail` still refers
only to the current instance.

`DODO_FEDERATION_LOCAL_TEST` defaults to `false` and requires a restart after
changes. It allows plain HTTP only for the exact `localhost` hostname, with
outbound connections pinned directly to `127.0.0.1`. Incoming HTTP transport
and local owner pairing require a loopback client and the matching workspace
Host and port. Other private IPs/hostnames remain blocked; public peers still
require verified HTTPS. Local and public peers cannot be paired together.
Keys, server permissions, ownership, CSRF, quotas and replay protection remain
active. The root setting is read before service dotenvs. Set it back to `false`
and restart when finished; saved local connections then stop working.

In DodoMail, **External servers** lists the connections enabled by the owner.
All users on those connected servers can exchange mail automatically; individual
contact approval is not required. Use a full address such as
`kaur@anotherdodostack.duckdns.org:8000`. `kaur@dmail` remains local.
Both owners must enable the connection. Disabling it blocks new external mail.
Support and announcements remain local. The connection screen shows which
address domain to use; use the workspace hostname rather than the DodoMail
service subdomain. Existing saved contact approvals are retained as legacy data
but no longer control delivery.

External mail has persistent limits in each direction: 5 messages/minute and
100/day per sender, 30/minute per peer, 100/day per recipient, and 120/minute or
2,000/day server-wide. Windows use UTC minute/day boundaries. Each user can
store 1,000 external messages, with subjects up to 200
characters and bodies up to 12,000. Permanent deletion from Sent or Trash frees
the storage allowance and clears the content; a small delivery receipt remains
for up to seven days, until the next accepted external delivery. Failed or
interrupted sends can be retried from Sent (wait 30 seconds for an interrupted
send); retries retain the message ID to avoid duplicate delivery. Retry within
seven days; older messages must be composed again. Sending is synchronous with
four concurrent outbound slots and bounded network I/O; no background delivery
worker runs. DNS resolution uses the operating system resolver.

Outside the explicit localhost test mode, the versioned workspace endpoint
`/_federation/v1/mail` uses HTTPS with certificate verification and separate directional bearer credentials. Connections use checked
public IP addresses and do not follow redirects. Reverse proxies must forward
Authorization and preserve Host. A custom port such as 8000 must itself provide
HTTPS. This is server-to-server transport encryption; both server owners can
access mail stored on their servers. A trusted remote server can assert its own
users' identities. All users on a connected server may send mail within the
limits. Disable the connection if that server sends unwanted messages.
Backups of the shared account database include connection credentials and must
remain private.

The pairing tables and owner controls live in `dodo/federation.py` and
`dodo/federation_ui.py`, separately from DodoMail's UI. Only the mail capability
is implemented. Future integrations must add their own versioned endpoints,
explicit capability permissions, validation and quotas; pairing alone must
never grant access to accounts, source, files or administration.

Use **Compose** to send plain-text mail to up to five recipients, separated by commas, semicolons or whitespace. Local and connected-server addresses can be mixed; repeated addresses receive one copy. Each recipient gets a private separate copy and each external delivery counts against the existing quotas. Invalid addresses or unavailable connections stop validation before sending. If a limit interrupts a batch, completed deliveries remain in Sent and only unsent addresses remain in the form. Unconfirmed external deliveries are retried individually from Sent rather than resubmitting the batch. **Sent** shows your outgoing mail. Open a personal message to reply or forward it. Send questions to `support@dmail`. Administrators can read and reply to those messages from the workspace’s **Support** tab.

DodoMail also receives plain-text updates from DodoStack services. From an
authenticated `WebApplication` handler, import `deliver` from `dodo.mail` and call
`deliver(request, recipient_id, subject, body)`. Do not import or start the optional
DodoMail application to send a message. The sending service and DodoMail must be
active. The sender comes from the server's service routing context and is
authenticated with a shared service assertion. Use an approved recipient's shared
account ID, a nonblank subject of at most 200 characters and a nonblank body of
at most 4,000 characters.

To invite someone, open an event you own in Dodo Calender and enter their username or DodoMail address under **Sharing**. They can accept or decline from their inbox. Accepted events appear in their calendar alongside events added through sharing links.

## Add a service and admin tab

Create a Python app module in `services/<package>/` and add `service.json` in
that directory. At startup, DodoStack scans immediate subdirectories and loads
active services. Directories without a manifest are ignored; disabled service
applications and their dotenv files are not loaded. Invalid manifests and
duplicate service IDs or CLI commands stop startup with the manifest path in the
error. A failure during a marked application's import/validation or `bind_host`
startup instead lets the supervisor disable that package and retry in a fresh
worker, preserving source and data. Check `error_logs/server.log` and
`error_logs/supervisor.log`, fix the service, then enable it in Service Store.
Unrelated startup failures and later request errors do not disable services.
Restart after adding, removing or changing a service; no central service list
needs editing.

For `services/example/app.py`, use a manifest such as:

```json
{
  "id": "example",
  "name": "Example",
  "description": "A short description for the workspace and Doodle.",
  "entrypoint": "app:app",
  "logo": "static/logo.png",
  "search_aliases": ["example service"],
  "admin_label": "Example",
  "order": 100,
  "backup": {
    "description": "User records and local configuration.",
    "paths": [
      {"path": "/instance", "kind": "directory"},
      {"path": "/.env", "kind": "file"}
    ]
  }
}
```

`id` is the service's lowercase hostname label and permission key, at most 63
characters and beginning/ending with a letter or digit. `stack`, `accounts`,
`updates`, `servicestore`, `environment`, `connections` and `setup-wizard` are
reserved. `entrypoint` is `module:attribute` relative to the service package; for
example, `server:app` loads `services.example.server.app`. The PNG logo path is
relative to the service directory. Names, descriptions, logos, Doodle search aliases
and admin permission labels are read from these files. `search_aliases` defaults
to an empty list and `order` to 100; equal orders sort by ID. Omit `admin_label`
for services without administration. Existing account permissions keep their service IDs.

Use `Application` in `dodo/framework.py` for simple request handlers or `WebApplication` in `dodo/web.py` for templates, JSON, forms, and streaming.

```python
from dodo.web import WebApplication, admin_only, render_template

app = WebApplication(__name__)

@app.get("/management")
@admin_only
def management():
    return render_template("management.html")

app.admin_tab("Example", "/management", endpoints=("management",))
```

The tab and its routes appear automatically under `/admin/<service>` on the main
server. Add admin actions to `endpoints` or use `prefixes=("admin.",)` for a whole
admin blueprint. Use `assets` for explicitly allowed read-only dependencies such as
stylesheets and media previews. Use `url_for()` for links and form actions, and
include `{{ admin_navigation }}` in the service's admin template to show the shared
tabs. `admin_only` requires the workspace admin mount and the current service's
permission. For privileged handlers on the service hostname, check
`can_admin(request.shared_user, request.service)` from `dodo.auth`; global
`is_admin` is insufficient. Register `on_service=True` only when those admin
endpoints should also be reachable on the service hostname; it does not relax
`admin_only`'s workspace-mount requirement. Require CSRF for mutations on either
host.

Protect private service handlers with `require_login` and scope records to the
shared account ID. An optional service profile loader must preserve this ownership
boundary. `Identity.issue_assertion()` and `verify_assertion()` are available for
short-lived, service-scoped calls.

Services can also declare local CLI commands in their manifest. For example, DodoTV declares `"commands": {"seed-tv-demo": {"handler": "app.demo:seed_demo_command", "help": "Generate the Dodo TV demo catalog"}}`. The server imports and calls the zero-argument handler inside the service's app context when available, and prints its return value if present. `set-admin` and `set-owner` remain reserved workspace commands.

### Bundled subservices

A package can include up to 32 subservices in its root manifest:

```json
"subservices": [
  {
    "id": "example-chat",
    "name": "Example Chat",
    "description": "A focused chat view of Example.",
    "logo": "static/chat.png",
    "search_aliases": ["chat"],
    "order": 51
  }
]
```

Each subservice has its own globally unique lowercase service ID, hostname,
workspace card, logo, search aliases and service-scoped sign-in session. Its PNG
and optional `entrypoint` are resolved inside the parent package; omitted
`entrypoint` uses the parent's app and omitted `order` uses the parent's order + 1.
A shared WebApplication selects its view using `request.service`. An independent
app may be declared with e.g. `"entrypoint": "chat:app"` in the same package.

Subservices share the parent's installation, source, dependencies, configuration,
backup, activation, visibility and admin permission. Install/update/remove and data
commands target the parent; disabling the parent removes all its service routes.
Subservices cannot declare nested subservices, commands, backups or separate admin
settings. Shared app objects bind to the host only once under the parent and reuse
its administration tab; a startup failure in a child disables the entire package.
Services remain responsible for record ownership and CSRF checks on each host.
`discover_services()` returns packages for lifecycle/data operations; pass
`include_subservices=True` to expand their views. `configured_services()` and
`active_services()` expand them by default for runtime routing and visibility.

DodoBook bundles `dodoyap`, a light chat view of its existing profiles, friends,
groups and messages with no feed. It uses `dodoyap.<service-domain>` and requires
the corresponding DNS/proxy hostname alongside DodoBook.

### Updating an installed service

An owner can use **Update** on an installed card after **Check for updates** reports
a changed version. The CSRF-protected update pins the reviewed built-in fingerprint
or Git commit, stages and validates source, enters maintenance, drains requests,
installs changed requirements and restarts. Git publishers outside the current trust
list require the same explicit warning acknowledgment as a new installation.

Updates preserve activation settings, configuration, databases, uploads and all
declared data roots. Existing backup path/kind/environment mappings must remain
compatible; location changes require a manual migration. Only previously managed
source files can be removed. Legacy untracked extras stay in place, and conflicts
with untracked files or detected local source edits stop the update for review.
Source changes made after the version check also stop it.

A source-write failure restores the files and version metadata already changed.
A dependency preflight failure ends maintenance without changing the environment.
An actual pip failure restarts the restored installation after cleanup and preserves
the error notice. An incomplete source rollback retains its `.service-install-update-*`
recovery directory and logs its name for trusted local recovery. Application startup
failures retain the supervisor maintenance page, as with workspace updates.

All Service Store form actions use POST/redirect/GET. Opening an action URL such as
`/admin/servicestore/toggle` with GET/HEAD returns to `/admin/servicestore` without
changing services. Validation/busy messages and publisher confirmations use a
short-lived signed HttpOnly cookie bound to the owner, so refresh never resubmits
a mutation or leaves the browser on a POST-only action page.

### Updating all ready services

Use **Update all** next to **Check for updates** to apply every ready update,
including disabled services. The ready count excludes services blocked by local
edits or missing update information; those remain visible for individual review.
The operation uses one maintenance pause, processes services in order and restarts
once after successful changes. Versions, source URLs, installed fingerprints and
publisher trust are bound to the reviewed batch; changed selections require review
again. Untrusted Git sources are listed together and require explicit acknowledgment.

Successful services immediately persist an **Up to date** result in memory and on
disk, so they disappear from **Updates** without another network check. Startup
also reconciles stale results left by older updaters with the installed version
metadata. A source/check failure preserves that service and continues the rest;
successful updates are retained. A dependency preflight failure continues to the next service. An actual pip failure
stops remaining work and restarts the restored installation; a rollback failure stops
remaining work and retains maintenance for repair. The final message lists failures and
services not attempted. Service data and activation settings are preserved.

### Passkeys and security keys

After installing `requirements.txt` and restarting DodoStack, open **Profile settings → Passkeys**. No API keys, OAuth application or external authentication server are needed. Choose a method, give it a name, enter your current password and confirm in your browser:

- **Device or password manager:** a discoverable passkey with fingerprint, face recognition or device PIN verification. The browser offers compatible device and password-manager providers; no provider credentials are configured in DodoStack.
- **Phone or tablet:** the browser is asked to offer another device, usually through its QR-code flow. Availability depends on browser, operating system and provider support; Bluetooth/proximity checks and internet access may be needed. DodoStack does not create its own QR authentication protocol.
- **Physical security key:** USB/NFC FIDO authenticators, including older U2F keys. For Flipper Zero, close qFlipper, connect USB, open **U2F**, then confirm with **OK**. U2F keys use the account-first flow and are not discoverable passkeys. Modern FIDO2 security keys can also be chosen from the general passkey option if they support resident credentials and user verification.

Use a WebAuthn-capable browser over HTTPS, or localhost for local development. Keep using the same workspace hostname; a key registered at localhost is separate from one registered at a public hostname. Provider availability and sync depend on your device/provider configuration.

On the sign-in page choose **Sign in with passkey**. Discoverable passkeys can select the account in the browser without entering an identifier. For older U2F keys, first enter your username, email address or DodoMail address. With **2FA enabled**, use the password sign-in form first and then confirm with any registered passkey or security key. Neither key-only flow bypasses 2FA.

The settings list lets you rename or remove credentials and shows their last recorded use. Old keys remain usable after the additive migration. Register a spare method before enabling 2FA: losing all registered methods prevents a fresh sign-in, and resetting the password does not disable 2FA. When removing the last credential for the current address with 2FA on, the button explicitly reads **Remove and turn off 2FA**; confirming with your current password removes the credential and disables 2FA atomically. Add another method first if you want to keep 2FA enabled.

DodoStack stores public verification material and metadata in the shared account database; these are covered by normal offline backups. Biometrics are not sent to DodoStack. Private keys remain with the authenticator or chosen passkey provider. Synced passkeys use signed backup flags and user verification; their counters need not be shared between copies. Device-bound keys retain strict counter checks.

Other possible additions without hosted API keys are TOTP authenticator codes and one-use recovery codes; these are not currently implemented. SMS/email OTP and social sign-in would need delivery infrastructure or an OAuth client setup.

### Service regression locations

Host-maintained service tests live in `checks/`, so installing a service does not
ship its test suite. DodoTV upload, viewing and converter checks are
`checks.test_dodotv_uploads`, `checks.test_dodotv_viewing` and
`checks.test_dodotv_converter`; its browser checks run with
`node --test checks/test_dodotv_subtitle_timing.cjs checks/test_dodotv_processing_progress.cjs`.
Optional installed-service suites run with
`.venv/bin/python -m unittest checks.test_installed_services -v` against filtered
temporary copies. Missing services and Dodolingo's optional pytest dependency are
reported as skips; independent upstream repositories retain their own tests.
