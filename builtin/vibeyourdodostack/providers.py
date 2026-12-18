"""Official HTTP APIs and an optional tool-free Copilot SDK bridge.

No provider receives filesystem access. All requested actions return to the
same local authorization/approval engine, including the Copilot JSON bridge.
"""
import asyncio
import base64
import importlib.util
import json
import logging
import os
import re
import time
from urllib.parse import urlsplit, quote

import requests
from urllib3.exceptions import HTTPError as StreamError

from .models import Problem, identifier, pack

DEFAULTS = {
    'openai': 'https://api.openai.com/v1',
    'anthropic': 'https://api.anthropic.com/v1',
    'gemini': 'https://generativelanguage.googleapis.com/v1beta',
    'openrouter': 'https://openrouter.ai/api/v1',
    'groq': 'https://api.groq.com/openai/v1',
    'opencode': 'https://opencode.ai/inference',
    'ollama': 'http://127.0.0.1:11434/api',
    'ollama_cloud': 'https://ollama.com/api',
    'copilot': '',
}
LABELS = {'openai': 'OpenAI', 'anthropic': 'Anthropic', 'gemini': 'Google Gemini',
          'openrouter': 'OpenRouter', 'groq': 'GroqCloud', 'opencode': 'OpenCode Zen',
          'ollama': 'Ollama local', 'ollama_cloud': 'Ollama Cloud', 'copilot': 'GitHub Copilot'}
MAX_RESPONSE = 4 * 1024 * 1024
CATALOG_PROVIDERS = {'openrouter', 'groq', 'opencode'}
OPENCODE_PROTOCOLS = {'responses': 'openai', 'messages': 'anthropic',
                      'generate-content': 'gemini', 'chat-completions': 'chat'}
GROQ_CHAT_MODELS = {'llama-3.1-8b-instant', 'llama-3.3-70b-versatile', 'openai/gpt-oss-20b',
                    'openai/gpt-oss-120b', 'openai/gpt-oss-safeguard-20b', 'qwen/qwen3.8-27b',
                    'minimaxai/minimax-m2.7', 'meta-models/muse-spark-open'}
GROQ_VISION_MODELS = {'qwen/qwen3.8-27b'}

PROVIDER_HELP = {
    'openai': 'Use an OpenAI API key with model access. API billing is separate from ChatGPT subscriptions.',
    'anthropic': 'Use an Anthropic API key with model access. Claude chat subscriptions do not provide API access.',
    'gemini': 'Use a Gemini API key with access to the selected model.',
    'openrouter': 'Use an OpenRouter API key, then discover models and their tool/image capabilities.',
    'groq': 'Use a GroqCloud API key, then select a supported chat model from its catalog.',
    'opencode': 'Use an OpenCode Console (Zen) API key. Its model catalog selects the API automatically. Paid model access is required for third-party clients.',
    'ollama': 'Local Ollama needs no key by default. Additional endpoints must be allowed in the server configuration.',
    'ollama_cloud': 'Use an Ollama API key for the official cloud endpoint.',
    'copilot': 'Connect through GitHub with a verification link and code, or paste a supported token. Inference also needs the optional official SDK and isolated runtime.',
}


def templates():
    return [{'id': provider, 'name': label, 'endpoint': DEFAULTS[provider],
             'auth': 'github_device' if provider == 'copilot' else 'optional_key' if provider == 'ollama' else 'api_key',
             'help': PROVIDER_HELP[provider]} for provider, label in LABELS.items()]


def endpoint(provider, value=''):
    if not isinstance(provider, str) or provider not in DEFAULTS or not isinstance(value, str):
        raise Problem('Choose a supported provider.')
    value = value.strip().rstrip('/') or DEFAULTS[provider]
    if provider != 'ollama':
        if value != DEFAULTS[provider]:
            raise Problem('This provider uses its fixed official endpoint.')
        return value
    allowed = {'http://127.0.0.1:11434/api', 'http://localhost:11434/api',
               *filter(None, os.environ.get('VIBE_OLLAMA_ENDPOINTS', '').split(','))}
    parts = urlsplit(value)
    if (value not in allowed or parts.scheme not in {'http', 'https'} or parts.username or parts.password
            or parts.query or parts.fragment):
        raise Problem('Allow this Ollama endpoint in VIBE_OLLAMA_ENDPOINTS on the server first.')
    return value


