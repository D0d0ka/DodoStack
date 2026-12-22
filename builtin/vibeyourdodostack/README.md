# VibeYourDodoStack

An administrator-only DodoStack workshop for creating service projects with a
supervised AI agent. Each private project has a shared source tree, project
instructions, multiple conversations, attachments and durable job history.

## Service Store guide

Install this bundled service through **Admin → Service Store** as a workspace owner, then open it from the workspace or its administration tab. Use **Read guide** on its store card to view this README before installation. After installation, the guide shows the installed version, including while the service is disabled.

Owners can expand **Visibility** to choose **All members** or **Admins only**. The latter permits owners and administrators explicitly granted this service's permission. Save to apply the choice through a workspace restart. Service visibility and permissions for individual records or administrative actions are separate checks.

Configuration and personal data belong in the installed `services/` copy. Install updates through Service Store so declared data paths are preserved; editing bundled source alone does not update a running installation.

## Using the service

Providers: OpenAI, Anthropic, Google Gemini, OpenRouter, GroqCloud, OpenCode Zen
(Console), local/cloud Ollama and GitHub Copilot. Configure and test each
connection in **AI connections**; see [provider setup](docs/providers.md).

## Install

This directory is bundled service source, available in **Admin → Service Store**.
Install **VibeYourDodoStack** there as an approved owner. The
host discovers installed services only in `services/`. The accompanying host
changes add `admin_only` manifests, exclusive interactive maintenance leases,
an optional `bind_host` integration and reviewed local-source publication.
Use this version of the host or a later compatible version.

For a manual installation from the DodoStack root, with the workspace stopped:

```sh
# The destination must not already contain an installation or personal data.
test ! -e services/vibeyourdodostack && mkdir -p services && cp -R builtin/vibeyourdodostack services/vibeyourdodostack
.venv/bin/python server.py
```

Do not copy a populated `instance/`, `.env` or caches between installations.
For distribution, use this directory as the root of an HTTPS Git repository;
owners can install that repository through Service Store. Service Store installs the service requirements, including the official Copilot
SDK. Copilot prepares its matching isolated runtime automatically on first use; see
[provider setup](docs/providers.md).

Open **Admin → VibeYourDodoStack** at `/admin/vibeyourdodostack/studio`. Owners
already have access. Other approved administrators need the manifest's
VibeYourDodoStack development permission. There is no service homepage or public
workspace card. All project data, connections and jobs are additionally scoped
to the initiating shared account, including between owners.

## Use

The studio uses an OpenCode-inspired dark workspace: collapsible projects and
conversations on the left, a scrolling conversation in the center, a docked
composer with model controls, and a source editor on the right. On mobile the
sidebar and source editor open as panels. The top **Workspace** menu keeps
DodoStack administration links accessible. **Model capabilities** expands the
selected model’s details; required capability confirmations stay visible.

1. Open **AI connections**, choose a provider template, save a credential and
   use its **Edit → Test & list models** action. Templates fill the name, official
   endpoint and authentication guidance; private keys remain yours to supply.
   Every save from a template creates another connection. Existing providers stay
   in **Saved connections** and in the conversation picker. Use **Edit** to change
   a saved connection, or **New connection** to add another account/provider.
   This checks model discovery without an inference request.
   Copilot also offers **Connect with GitHub**: open the verification link, enter
   the displayed one-time code and authorize your OAuth app. Model discovery and
   secure runtime preparation then start automatically. No manual SDK/runtime
   setup is needed on supported macOS/Linux hosts. See the provider guide for
   one-time Client ID setup; no API token is copied into the browser.
   To remove a saved connection, choose **Remove** on its card and confirm. Its
   saved credential and pending GitHub reconnections are removed; projects,
   conversations and completed job history remain. Finish or cancel unfinished
   jobs using the connection first. Removal does not revoke a key at its provider.
2. Create a project from the DodoStack template (a bundled starter is used if the
   optional template submodule is absent), or copy an installed service's
   source. Live databases, configuration and media are excluded. Copying is not
   editing the running installation.
3. Add project instructions and a conversation. Choose a connection, press
   **Load models**, then select a model from its dropdown and an approval policy.
   **Refresh** updates the model list without an inference request; cached lists
   and the last model selected for each connection remain available. Unknown model capabilities require explicit verification;
   unsupported image inputs are rejected rather than silently discarded.
4. Describe the change and optionally attach files. Supported images are decoded,
   resized and normalized to PNG, removing source metadata; code, Markdown, JSON,
   CSV, SVG and other supported UTF-8 text can be attached. Upload input is at
   most 4 MiB and stored attachments at most 512 KiB by default (configurable below).
   Project source files remain limited to 512 KiB. Select the files
   to make available with each message. Files stay in private `instance/context/`
   storage; only metadata is added to the prompt, never complete text/image payloads.
   The agent reads or searches bounded text excerpts on demand, so a large HTML
   file need not fit into the initial model context. Images expose metadata and
   can be copied into the app; they are not automatically sent for vision input.
   Older attachments remain readable from legacy storage.
