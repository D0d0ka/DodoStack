# Architecture and maintenance contract

`app.py` registers only workspace-admin routes and same-origin local assets.
`bind_host` is called by the host after identities and routes exist. It supplies
the workspace source root, UpdateManager, AccountStore, actual service ID and a
trusted local-source publication callback. Importing the application performs no
database, network or worker-thread work. Host binding initializes/migrates the
service store and marks unfinished work interrupted.

- `models.py`: lazy SQLiteStore migrations, owned records, server credentials.
- `copilot_auth.py`: standard GitHub device authorization, account/session-bound
  durable flows, server-only device/token secrets and enforced polling intervals.
  The additive schemas v2/v3 preserve existing projects, connections and history.
  Connection removal clears credentials and authorization, cancels pending
  reconnections and retains a hidden credential-free row for historical job
  references. Unfinished jobs block removal; engine/device-login locks and a
  pre-enqueue connection check prevent removal/start/reconnect races.
- `filesystem.py`: bounded descriptor-relative source access, source inventory.
- `providers.py`: canonical history conversion, official HTTP streaming APIs and
  managed SDK local-tool bridge. No provider owns a host filesystem.
  OpenRouter/GroqCloud use Chat Completions, including fragmented tool calls and
  server-side reasoning continuity. OpenCode Zen selects a fixed official native
  API path from catalog protocol metadata; that protocol is pinned in the run's
  capabilities and retained through explicit capability verification/resume.
- `tools.py`: declared schemas, validation, read/write/asset/check actions.
  `validate_project` reuses publication's manifest/Python/Jinja static checks
  without importing generated code or needing a container. Denied source reads
  block this whole-project scan too. Runtime verification still uses the sandbox.
  Recursive bounded schemas support batch reads, source slices, exact replacements
  and HTTP case arrays. Read aliases share canonical target guards; every
  execution recipe shares the existing whole-check denial guard. Large source
  results use explicit offsets; any other oversized result becomes a valid JSON
  truncation envelope, never a sliced/incomplete JSON document.
- `quality.py`: AST/Jinja source audit for conventional package layouts, missing
  dependencies/references and completion warnings. It never imports project code.
- `sandbox.py`: unprivileged disposable copies in a networkless container.
  Fixed recipes copy trusted `check_runner.py` and bounded JSON configuration
  beside the source snapshot. Model values remain data files, outside shell
  command interpolation. Runtime recipes keep the ordinary approval/cancellation
  path and 90-second limit. Reports cannot pass when their process fails or the
  final report is missing. `check_runner.py` runs unittest/Node/handler probes;
  it never starts a host listener. Handler smoke checks seed temporary accounts,
  use real shared identities with separate fixture clients, StrictUndefined and
  explicit response assertions. Fresh checks never reuse mutable runtime data.
- `engine.py`: durable agent loop, approvals, answers, pause/resume and revocation.
- `static/studio.js`: escaped DOM rendering, event cursors, decisions, heartbeat
  and selection references. No credentials in persistent browser storage.
  Provider templates always start a new connection; editing is explicit. Model
  selections are kept separately by connection, and refreshing the provider list
  does not replace an in-progress custom endpoint.

## Durable state

Projects belong to shared account IDs; chats belong to projects. Connections also
belong to accounts and are selected per run. Runs retain model, capabilities,
session revision and approval policy. Canonical messages include native function
references and tool responses. Events are ordered by database IDs; the client
uses `after` cursors, bounded batches and a separate CSRF POST heartbeat.

Run states are queued → running ↔ waiting → done/failed/cancelled, with cooperative
pausing/cancelling intermediates. Paused and interrupted jobs require explicit
resume. Calls are pending → approved/denied/answered → executing → complete.
Restarted executing calls become uncertain. Mutations never replay from uncertain
state. Tool output and completed-call status are committed together; partial model
streams never create calls. Questions use the same persistent pending records.