def model_capabilities(provider, model, data=None):
    """Unknown capabilities remain unknown; users can explicitly verify them."""
    data = data or {}
    tools = images = None
    source = 'Not reported by the provider; verify with its model documentation.'
    protocol = None
    if provider == 'openrouter':
        if isinstance(data.get('supported_parameters'), list):
            tools = 'tools' in data['supported_parameters']
        modalities = (data.get('architecture') or {}).get('input_modalities')
        if isinstance(modalities, list):
            images = 'image' in modalities
        source = 'OpenRouter model catalog: supported_parameters and input_modalities.'
    elif provider == 'groq' and model in GROQ_CHAT_MODELS:
        tools = True
        # Only assert image support for the documented vision model. Future
        # models remain unreported rather than inheriting another model's traits.
        images = True if model in GROQ_VISION_MODELS else (
            False if model.startswith(('llama-', 'openai/gpt-oss-')) else None)
        source = 'GroqCloud tool-use and vision documentation; request acceptance is authoritative.'
    elif provider == 'opencode':
        reported = ((data.get('capabilities') or {}).get('tools') or {}).get('supported')
        tools = reported if type(reported) is bool else None
        modalities = (data.get('modalities') or {}).get('input')
        if isinstance(modalities, list):
            images = any(isinstance(value, str) and (value == 'image' or value.startswith('image/')) for value in modalities)
        protocol = next((value for name, value in OPENCODE_PROTOCOLS.items() if name in (data.get('api') or {})), None)
        source = 'OpenCode model catalog: tools, input modalities and native API protocol.'
    elif provider.startswith('ollama') and isinstance(data.get('capabilities'), list):
        tools = 'tools' in data['capabilities']
        images = 'vision' in data['capabilities']
        source = 'Ollama /show capability metadata.'
    elif provider == 'anthropic' and model.startswith('claude-'):
        tools = images = True
        source = 'Claude model family documentation; request errors remain authoritative.'
    elif provider == 'gemini' and model.startswith('gemini-') and not any(x in model for x in ('embedding', 'tts', 'image', 'live')):
        tools = images = True
        source = 'Gemini general-purpose model documentation; request errors remain authoritative.'
    elif provider == 'openai' and re.match(r'^(gpt-(4o|4\.1|[56](?:\.\d+)?)(-|$)|o[134](-|$))', model) and not any(
            name in model for name in ('audio', 'realtime', 'transcribe', 'tts', 'search', 'o1-mini', 'o1-preview')):
        tools = images = True
        if model.startswith('o3-mini'):
            images = False
        source = 'OpenAI general-purpose model documentation; request errors remain authoritative.'
    elif provider == 'copilot':
        # The bridge uses a validated action envelope, not SDK-hosted tools.
        tools, images = True, False
        source = 'This integration supports supervised JSON actions; image input is unavailable in this bridge.'
    result = {'tools': tools, 'images': images, 'source': source}
    if provider == 'opencode':
        result['protocol'] = protocol
    return result


def protocol(connection):
    provider = connection['provider']
    if provider == 'opencode':
        value = connection.get('protocol')
        if value not in OPENCODE_PROTOCOLS.values():
            raise Problem('OpenCode did not report a supported chat protocol. Refresh its model list and select a text model.')
        return value
    return 'chat' if provider in {'openrouter', 'groq'} else provider


def _session(connection):
    session = requests.Session()
    session.trust_env = False  # no ambient proxy credentials, .netrc or host secrets
    session.headers['Accept'] = 'application/json'
    session.headers['User-Agent'] = 'VibeYourDodoStack/1'
    key = connection.get('key', '')
    provider = connection['provider']
    if provider == 'anthropic':
        session.headers.update({'x-api-key': key, 'anthropic-version': '2023-06-01'})
    elif provider == 'gemini':
        session.headers['x-goog-api-key'] = key
    elif key:
        session.headers['Authorization'] = 'Bearer ' + key
    if provider == 'opencode' and connection.get('protocol') == 'anthropic':
        session.headers['anthropic-version'] = '2023-06-01'
    return session