5. Start building. Other users see the host's maintenance page while the agent is
   active. Only your account can access this service's control routes through the
   maintenance exception. Even you cannot use unrelated workspace/service routes
   during this lease. The agent waits for approvals and answers in this page.
   Copilot uses one SDK user send for the entire job: tool calls and your
   approval/answer responses continue that turn. It no longer sends a new
   Copilot prompt for each file read or edit. Actual billing depends on GitHub's
   plan/model policy; this does not guarantee one billable unit. The agent is
   instructed to finish routes, templates, assets and verification in that run.
6. **Changes & checks** is the default: filtered source reads run automatically,
   while writes/deletes, asset copies and checks wait for approval. **Every action**
   also asks before reads. **Approve all actions** automatically permits tools
   within the same project sandbox; questions still wait for an answer.
   Approval/denial controls and questions appear immediately above the composer,
   with expandable arguments and change previews. **Approve all shown** approves
   only the displayed tool requests, atomically; it leaves questions, denied
   requests and future requests untouched. A denied target stays blocked for the
   rest of that job, including retries with different content or mutation tools.
   The prompt grows as you type. Use Ctrl/⌘+Enter to send, Enter for a new line,
   and draft the next message while the current job is active. Drafts are not sent
   until you explicitly submit them after the job finishes.
7. Pause/cancel as needed. Pause releases maintenance once the current operation
   reaches a checkpoint. Resume is explicit and rechecks authorization. A job
   unattended for five minutes pauses automatically. Maximum job duration is
   45 minutes and 60 model turns per execution. Provider read timeouts bound
   cancellation delays; no partial tool call from an incomplete stream executes.
8. Inspect/edit source while the project is idle, export a source ZIP, or, as an
   approved owner, choose **Review & publish**. Publication pins both project and
   installed-source fingerprints, shows source changes/dependencies, and requires
   explicit acknowledgement. Review/publication first rejects nested service
   manifests and invalid Python/Jinja syntax without executing the application.
   The project root is the service package; write app.py, templates/ and static/
   there, not under services/<name>/. This static check does not establish that
   runtime imports, database queries or downloads work. The host validates, drains, installs dependencies,
   installs/updates source and restarts through Service Store. Existing declared
   service data and disabled state are preserved; source updates use its rollback
   journal. Review the *complete* exported source if a diff exceeds the display
   limit. Published code and dependencies run with host privileges: the development
   sandbox does not turn a published service into an isolated application.

On reload, the selected project/conversation is restored from browser
sessionStorage (references only). Work, approvals and events remain in SQLite.
On server restart, unfinished work becomes interrupted and never auto-replays.
An action with an uncertain crash outcome requires file review, cancellation and
a new job. No network request is made just by importing this app.

## Isolated checks

The agent can use these tools within the same job:

| Tool | Purpose |
| --- | --- |
| `read_files`, `read_file_slice` | Read related files together and continue bounded excerpts with whole-file revisions. |
| `replace_text` | Apply one unambiguous literal replacement with a reviewed revision and diff. |
| `validate_project`, `audit_project` | Check manifests/syntax, missing local imports/templates/assets, Dodo API names, template context and starter leftovers without executing the app. |
| `check_environment` | Check whether the configured container engine/image is available. |
| `run_tests` | Discover/run unittest tests; zero tests and all-skipped runs fail. |
| `check_javascript` | Run Node syntax checks on project JavaScript without executing scripts. |
| `smoke_test` | Exercise ordered service-handler requests with guest/two member/owner fixtures, CSRF, status/header/text assertions, strict template context and local asset checks. |
| `run_checks` | Run custom test commands in the same disposable container. |

For `smoke_test`, provide up to twelve cases. Each requires `method`, `path`,
`actor` (`guest`, `member`, `other`, `owner`) and expected `status`. Optional
`data`, `csrf` (`valid`, `missing`, `invalid`), `contains`, `excludes` and exact
`headers` assertions cover a complete create/read/account-isolation flow. State
and each actor's separate cookie jar last for that single tool call. Templates
use StrictUndefined to expose missing context. This recipe supports
`dodo.web.WebApplication` service handlers; it does not exercise host sign-in
tickets, host binding hooks, external downloads or browser rendering. Test those
separately where applicable. Static audit warnings can reflect dynamic code and
must be investigated rather than treated as runtime proof.

Generated code never executes on the host. `run_checks` needs a running Docker or
Podman engine and a pre-provisioned local image. There is no host fallback and
the application never pulls images or downloads dependencies automatically.
Provision images yourself, for example:

