# Providers and model capabilities

Reviewed against official documentation on 2026-12-18. Authentication, API access,
model IDs, SDKs and subscriptions can change; consult the links when updating this
adapter. Model lists come from live discovery, not a hard-coded list of releases.
Connection tests list models without generating text; starting a job makes
inference requests and can incur your provider's charges.

| Provider | API and authentication | Integration |
| --- | --- | --- |
| OpenAI | `https://api.openai.com/v1`, Bearer API key | Responses streaming, function calls, inline images and stateless encrypted reasoning continuity; `store=false` |
| Anthropic | `https://api.anthropic.com/v1`, `x-api-key` and API version header | Messages streaming, tool use/results and base64 images |
| Google Gemini | `https://generativelanguage.googleapis.com/v1beta`, `x-goog-api-key` | `streamGenerateContent`, function responses, inline images; preserves function-call thought signatures |
| OpenRouter | `https://openrouter.ai/api/v1`, Bearer OpenRouter API key | Chat Completions streaming, native function calls/images, catalog capability metadata and reasoning continuity |
| GroqCloud | `https://api.groq.com/openai/v1`, Bearer Groq API key | Chat Completions streaming and local function calls; vision depends on the selected model |
| OpenCode Zen / Console | `https://opencode.ai/inference`, Bearer OpenCode Console API key | `/v1/models` discovery; selects native Responses, Messages, Gemini or Chat Completions from model metadata |
| Ollama local | `http://127.0.0.1:11434/api`, usually no key | `/tags`, `/show`, `/chat`; model capability metadata and native tools/images |
| Ollama Cloud | `https://ollama.com/api`, Bearer Ollama API key | Same chat/tool protocol; available models and capabilities depend on the cloud account |
| GitHub Copilot | Automatically managed official Python SDK/runtime with OS isolation | One SDK user turn with pipe-backed local tools, approvals and results |

Cloud API endpoints are fixed. Ollama endpoints other than the two default
loopback spellings must be allowed exactly in `VIBE_OLLAMA_ENDPOINTS` by the host
operator. HTTP is intended for a trusted local connection; use HTTPS for remote
Ollama. Redirects, ambient proxies, `.netrc` and inherited authentication are not
used by HTTP adapters. Private endpoint configuration is explicit, never inferred
from an agent's requested URL. Models and streamed payloads have bounded sizes.

The model picker reports tools and image input separately. Ollama supplies
`/show` capabilities. OpenRouter reports `supported_parameters` and input
modalities; OpenCode reports tools, modalities and the native API family. Groq
uses the documented chat-model capabilities, with vision enabled only for
explicitly supported models. New/unreported models require verification.
Known general-purpose OpenAI/Gemini families and Claude
models use their documented family capabilities; unrecognized families remain
unreported. A capability label is not a successful inference test: model access
and actual request acceptance remain authoritative. Administrators may explicitly
verify an unreported model against its documentation. The UI never infers vision
from the fact that another model at that provider supports it.

Provider/model is fixed after a conversation's first job so native tool signatures
and reasoning history stay valid. Choose a fresh conversation to change models.
Binary document/audio/video parsing is not implemented. Attach
UTF-8 excerpts or a supported image; unsupported types are rejected clearly.

## OpenRouter, GroqCloud and OpenCode Zen

Save a separate connection for each account/key, then use **Test & list models**.
The test performs model discovery only. Available models and permissions depend
on the key. OpenRouter uses full `author/model` identifiers; Groq uses the exact
IDs returned by its catalog. Selected IDs beyond the picker's first 200 entries
can be entered manually and resolved through the full bounded catalog response.
Only ordinary function tools are supplied; their execution remains behind this
service's local approvals and sandbox. OpenRouter requests require endpoints
supporting the supplied parameters. Fragmented streaming calls are assembled
before execution; output-limit/error termination never executes partial calls.
Required OpenRouter reasoning details are retained server-side for subsequent
turns and omitted from browser conversation responses.

The OpenCode integration targets **Zen's hosted model API**, now documented as
OpenCode Console. Its current root is `/inference`; legacy `/zen/v1` URLs are
not configured. Use a Console personal/service-account API key with model-read
and inference access and sufficient credits. Free-tier chat models are restricted
to OpenCode clients and can return 403 here. The catalog's API family selects a
fixed official endpoint; catalog URLs never redirect credentials. The selected
protocol is pinned to each job, including resumed jobs. A model without supported
protocol metadata cannot start a job. OpenCode's local CLI is never launched.