def request_data(connection, path, body=None):
    try:
        with _session(connection) as session:
            with session.request('POST' if body is not None else 'GET', connection['endpoint'] + path,
                                 json=body, timeout=(10, 90), allow_redirects=False, stream=True) as response:
                check_response(response)
                data = bytearray()
                for chunk in response.iter_content(64 * 1024):
                    data.extend(chunk)
                    if len(data) > MAX_RESPONSE:
                        raise Problem('Provider response exceeded the size limit.')
                return json.loads(data)
    except (requests.RequestException, StreamError, ValueError, KeyError, TypeError):
        raise Problem('The provider request failed. Check connectivity, credentials and model access.') from None


def check_response(response):
    if response.status_code == 429:
        raise Problem('The provider rate limit or usage quota was reached. Try again later.')
    if response.status_code in {401, 403}:
        raise Problem('The provider denied access. Check this credential and its subscription or API permissions.')
    if response.status_code < 200 or response.status_code >= 300:
        raise Problem('The provider rejected the request. Check model availability and supported capabilities.')


def catalog(connection):
    provider = connection['provider']
    path = '/tags' if provider.startswith('ollama') else '/v1/models' if provider == 'opencode' else '/models'
    result = request_data(connection, path)
    entries = result.get('models', result.get('data', []))
    if not isinstance(entries, list):
        raise Problem('The provider returned an invalid model catalog.')
    return entries


def models(connection):
    provider = connection['provider']
    if provider == 'copilot':
        return asyncio.run(copilot_request(connection, listing=True))
    output = []
    for item in catalog(connection):
        if not isinstance(item, dict):
            continue
        model = item.get('id', item.get('name', '')).removeprefix('models/')
        if not re.fullmatch(r'[A-Za-z0-9._:/-]{1,180}', model):
            continue
        if provider == 'gemini' and 'generateContent' not in item.get('supportedGenerationMethods', []):
            continue
        if provider == 'opencode' and item.get('type', 'chat') != 'chat':
            continue
        output.append({'id': model, 'capabilities': model_capabilities(provider, model, item)})
        if len(output) >= 200:
            break
    return output


def capabilities(connection, model):
    if not re.fullmatch(r'[A-Za-z0-9._:/-]{1,180}', model or ''):
        raise Problem('Invalid model identifier.')
    if connection['provider'].startswith('ollama'):
        data = request_data(connection, '/show', {'model': model})
        return model_capabilities(connection['provider'], model, data)
    if connection['provider'] in CATALOG_PROVIDERS:
        # Cached entries were normalized server-side by models(), never accepted
        # from a browser. Manual model IDs can still be resolved beyond page 1.
        for item in connection.get('models', []):
            if item.get('id') == model:
                return dict(item['capabilities'])
        for item in catalog(connection):
            if isinstance(item, dict) and item.get('id') == model:
                if connection['provider'] == 'opencode' and item.get('type', 'chat') != 'chat':
                    raise Problem('Choose an OpenCode text/chat model.')
                return model_capabilities(connection['provider'], model, item)
        raise Problem('This model is absent from the provider catalog. Refresh the model list and check access.')
    return model_capabilities(connection['provider'], model)


def openai_messages(system, history):
    messages = []
    for entry in history:
        role = entry['role']
        if role == 'tool':
            messages.append({'type': 'function_call_output', 'call_id': entry['call_id'], 'output': entry['text']})
            continue
        if entry.get('_openai'):
            messages.extend(entry['_openai'])
            continue
        content = [{'type': 'output_text' if role == 'assistant' else 'input_text', 'text': entry.get('text') or ' '}]
        for image in entry.get('images', []):
            content.append({'type': 'input_image', 'image_url': f"data:{image['mime']};base64,{image['data']}"})
        message = {'role': role, 'content': content}
        messages.append(message)
        messages.extend({'type': 'function_call', 'call_id': call['id'], 'name': call['name'], 'arguments': pack(call['args'])}
                        for call in entry.get('calls', []))
    return messages


