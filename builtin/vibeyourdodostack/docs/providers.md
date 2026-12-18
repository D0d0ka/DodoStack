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
| GitHub Copilot | Official optional Python SDK plus owner-provisioned isolated runtime | Tool-free SDK session returning validated JSON actions to the local approval engine |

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
alone does not prove Copilot entitlement or provision an inference runtime.

### Inference runtime

Do not use reverse-engineered Copilot completion URLs or repurpose browser tokens.
This adapter uses the official Copilot SDK v2 API. Provision the optional package
in the DodoStack virtual environment:

```sh
.venv/bin/python -m pip install -r services/vibeyourdodostack/requirements-copilot.txt
```

Provision an official compatible Copilot runtime **outside the DodoStack host
filesystem**, for example in a dedicated container with no host mounts, no Docker
socket and a private empty working directory. Follow GitHub's headless/backend
runtime setup, bind only loopback, and configure its connection token when
available. Do not run an unrestricted Copilot CLI against your DodoStack checkout.
The application never starts or downloads a runtime itself.

Set in the installed service `.env` and restart:

```dotenv
VIBE_COPILOT_RUNTIME=127.0.0.1:4321
VIBE_COPILOT_RUNTIME_TOKEN=replace-with-runtime-connection-secret
```

Connect through GitHub, or save a supported token with **Use an existing token**.
GitHub subscription/org
policy and supported token types determine access; a saved token alone does not
guarantee Copilot entitlement. Session inference uses a per-session token provider
and rejects unexpected authentication hosts. Runtime-level model discovery uses
the runtime's own provisioned authentication, so list availability may differ
from the saved token's actual inference access. No inference probe is hidden in
the connection test.

Sessions use SDK `mode='empty'`, an empty native tool allowlist, disabled skills,
custom-instruction discovery and MCP, and a rejecting native permission handler.
Text responses must be a validated `{text,calls}` JSON envelope, at most one action
per turn. Calls become ordinary local pending actions. No SDK shell/edit tool is
enabled, and the isolated runtime cannot access host files. The bridge currently
supports text and supervised actions, **not image input**, even if a Copilot model
supports vision elsewhere. This limitation appears in the model capability UI.
SDK/runtime incompatibility, missing configuration or access failure is a real
error; there is no pretend Copilot response or silent provider fallback.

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