## GitHub Copilot

### Connect through GitHub

**AI connections → GitHub Copilot template → Connect with GitHub** uses GitHub's
device authorization grant: a verification link, a short user code and polling
until GitHub confirms authorization. This is the same interaction pattern as
Hermes' Copilot sign-in. DodoStack uses the standard GitHub endpoints and your own
registered OAuth app rather than another application's client identity.

Create a GitHub OAuth app under **Settings → Developer settings → OAuth Apps**
and enable its device flow. Put its public Client ID in the connection's
**GitHub OAuth app settings**, or set this once in the installed service `.env`:

```dotenv
VIBE_COPILOT_OAUTH_CLIENT_ID=your-oauth-app-client-id
```

No client secret is needed for this device grant. The flow requests `read:user`,
binds to the initiating DodoStack account/session revision and requires CSRF on
begin/poll/cancel. The device secret and acquired token remain in server-side
0600 credential files; only the verification URL/code and fixed status reach the
browser. Polling observes GitHub's minimum interval and `slow_down`. Denial,
expiration, cancellation and revoked DodoStack authorization stop the flow. A
successful sign-in creates a new connection, or explicitly reconnects the selected
Copilot connection; it never replaces another provider.

GitHub token expiry is recorded. An expired token requires **Connect with GitHub**
again; automatic refresh-token rotation is not implemented. GitHub authorization
alone does not prove Copilot entitlement. After sign-in the service prepares the
official runtime automatically and discovers models using that same account token.

If the GitHub App user token is valid for GitHub but Copilot refuses it, check
the app's permissions and reauthorize it. Alternatively, create a personal
fine-grained token owned by your own GitHub account with the Copilot Requests
account permission, then choose **Use an existing token** in the connection.
Classic personal access tokens are unsupported by the Copilot SDK.

GitHub CLI OAuth tokens can also be pasted through **Use an existing token**.
First request Copilot authorization using
`gh auth refresh --hostname github.com --scopes copilot`, then obtain the token
using `gh auth token --hostname github.com` on your own computer. A valid GitHub
CLI login can still lack the Copilot scope.
GitHub can refuse Copilot authentication even when the scope is present and the
account has an active subscription. In that case check your GitHub Copilot CLI
feature policy, try a supported fine-grained token, or contact GitHub Support.
If the explicit SDK OAuth credential is rejected before inference, a fresh
isolated helper retries using its documented `COPILOT_GITHUB_TOKEN` route with
the same account token. It never reads the host's GitHub CLI configuration.
When a CLI-issued token expires, retrieve a fresh one and replace it in the
saved connection. An authentication failure after inference begins is not retried.

### Automatically managed inference

Install/update this service through Service Store. Its requirements include the
pinned official Copilot SDK; no separate pip command, CLI installation, container
or runtime address is required. After **Connect with GitHub**, model discovery
starts automatically. First use may take longer while the SDK downloads its
matching official GitHub release and verifies its SHA-256 release checksums.
The reusable, credential-free bundle is cached under
`instance/copilot-runtime/<sdk-version>/`. A failed/interrupted preparation can
be retried with **Load models**. Existing connections also use managed inference.
Legacy `VIBE_COPILOT_RUNTIME`/`VIBE_COPILOT_RUNTIME_TOKEN` settings are unused.

Each request starts a clean temporary helper. The runtime is loaded in that
helper, never inside the DodoStack server. macOS uses the built-in Seatbelt
sandbox; Linux requires Landlock ABI 4+ on x86-64/ARM64 (typically kernel 6.7+).
Other platforms fail closed; this version does not provide a Windows sandbox.
Only Python/SDK/system libraries, the read-only verified runtime cache and the
private disposable working directory are readable. Host source, databases,
configuration, other user directories and secrets are outside that allowlist.
Writes remain in the temporary directory. Limits bound time, output, file size,
open descriptors and concurrent helpers. Cancellation terminates the helper.

The helper has no direct public-network permission. It connects through a
per-request, authenticated local CONNECT broker restricted to GitHub Copilot's
documented API/authentication hosts on port 443. DNS answers must be public;
connections use the checked addresses. The OS permits the broker port only
(Seatbelt additionally restricts it to loopback). No arbitrary HTTP proxy,
credential fallback or inherited host environment is used. Runtime downloads
happen separately without tokens or conversation data.

