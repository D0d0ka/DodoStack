# Agent boundary and approvals

The model is an untrusted proposer. Its system prompt explains policy, but Python
tools and operating-system isolation enforce the boundary. All admin endpoints
require a current approved shared identity with the service permission; records
are additionally account-scoped. Every browser mutation requires CSRF. Owner-only
publication is checked again server-side, independently of visible buttons.

## Files and execution

Project IDs map to fixed private directories under this service's `instance/`.
Agent paths must be normalized relative paths with allowed source/asset types.
Runtime/hidden/credential paths are excluded. Reads/writes traverse directories
using descriptor-relative opens and `O_NOFOLLOW`; nonregular files, symbolic links
and hard-linked files are rejected. Source size, result size and file count are
bounded. Writes use temporary files, fsync, atomic replacement and the expected
SHA-256 revision. The source inventory excludes manifest-declared service data,
databases, uploads, environment files, private keys, caches and Git metadata.

This is a source inventory, not semantic secret detection for arbitrary code.
Do not embed secrets in source. Configured provider credentials are redacted from
prompts, tool results, persisted events and browser output. Streaming retains a
credential-length tail before emitting text, protecting keys split across chunks.
The agent has no tool for credential/configuration access. Credentials are local
0600 files in a 0700 directory, not browser storage or environment variables.

Arbitrary code only runs in an unprivileged container with copied, filtered
source. It receives no live host mounts or environment and no network or container
socket. The project copy and temporary directories are disposable. Host shell
execution, install commands, dependency downloads and filesystem privileges are
not exposed. This depends on a trusted, patched container engine and provisioned
image; it is not a claim of absolute security against kernel/runtime exploits.
Without the engine/image, command execution is unavailable. CPU, RAM, processes,
open files, per-file size, temporary storage, execution time and output are capped.
Cancellation explicitly removes the container before releasing maintenance.

Managed Copilot uses an OS-restricted disposable helper (macOS Seatbelt or Linux
Landlock ABI 4+), not an unrestricted SDK inside the host. It cannot read host
source/runtime data or inherit host credentials. Only its explicit account token
crosses stdin. A per-helper authenticated broker allows only documented Copilot
API/auth hosts, checks public DNS addresses and never logs tunnel contents.
Built-in SDK tools, repository/host hooks, skills, discovery, MCP and ambient
login are disabled. The exact custom-tool allowlist forwards complete requests
over bounded JSON-lines IPC to the same local authorization/approval engine.
The helper receives only the result of an authorized local action. SDK permission
skipping for these forwarding tools never bypasses the host's approval policy.
The parent serializes actions, rejects duplicate IDs and terminates the helper on
cancellation or malformed protocol data. No model text is interpreted as actions.
There is no unrestricted fallback when isolation is unavailable. See provider
docs for platform limits; this is not protection against kernel/runtime exploits.

## Approval, interruption and concurrency

Default: Changes & checks requires approval for mutations and checks. Filtered read-only actions can be
automatic. Writes, deletes, copies and checks always need approval. Tool names,
argument types, allowed properties and source revisions are validated before
execution. Decisions apply once to a durable call ID and immutable arguments.
Duplicate decisions fail. A denied mutation blocks its target path across mutation
tools for the rest of the job; denied checks block all check commands in that job.
Case/Unicode aliases and path traversal cannot rename a denied target. Denied
source reads are also excluded from searches; checks are unavailable for the
remainder of that job because they could indirectly read the denied source.
Batch reads and slices retain the same canonical per-file guards. A denied batch
blocks its targets through single-file aliases too. Exact replacements share the
write/delete guard and reject stale/ambiguous matches before writing. Audits and
all check recipes refuse to run after any source-read denial; changing recipe
names or commands cannot bypass a denied check. Static scans never import apps.
Runtime recipes run only inside the existing source-copy container. Their JSON
configuration is a bounded read-only input file, never interpolated into shell
commands; no new network, dependency-install or host-execution capability exists.
A new job is a new explicit
user authorization, not an automatic retry.

Only one agent worker exists per service process; project/job checks also prevent
simultaneous work in separate conversations of one project. The shared host
operation lock serializes agents with installs, updates and environment changes.
Admin file/settings changes and publication require an idle project. File revision
checks reject stale edits. Background checkpoints recheck account permission,
approval, terms and session revision, including after a human approval.

Job state, messages, calls, decisions and events are durable. No in-memory event
cursor is required to recover a page. Restart marks unfinished jobs interrupted,
resets unused approvals and marks executing actions uncertain. A potentially
completed action is never replayed automatically; review files, cancel and start
a new job. Pause/cancel is cooperative with bounded provider/command waits. Lost
browser heartbeats pause after five minutes. Process-local maintenance leases
disappear when a worker dies; normal startup maintenance belongs to the supervisor.

## Publication boundary

Export does not execute source. Only an approved owner can publish after explicit
review of complete source and dependencies. A preview is bounded; use the full
export when needed. Both project and installed-source hashes are pinned and
revalidated. Store rejects manifest/command/destination conflicts, links, invalid
Python and changes to existing declared data mappings. It reuses existing
maintenance, dependency, source rollback and restart handling. A pip failure may
require trusted environment repair and intentionally retains maintenance.

After publication, a service is trusted host code with ordinary DodoStack service
privileges. Owner approval is the intentional crossing of that boundary. The
development agent cannot itself publish, invoke pip, modify the host or widen
its sandbox. Backups contain credentials and personal development history; protect
them accordingly and use the standard offline backup/restore procedure.