Limits: 200 projects/account, 200 chats/project, 100 connections/account,
100 attachments/chat, 8 selected attachments/turn, 512 KiB/source file, 3,000 source
files/tree, 40 MiB/source snapshot/export, 500 messages/conversation, 6 MiB/context,
8 native calls/HTTP model turn, 60 model turns/execution (Copilot: one SDK user
send, up to 240 local actions), 45 minutes/job and a
five-minute browser heartbeat timeout. Limits stop work with actionable errors;
history is never silently truncated across a function-call boundary.

## Host changes

`Service.admin_only` is an optional strict boolean requiring `admin_label`. It
removes a service's public dashboard card and service hostname. WebApplication's existing admin mount
and the service's before-request guard enforce access; this flag alone does not
protect handlers. Other manifests keep the previous default.

`UpdateManager.interactive_operation(service, account_id, job_id)` acquires the
existing nonblocking operation lock, enables maintenance, drains active normal
requests and yields to the worker. The HTTP host checks workspace host, exact
service admin path, approved current account/session, service permission and terms
on every exception request. Only that account may reach those control routes and
the two shared menu/navigation styles. Other traffic receives the existing HTML
or JSON 503 maintenance response. Bypass requests are not counted in draining.
The context releases maintenance and lock on completion/error. Store restart and
dependency-repair maintenance remain separate exclusive operations.

`ServiceStore.start_local_source(directory, reviewed_hash, installed_hash)` is a
trusted server callback, not a free-path HTTP endpoint. It only accepts project
source inside an installed service directory, verifies hashes and delegates to
the existing install/update worker. `local` provenance records a fixed source
label and hash, never private project installation paths. Local-source upgrades
are explicitly reviewed publications; hourly Store checks report their manual
update source rather than pretending there is an upstream Git repository.

## Extending this service

Append migrations; keep transaction ownership in SQLiteStore. Add tools through
the schema registry, enforce their permissions in Python and test denial/replay
semantics. Add providers by converting canonical messages to official protocols,
preserving tool IDs, image capability checks and required signature data. Return
classified errors; never log raw SDK/HTTP exception text, headers or responses.
Recheck official provider documentation when changing adapters and update the
provider guide and fixtures together. Test new routes on the workspace admin
mount with signed-out, ordinary, delegated-admin and different-owner accounts.

Approval policies are `mutations` (default: reads automatically, writes/checks
confirmed), `all` (every action confirmed), and `auto` (tools automatically,
questions still answered explicitly). All policies retain sandbox, denial,
authorization and host-change restrictions. The CSRF/owner-bound
`POST /api/runs/<id>/approve-pending` accepts an explicit snapshot of at most
8 unique call IDs. One transaction rejects stale, denied, foreign or question
IDs before approving any call and recording its decision event. It grants no
permission to future requests. Pending decisions and run controls live in the
composer dock, outside its form, so they remain visible while the thread scrolls.

- `copilot_runtime.py` provisions the pinned official SDK runtime, limits helpers,
  bounds IPC, scrubs environment and terminates on cancellation. It never gives
  the runtime host-process privileges. `copilot_worker.py` runs SDK empty mode
  with explicit per-account authentication and rejecting native permissions.
  Only declared custom tools are enabled: their handlers forward requests over
  a bounded JSON-lines pipe, never execute them. The parent records each request
  and processes it through the same approvals/questions/denials as HTTP tools.
  Results continue the live SDK turn without a new user send. Explicit resume
  starts a fresh SDK turn; failed inference is never automatically retried.
- `copilot_isolation.py` applies Seatbelt/Landlock; `copilot_proxy.py` is the
  authenticated, public-DNS-checked Copilot-only network broker. The helper has
  read-only runtime/dependency access and a disposable writable directory. No
  project source or live data is mounted/readable. First-login model discovery
  triggers automatic preparation; the ordinary approval engine owns all actions.