def chat_messages(system, history):
    messages = [{'role': 'system', 'content': system}]
    for entry in history:
        if entry['role'] == 'tool':
            messages.append({'role': 'tool', 'tool_call_id': entry['call_id'], 'content': entry['text']})
            continue
        content = entry.get('text') or ''
        if entry.get('images'):
            content = [{'type': 'text', 'text': content or ' '}]
            content.extend({'type': 'image_url', 'image_url': {'url': f"data:{image['mime']};base64,{image['data']}"}}
                           for image in entry['images'])
        message = {'role': entry['role'], 'content': content}
        if entry.get('calls'):
            message['tool_calls'] = [{'id': call['id'], 'type': 'function', 'function': {
                'name': call['name'], 'arguments': pack(call['args'])}} for call in entry['calls']]
        if entry.get('_chat'):
            message['reasoning_details'] = entry['_chat']
        messages.append(message)
    return messages


def anthropic_messages(history):
    messages = []
    for entry in history:
        if entry['role'] == 'tool':
            role = 'user'
            content = [{'type': 'tool_result', 'tool_use_id': entry['call_id'], 'content': entry['text']}]
        else:
            role = entry['role']
            content = []
            if entry.get('text'):
                content.append({'type': 'text', 'text': entry['text']})
            for image in entry.get('images', []):
                content.append({'type': 'image', 'source': {'type': 'base64', 'media_type': image['mime'], 'data': image['data']}})
            content.extend({'type': 'tool_use', 'id': call['id'], 'name': call['name'], 'input': call['args']}
                           for call in entry.get('calls', []))
        if not content:
            content = [{'type': 'text', 'text': ' '}]
        if messages and messages[-1]['role'] == role:
            messages[-1]['content'].extend(content)
        else:
            messages.append({'role': role, 'content': content})
    return messages


def gemini_messages(history):
    messages = []
    for entry in history:
        if entry['role'] == 'tool':
            role = 'user'
            content = [{'functionResponse': {'name': entry['name'], 'response': {'result': entry['text']}}}]
        elif entry.get('_gemini'):
            role, content = 'model', entry['_gemini']
        else:
            role = 'model' if entry['role'] == 'assistant' else 'user'
            content = [{'text': entry.get('text') or ' '}]
            content.extend({'inlineData': {'mimeType': image['mime'], 'data': image['data']}}
                           for image in entry.get('images', []))
            content.extend({'functionCall': {'name': call['name'], 'args': call['args']}}
                           for call in entry.get('calls', []))
        if messages and messages[-1]['role'] == role:
            messages[-1]['parts'].extend(content)
        else:
            messages.append({'role': role, 'parts': content})
    return messages


def build_request(connection, model, system, history, tools):
    provider = protocol(connection)
    if connection['provider'] == 'opencode':
        prefix = {'openai': '/openai/v1', 'chat': '/openai/v1',
                  'anthropic': '/anthropic/v1', 'gemini': '/google/v1beta'}[provider]
        # Ignore catalog-provided URLs: credentials only go to fixed official
        # destinations. The selected native protocol is pinned to the job.
        path, body = build_request({'provider': provider}, model, system, history, tools)
        return prefix + path, body
    if provider == 'openai':
        body = {'model': model, 'instructions': system, 'input': openai_messages(system, history), 'stream': True,
                'store': False, 'include': ['reasoning.encrypted_content'], 'max_output_tokens': 8192}
        if tools:
            body['tools'] = [{'type': 'function', **tool, 'strict': False} for tool in tools]
        return '/responses', body
    if provider == 'anthropic':
        body = {'model': model, 'system': system, 'messages': anthropic_messages(history), 'max_tokens': 8192, 'stream': True}
        if tools:
            body['tools'] = [{'name': tool['name'], 'description': tool['description'], 'input_schema': tool['parameters']} for tool in tools]
        return '/messages', body
    if provider == 'gemini':
        body = {'systemInstruction': {'parts': [{'text': system}]}, 'contents': gemini_messages(history),
                'generationConfig': {'maxOutputTokens': 8192}}
        if tools:
            body['tools'] = [{'functionDeclarations': tools}]
        return '/models/' + quote(model, safe='-._') + ':streamGenerateContent?alt=sse', body
    if provider == 'chat':
        body = {'model': model, 'messages': chat_messages(system, history), 'stream': True}
        if tools:
            body['tools'] = [{'type': 'function', 'function': tool} for tool in tools]
        if connection['provider'] == 'openrouter':
            body['provider'] = {'require_parameters': True}
        return '/chat/completions', body
    messages = [{'role': 'system', 'content': system}]
    for entry in history:
        message = {'role': entry['role'], 'content': entry.get('text', '')}
        if entry.get('images'):
            message['images'] = [image['data'] for image in entry['images']]
        if entry['role'] == 'tool':
            message['tool_name'] = entry['name']
        if entry.get('calls'):
            message['tool_calls'] = [{'function': {'name': call['name'], 'arguments': call['args']}} for call in entry['calls']]
        messages.append(message)
    body = {'model': model, 'messages': messages, 'stream': True}
    if tools:
        body['tools'] = [{'type': 'function', 'function': tool} for tool in tools]
    return '/chat', body


