"""Standalone helper. Loaded only inside the OS sandbox; no workspace imports."""
import asyncio
import json
import logging
import os
from pathlib import Path
import resource
import re
import sys

MAX_INPUT = 8 * 1024 * 1024
PHASE = 'startup'


def failure(error):
    # Inspect diagnostics only for classification; never return their contents.
    message = str(error).casefold()
    code = ('rate_limit' if re.search(r'\b429\b', message) or 'rate limit' in message
        else 'proxy_authentication' if re.search(r'\b407\b', message) or 'proxy authentication' in message
        else 'authentication' if re.search(r'\b401\b', message) or any(word in message for word in ('not authenticated', 'unauthorized', 'bad credentials'))
        else 'forbidden' if re.search(r'\b403\b', message) or any(word in message for word in ('forbidden', 'subscription', 'copilot requests'))
        else 'authentication' if 'authentication' in message
        else 'network' if any(word in message for word in ('proxy', 'network', 'connect', 'certificate', 'fetch', 'socket', 'resolve'))
        else 'permissions' if isinstance(error, PermissionError) else 'runtime')
    return {'error': 'copilot_unavailable', 'code': code, 'phase': PHASE}


async def request(data):
    global PHASE
    from copilot import CopilotClient, RuntimeConnection
    from copilot.rpc import PermissionDecisionReject
    key = data.get('key', '')
    github = {'token': key, 'use_logged_in_user': False}
    if data.get('oauth_environment') and key.startswith(('gho_', 'ghu_')):
        # The clean, isolated helper has no host credentials. This uses the
        # runtime's documented environment-token authentication route.
        os.environ['COPILOT_GITHUB_TOKEN'] = key
        github = {'use_logged_in_user': True}
    runtime = RuntimeConnection.for_inprocess(base_directory=os.getcwd())
    port = os.environ['VIBE_COPILOT_PROXY_PORT']
    password = os.environ['VIBE_COPILOT_PROXY_PASSWORD']
    from copilot.rpc import NetworkAuthenticateBasicResult
    async def proxy_auth(args):
        if args.proxy not in {f'http://127.0.0.1:{port}', f'http://localhost:{port}'}:
            return None
        return NetworkAuthenticateBasicResult(username='copilot', password=password)
    PHASE = 'runtime_start'
    async with CopilotClient(mode='empty', runtime=runtime,
            github=github,
            network={'scope': 'runtime', 'resolve_proxy': lambda *_: f'PROXY 127.0.0.1:{port}', 'authenticate_basic': proxy_auth},
            plugins={'builtin_directories': []}, observability={'log_level': 'error'}) as client:
        if data.get('probe'):
            return {'ready': True}
        if data['listing']:
            PHASE = 'model_listing'
            result = await asyncio.wait_for(client.list_models(), 30)
            return {'models': [model.id for model in result][:200]}
        PHASE = 'session_create'
        async with await client.create_session(model=data['model'], working_directory=os.getcwd(),
                config_directory=os.getcwd(), enable_config_discovery=False,
                tools={'available_tools': [], 'definitions': []},
                permissions={'on_request': lambda *_: PermissionDecisionReject()},
                github={**({'token': key} if 'token' in github else {}), 'telemetry_enabled': False, 'fetch_managed_settings': False,
                    'mcp': {'enable_all_tools': False, 'additional_toolsets': [], 'additional_tools': []}},
                instructions={'skip_custom_instructions': True, 'on_demand_discovery': False, 'directories': []},
                skills={'enabled': False, 'included_builtin_skills': [], 'directories': []},
                agents={'included_builtin_agents': [], 'directories': []},
                git={'enable_host_git_operations': False, 'coauthor_enabled': False},
                state={'enable_cross_session_store': False, 'skip_embedding_retrieval': True},
                mcp={'servers': {}, 'enable_apps': False},
                hooks={'enable_repository_hooks': False, 'enable_host_hooks': False, 'handlers': {'on_pre_tool_use': lambda *_: {
                    'permissionDecision': 'deny', 'permissionDecisionReason': 'Native tools are disabled.'}}},
                system_message={'mode': 'replace', 'content': data['instructions']}) as session:
            PHASE = 'inference'
            reply = await session.send_and_wait(data['history'], timeout=120, max_tool_turns=1,
                                               response_schema=data['response_schema'])
            if reply is None or not isinstance(reply.data.content, str) or not reply.data.content.strip():
                raise ValueError('Missing structured assistant response')
            return {'content': reply.data.content}


def main():
    # Credentials arrive over stdin, never through argv, inherited environment or a file.
    raw = sys.stdin.buffer.read(MAX_INPUT + 1)
    if len(raw) > MAX_INPUT:
        return {'error': 'input_limit'}
    data = json.loads(raw)
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    resource.setrlimit(resource.RLIMIT_FSIZE, (2 * 1024 * 1024, 2 * 1024 * 1024))
    resource.setrlimit(resource.RLIMIT_NOFILE, (256, 256))
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(Path(__file__).parent))
    from copilot_isolation import restrict, IsolationUnavailable
    try:
        restrict(os.environ['VIBE_COPILOT_CACHE'], os.getcwd(), int(os.environ['VIBE_COPILOT_PROXY_PORT']))
    except IsolationUnavailable:
        return {'error': 'isolation'}
    if data.get('isolation_probe'):
        # Tests exercise the same restricted process without loading the SDK.
        results = []
        for path in data['paths']:
            try:
                with open(path, 'rb') as stream: stream.read(1)
                results.append(True)
            except OSError:
                results.append(False)
        writable = []
        for path in data.get('write_paths', []):
            try:
                with open(path, 'w') as stream: stream.write('fixture')
                writable.append(True)
            except OSError:
                writable.append(False)
        network = False
        if data.get('blocked_port'):
            import socket
            try:
                with socket.create_connection(('127.0.0.1', data['blocked_port']), timeout=.3):
                    network = True
            except OSError:
                pass
        return {'readable': results, 'writable': writable, 'other_network': network}
    logging.disable(logging.CRITICAL)
    return asyncio.run(request(data))


if __name__ == '__main__':
    try:
        output = main()
    except BaseException as error:
        output = failure(error)
    # Never serialize runtime exceptions, diagnostic text, tokens or history.
    print(json.dumps(output), flush=True)
