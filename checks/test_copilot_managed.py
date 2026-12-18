"""Managed Copilot: isolated fixtures, no accounts, tokens or paid AI calls."""
import asyncio
import importlib.metadata
import io
import json
import os
from pathlib import Path
import socket
import sys
import sysconfig
import tempfile
import threading
import types
import unittest
from unittest.mock import patch

from builtin.vibeyourdodostack import copilot_runtime as runtime
from builtin.vibeyourdodostack import copilot_worker as worker
from builtin.vibeyourdodostack import copilot_proxy as proxy
from builtin.vibeyourdodostack.models import Problem


class ManagedTests(unittest.TestCase):
    def test_oauth_token_retries_only_with_same_connection_credential(self):
        data = {'key': 'gho_fixture-token', 'listing': True}
        with patch.object(runtime, 'prepare', return_value='fixture-cache'), \
             patch.object(runtime, 'launch_worker', side_effect=[runtime.OAuthAuthenticationRejected('fixture'), {'models': ['fixture']}]) as launch:
            self.assertEqual(runtime.request(**data), {'models': ['fixture']})
            self.assertEqual(launch.call_args_list[0].args[0], data)
            self.assertEqual(launch.call_args_list[1].args[0], {**data, 'oauth_environment': True})
        with patch.object(runtime, 'prepare', return_value='fixture-cache'), \
             patch.object(runtime, 'launch_worker', side_effect=Problem('inference failed')) as launch:
            with self.assertRaises(Problem):
                runtime.request(**data)
            launch.assert_called_once()

    def test_authentication_errors_are_classified_without_returning_secrets(self):
        for message, code in [('HTTP 401 private', 'authentication'),
                              ('HTTP 403 private', 'forbidden'),
                              ('HTTP 407 private', 'proxy_authentication'),
                              ('HTTP 403 rate limit private', 'rate_limit')]:
            result = worker.failure(RuntimeError(message))
            self.assertEqual(result['code'], code)
            self.assertNotIn('private', json.dumps(result))

    def test_environment_never_inherits_host_credentials_or_proxy_settings(self):
        with patch.dict(os.environ, {'GITHUB_TOKEN':'private', 'OTHER_API_KEY':'private', 'HTTPS_PROXY':'http://untrusted'}):
            env = runtime.environment('/private/helper', '/private/runtime')
        self.assertNotIn('private', env.values())
        self.assertNotIn('HTTPS_PROXY', env)
        self.assertNotIn('GITHUB_TOKEN', env)
        self.assertEqual(env['HOME'], '/private/helper')

    def test_preparation_is_automatic_cached_and_credential_free(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(runtime, '__file__', str(Path(folder)/'managed.py')), \
             patch.object(runtime.importlib.metadata, 'version', return_value=runtime.SDK_VERSION):
            def provision(command, **kwargs):
                cache=Path(kwargs['env']['COPILOT_CLI_EXTRACT_DIR'])
                (cache/'runtime.node').write_bytes(b'isolated fixture runtime')
                self.assertIn('--in-process', command)
                self.assertNotIn('GITHUB_TOKEN', kwargs['env'])
                self.assertEqual(kwargs.get('payload',b''), b'')
                return b''
            with patch.object(runtime, 'run_process', side_effect=provision) as launch:
                self.assertEqual(runtime.prepare(), runtime.prepare())
                self.assertEqual(launch.call_count, 1)

    @unittest.skipUnless(sys.platform == 'darwin', 'Real macOS sandbox check')
    def test_real_helper_cannot_read_or_follow_links_into_host_source_and_secrets(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder).resolve(); secret=root/'private.env';secret.write_text('fixture-secret')
            cache=root/'cache';cache.mkdir();(cache/'link').symlink_to(secret)
            with socket.socket() as listener:
                listener.bind(('127.0.0.1',0));listener.listen()
                result=runtime.launch_worker({'isolation_probe':True,'paths':[
                    str(secret),str(cache/'link'),str(Path(__file__).resolve().parents[1]/'server.py'),
                    str(Path(sysconfig.get_paths()['stdlib'])/'os.py')],
                    'write_paths':[str(secret),str(cache/'link'),str(root/'new-file')],
                    'blocked_port':listener.getsockname()[1]},cache)
            self.assertEqual(result['readable'], [False,False,False,True])
            self.assertEqual(result['writable'], [False,False,False])
            self.assertFalse(result['other_network'])
            self.assertEqual(secret.read_text(),'fixture-secret')

    def test_single_sdk_send_uses_only_local_tools_and_explicit_account_token(self):
        calls={}
        class Session:
            async def __aenter__(self):return self
            async def __aexit__(self,*args):pass
            async def send_and_wait(self,prompt,**kwargs):
                calls['sends'] = calls.get('sends', 0) + 1
                calls['prompt']=prompt
                calls['send']=kwargs
                tool = calls['session']['tools']['definitions'][0]
                calls['tool_results'] = []
                for number in range(2):
                    result = await tool.handler(types.SimpleNamespace(tool_call_id='call' + str(number),
                        tool_name='list_files', arguments={'scope': 'project'}))
                    calls['tool_results'].append(result.text_result_for_llm)
                return types.SimpleNamespace(data=types.SimpleNamespace(content='Finished'))
        class Client:
            def __init__(self,**kwargs):calls['client']=kwargs
            async def __aenter__(self):return self
            async def __aexit__(self,*args):pass
            async def create_session(self,**kwargs):calls['session']=kwargs;return Session()
            async def list_models(self):
                calls['environment_token'] = os.environ.get('COPILOT_GITHUB_TOKEN')
                return [types.SimpleNamespace(id='fixture-model')]
        class Connection:
            @staticmethod
            def for_inprocess(**kwargs):return 'isolated-native'
        sdk=types.ModuleType('copilot');sdk.CopilotClient=Client;sdk.RuntimeConnection=Connection
        rpc=types.ModuleType('copilot.rpc');rpc.PermissionDecisionReject=type('Reject',(),{})
        rpc.NetworkAuthenticateBasicResult=lambda **kwargs:kwargs
        sdk_tools=types.ModuleType('copilot.tools')
        sdk_tools.Tool=lambda **kwargs:types.SimpleNamespace(**kwargs)
        sdk_tools.ToolResult=lambda **kwargs:types.SimpleNamespace(**kwargs)
        replies = b''.join(json.dumps({'type': 'tool_result', 'id': 'call' + str(i), 'text': '["app.py"]'}).encode() + b'\n' for i in range(2))
        output = io.StringIO()
        with patch.dict(sys.modules,{'copilot':sdk,'copilot.rpc':rpc,'copilot.tools':sdk_tools}), patch.dict(os.environ,{
                'VIBE_COPILOT_PROXY_PORT':'43210','VIBE_COPILOT_PROXY_PASSWORD':'fixture-proxy'}):
            with patch.object(sys, 'stdin', types.SimpleNamespace(buffer=io.BytesIO(replies))), patch.object(sys, 'stdout', output):
                result=asyncio.run(worker.request({'key':'fixture-account-token','listing':False,'model':'fixture',
                    'instructions':'System','history':'[{"role":"user","text":"Build"}]',
                    'tools':[{'name':'list_files','description':'List','parameters':{'type':'object'}}]}))
        self.assertIn('content',result)
        self.assertEqual(calls['sends'], 1)
        self.assertNotIn('response_schema', calls['send'])
        self.assertEqual(calls['send']['max_tool_turns'], 60)
        self.assertEqual(calls['tool_results'], ['["app.py"]'] * 2)
        self.assertEqual(len(output.getvalue().splitlines()), 2)
        self.assertEqual(calls['client']['mode'],'empty')
        self.assertFalse(calls['client']['github']['use_logged_in_user'])
        self.assertEqual(calls['client']['github']['token'],'fixture-account-token')
        self.assertEqual(calls['client']['network']['resolve_proxy'](None),'PROXY 127.0.0.1:43210')
        self.assertEqual(calls['session']['tools']['available_tools'],['list_files'])
        self.assertTrue(calls['session']['tools']['definitions'][0].skip_permission)
        self.assertTrue(calls['session']['tools']['definitions'][0].overrides_built_in_tool)
        self.assertFalse(calls['session']['enable_config_discovery'])
        self.assertFalse(calls['session']['skills']['enabled'])
        self.assertFalse(calls['session']['git']['enable_host_git_operations'])
        hook = calls['session']['hooks']['handlers']['on_pre_tool_use']
        self.assertEqual(hook({'toolName':'shell'})['permissionDecision'],'deny')
        self.assertEqual(hook({'toolName':'list_files'})['permissionDecision'],'allow')
        self.assertNotIn('fixture-account-token',calls['prompt'])
        with patch.dict(sys.modules,{'copilot':sdk,'copilot.rpc':rpc}), patch.dict(os.environ,{
                'VIBE_COPILOT_PROXY_PORT':'43210','VIBE_COPILOT_PROXY_PASSWORD':'fixture-proxy'}):
            result = asyncio.run(worker.request({'key':'gho_fixture-cli-token','listing':True,'oauth_environment':True}))
            self.assertEqual(result, {'models': ['fixture-model']})
            self.assertEqual(calls['environment_token'], 'gho_fixture-cli-token')
            self.assertEqual(calls['client']['github'], {'use_logged_in_user': True})
            self.assertEqual(calls['client']['mode'], 'empty')

    def test_cancellation_kills_helper_and_does_not_expose_stderr(self):
        class Cancelled(BaseException):pass
        with tempfile.TemporaryDirectory() as folder:
            def cancel():raise Cancelled()
            with self.assertRaises(Cancelled):
                runtime.run_process([sys.executable,'-I','-c','import time;time.sleep(30)'],
                    cwd=folder,env=runtime.environment(folder,folder),checkpoint=cancel)
            with self.assertRaises(Problem) as failure:
                runtime.run_process([sys.executable,'-I','-c','import sys;sys.stderr.write("fixture-private-token");sys.exit(1)'],
                    cwd=folder,env=runtime.environment(folder,folder))
            self.assertNotIn('fixture-private-token',str(failure.exception))

    def test_live_pipe_multiple_tools_share_one_process_and_results(self):
        script = '''import sys,json
initial=json.loads(sys.stdin.readline())
for i in range(2):
    print(json.dumps({'type':'tool','call':{'id':str(i),'name':'read_file','args':{'path':'app.py'}}}),flush=True)
    result=json.loads(sys.stdin.readline())
    assert result == {'type':'tool_result','id':str(i),'text':'fixture result'}
print(json.dumps({'content':'Complete'}),flush=True)
'''
        calls = []
        def action(call):
            calls.append(call)
            return 'fixture result'
        with tempfile.TemporaryDirectory() as folder:
            result = runtime.run_process([sys.executable, '-I', '-c', script], cwd=folder,
                env=runtime.environment(folder, folder), payload=b'{"history":"Build"}', on_tool=action)
        self.assertEqual(json.loads(result), {'content':'Complete'})
        self.assertEqual([call['id'] for call in calls], ['0', '1'])

    def test_pipe_rejects_malformed_and_post_completion_requests(self):
        for output in ('[]', '{"type":"tool","call":{},"extra":true}',
                       '{"content":"Done"}\\n{"type":"tool","call":{}}'):
            script = 'import sys;sys.stdin.readline();print(' + repr(output.replace('\\n', '\n')) + ',flush=True)'
            with self.subTest(output=output), tempfile.TemporaryDirectory() as folder:
                calls = []
                with self.assertRaisesRegex(Problem, 'invalid tool bridge'):
                    runtime.run_process([sys.executable, '-I', '-c', script], cwd=folder,
                        env=runtime.environment(folder, folder), payload=b'{}', on_tool=calls.append)
                self.assertEqual(calls, [])


class BrokerTests(unittest.TestCase):
    def test_only_copilot_domains_and_public_dns_destinations_are_allowed(self):
        for host in ['localhost','127.0.0.1','github.com.evil','api.githubcopilot.com.evil','evilgithubcopilot.com','example.com']:
            self.assertFalse(proxy.allowed(host))
        self.assertTrue(proxy.allowed('api.individual.githubcopilot.com'))
        self.assertTrue(proxy.allowed('api.github.com'))
        addresses=[(socket.AF_INET,socket.SOCK_STREAM,6,'',('127.0.0.1',443))]
        with patch.object(proxy.socket,'getaddrinfo',return_value=addresses):
            with self.assertRaises(OSError):proxy.connect_public('api.github.com')

    def test_broker_rejects_foreign_hosts_and_requires_per_helper_auth(self):
        with proxy.broker() as broker, patch.object(proxy,'connect_public') as connect:
            with socket.create_connection(broker.server_address,timeout=2) as client:
                client.sendall(b'CONNECT example.com:443 HTTP/1.1\r\n\r\n')
                self.assertEqual(client.recv(100),b'')
            with socket.create_connection(broker.server_address,timeout=2) as client:
                client.sendall(b'CONNECT api.github.com:443 HTTP/1.1\r\n\r\n')
                self.assertIn(b'407',client.recv(500))
            connect.assert_not_called()

    def test_authenticated_connect_tunnels_only_to_checked_peer(self):
        left,right=socket.socketpair()
        with proxy.broker() as broker, patch.object(proxy,'connect_public',return_value=left) as connect:
            with socket.create_connection(broker.server_address,timeout=2) as client:
                client.sendall(('CONNECT api.github.com:443 HTTP/1.1\r\nProxy-Authorization: '+broker.auth+'\r\n\r\n').encode())
                self.assertIn(b'200 Connection Established',client.recv(1000))
                right.sendall(b'fixture TLS bytes');self.assertEqual(client.recv(100),b'fixture TLS bytes')
                connect.assert_called_once_with('api.github.com')
        right.close();left.close()


if __name__=='__main__':unittest.main()