def stream_lines(response, checkpoint, deadline):
    """Bound the raw stream before newline parsing, including hostile long lines."""
    pending = b''
    total = 0
    while True:
        checkpoint()
        if time.monotonic() > deadline:
            raise Problem('The provider response timed out.')
        chunk = response.raw.read1(8192, decode_content=True)
        if not chunk:
            break
        total += len(chunk)
        if total > MAX_RESPONSE:
            raise Problem('Provider response exceeded the size limit.')
        pending += chunk
        lines = pending.split(b'\n')
        pending = lines.pop()
        for line in lines:
            yield line.rstrip(b'\r')
    if pending:
        yield pending.rstrip(b'\r')


def complete(connection, model, system, history, tools, on_delta, checkpoint):
    if connection['provider'] == 'copilot':
        result = asyncio.run(copilot_request(connection, model=model, system=system, history=history, tools=tools, checkpoint=checkpoint))
        checkpoint()
        on_delta(result.get('text', ''))
        return result
    path, body = build_request(connection, model, system, history, tools)
    result = {'role': 'assistant', 'text': '', 'calls': []}
    provider = protocol(connection)
    calls = {}
    reasoning = {}
    raw_parts = []
    total = 0
    finished = False
    deadline = time.monotonic() + 180
    try:
        with _session(connection) as session:
            with session.post(connection['endpoint'] + path, json=body, stream=True, allow_redirects=False,
                              timeout=(10, 15)) as response:
                check_response(response)
                for line in stream_lines(response, checkpoint, deadline):
                    checkpoint()
                    if time.monotonic() > deadline:
                        raise Problem('The provider response timed out.')
                    total += len(line)
                    if total > MAX_RESPONSE:
                        raise Problem('Provider response exceeded the size limit.')
                    if not line or line.startswith((b':', b'event:')):
                        continue
                    if line == b'data: [DONE]':
                        break
                    if line.startswith(b'data:'):
                        line = line[5:].strip()
                    item = json.loads(line)
                    if item.get('error') or item.get('type') == 'error':
                        raise Problem('The provider stopped generation with an error.')
                    delta = ''
                    if provider == 'openai':
                        if item.get('type') == 'response.output_text.delta':
                            delta = item.get('delta', '')
                        if item.get('type') == 'response.completed':
                            response_data = item['response']
                            finished = response_data.get('status') == 'completed'
                            result['_openai'] = response_data.get('output', [])
                            for output in result['_openai']:
                                if output.get('type') == 'function_call':
                                    calls[len(calls)] = {'id': output['call_id'], 'name': output['name'], 'arguments': output['arguments']}
                        if item.get('type') in {'response.failed', 'response.incomplete'}:
                            raise Problem('Generation did not complete. No partial tool calls were executed.')
                    elif provider == 'chat':
                        for choice in item.get('choices', []):
                            if choice.get('index', 0) != 0:
                                continue
                            change = choice.get('delta', {})
                            delta += change.get('content') or ''
                            for call in change.get('tool_calls', []):
                                index = call['index']
                                if type(index) is not int or not 0 <= index < 8:
                                    raise Problem('The model returned an invalid tool index.')
                                record = calls.setdefault(index, {'id': '', 'name': '', 'arguments': ''})
                                record['id'] += call.get('id') or ''
                                record['name'] += call.get('function', {}).get('name') or ''
                                record['arguments'] += call.get('function', {}).get('arguments') or ''
                            for detail in change.get('reasoning_details') or []:
                                index = detail.get('index', detail.get('id'))
                                record = reasoning.setdefault(index, {})
                                for key, value in detail.items():
                                    if key in {'text', 'data', 'summary', 'signature'} and isinstance(value, str):
                                        record[key] = (record.get(key) or '') + value
                                    elif value is not None:
                                        record[key] = value
                            finish = choice.get('finish_reason')
                            if finish is not None:
                                if finish not in {'stop', 'tool_calls'}:
                                    raise Problem('Generation did not complete. No partial tool calls were executed.')
                                finished = True
                    elif provider == 'anthropic':
                        if item.get('type') == 'content_block_start' and item['content_block']['type'] == 'tool_use':
                            block = item['content_block']
                            calls[item['index']] = {'id': block['id'], 'name': block['name'], 'arguments': ''}
                        change = item.get('delta', {})
                        delta = change.get('text', '')
                        if change.get('type') == 'input_json_delta':
                            calls[item['index']]['arguments'] += change['partial_json']
                        finished = finished or (item.get('type') == 'message_delta' and
                                               change.get('stop_reason') in {'end_turn', 'tool_use'})
                    elif provider == 'gemini':
                        for candidate in item.get('candidates', []):
                            for part in candidate.get('content', {}).get('parts', []):
                                if part.get('thought'):
                                    continue
                                raw_parts.append(part)  # preserve thoughtSignature on function calls
                                delta += part.get('text', '')
                                if 'functionCall' in part:
                                    call = part['functionCall']
                                    calls[len(calls)] = {'id': identifier(), 'name': call['name'], 'args': call.get('args', {})}
                            finished = finished or candidate.get('finishReason') == 'STOP'
                    else:
                        message = item.get('message', {})
                        delta = message.get('content', '')
                        for call in message.get('tool_calls', []):
                            calls[len(calls)] = {'id': identifier(), 'name': call['function']['name'],
                                                 'args': call['function'].get('arguments', {})}
                        finished = finished or (item.get('done') is True and item.get('done_reason', 'stop') == 'stop')
                    result['text'] += delta
                    if delta:
                        on_delta(delta)
        if not finished:
            raise Problem('Generation was interrupted or reached its output limit. No partial tool calls were executed.')
        for call in calls.values():
            if 'arguments' in call:
                call['args'] = json.loads(call.pop('arguments') or '{}')
            if not isinstance(call['args'], dict):
                raise Problem('The model returned invalid tool arguments.')
            result['calls'].append(call)
        if len(result['calls']) > 8:
            raise Problem('The model requested too many tools in one turn.')
        if provider == 'gemini':
            result['_gemini'] = raw_parts
        if reasoning:
            result['_chat'] = list(reasoning.values())
        if provider == 'openai' and not result['text']:
            result['text'] = ''.join(part.get('text', part.get('refusal', '')) for output in result.get('_openai', [])
                                     for part in output.get('content', []))
        return result
    except (requests.RequestException, StreamError, ValueError, KeyError, TypeError):
        raise Problem('The provider response failed or was invalid. No partial tool calls were executed.') from None


