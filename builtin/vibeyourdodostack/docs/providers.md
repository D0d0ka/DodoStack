# Providers and model capabilities

Reviewed against official documentation on 2026-12-17. Authentication, API access,
model IDs, SDKs and subscriptions can change; consult the links when updating this
adapter. Model lists come from live discovery, not a hard-coded list of releases.
Connection tests list models without generating text; starting a job makes
inference requests and can incur your provider's charges.

| Provider | API and authentication | Integration |
| --- | --- | --- |
| OpenAI | `https://api.openai.com/v1`, Bearer API key | Responses streaming, function calls, inline images and stateless encrypted reasoning continuity; `store=false` |
| Anthropic | `https://api.anthropic.com/v1`, `x-api-key` and API version header | Messages streaming, tool use/results and base64 images |
| Google Gemini | `https://generativelanguage.googleapis.com/v1beta`, `x-goog-api-key` | `streamGenerateContent`, function responses, inline images; preserves function-call thought signatures |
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
`/show` capabilities. Known general-purpose OpenAI/Gemini families and Claude
models use their documented family capabilities; unrecognized families remain
unreported. A capability label is not a successful inference test: model access
and actual request acceptance remain authoritative. Administrators may explicitly
verify an unreported model against its documentation. The UI never infers vision
from the fact that another model at that provider supports it.

Provider/model is fixed after a conversation's first job so native tool signatures
and reasoning history stay valid. Choose a fresh conversation to change models.
Binary document/audio/video parsing is not implemented. Attach
UTF-8 excerpts or a supported image; unsupported types are rejected clearly.

## GitHub Copilot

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

Save a supported GitHub token in **AI connections**. GitHub subscription/org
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
- [Ollama chat](https://docs.ollama.com/api/chat)
- [Ollama cloud](https://docs.ollama.com/cloud)
- [Copilot SDK Python documentation](https://github.com/github/copilot-sdk/blob/main/python/README.md)
- [Copilot backend services](https://docs.github.com/en/copilot/how-tos/copilot-sdk/setup/backend-services)