The initiating account's token is supplied through a private stdin pipe and
explicit client/session authentication, with logged-in-user fallback disabled.
Model discovery and inference use that same identity. No credentials enter argv,
model prompts or diagnostics; temporary files are removed after the process ends.
The connection test discovers models without an inference request. GitHub's
subscription, organization policies and token support still determine access.

Sessions use SDK `mode='empty'` with an exact allowlist of custom, pipe-backed
DodoStack tools. Built-in shell/edit tools, skills, custom-instruction discovery
and MCP remain disabled, with rejecting native permissions. Custom tools skip
the SDK permission dialog because their parent-side execution still requires the
ordinary DodoStack validation, authorization, denial guards and local approvals.
Name collisions explicitly override built-ins with these forwarding handlers.
The helper never executes project actions or receives a project filesystem mount.

A job calls `send_and_wait` **once**. The SDK keeps the agent loop alive through
source reads, edits, questions, approvals and check results, up to 60 model turns
and 240 local actions. A bounded JSON-lines pipe forwards each complete tool
request to the host and its durable result back to that same SDK turn. There is
no new user prompt/session after each action and no one-action JSON response
schema. The final assistant text is a report, never a source of executable calls.
Malformed/duplicate calls fail before execution; cancellation kills the helper.
Already completed actions remain recorded if a later request/final response
fails. There is no automatic inference retry. Explicit resume starts a new SDK
turn with the saved history, pending approvals and normal uncertain-action guards.

This removes DodoStack's former prompt-per-file overhead. It is not a promise of
one billable unit or any fixed percentage: GitHub's current plan, model multiplier
and billing policy determine actual charges, and one SDK turn can contain several
model API calls. See [SDK usage and billing](https://docs.github.com/en/copilot/how-tos/copilot-sdk/features/usage-and-billing)
and the account's usage dashboard. No paid inference is made by the regressions.
The bridge supports text and supervised tools, **not image input**, even if a
Copilot model supports vision elsewhere. This appears in the capability UI.
SDK/runtime incompatibility, unavailable OS isolation or access failure is a real
error; there is no pretend Copilot response or silent provider fallback.

HTTP adapters retain Anthropic tool inputs supplied in the initial content block
as well as streamed JSON argument fragments. Gemini keeps the first candidate's
parts (including thought signatures) server-side and returns native function-call
IDs in function responses; alternate candidates cannot add actions to that turn.
Missing/duplicate tool IDs, malformed payloads and incomplete generation fail
before local action execution across all HTTP protocols.

## Official references

- [OpenAI function calling with Responses](https://developers.openai.com/api/docs/guides/function-calling)
- [OpenAI reasoning](https://developers.openai.com/api/docs/guides/reasoning)
- [Anthropic Messages](https://platform.claude.com/docs/en/api/messages)
- [Gemini content generation](https://ai.google.dev/api/generate-content)
- [Gemini models](https://ai.google.dev/api/models)
- [OpenRouter models and capabilities](https://openrouter.ai/docs/api/api-reference/models/get-models)
- [OpenRouter tool calling](https://openrouter.ai/docs/guides/features/tool-calling)
- [OpenRouter reasoning continuity](https://openrouter.ai/docs/guides/best-practices/reasoning-tokens)
- [GroqCloud compatibility](https://console.groq.com/docs/openai)
- [GroqCloud tool use](https://console.groq.com/docs/tool-use/overview)
- [GroqCloud vision](https://console.groq.com/docs/vision)
- [OpenCode model discovery](https://opencode.ai/docs/console/api/models/)
- [OpenCode inference and access restrictions](https://opencode.ai/docs/console/api/inference/)
- [Ollama chat](https://docs.ollama.com/api/chat)
- [Ollama cloud](https://docs.ollama.com/cloud)
- [Copilot SDK Python documentation](https://github.com/github/copilot-sdk/blob/main/python/README.md)
- [Copilot backend services](https://docs.github.com/en/copilot/how-tos/copilot-sdk/setup/backend-services)
- [GitHub device authorization](https://docs.github.com/en/apps/oauth-apps/building-oauth-apps/authorizing-oauth-apps#device-flow)
- [Copilot SDK GitHub OAuth setup](https://docs.github.com/en/copilot/how-tos/copilot-sdk/setup/github-oauth)
- [Hermes provider sign-in overview](https://github.com/NousResearch/hermes-agent/blob/main/website/docs/integrations/providers.md)

- [Official automatic runtime setup](https://github.com/github/copilot-sdk/blob/main/python/README.md#runtime)
- [Copilot network allowlist](https://docs.github.com/en/copilot/reference/copilot-allowlist-reference)