```sh
docker pull python:3.13-slim
```

An image with DodoStack and service dependencies installed is needed for
integration tests and `smoke_test`. JavaScript checking also needs Node in that
image; FFmpeg-dependent tests need FFmpeg there.
Build one yourself using the host requirements, then select it with
`VIBE_CHECK_IMAGE`. Prefer a pinned image digest for reproducibility. The default
image only includes Python and its standard library.

Configure these optional values in the installed service's `.env`, then restart:

```dotenv
VIBE_CONTAINER_ENGINE=docker
VIBE_CHECK_IMAGE=python:3.13-slim
VIBE_MAX_UPLOAD_MB=4
VIBE_MAX_ATTACHMENT_KB=512
VIBE_MAX_ATTACHMENTS=100
# Additional exact Ollama API roots, comma-separated; never include credentials.
VIBE_OLLAMA_ENDPOINTS=http://192.168.1.20:11434/api
```

Attachment limits accept non-negative integers; `0` disables the respective
limit. Upload MB and stored-attachment KB use MiB/KiB (1024-based). For example,
`VIBE_MAX_UPLOAD_MB=20` and `VIBE_MAX_ATTACHMENT_KB=20480` allow 20 MiB files;
set all three values to `0` to remove upload size, stored size and conversation
attachment-count limits. The HTTP request allowance follows the upload limit
with 1 MiB for multipart overhead. Reverse proxies may impose their own limits.
Image validation/resizing, project source limits and model/context limits still
apply; raising attachment limits does not raise those limits. Unlimited uploads
can consume available memory and disk space.

Checks receive disposable source copies, a read-only container root, a writable
temporary project, no network, no host environment/credentials, no Docker socket,
and bounded CPU, RAM, process count, output, disk usage and duration (90 seconds).
File changes made inside checks are discarded. See [security](docs/security.md).

## Storage, backup and maintenance

`instance/vibe.sqlite3` stores project ownership, chats, messages, runs, tool
decisions and events. `instance/projects/<id>/service/` contains working source;
`instance/context/` contains normalized attachments (`instance/attachments/` is
supported for older files); `instance/credentials/`
contains randomly named mode-0600 provider credentials. The instance directory is
0700 and the primary database is 0600. These files are local secrets, not encrypted
at rest; restrict the host account and protect backups. No key is returned by
the HTTP API. This service does not put credentials in the process environment.

The manifest declares `instance/` and `.env` for normal offline DodoStack backup.
Stop all services before root backup, restore or `cleanup.py --apply`. The service
cleanup compacts SQLite without expiring projects, histories or attachments.
Deleting accounts does not reassign their service data because shared IDs are
non-reusable. Source stays outside Git only after activation under `services/`;
this portable source directory contains no personal data.

## Verification

From the DodoStack root:

```sh
.venv/bin/python -m unittest checks.test_vibeyourdodostack checks.test_copilot_managed checks.test_vibe_tools -v
node --check builtin/vibeyourdodostack/static/studio.js
.venv/bin/python -m unittest checks.test_service_discovery checks.test_updates checks.test_service_updates -v
```

Tests use temporary source/accounts and loopback HTTP/provider fixtures, not
personal stores or paid inference. Container execution is exercised separately
when an engine is available; the unavailable-engine path must remain fail-closed.
See [architecture](docs/architecture.md) for extension points and state semantics.

Projects and conversations have a delete button in the studio sidebar. Deletion
requires confirmation and unfinished jobs must be finished or cancelled first.
Deleting a conversation removes its messages, attachments and job history while
preserving the project's shared source. Deleting a project removes its source
and all conversations; published services remain installed. Only the selected
project's conversations are shown, including when switching projects quickly.

Studio selection regressions: `node --test checks/test_vibe_studio.cjs`.

## SVG artwork and live progress

The agent can build layered SVG artwork with `create_svg`, edit it with
`replace_text`, check it with `validate_svg`, and rasterize a reviewed revision
with `svg_to_png`. The supported subset includes shapes, paths, groups, text and
gradients. Scripts, external resources and CSS are rejected. Install service
requirements for the pinned resvg_py renderer; PNG output is bounded to 2048px
per side and the project file limit. Rendering uses a separate trusted process
with CPU and wall-clock limits, without passing server credentials.

Completed tool calls and assistant messages appear as expandable timeline rows
while a job runs. Click a row to inspect arguments/results. `report_progress`
lets the agent publish a concise completed planning/milestone summary during
long Copilot turns. These are progress summaries, not private reasoning traces.
Partial streaming chunks do not create rows.

SVG and PNG files saved, edited, copied or moved by the agent appear as inline
previews below their completed timeline row. SVG previews are rasterized on the
server, and all preview requests check project ownership and the saved revision.
If a file is subsequently changed or removed, its old preview is marked unavailable.