async def copilot_request(connection, *, listing=False, model='', system='', history=(), tools=(), checkpoint=lambda: None):
    """Connect to an owner-provisioned official runtime; never spawn it on host.

    Empty mode, no native tools, no discovery and unconditional permission
    rejection keep SDK operations out of the host. A model's JSON action
    envelope is parsed as data and handled by our ordinary approval engine.
    """
    address = os.environ.get('VIBE_COPILOT_RUNTIME', '')
    if not address or importlib.util.find_spec('copilot') is None:
        raise Problem('Copilot needs the optional official SDK and an isolated runtime. See docs/providers.md.')
    if not re.fullmatch(r'127\.0\.0\.1:[0-9]{1,5}', address):
        raise Problem('VIBE_COPILOT_RUNTIME must name a loopback runtime port.')
    # SDK diagnostic exceptions and JSON-RPC payloads must not reach host debug
    # logs. Our public errors and durable events use classified messages only.
    logger = logging.getLogger('copilot')
    logger.handlers = [logging.NullHandler()]
    logger.propagate = False
    try:
        from copilot import CopilotClient, RuntimeConnection
        from copilot.rpc import PermissionDecisionReject
    except ImportError:
        raise Problem('Install a compatible official Copilot SDK v2. See docs/providers.md.') from None
    host, port = address.split(':')
    if not 1 <= int(port) <= 65535:
        raise Problem('Configure a valid loopback Copilot runtime port.')
    runtime = RuntimeConnection.for_tcp(host, int(port),
        connection_token=os.environ.get('VIBE_COPILOT_RUNTIME_TOKEN') or None)
    try:
        async with CopilotClient(mode='empty', runtime=runtime) as client:
            if listing:
                result = await asyncio.wait_for(client.list_models(), 20)
                return [{'id': item.id, 'capabilities': model_capabilities('copilot', item.id)} for item in result][:200]
            instructions = (system + '\nReturn only a JSON object with text (string) and calls (array). '
                'Each call contains name and args. Request at most one action, then wait for its result. '
                'Do not execute tools yourself. Available actions: ' + pack(tools))
            async def token_provider(args):
                if args.get('host', 'github.com') != 'github.com':
                    raise Problem('Copilot requested an unexpected authentication host.')
                return {'kind': 'token', 'accessToken': connection['key'], 'expiresIn': 3600}
            async with await client.create_session(model=model,
                tools={'available_tools': [], 'definitions': []},
                permissions={'on_request': lambda *_: PermissionDecisionReject()},
                github={'token_provider': token_provider, 'telemetry_enabled': False,
                        'mcp': {'enable_all_tools': False, 'additional_toolsets': [], 'additional_tools': []}},
                instructions={'skip_custom_instructions': True, 'on_demand_discovery': False, 'directories': []},
                skills={'enabled': False, 'included_builtin_skills': [], 'directories': []},
                agents={'included_builtin_agents': [], 'directories': []},
                git={'enable_host_git_operations': False, 'coauthor_enabled': False},
                state={'enable_cross_session_store': False, 'skip_embedding_retrieval': True},
                mcp={'servers': {}, 'enable_apps': False},
                hooks={'handlers': {'on_pre_tool_use': lambda *_: {
                    'permissionDecision': 'deny', 'permissionDecisionReason': 'Native tools are disabled by this integration.'}}},
                system_message={'mode': 'replace', 'content': instructions}) as session:
                task = asyncio.create_task(session.send_and_wait(pack(history), timeout=120, max_tool_turns=1))
                try:
                    deadline = time.monotonic() + 125
                    while not task.done():
                        checkpoint()
                        if time.monotonic() >= deadline:
                            raise Problem('The Copilot response timed out.')
                        await asyncio.wait({task}, timeout=0.25)
                    reply = await task
                finally:
                    if not task.done():
                        task.cancel()
                        try:
                            await asyncio.wait_for(task, 2)
                        except (asyncio.CancelledError, asyncio.TimeoutError):
                            pass
                value = json.loads(reply.data.content)
                if not isinstance(value.get('text'), str) or not isinstance(value.get('calls'), list) or len(value['calls']) > 1:
                    raise Problem('Copilot returned an invalid action envelope.')
                calls = [{'id': identifier(), 'name': c['name'], 'args': c['args']} for c in value['calls']]
                if any(not isinstance(c['name'], str) or not isinstance(c['args'], dict) for c in calls):
                    raise Problem('Copilot returned invalid action arguments.')
                return {'role': 'assistant', 'text': value['text'], 'calls': calls}
    except Problem:
        raise
    except Exception:
        raise Problem('Copilot could not complete the request. Check SDK/runtime versions, authentication and subscription access.') from None
