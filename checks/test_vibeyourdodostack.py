"""Isolated agent, filesystem, provider, publication and HTTP regressions."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from dodo.services import discover_services, ServiceConfigError
from dodo.servicestore import ServiceStore, source_revision, StoreError
from dodo.updates import UpdateManager, UpdateError
from builtin.vibeyourdodostack.engine import Engine
from builtin.vibeyourdodostack.filesystem import SourceTree, WorkspaceSource, MAX_FILE
from builtin.vibeyourdodostack.models import Repository, Problem, identifier, pack
from builtin.vibeyourdodostack import providers
from builtin.vibeyourdodostack.sandbox import Sandbox
from builtin.vibeyourdodostack.copilot_auth import DeviceLogin, DEVICE_URL, TOKEN_URL
from builtin.vibeyourdodostack.publication import project_definition

REPO = Path(__file__).resolve().parents[1]


def wait_for(predicate, timeout=8):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(0.02)
    raise AssertionError('Timed out waiting for fixture state')


class Temporary(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix='dodo-vibe-')
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name).resolve()


class FileTests(Temporary):
    def test_attachment_limit_configuration(self):
        from builtin.vibeyourdodostack import limits
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(limits.upload_bytes(), 4 * 1024 * 1024)
            self.assertEqual(limits.attachment_bytes(), MAX_FILE)
            self.assertEqual(limits.attachment_count(), 100)
            self.assertEqual(limits.request_bytes(), 5 * 1024 * 1024)
        for value in ('-1', '1.5', '', 'unlimited', 'abc'):
            with self.subTest(value=value), patch.dict(os.environ, {'VIBE_MAX_UPLOAD_MB': value}):
                with self.assertRaises(ValueError):
                    limits.request_bytes()

    def test_instance_root_cannot_be_redirected_by_a_symbolic_link(self):
        outside = self.root / 'outside'
        outside.mkdir()
        (self.root / 'instance').symlink_to(outside, target_is_directory=True)
        repository = Repository(self.root / 'instance')
        with self.assertRaises(Problem):
            repository.prepare()
        self.assertEqual(list(outside.iterdir()), [])

    def test_scoped_files_revisions_links_special_files_and_limits(self):
        tree = SourceTree(self.root / 'project')
        tree.write('nested/a.py', b'first\n', 'new')
        current = hashlib.sha256(b'first\n').hexdigest()
        tree.write('nested/a.py', b'second\n', current)
        with self.assertRaises(Problem):
            tree.write('nested/a.py', b'wrong', current)
        self.assertEqual(tree.read('nested/a.py'), b'second\n')
        for path in ('../outside.py', '/etc/passwd', 'nested/../outside.py', 'nested//a.py',
                     '.env', 'instance/a.py', '.git/config', 'nested\\a.py', 'vault.key', 'secrets.json'):
            with self.subTest(path=path), self.assertRaises(Problem):
                tree.write(path, b'blocked')
        outside = self.root / 'private.py'
        outside.write_text('private fixture')
        (tree.root / 'link.py').symlink_to(outside)
        os.link(outside, tree.root / 'hard.py')
        (tree.root / 'directory').symlink_to(self.root, target_is_directory=True)
        os.mkfifo(tree.root / 'pipe.py')
        for path in ('link.py', 'hard.py', 'directory/private.py', 'pipe.py'):
            for operation in (lambda: tree.read(path), lambda: tree.write(path, b'blocked')):
                with self.subTest(path=path), self.assertRaises(Problem):
                    operation()
        self.assertEqual(outside.read_text(), 'private fixture')
        self.assertNotIn('hard.py', tree.files())
        with self.assertRaises(Problem):
            tree.write('large.py', b'x' * (MAX_FILE + 1))
        revision = hashlib.sha256(tree.read('nested/a.py')).hexdigest()
        tree.delete('nested/a.py', revision)
        self.assertFalse((tree.root / 'nested/a.py').exists())

    def test_source_inventory_excludes_runtime_and_manifest_data(self):
        service = self.root / 'services/example'
        service.mkdir(parents=True)
        (service / 'app.py').write_text('app = None\n')
        (service / 'logo.png').write_bytes(b'png')
        (service / 'service.json').write_text(pack(dict(id='example', name='Example', description='Fixture',
            entrypoint='app:app', logo='logo.png', backup={'description': 'Data', 'paths': [{'path': '/custom-private', 'kind': 'directory'}]})))
        for relative in ('.env', 'instance/secret.txt', 'custom-private/personal.json', 'uploads/photo.png', 'server.key', 'data.sqlite3'):
            file = service / relative
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text('private fixture')
        (self.root / '.env').write_text('ROOT_SECRET=private')
        (self.root / 'server.py').write_text('SOURCE = True\n')
        source = WorkspaceSource(self.root)
        inventory = source.inventory()
        self.assertIn('server.py', inventory)
        self.assertIn('services/example/app.py', inventory)
        self.assertFalse(any('private' in path or '.env' in path or '.key' in path for path in inventory))
        with self.assertRaises(Problem):
            source.read('services/example/custom-private/personal.json')
        copy = self.root / 'snapshot'
        source.copy_to(copy)
        self.assertTrue((copy / 'services/example/app.py').is_file())
        self.assertFalse((copy / 'services/example/instance').exists())

    def test_admin_only_manifest_is_strict(self):
        shutil.copytree(REPO / 'builtin/vibeyourdodostack', self.root / 'vibe', ignore=shutil.ignore_patterns('instance', '__pycache__'))
        found = discover_services(self.root)
        self.assertTrue(found['vibeyourdodostack'].admin_only)
        path = self.root / 'vibe/service.json'
        data = json.loads(path.read_text())
        del data['admin_label']
        path.write_text(pack(data))
        with self.assertRaises(ServiceConfigError):
            discover_services(self.root)


class Accounts:
    def __init__(self):
        self.allowed = True
        self.version = 1
    def account(self, account):
        return {'id': account, 'approved': True, 'is_owner': self.allowed}
    def session_version(self, account):
        return self.version
    def needs_terms(self, account):
        return False


class EngineTests(Temporary):
    def setUp(self):
        super().setUp()
        self.repo = Repository(self.root / 'instance')
        self.updates = UpdateManager(self.root)
        self.accounts = Accounts()
        self.engine = Engine(self.repo, root=self.root, updates=self.updates, accounts=self.accounts, service_id='vibeyourdodostack')
        self.project_id, self.chat_id, self.connection_id = [identifier() for _ in range(3)]
        self.key = 'fixture-provider-credential-abcdef'
        ref = self.repo.save_secret(self.key)
        with self.repo.store.transaction() as db:
            db.execute('INSERT INTO projects VALUES (?,?,?,?,?)', (self.project_id, 1, 'Fixture', '', time.time()))
            db.execute('INSERT INTO chats VALUES (?,?,?,?)', (self.chat_id, self.project_id, 'Build', time.time()))
            db.execute('INSERT INTO connections(id,account_id,name,provider,endpoint,secret_ref) VALUES (?,?,?,?,?,?)',
                       (self.connection_id, 1, 'Fixture', 'openai', providers.DEFAULTS['openai'], ref))
        self.tree = SourceTree(self.repo.project_dir(self.project_id))
        self.tree.write('README.md', b'Initial\n')
        self.addCleanup(self.stop_worker)

    def stop_worker(self):
        if self.engine.worker and self.engine.worker.is_alive():
            self.engine.stop.set()
            self.engine.worker.join(5)

    def start(self, responder, approval='all'):
        self.provider_patch = patch('builtin.vibeyourdodostack.engine.providers.complete', side_effect=responder)
        self.provider_patch.start()
        self.addCleanup(self.provider_patch.stop)
        return self.engine.start(1, self.chat_id, self.connection_id, 'gpt-4.1', 'Build a fixture ' + self.key, approval)

    def pending(self, run_id, name):
        def find():
            with self.repo.store.transaction() as db:
                row = db.execute("SELECT calls.* FROM calls JOIN runs ON runs.id=calls.run_id "
                    "WHERE run_id=? AND name=? AND calls.state='pending' AND runs.state='waiting'", (run_id, name)).fetchone()
            return dict(row) if row else None
        return wait_for(find)

    def done(self, run_id):
        self.engine.worker.join(8)
        self.assertFalse(self.engine.worker.is_alive())
        self.assertFalse(self.updates.maintenance)
        self.assertIsNone(self.updates.interactive_job)
        self.assertTrue(self.updates.operation.acquire(blocking=False))
        self.updates.operation.release()
        return self.repo.run(1, run_id)

    def test_large_context_is_read_on_demand_and_isolated(self):
        from builtin.vibeyourdodostack.tools import Tools
        attachment = identifier()
        body = ('<html>' + 'õ' * 700000 + 'NEEDLE_AT_END</html>').encode()
        directory = self.repo.instance / 'context'
        directory.mkdir()
        (directory / attachment).write_bytes(body)
        with self.repo.store.transaction() as db:
            db.execute('INSERT INTO attachments VALUES (?,?,?,?,?,?)', (attachment, self.chat_id, 'large.html', 'text/plain', len(body), time.time()))
        tools = Tools(self.repo, self.project_id, self.chat_id, self.engine.workspace, self.engine.sandbox)
        args = {'path': 'context/' + attachment, 'offset': 699999, 'limit': 100}
        with patch.dict(os.environ, {'VIBE_MAX_ATTACHMENT_KB': '0'}):
            excerpt = tools.execute('read_context', args, lambda: None)
            self.assertIn('NEEDLE_AT_END', excerpt['content'])
            matches = tools.execute('search_context', {'path': args['path'], 'query': 'NEEDLE_AT_END', 'offset': 0}, lambda: None)
            self.assertEqual(matches['matches'][0]['offset'], 700006)
            self.assertLess(len(pack(matches)), 2000)
            self.assertNotIn('content', tools.execute('list_context', {}, lambda: None)[0])
            other = Tools(self.repo, self.project_id, 'different-chat', self.engine.workspace, self.engine.sandbox)
            with self.assertRaises(Problem):
                other.execute('read_context', args, lambda: None)
            tools.blocked_reads.add(('context', args['path']))
            with self.assertRaises(Problem):
                tools.attachment(attachment)
            with self.assertRaises(Problem):
                tools.execute('search_context', {'path': args['path'], 'query': 'NEEDLE', 'offset': 0}, lambda: None)
            def responder(connection, model, system, messages, definitions, delta, checkpoint, **kwargs):
                self.assertIn('context/' + attachment, messages[0]['text'])
                self.assertNotIn('NEEDLE_AT_END', pack(messages))
                self.assertFalse(messages[0].get('images'))
                return {'role': 'assistant', 'text': 'Read on demand', 'calls': []}
            with patch.object(providers, 'complete', side_effect=responder):
                run = self.engine.start(1, self.chat_id, self.connection_id, 'gpt-4.1', 'Inspect HTML', 'auto', attachment_ids=[attachment])
                self.assertEqual(self.done(run)['state'], 'done')

    def test_failed_schema_preview_and_execution_return_results_then_retry(self):
        from builtin.vibeyourdodostack.tools import Tools
        count = 0
        original_preview, original_execute = Tools.preview, Tools.execute
        def preview(tools, name, args):
            if name == 'copy_attachment':
                raise OSError('private-preview-secret')
            return original_preview(tools, name, args)
        def execute(tools, name, args, checkpoint):
            if name == 'list_files':
                raise OSError('private-execution-secret')
            return original_execute(tools, name, args, checkpoint)
        def responder(connection, model, system, messages, definitions, delta, checkpoint, **kwargs):
            nonlocal count
            count += 1
            if count == 1:
                return {'role': 'assistant', 'text': '', 'calls': [
                    {'id': 'bad-schema', 'name': 'read_file', 'args': {'scope': 'project'}},
                    {'id': 'bad-preview', 'name': 'copy_attachment', 'args': {'attachment_id': 'missing', 'path': 'asset.png', 'expected': 'new'}},
                    {'id': 'bad-execution', 'name': 'list_files', 'args': {'scope': 'project'}}]}
            if count == 2:
                results = [json.loads(m['text']) for m in messages if m['role'] == 'tool']
                self.assertEqual(len(results), 3)
                self.assertTrue(all(result['ok'] is False for result in results))
                self.assertNotIn('private-preview-secret', pack(results))
                self.assertNotIn('private-execution-secret', pack(results))
                return {'role': 'assistant', 'text': '', 'calls': [
                    {'id': 'corrected', 'name': 'read_file', 'args': {'scope': 'project', 'path': 'README.md'}}]}
            self.assertIn('Initial', messages[-1]['text'])
            return {'role': 'assistant', 'text': 'Recovered', 'calls': []}
        with patch.object(Tools, 'preview', preview), patch.object(Tools, 'execute', execute):
            run = self.start(responder, approval='mutations')
            self.assertEqual(self.done(run)['state'], 'done')
        self.assertEqual(count, 3)

    def test_copilot_completes_reads_edits_answers_denials_and_checks_in_one_request(self):
        from builtin.vibeyourdodostack import copilot_runtime
        results = []
        with self.repo.store.transaction() as db:
            db.execute("UPDATE connections SET provider='copilot',endpoint='' WHERE id=?", (self.connection_id,))
        def managed(**data):
            self.assertNotIn(self.key, data['history'])
            action = data['on_tool']
            def call(name, args):
                result = action({'id':'native-' + str(len(results)), 'name':name, 'args':args})
                self.assertNotIn(self.key, result)
                results.append(result)
                return result
            self.assertFalse(json.loads(call('read_file', {'scope': 'project'}))['ok'])
            self.assertFalse(json.loads(call('read_file', {'scope': 'project', 'path': 'missing.py'}))['ok'])
            self.assertIn('README.md', call('list_files', {'scope':'project'}))
            source = json.loads(call('read_file', {'scope':'project', 'path':'README.md'}))
            call('write_file', {'path':'README.md', 'content':'Completed ' + self.key, 'expected':source['revision']})
            self.assertEqual(call('ask_user', {'question':'Choose a color'}), 'Blue')
            call('write_file', {'path':'denied.py', 'content':'VALUE=1', 'expected':'new'})
            self.assertIn('User denied', call('write_file', {'path':'DENIED.py', 'content':'VALUE=2', 'expected':'new'}))
            call('run_checks', {'command':'python -m unittest'})
            return {'content':'Completed and checked ' + self.key}
        with patch.object(copilot_runtime, 'request', side_effect=managed) as remote, \
             patch.object(self.engine.sandbox, 'run', return_value={'exit_code':0,'output':'Fixture passed'}) as check:
            run_id = self.engine.start(1, self.chat_id, self.connection_id, 'fixture-model', 'Finish the app', 'mutations')
            write = self.pending(run_id, 'write_file')
            self.assertEqual(self.tree.read('README.md'), b'Initial\n')
            self.engine.decision(1, run_id, write['id'], 'approve')
            question = self.pending(run_id, 'ask_user')
            self.engine.decision(1, run_id, question['id'], 'answer', 'Blue')
            denied = self.pending(run_id, 'write_file')
            self.engine.decision(1, run_id, denied['id'], 'deny')
            checks = self.pending(run_id, 'run_checks')
            self.engine.decision(1, run_id, checks['id'], 'approve')
            self.assertEqual(self.done(run_id)['state'], 'done')
            remote.assert_called_once()
            check.assert_called_once()
        self.assertEqual(len(results), 9)
        self.assertEqual(self.tree.read('README.md'), b'Completed [credential removed]')
        self.assertNotIn('denied.py', self.tree.files())
        self.assertNotIn('DENIED.py', self.tree.files())

    def test_copilot_duplicate_tool_id_fails_without_replaying_or_reprompting(self):
        from builtin.vibeyourdodostack import copilot_runtime
        with self.repo.store.transaction() as db:
            db.execute("UPDATE connections SET provider='copilot',endpoint='' WHERE id=?", (self.connection_id,))
        def managed(**data):
            call = {'id':'duplicate', 'name':'write_file', 'args':{'path':'once.py','content':'VALUE=1','expected':'new'}}
            data['on_tool'](call)
            data['on_tool'](call)
            self.fail('Duplicate action should terminate the request')
        with patch.object(copilot_runtime, 'request', side_effect=managed) as remote:
            run_id = self.engine.start(1, self.chat_id, self.connection_id, 'fixture-model', 'Finish', 'auto')
            self.assertEqual(self.done(run_id)['state'], 'failed')
            remote.assert_called_once()
        self.assertEqual(self.tree.read('once.py'), b'VALUE=1')
        with self.repo.store.transaction() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM calls WHERE run_id=?', (run_id,)).fetchone()[0], 1)

    def test_real_loop_approvals_questions_revisions_and_secret_redaction(self):
        responses = iter([
            {'role': 'assistant', 'text': 'Creating a view', 'calls': [{'id': 'w1', 'name': 'write_file', 'args': {'path': 'view.py', 'content': 'VALUE = 1\n', 'expected': 'new'}}]},
            {'role': 'assistant', 'text': 'A question', 'calls': [{'id': 'q1', 'name': 'ask_user', 'args': {'question': 'Which color?'}}]},
            {'role': 'assistant', 'text': 'Finished ' + self.key, 'calls': []},
        ])
        def responder(connection, model, system, history, tools, delta, checkpoint):
            self.assertNotIn(self.key, pack(history))
            result = next(responses)
            delta(result['text'])
            return result
        run_id = self.start(responder)
        call = self.pending(run_id, 'write_file')
        self.assertFalse((self.tree.root / 'view.py').exists())
        self.assertTrue(self.updates.maintenance)
        with self.assertRaises(Problem):
            self.engine.decision(2, run_id, call['id'], 'approve')
        self.engine.decision(1, run_id, call['id'], 'approve')
        with self.assertRaises(Problem):
            self.engine.decision(1, run_id, call['id'], 'approve')
        question = self.pending(run_id, 'ask_user')
        self.assertEqual(self.tree.read('view.py'), b'VALUE = 1\n')
        self.engine.decision(1, run_id, question['id'], 'answer', 'Green')
        self.assertEqual(self.done(run_id)['state'], 'done')
        with self.repo.store.transaction() as db:
            content = pack([tuple(row) for row in db.execute('SELECT body FROM events')])
            content += pack([tuple(row) for row in db.execute('SELECT body FROM messages')])
        self.assertNotIn(self.key, content)
        self.assertIn('credential removed', content)
        self.assertIn('Green', content)
        credentials = list((self.repo.instance / 'credentials').iterdir())
        self.assertEqual(credentials[0].stat().st_mode & 0o777, 0o600)

    def test_default_policy_and_atomic_bulk_approval_leave_questions_unanswered(self):
        responses = iter([
            {'role': 'assistant', 'text': '', 'calls': [{'id': 'r', 'name': 'read_file', 'args': {'scope': 'project', 'path': 'README.md'}}]},
            {'role': 'assistant', 'text': '', 'calls': [
                {'id': 'a', 'name': 'write_file', 'args': {'path': 'a.py', 'content': 'A=1\n', 'expected': 'new'}},
                {'id': 'b', 'name': 'write_file', 'args': {'path': 'b.py', 'content': 'B=2\n', 'expected': 'new'}},
                {'id': 'q', 'name': 'ask_user', 'args': {'question': 'Continue?'}}]},
            {'role': 'assistant', 'text': 'Done', 'calls': []},
        ])
        with patch('builtin.vibeyourdodostack.engine.providers.complete', side_effect=lambda *args: next(responses)):
            run = self.engine.start(1, self.chat_id, self.connection_id, 'gpt-4.1', 'Build')
            self.pending(run, 'write_file')
            self.assertEqual(self.repo.run(1, run)['approval'], 'mutations')
            with self.repo.store.transaction() as db:
                self.assertEqual(db.execute("SELECT state FROM calls WHERE name='read_file'").fetchone()[0], 'complete')
                rows = [dict(row) for row in db.execute("SELECT id,name FROM calls WHERE run_id=? AND state='pending'", (run,))]
            ids = [row['id'] for row in rows if row['name'] != 'ask_user']
            question = next(row['id'] for row in rows if row['name'] == 'ask_user')
            with self.assertRaises(Problem): self.engine.approve_pending(2, run, ids)
            for invalid in [[], ids + [question], ids + [ids[0]], ids + ['stale-id']]:
                with self.assertRaises(Problem): self.engine.approve_pending(1, run, invalid)
            with self.repo.store.transaction() as db:
                self.assertEqual(db.execute("SELECT count(*) FROM calls WHERE run_id=? AND state='approved'", (run,)).fetchone()[0], 0)
            self.engine.approve_pending(1, run, ids)
            wait_for(lambda: (self.tree.root / 'a.py').is_file() and (self.tree.root / 'b.py').is_file())
            self.pending(run, 'ask_user')
            self.assertEqual(self.tree.read('a.py'), b'A=1\n')
            self.assertEqual(self.tree.read('b.py'), b'B=2\n')
            with self.assertRaises(Problem): self.engine.approve_pending(1, run, ids)
            self.engine.decision(1, run, question, 'answer', 'Yes')
            self.assertEqual(self.done(run)['state'], 'done')

    def test_approve_all_policy_executes_tools_but_still_waits_for_questions(self):
        responses = iter([
            {'role': 'assistant', 'text': '', 'calls': [
                {'id': 'w', 'name': 'write_file', 'args': {'path': 'automatic.py', 'content': 'AUTO=1\n', 'expected': 'new'}},
                {'id': 'q', 'name': 'ask_user', 'args': {'question': 'Which title?'}}]},
            {'role': 'assistant', 'text': 'Done', 'calls': []},
        ])
        run = self.start(lambda *args: next(responses), approval='auto')
        question = self.pending(run, 'ask_user')
        self.assertEqual(self.tree.read('automatic.py'), b'AUTO=1\n')
        self.engine.decision(1, run, question['id'], 'answer', 'My service')
        self.assertEqual(self.done(run)['state'], 'done')

    def test_denial_blocks_same_target_across_mutation_tools_and_changed_args(self):
        revision = hashlib.sha256(self.tree.read('README.md')).hexdigest()
        responses = iter([
            {'role': 'assistant', 'text': '', 'calls': [{'id': 'first', 'name': 'write_file', 'args': {'path': 'README.md', 'content': 'Denied\n', 'expected': revision}}]},
            {'role': 'assistant', 'text': '', 'calls': [{'id': 'retry', 'name': 'delete_file', 'args': {'path': 'readme.md', 'expected': revision}}]},
            {'role': 'assistant', 'text': 'Stopped changing that target', 'calls': []},
        ])
        run_id = self.start(lambda *args: next(responses))
        call = self.pending(run_id, 'write_file')
        self.engine.decision(1, run_id, call['id'], 'deny')
        self.assertEqual(self.done(run_id)['state'], 'done')
        self.assertEqual(self.tree.read('README.md'), b'Initial\n')
        with self.repo.store.transaction() as db:
            rows = db.execute('SELECT result FROM calls WHERE run_id=?', (run_id,)).fetchall()
        self.assertEqual(len(rows), 2)
        self.assertTrue(all(row[0].startswith('User denied') for row in rows))

    def test_denied_reads_cannot_be_retrieved_by_search_or_commands(self):
        responses = iter([
            {'role': 'assistant', 'text': '', 'calls': [{'id': 'read', 'name': 'read_file', 'args': {'scope': 'project', 'path': 'README.md'}}]},
            {'role': 'assistant', 'text': '', 'calls': [{'id': 'search', 'name': 'search_files', 'args': {'scope': 'project', 'query': 'Initial'}}]},
            {'role': 'assistant', 'text': '', 'calls': [{'id': 'check', 'name': 'run_checks', 'args': {'command': 'cat README.md'}}]},
            {'role': 'assistant', 'text': 'Finished independent work', 'calls': []},
        ])
        with patch.object(self.engine.sandbox, 'run', side_effect=AssertionError('Denied reads must not reach a command')):
            run_id = self.start(lambda *args: next(responses))
            self.engine.decision(1, run_id, self.pending(run_id, 'read_file')['id'], 'deny')
            self.engine.decision(1, run_id, self.pending(run_id, 'search_files')['id'], 'approve')
            self.engine.decision(1, run_id, self.pending(run_id, 'run_checks')['id'], 'approve')
            self.assertEqual(self.done(run_id)['state'], 'done')
        with self.repo.store.transaction() as db:
            search = db.execute("SELECT result FROM calls WHERE run_id=? AND name='search_files'", (run_id,)).fetchone()[0]
            check = db.execute("SELECT result FROM calls WHERE run_id=? AND name='run_checks'", (run_id,)).fetchone()[0]
        self.assertEqual(search, '[]')
        self.assertIn('indirectly read', check)

    def test_batch_and_slice_reads_share_denials_with_single_reads(self):
        responses = iter([
            {'role':'assistant','text':'','calls':[{'id':'batch','name':'read_files','args':{'scope':'project','paths':['README.md']}}]},
            {'role':'assistant','text':'','calls':[
                {'id':'slice','name':'read_file_slice','args':{'scope':'project','path':'README.md','offset':0,'limit':100}},
                {'id':'single','name':'read_file','args':{'scope':'project','path':'README.md'}},
                {'id':'batch2','name':'read_files','args':{'scope':'project','paths':['README.md','other.py']}}]},
            {'role':'assistant','text':'Done','calls':[]}])
        run_id = self.start(lambda *args:next(responses))
        self.engine.decision(1,run_id,self.pending(run_id,'read_files')['id'],'deny')
        self.assertEqual(self.done(run_id)['state'],'done')
        with self.repo.store.transaction() as db:
            results = [row[0] for row in db.execute('SELECT result FROM calls WHERE run_id=?',(run_id,))]
        self.assertEqual(len(results),4)
        self.assertTrue(all(result.startswith('User denied') for result in results))

    def test_new_check_recipes_cannot_bypass_a_denied_check(self):
        responses = iter([
            {'role':'assistant','text':'','calls':[{'id':'tests','name':'run_tests','args':{'directory':'.','pattern':'test_*.py'}}]},
            {'role':'assistant','text':'','calls':[
                {'id':'js','name':'check_javascript','args':{}},
                {'id':'smoke','name':'smoke_test','args':{'cases':[{'method':'GET','path':'/','actor':'member','status':200}]}},
                {'id':'shell','name':'run_checks','args':{'command':'echo changed'}}]},
            {'role':'assistant','text':'Done','calls':[]}])
        with patch.object(self.engine.sandbox,'probe',side_effect=AssertionError('Denied checks must not execute')), \
             patch.object(self.engine.sandbox,'run',side_effect=AssertionError('Denied checks must not execute')):
            run_id = self.start(lambda *args:next(responses))
            self.engine.decision(1,run_id,self.pending(run_id,'run_tests')['id'],'deny')
            self.assertEqual(self.done(run_id)['state'],'done')
        with self.repo.store.transaction() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM calls WHERE run_id=? AND result LIKE 'User denied%'",(run_id,)).fetchone()[0],4)

    def test_large_tool_results_keep_valid_json_and_explicit_truncation(self):
        replies = []
        def responder(connection,model,system,history,tools,delta,checkpoint):
            if not replies:
                replies.append(True)
                return {'role':'assistant','text':'','calls':[{'id':'output','name':'run_checks','args':{'command':'fixture'}}]}
            result = json.loads(history[-1]['text'])
            self.assertTrue(result['truncated'])
            self.assertLessEqual(len(history[-1]['text']),180000)
            return {'role':'assistant','text':'Output limit reported','calls':[]}
        with patch.object(self.engine.sandbox,'run',return_value={'output':'\\'*160000,'exit_code':0}):
            run_id = self.start(responder,approval='auto')
            self.assertEqual(self.done(run_id)['state'],'done')

    def test_pause_resume_requires_fresh_approval_and_never_replays_on_restart(self):
        responses = iter([
            {'role': 'assistant', 'text': '', 'calls': [{'id': 'w', 'name': 'write_file', 'args': {'path': 'new.py', 'content': 'OK=1\n', 'expected': 'new'}}]},
            {'role': 'assistant', 'text': 'Done', 'calls': []}])
        run_id = self.start(lambda *args: next(responses))
        first = self.pending(run_id, 'write_file')
        self.engine.control(1, run_id, 'pause')
        self.assertEqual(self.done(run_id)['state'], 'paused')
        self.assertFalse((self.tree.root / 'new.py').exists())
        self.engine.control(1, run_id, 'resume')
        call = self.pending(run_id, 'write_file')
        self.assertEqual(call['id'], first['id'])
        self.engine.decision(1, run_id, call['id'], 'approve')
        self.assertEqual(self.done(run_id)['state'], 'done')
        self.assertEqual(self.tree.read('new.py'), b'OK=1\n')
        with self.repo.store.transaction() as db:
            db.execute("UPDATE runs SET state='running' WHERE id=?", (run_id,))
            db.execute("UPDATE calls SET state='executing' WHERE run_id=?", (run_id,))
        self.repo.recover()
        self.assertEqual(self.repo.run(1, run_id)['state'], 'interrupted')
        with self.assertRaisesRegex(Problem, 'may have completed'):
            self.engine.control(1, run_id, 'resume')
        self.engine.control(1, run_id, 'cancel')
        self.assertEqual(self.repo.run(1, run_id)['state'], 'cancelled')

    def test_permission_revocation_and_lost_browser_release_maintenance(self):
        result = {'role': 'assistant', 'text': '', 'calls': [{'id': 'q', 'name': 'ask_user', 'args': {'question': 'Continue?'}}]}
        run_id = self.start(lambda *args: result)
        self.pending(run_id, 'ask_user')
        self.accounts.allowed = False
        self.assertEqual(self.done(run_id)['state'], 'failed')
        self.accounts.allowed = True
        run_id = self.engine.start(1, self.chat_id, self.connection_id, 'gpt-4.1', 'Next')
        self.pending(run_id, 'ask_user')
        with self.repo.store.transaction() as db:
            db.execute('UPDATE runs SET heartbeat=? WHERE id=?', (time.time() - 301, run_id))
        self.assertEqual(self.done(run_id)['state'], 'paused')

    def test_project_concurrency_and_host_change_do_not_grant_host_writes(self):
        result = {'role': 'assistant', 'text': '', 'calls': [{'id': 'q', 'name': 'ask_user', 'args': {'question': 'Wait'}}]}
        run_id = self.start(lambda *args: result)
        self.pending(run_id, 'ask_user')
        with self.assertRaises(Problem):
            self.engine.start(1, self.chat_id, self.connection_id, 'gpt-4.1', 'Conflicting job')
        self.engine.control(1, run_id, 'cancel')
        self.done(run_id)
        self.provider_patch.stop()
        with patch('builtin.vibeyourdodostack.engine.providers.complete', return_value={'role': 'assistant', 'text': 'Missing API',
              'calls': [{'id': 'host', 'name': 'request_host_change', 'args': {'reason': 'Need another host API'}}]}):
            run_id = self.engine.start(1, self.chat_id, self.connection_id, 'gpt-4.1', 'Request host support', 'mutations')
            self.assertEqual(self.done(run_id)['state'], 'failed')
        self.assertFalse((self.root / 'server.py').exists())

    def test_provider_failure_never_executes_partial_tool(self):
        def fail(*args):
            raise Problem('The provider failed safely.')
        run_id = self.start(fail)
        self.assertEqual(self.done(run_id)['state'], 'failed')
        self.assertEqual(self.tree.files(), ['README.md'])

    def test_credentials_configured_after_old_messages_are_still_redacted(self):
        with self.repo.store.transaction() as db:
            self.repo.message(db, self.chat_id, None, {'role': 'user', 'text': 'Earlier text ' + self.key})
        def responder(connection, model, system, history, tools, delta, checkpoint):
            self.assertNotIn(self.key, pack(history))
            self.assertIn('[credential removed]', pack(history))
            return {'role': 'assistant', 'text': 'Checked', 'calls': []}
        run_id = self.start(responder)
        self.assertEqual(self.done(run_id)['state'], 'done')

    def test_opencode_native_protocol_is_pinned_through_explicit_verification(self):
        with self.repo.store.transaction() as db:
            db.execute("UPDATE connections SET provider='opencode',endpoint=? WHERE id=?",
                       (providers.DEFAULTS['opencode'], self.connection_id))
        def responder(connection, *args):
            self.assertEqual(connection['provider'], 'opencode')
            self.assertEqual(connection['protocol'], 'chat')
            return {'role': 'assistant', 'text': 'Protocol retained', 'calls': []}
        with patch.object(providers, 'capabilities', return_value={'tools': None, 'images': None, 'protocol': 'chat', 'source': 'Fixture catalog'}), \
             patch.object(providers, 'complete', side_effect=responder):
            run_id = self.engine.start(1, self.chat_id, self.connection_id, 'fixture-model', 'Build', verified={'images': False})
            completed = self.done(run_id)
        self.assertEqual(completed['state'], 'done')
        self.assertEqual(json.loads(completed['capabilities'])['protocol'], 'chat')


class ProviderTests(unittest.TestCase):
    def test_templates_cover_every_provider_without_credentials(self):
        templates = providers.templates()
        self.assertEqual({row['id'] for row in templates}, set(providers.LABELS))
        self.assertEqual(len(templates), 9)
        for row in templates:
            self.assertEqual(row['endpoint'], providers.DEFAULTS[row['id']])
            self.assertNotIn('key', row)
        self.assertEqual(next(row['auth'] for row in templates if row['id'] == 'copilot'), 'github_device')
    def test_gateway_catalog_capabilities_and_opencode_native_routing(self):
        router_entry = {'id': 'vendor/fixture', 'supported_parameters': ['tools'],
                        'architecture': {'input_modalities': ['text', 'image']}}
        opencode_entry = {'id': 'fixture-claude', 'type': 'chat',
            'capabilities': {'tools': {'supported': True}}, 'modalities': {'input': ['text', 'image/png']},
            'api': {'messages': {'base_url': 'https://untrusted.invalid/never-use-this'}}}
        with patch.object(providers, 'request_data', return_value={'data': [router_entry]}) as request:
            connection = {'provider': 'openrouter'}
            listed = providers.models(connection)
            self.assertTrue(listed[0]['capabilities']['tools'])
            self.assertTrue(listed[0]['capabilities']['images'])
            request.assert_called_once_with(connection, '/models')
            connection['models'] = listed
            self.assertTrue(providers.capabilities(connection, 'vendor/fixture')['images'])
            self.assertEqual(request.call_count, 1)
        with patch.object(providers, 'request_data', return_value={'data': [opencode_entry]}) as request:
            connection = {'provider': 'opencode'}
            caps = providers.capabilities(connection, 'fixture-claude')
            self.assertEqual(caps['protocol'], 'anthropic')
            self.assertTrue(caps['images'])
            request.assert_called_once_with(connection, '/v1/models')
            connection['protocol'] = caps['protocol']
            path, payload = providers.build_request(connection, 'fixture-claude', 'System', [{'role': 'user', 'text': 'Hello'}], [])
            self.assertEqual(path, '/anthropic/v1/messages')
            self.assertEqual(payload['system'], 'System')
        with self.assertRaises(Problem):
            providers.build_request({'provider': 'opencode'}, 'unreported', '', [], [])
        self.assertTrue(providers.model_capabilities('groq', 'llama-3.3-70b-versatile')['tools'])
        self.assertFalse(providers.model_capabilities('groq', 'llama-3.3-70b-versatile')['images'])
        self.assertTrue(providers.model_capabilities('groq', 'qwen/qwen3.8-27b')['images'])
        self.assertIsNone(providers.model_capabilities('groq', 'unreported-new-model')['tools'])
        self.assertFalse(providers.model_capabilities('openrouter', 'no-tools', {
            'supported_parameters': [], 'architecture': {'input_modalities': ['text']}})['tools'])

    def test_copilot_managed_bridge_keeps_tools_in_local_approval_engine(self):
        from builtin.vibeyourdodostack import copilot_runtime
        action = lambda call: 'Local result'
        with patch.object(copilot_runtime, 'request', return_value={'content': 'Completed'}) as managed:
            result = providers.complete({'provider': 'copilot', 'key': 'fixture-copilot-token'}, 'fixture', 'System',
                [{'role': 'user', 'text': 'Build'}], [], lambda value: None, lambda: None, on_tool=action)
        self.assertEqual(result, {'role':'assistant', 'text':'Completed', 'calls':[]})
        self.assertIs(managed.call_args.kwargs['on_tool'], action)
        self.assertEqual(managed.call_args.kwargs['key'], 'fixture-copilot-token')
        self.assertNotIn('fixture-copilot-token', managed.call_args.kwargs['history'])
        self.assertNotIn('fixture-copilot-token', managed.call_args.kwargs['instructions'])
        with patch.object(copilot_runtime, 'request', return_value={'models': ['fixture-model']}):
            self.assertEqual(providers.models({'provider': 'copilot', 'key': 'fixture'})[0]['id'], 'fixture-model')

    def test_native_tool_history_images_and_gemini_signatures(self):
        history = [{'role': 'user', 'text': 'Build', 'images': [{'mime': 'image/png', 'data': 'aW1hZ2U='}]},
            {'role': 'assistant', 'text': '', 'calls': [{'id': 'tool1', 'name': 'list_files', 'args': {'scope': 'project'}}],
             '_gemini': [{'functionCall': {'name': 'list_files', 'args': {'scope': 'project'}}, 'thoughtSignature': 'signature-fixture'}]},
            {'role': 'tool', 'call_id': 'tool1', 'name': 'list_files', 'text': '["app.py"]'}]
        for provider in ('openai', 'anthropic', 'gemini', 'ollama', 'ollama_cloud', 'openrouter', 'groq'):
            path, data = providers.build_request({'provider': provider}, 'fixture-model', 'System', history, [])
            self.assertIn('Build', pack(data))
            self.assertIn('aW1hZ2U=', pack(data))
            self.assertIn('list_files', pack(data))
            if provider == 'gemini':
                self.assertIn('signature-fixture', pack(data))
        self.assertIsNone(providers.model_capabilities('openai', 'unknown-model')['images'])
        self.assertFalse(providers.model_capabilities('copilot', 'any')['images'])
        self.assertTrue(providers.model_capabilities('ollama', 'fixture', {'capabilities': ['tools', 'vision']})['images'])

    def test_copilot_never_extracts_actions_from_final_text_or_uses_legacy_fallback(self):
        from builtin.vibeyourdodostack import copilot_runtime
        from builtin.vibeyourdodostack.tools import DEFINITIONS
        envelope = pack({'text': 'Read source', 'calls': [{'name': 'list_files', 'args': {'scope': 'project'}}]})
        for content in ('Completed', envelope, '\n```json\n' + envelope + '\n```\n'):
            with self.subTest(content=content), patch.object(copilot_runtime, 'request', return_value={'content': content}) as managed:
                result = providers.complete({'provider': 'copilot'}, 'fixture', 'System', [], DEFINITIONS,
                    lambda x: None, lambda: None, on_tool=lambda call: 'Approved result')
                self.assertEqual(result['text'], content)
                self.assertEqual(result['calls'], [])
                self.assertNotIn('response_schema', managed.call_args.kwargs)
                self.assertEqual(managed.call_args.kwargs['tools'], DEFINITIONS)
        for content in ('', None, []):
            with self.subTest(content=content), patch.object(copilot_runtime, 'request', return_value={'content': content}):
                with self.assertRaisesRegex(Problem, 'without a final'):
                    providers.complete({'provider': 'copilot'}, 'fixture', '', [], DEFINITIONS,
                        lambda x: None, lambda: None, on_tool=lambda call: '')
        with patch.object(copilot_runtime, 'request') as managed:
            with self.assertRaisesRegex(Problem, 'requires the supervised'):
                providers.complete({'provider':'copilot'}, 'fixture', '', [], DEFINITIONS, lambda x:None, lambda:None)
            managed.assert_not_called()

    def test_http_endpoint_secrets_and_missing_copilot_are_not_fake_success(self):
        for provider in ('openai', 'anthropic', 'gemini', 'ollama_cloud', 'openrouter', 'groq', 'opencode'):
            with self.assertRaises(Problem):
                providers.endpoint(provider, 'https://attacker.invalid/api')
        with self.assertRaises(Problem):
            providers.endpoint('ollama', 'http://169.254.169.254/api')
        with patch('builtin.vibeyourdodostack.copilot_runtime.importlib.metadata.version', return_value='0.0'):
            with self.assertRaisesRegex(Problem, 'Service Store'):
                providers.models({'provider': 'copilot'})
        connection = {'provider': 'openai', 'endpoint': providers.DEFAULTS['openai'], 'key': 'private-fixture-key'}
        with providers._session(connection) as session:
            self.assertFalse(session.trust_env)
            self.assertEqual(session.headers['Authorization'], 'Bearer private-fixture-key')

    def test_streams_are_bounded_and_incomplete_calls_never_return(self):
        class FakeResponse:
            status_code = 200
            def __init__(self, lines):
                import io
                stream = io.BytesIO(b'\n'.join(lines) + b'\n')
                class Raw:
                    def read1(self, amount, **kwargs): return stream.read(amount)
                self.raw = Raw()
            def __enter__(self): return self
            def __exit__(self, *args): pass
        class FakeSession:
            def __init__(self, lines): self.lines = lines
            def __enter__(self): return self
            def __exit__(self, *args): pass
            def post(self, *args, **kwargs): return FakeResponse(self.lines)
        def line(value): return b'data: ' + json.dumps(value).encode()
        samples = {
            'openai': [line({'type': 'response.output_text.delta', 'delta': 'Hi'}), line({'type': 'response.completed',
                'response': {'status': 'completed', 'output': [{'type': 'function_call', 'call_id': 'call1', 'name': 'list_files', 'arguments': '{"scope":"project"}'}]}})],
            'anthropic': [line({'type': 'content_block_start', 'index': 0, 'content_block': {'type': 'tool_use', 'id': 'call1', 'name': 'list_files'}}),
                line({'type': 'content_block_delta', 'index': 0, 'delta': {'type': 'input_json_delta', 'partial_json': '{"scope":"project"}'}}),
                line({'type': 'message_delta', 'delta': {'stop_reason': 'tool_use'}})],
            'gemini': [line({'candidates': [{'content': {'parts': [{'functionCall': {'name': 'list_files', 'args': {'scope': 'project'}}, 'thoughtSignature': 'fixture'}]}, 'finishReason': 'STOP'}]})],
            'ollama': [json.dumps({'message': {'tool_calls': [{'function': {'name': 'list_files', 'arguments': {'scope': 'project'}}}]}, 'done': True, 'done_reason': 'stop'}).encode()],
        }
        for provider, lines in samples.items():
            with self.subTest(provider=provider), patch.object(providers, '_session', return_value=FakeSession(lines)):
                result = providers.complete({'provider': provider, 'endpoint': 'http://fixture.invalid'}, 'fixture', '', [], [], lambda x: None, lambda: None)
                self.assertEqual(result['calls'][0]['args'], {'scope': 'project'})
        initial = [line({'type': 'content_block_start', 'index': 0, 'content_block': {
            'type': 'text', 'text': 'Initial text'}}), line({'type': 'content_block_start', 'index': 1,
            'content_block': {'type': 'tool_use', 'id': 'call1', 'name': 'list_files', 'input': {'scope': 'project'}}}),
            line({'type': 'message_delta', 'delta': {'stop_reason': 'tool_use'}})]
        with patch.object(providers, '_session', return_value=FakeSession(initial)):
            result = providers.complete({'provider': 'anthropic', 'endpoint': ''}, 'fixture', '', [], [], lambda x: None, lambda: None)
            self.assertEqual(result['text'], 'Initial text')
            self.assertEqual(result['calls'][0]['args'], {'scope': 'project'})
        gemini = [line({'candidates': [
            {'index': 0, 'content': {'parts': [{'thought': True, 'text': 'Private reasoning', 'thoughtSignature': 'thought-signature'},
                {'functionCall': {'id': 'native-id', 'name': 'list_files', 'args': {'scope': 'project'}}, 'thoughtSignature': 'call-signature'}]}, 'finishReason': 'STOP'},
            {'index': 1, 'content': {'parts': [{'text': 'Other candidate'}]}, 'finishReason': 'MAX_TOKENS'}]})]
        with patch.object(providers, '_session', return_value=FakeSession(gemini)):
            result = providers.complete({'provider': 'gemini', 'endpoint': ''}, 'fixture', '', [], [], lambda x: None, lambda: None)
            self.assertEqual(result['text'], '')
            self.assertEqual(result['calls'][0]['id'], 'native-id')
            self.assertEqual(result['_gemini'][0]['thoughtSignature'], 'thought-signature')
            messages = providers.gemini_messages([result, {'role': 'tool', 'call_id': 'native-id', 'name': 'list_files', 'text': '[]'}])
            self.assertEqual(messages[0]['parts'], result['_gemini'])
            self.assertEqual(messages[1]['parts'][0]['functionResponse']['id'], 'native-id')
        for provider, lines in {
            'openai': [line({'type': 'response.completed', 'response': {'status': 'completed', 'output': [
                {'type': 'function_call', 'call_id': '', 'name': 'list_files', 'arguments': '{}'}]}})],
            'anthropic': initial[:-1] + [line({'type': 'message_delta', 'delta': {'stop_reason': 'max_tokens'}})],
            'gemini': [line({'candidates': [{'content': {'parts': [{'functionCall': {'name': 'list_files', 'args': {}}}]}, 'finishReason': 'MAX_TOKENS'}]})],
            'ollama': [b'[]'],
            'groq': [line({'choices': [{'delta': {'tool_calls': [{'index': 0, 'function': {'name': 'list_files', 'arguments': '{}'}}]}, 'finish_reason': 'tool_calls'}]})],
        }.items():
            with self.subTest(invalid_provider=provider), patch.object(providers, '_session', return_value=FakeSession(lines)), self.assertRaises(Problem):
                providers.complete({'provider': provider, 'endpoint': ''}, 'fixture', '', [], [], lambda x: None, lambda: None)
        unfinished = [line({'type': 'response.function_call_arguments.delta', 'delta': '{'}), b'data: [DONE]']
        with patch.object(providers, '_session', return_value=FakeSession(unfinished)), self.assertRaises(Problem):
            providers.complete({'provider': 'openai', 'endpoint': ''}, 'fixture', '', [], [], lambda x: None, lambda: None)


class MaintenanceAndSandboxTests(Temporary):
    def test_interactive_lease_is_bound_to_exact_job_and_releases_on_failure(self):
        manager = UpdateManager(self.root)
        with self.assertRaisesRegex(RuntimeError, 'fixture'):
            with manager.interactive_operation('vibeyourdodostack', 7, 'job'):
                self.assertTrue(manager.maintenance)
                with manager.request_slot() as allowed: self.assertFalse(allowed)
                with manager.request_slot(interactive=('vibeyourdodostack', 7, 'job')) as allowed:
                    self.assertTrue(allowed)
                    self.assertEqual(manager.active_requests, 0)
                with manager.request_slot(interactive=('vibeyourdodostack', 7, 'old')) as allowed: self.assertFalse(allowed)
                with self.assertRaises(UpdateError):
                    with manager.interactive_operation('other', 8, 'other-job'): pass
                raise RuntimeError('fixture')
        self.assertFalse(manager.maintenance)
        self.assertIsNone(manager.interactive_job)
        self.assertTrue(manager.operation.acquire(blocking=False))
        manager.operation.release()

    def test_sandbox_has_no_host_fallback_or_live_mount(self):
        with patch('builtin.vibeyourdodostack.sandbox.shutil.which', return_value=None):
            sandbox = Sandbox()
        self.assertFalse(sandbox.status()['available'])
        with self.assertRaisesRegex(Problem, 'unavailable'):
            sandbox.run(None, None, 'echo forbidden', lambda: None)
        sandbox.executable = '/fixture/docker'
        command = sandbox.command('fixture', '/tmp/disposable-source')
        for flag in ('--network=none', '--read-only', '--cap-drop=ALL', '--user=65534:65534', '--pull=never'):
            self.assertIn(flag, command)
        self.assertFalse(any('docker.sock' in value for value in command))
        self.assertNotIn('--privileged', command)
        self.assertEqual(sum(value.startswith('type=bind') for value in command), 1)


class CopilotDeviceTests(Temporary):
    def setUp(self):
        super().setUp()
        self.repo = Repository(self.root / 'instance')
        self.repo.prepare()
        self.login = DeviceLogin(self.repo)
        self.details = {'device_code': 'private-device-code-fixture', 'user_code': 'TEST-CODE',
                        'verification_uri': 'https://github.com/login/device', 'expires_in': 900, 'interval': 5}

    def begin(self, target=''):
        with patch('builtin.vibeyourdodostack.copilot_auth.post_github', return_value=self.details) as post:
            flow = self.login.begin(1, 7, 'GitHub personal', 'Iv1.fixture-client-id', target)
            self.assertEqual(post.call_args.args[0], DEVICE_URL)
            self.assertEqual(post.call_args.args[1]['scope'], 'read:user')
        self.assertNotIn('device_code', flow)
        self.assertNotIn(self.details['device_code'], pack(flow))
        return flow

    def ready(self, flow):
        with self.repo.store.transaction() as db:
            db.execute('UPDATE copilot_logins SET next_poll=0 WHERE id=?', (flow['id'],))

    def test_device_login_link_polling_secret_storage_and_multiple_connections(self):
        ref = self.repo.save_secret('existing-openrouter-key')
        existing = identifier()
        with self.repo.store.transaction() as db:
            db.execute('INSERT INTO connections(id,account_id,name,provider,endpoint,secret_ref) VALUES (?,?,?,?,?,?)',
                       (existing, 1, 'Existing provider', 'openrouter', providers.DEFAULTS['openrouter'], ref))
        flow = self.begin()
        with self.assertRaises(Problem): self.login.poll(2, 7, flow['id'])
        self.ready(flow)
        with patch('builtin.vibeyourdodostack.copilot_auth.post_github', return_value={'error': 'authorization_pending'}) as post:
            self.assertEqual(self.login.poll(1, 7, flow['id'])['state'], 'pending')
            self.assertEqual(self.login.poll(1, 7, flow['id'])['state'], 'pending')
            self.assertEqual(post.call_count, 1)
        self.ready(flow)
        with patch('builtin.vibeyourdodostack.copilot_auth.post_github', return_value={'error': 'slow_down'}):
            slowed = self.login.poll(1, 7, flow['id'])
            self.assertEqual(slowed['interval'], 10)
        self.ready(flow)
        token = 'gho_fixture-authorized-github-token'
        with patch('builtin.vibeyourdodostack.copilot_auth.post_github', return_value={
                'access_token': token, 'token_type': 'bearer', 'expires_in': 3600}) as post:
            completed = self.login.poll(1, 7, flow['id'])
            self.assertEqual(post.call_args.args[0], TOKEN_URL)
            self.assertEqual(post.call_args.args[1]['device_code'], self.details['device_code'])
        self.assertEqual(completed['state'], 'connected')
        self.assertNotIn(token, pack(completed))
        self.assertEqual(self.repo.connection(1, completed['connection_id'], secret=True)['key'], token)
        self.assertEqual(self.repo.connection(1, existing, secret=True)['key'], 'existing-openrouter-key')
        with self.repo.store.transaction() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM connections WHERE account_id=1').fetchone()[0], 2)
        self.assertEqual(len(list((self.repo.instance / 'credentials').iterdir())), 2)
        self.assertEqual(self.repo.redact(token), '[credential removed]')
        for file in (self.repo.instance / 'credentials').iterdir(): self.assertEqual(file.stat().st_mode & 0o777, 0o600)

    def test_expiry_denial_session_binding_and_post_authorization_revocation(self):
        flow = self.begin()
        self.assertEqual(self.login.poll(1, 8, flow['id'])['state'], 'session_expired')
        flow = self.begin(); self.ready(flow)
        with patch('builtin.vibeyourdodostack.copilot_auth.post_github', return_value={'error': 'access_denied'}):
            self.assertEqual(self.login.poll(1, 7, flow['id'])['state'], 'denied')
        flow = self.begin(); self.ready(flow)
        with patch('builtin.vibeyourdodostack.copilot_auth.post_github', return_value={
                'access_token': 'gho_fixture-token', 'token_type': 'bearer'}):
            self.assertEqual(self.login.poll(1, 7, flow['id'], authorized=lambda: False)['state'], 'session_expired')
        flow = self.begin()
        with self.repo.store.transaction() as db: db.execute('UPDATE copilot_logins SET expires=0 WHERE id=?', (flow['id'],))
        self.assertEqual(self.login.poll(1, 7, flow['id'])['state'], 'expired')
        self.assertEqual(list((self.repo.instance / 'credentials').iterdir()), [])

    def test_client_registration_validation_cancel_and_expired_credentials(self):
        with patch.dict(os.environ, {'VIBE_COPILOT_OAUTH_CLIENT_ID': ''}), self.assertRaisesRegex(Problem, 'Client ID'):
            self.login.begin(1, 7, 'Copilot')
        bad = {**self.details, 'verification_uri': 'https://untrusted.invalid/login'}
        with patch('builtin.vibeyourdodostack.copilot_auth.post_github', return_value=bad), self.assertRaises(Problem):
            self.login.begin(1, 7, 'Copilot', 'Iv1.fixture-id')
        flow = self.begin()
        self.assertEqual(self.login.cancel(1, flow['id'])['state'], 'cancelled')
        flow = self.begin(); self.ready(flow)
        with patch('builtin.vibeyourdodostack.copilot_auth.post_github', return_value={
                'access_token': 'gho_fixture-token', 'token_type': 'bearer', 'expires_in': 1}):
            completed = self.login.poll(1, 7, flow['id'])
        with self.repo.store.transaction() as db: db.execute('UPDATE connection_auth SET expires=1')
        with self.assertRaisesRegex(Problem, 'expired'):
            self.repo.connection(1, completed['connection_id'], secret=True)

    def test_additive_schema_preserves_old_connection_and_conversation(self):
        import sqlite3
        from builtin.vibeyourdodostack.models import SCHEMA
        path = self.root / 'legacy' / 'vibe.sqlite3'
        path.parent.mkdir()
        db = sqlite3.connect(path)
        try:
            for statement in SCHEMA: db.execute(statement)
            db.execute('PRAGMA user_version=1')
            db.execute('INSERT INTO projects VALUES (?,?,?,?,?)', ('project', 1, 'Keep me', '', 1))
            db.commit()
        finally: db.close()
        repository = Repository(path.parent)
        repository.prepare()
        with repository.store.transaction() as db:
            self.assertEqual(db.execute('SELECT name FROM projects').fetchone()[0], 'Keep me')
            self.assertEqual(db.execute('PRAGMA user_version').fetchone()[0], 3)


class ConnectionRemovalTests(Temporary):
    def setUp(self):
        super().setUp()
        self.repo = Repository(self.root / 'instance')
        self.repo.prepare()
        self.ref = self.repo.save_secret('gho_disposable-fixture-key')
        with self.repo.store.transaction() as db:
            db.execute('INSERT INTO connections(id,account_id,name,provider,endpoint,secret_ref) VALUES (?,?,?,?,?,?)',
                       ('connection', 1, 'Copilot', 'copilot', '', self.ref))
            db.execute('INSERT INTO projects VALUES (?,?,?,?,?)', ('project', 1, 'Keep project', '', 1))
            db.execute('INSERT INTO chats VALUES (?,?,?,?)', ('chat', 'project', 'Keep chat', 1))
            db.execute('INSERT INTO runs(id,chat_id,account_id,connection_id,model,capabilities,session_version,state,approval,created,heartbeat) '
                'VALUES (?,?,?,?,?,?,?,?,?,?,?)', ('run', 'chat', 1, 'connection', 'fixture-model', '{}', 7, 'done', 'all', 1, 1))
            self.repo.message(db, 'chat', 'run', {'role': 'assistant', 'text': 'Keep completed conversation'})

    def test_removal_keeps_history_and_removes_credentials_and_pending_oauth(self):
        login = DeviceLogin(self.repo)
        with patch('builtin.vibeyourdodostack.copilot_auth.post_github', return_value={
                'device_code': 'private-fixture-device-code', 'user_code': 'TEST-CODE',
                'verification_uri': 'https://github.com/login/device', 'expires_in': 900, 'interval': 5}):
            flow = login.begin(1, 7, 'Reconnect', 'Iv1.fixture-client', 'connection')
        with self.repo.store.transaction() as db:
            device_ref = db.execute('SELECT secret_ref FROM copilot_logins WHERE id=?', (flow['id'],)).fetchone()[0]
            db.execute('INSERT INTO connection_auth VALUES (?,?)', ('connection', time.time() + 3600))
        self.repo.remove_connection(1, 'connection')
        with self.assertRaisesRegex(Problem, 'not found'):
            self.repo.connection(1, 'connection', secret=True)
        self.assertFalse((self.repo.instance / 'credentials' / self.ref).exists())
        self.assertFalse((self.repo.instance / 'credentials' / device_ref).exists())
        self.assertEqual(login.row(1, flow['id'])['state'], 'cancelled')
        self.assertEqual(self.repo.redact('Normal text'), 'Normal text')
        with self.repo.store.transaction() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM connection_auth').fetchone()[0], 0)
            self.assertEqual(db.execute('SELECT removed,secret_ref FROM connections').fetchone()[:], (1, ''))
            self.assertEqual(db.execute('SELECT state FROM runs').fetchone()[0], 'done')
            self.assertIn('Keep completed conversation', db.execute('SELECT body FROM messages').fetchone()[0])
            self.assertEqual(db.execute('PRAGMA foreign_key_check').fetchall(), [])
        with patch('builtin.vibeyourdodostack.copilot_auth.post_github') as remote:
            self.assertEqual(login.poll(1, 7, flow['id'])['state'], 'cancelled')
            remote.assert_not_called()

    def test_other_accounts_and_unfinished_jobs_cannot_remove_connection(self):
        with self.assertRaisesRegex(Problem, 'not found'):
            self.repo.remove_connection(2, 'connection')
        for state in ('queued', 'running', 'waiting', 'paused', 'interrupted', 'pausing', 'cancelling'):
            with self.subTest(state=state):
                with self.repo.store.transaction() as db: db.execute('UPDATE runs SET state=?', (state,))
                with self.assertRaisesRegex(Problem, 'Finish or cancel'):
                    self.repo.remove_connection(1, 'connection')
                self.assertEqual(self.repo.connection(1, 'connection', secret=True)['key'], 'gho_disposable-fixture-key')


class ProviderHTTPTests(unittest.TestCase):
    def test_real_gateway_catalog_fragmented_calls_images_and_native_protocols(self):
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        seen = []
        def chunk(delta, finish=None):
            return {'choices': [{'index': 0, 'delta': delta, 'finish_reason': finish}]}
        tool = {'name': 'list_files', 'description': 'List files', 'parameters': {'type': 'object', 'properties': {}}}
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                seen.append((self.path, None, dict(self.headers)))
                if self.path.startswith('/opencode'):
                    entries = [{'id': 'fixture-' + name, 'type': 'chat', 'capabilities': {'tools': {'supported': True}},
                        'modalities': {'input': ['text', 'image/png']}, 'api': {name: {'base_url': 'https://untrusted.invalid'}}}
                        for name in providers.OPENCODE_PROTOCOLS]
                    entries.append({'id': 'audio', 'type': 'speech'})
                elif self.path.startswith('/groq'):
                    entries = [{'id': 'llama-3.3-70b-versatile'}]
                else:
                    entries = [{'id': 'vendor/fixture', 'supported_parameters': ['tools'], 'architecture': {'input_modalities': ['text', 'image']}}]
                self.reply(json.dumps({'data': entries}).encode())
            def do_POST(self):
                payload = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                seen.append((self.path, payload, dict(self.headers)))
                if self.path.endswith('/responses'):
                    events = [{'type': 'response.completed', 'response': {'status': 'completed', 'output': [
                        {'type': 'function_call', 'call_id': 'call1', 'name': 'list_files', 'arguments': '{"scope":"project"}'}]}}]
                elif self.path.endswith('/messages'):
                    events = [{'type': 'content_block_start', 'index': 0, 'content_block': {'type': 'tool_use', 'id': 'call1', 'name': 'list_files'}},
                        {'type': 'content_block_delta', 'index': 0, 'delta': {'type': 'input_json_delta', 'partial_json': '{"scope":"project"}'}},
                        {'type': 'message_delta', 'delta': {'stop_reason': 'tool_use'}}]
                elif ':streamGenerateContent' in self.path:
                    events = [{'candidates': [{'content': {'parts': [{'functionCall': {'name': 'list_files', 'args': {'scope': 'project'}},
                         'thoughtSignature': 'signature-fixture'}]}, 'finishReason': 'STOP'}]}]
                elif payload['model'] == 'cutoff':
                    events = [chunk({'tool_calls': [{'index': 0, 'id': 'call1', 'function': {'name': 'list_files', 'arguments': '{}'}}]}, 'length')]
                else:
                    events = [chunk({'content': 'Fixture response', 'tool_calls': [{'index': 0, 'id': 'call1',
                        'function': {'name': 'list_', 'arguments': '{"scope":'}}],
                        'reasoning_details': [{'index': 0, 'type': 'reasoning.encrypted', 'id': 'r1', 'data': 'encrypted-'}]}),
                        chunk({'tool_calls': [{'index': 0, 'function': {'name': 'files', 'arguments': '"project"}'}}],
                            'reasoning_details': [{'index': 0, 'data': 'fixture'}]}, 'tool_calls')]
                output = b': keepalive\n\n' + b''.join(b'data: ' + json.dumps(event).encode() + b'\n\n' for event in events) + b'data: [DONE]\n\n'
                self.reply(output, stream=True)
            def reply(self, content, stream=False):
                self.send_response(200)
                self.send_header('Content-Type', 'text/event-stream' if stream else 'application/json')
                self.send_header('Content-Length', str(len(content)))
                self.end_headers(); self.wfile.write(content)
            def log_message(self, *args): pass
        httpd = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        worker = threading.Thread(target=httpd.serve_forever, daemon=True); worker.start()
        try:
            for provider in ('openrouter', 'groq', 'opencode'):
                connection = {'provider': provider, 'endpoint': f'http://127.0.0.1:{httpd.server_port}/{provider}', 'key': 'fixture-private-key'}
                listed = providers.models(connection)
                self.assertEqual(len(listed), 4 if provider == 'opencode' else 1)
                connection['models'] = listed
                for entry in listed:
                    with self.subTest(provider=provider, model=entry['id']):
                        model = entry['id']
                        caps = providers.capabilities(connection, model)
                        if provider == 'opencode':
                            connection['protocol'] = caps['protocol']
                        history = [{'role': 'user', 'text': 'Build', 'images': [{'mime': 'image/png', 'data': 'aW1hZ2U='}]}]
                        deltas = []
                        result = providers.complete(connection, model, 'System', history, [tool], deltas.append, lambda: None)
                        self.assertEqual(result['calls'][0]['args'], {'scope': 'project'})
                        path, payload, headers = seen[-1]
                        self.assertIn('aW1hZ2U=', pack(payload))
                        self.assertEqual(headers['Authorization'], 'Bearer fixture-private-key')
                        self.assertNotIn('fixture-private-key', pack(payload))
                        if provider != 'opencode' or connection['protocol'] == 'chat':
                            self.assertTrue(path.endswith('/chat/completions'))
                            self.assertEqual(result['_chat'][0]['data'], 'encrypted-fixture')
                            history.extend([result, {'role': 'tool', 'call_id': 'call1', 'name': 'list_files', 'text': '["app.py"]'}])
                            _, repeated = providers.build_request(connection, model, 'System', history, [tool])
                            self.assertEqual(repeated['messages'][-1]['tool_call_id'], 'call1')
                            self.assertEqual(repeated['messages'][-2]['reasoning_details'][0]['data'], 'encrypted-fixture')
            with self.assertRaises(Problem):
                providers.complete({'provider': 'groq', 'endpoint': f'http://127.0.0.1:{httpd.server_port}/groq', 'key': ''},
                                   'cutoff', 'System', [], [tool], lambda value: None, lambda: None)
        finally:
            httpd.shutdown(); httpd.server_close(); worker.join()

    def test_real_loopback_ollama_discovery_capabilities_and_stream(self):
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        requests_seen = []
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                self.reply({'models': [{'name': 'fixture-model'}]})
            def do_POST(self):
                value = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                requests_seen.append((self.path, value))
                if self.path == '/api/show':
                    self.reply({'capabilities': ['tools', 'vision']})
                else:
                    content = json.dumps({'message': {'content': 'Fixture response', 'tool_calls': [
                        {'function': {'name': 'list_files', 'arguments': {'scope': 'project'}}}]}, 'done': True, 'done_reason': 'stop'}).encode() + b'\n'
                    self.reply(content, raw=True)
            def reply(self, value, raw=False):
                content = value if raw else json.dumps(value).encode()
                self.send_response(200)
                self.send_header('Content-Type', 'application/x-ndjson' if raw else 'application/json')
                self.send_header('Content-Length', str(len(content)))
                self.end_headers(); self.wfile.write(content)
            def log_message(self, *args): pass
        httpd = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        worker = threading.Thread(target=httpd.serve_forever, daemon=True); worker.start()
        try:
            connection = {'provider': 'ollama', 'endpoint': f'http://127.0.0.1:{httpd.server_port}/api', 'key': ''}
            self.assertEqual(providers.models(connection)[0]['id'], 'fixture-model')
            self.assertTrue(providers.capabilities(connection, 'fixture-model')['images'])
            result = providers.complete(connection, 'fixture-model', 'System', [{'role': 'user', 'text': 'Hello'}],
                [], lambda value: None, lambda: None)
            self.assertEqual(result['text'], 'Fixture response')
            self.assertEqual(result['calls'][0]['args'], {'scope': 'project'})
            self.assertEqual(requests_seen[-1][1]['messages'][0]['role'], 'system')
        finally:
            httpd.shutdown(); httpd.server_close(); worker.join()


class LocalPublicationTests(Temporary):
    def setUp(self):
        super().setUp()
        self.updates = UpdateManager(self.root)
        self.restarts = []
        self.updates.restart = lambda: self.restarts.append(self.updates.maintenance)
        self.store = ServiceStore(self.root, self.updates)
        self.directory = self.root / 'services/developer/instance/projects/fixture/service'
        self.directory.mkdir(parents=True)
        (self.directory / 'app.py').write_text('raise RuntimeError("never import on publication")\n')
        (self.directory / 'logo.png').write_bytes(b'png')
        (self.directory / 'service.json').write_text(pack(dict(id='generated', name='Generated', description='Fixture',
            entrypoint='app:app', logo='logo.png', backup={'description': 'Data', 'paths': [{'path': '/instance', 'kind': 'directory'}]})))

    def source(self):
        return discover_services(self.directory.parent)['generated']

    def test_review_rejects_nested_package_instead_of_publishing_starter(self):
        nested = self.directory / 'services/youtube_mp3'
        nested.mkdir(parents=True)
        (nested / 'service.json').write_text('{}')
        (nested / 'app.py').write_text('raise RuntimeError("never import")\n')
        with self.assertRaisesRegex(Problem, 'unchanged root template'):
            project_definition(self.directory)
        from builtin.vibeyourdodostack.tools import validate
        with self.assertRaisesRegex(Problem, 'project root'):
            validate('write_file', {'path': 'services/youtube_mp3/service.json', 'content': '{}', 'expected': 'new'})

    def test_review_checks_template_syntax_without_executing_application(self):
        templates = self.directory / 'templates'
        templates.mkdir()
        page = templates / 'index.html'
        page.write_text('{% for file in files %}{{ file }}{% end %}')
        with self.assertRaisesRegex(Problem, 'Invalid template syntax'):
            project_definition(self.directory)
        page.write_text('{% for file in files %}{{ file }}{% endfor %}')
        self.assertEqual(project_definition(self.directory).id, 'generated')

    def test_agent_static_validation_reports_fixable_errors_without_execution_or_container(self):
        from types import SimpleNamespace
        from builtin.vibeyourdodostack.tools import Tools
        tools = Tools(SimpleNamespace(project_dir=lambda _:self.directory), 'project', 'chat',
                      WorkspaceSource(self.root), SimpleNamespace())
        result = tools.execute('validate_project', {}, lambda:None)
        self.assertTrue(result['valid'])  # app.py would raise if imported
        self.assertFalse(result['runtime_tested'])
        (self.directory / 'app.py').write_text('invalid python !')
        result = tools.execute('validate_project', {}, lambda:None)
        self.assertFalse(result['valid'])
        self.assertIn('Invalid Python', result['error'])
        (self.directory / 'app.py').write_text('raise RuntimeError("never import")\n')
        templates = self.directory / 'templates'
        templates.mkdir()
        (templates / 'index.html').write_text('{% if %}')
        result = tools.execute('validate_project', {}, lambda:None)
        self.assertFalse(result['valid'])
        self.assertIn('Invalid template', result['error'])
        tools.blocked_reads.add(('project', 'app.py'))
        with self.assertRaisesRegex(Problem, 'after a read was denied'):
            tools.execute('validate_project', {}, lambda:None)

    def publish(self, installed=''):
        self.store.start_local_source(self.directory, source_revision(self.source()), installed)
        wait_for(lambda: not self.store.snapshot()['busy'])
        self.updates.stopped.clear()
        self.updates.maintenance = False

    def test_install_update_preserve_data_and_record_path_free_local_provenance(self):
        self.publish()
        target = self.root / 'services/generated'
        self.assertTrue(target.is_dir(), self.store.snapshot())
        self.assertEqual(self.restarts, [True])
        recorded = self.store.installations()['generated']
        self.assertEqual(recorded['kind'], 'local')
        self.assertNotIn(str(self.directory), pack(recorded))
        (target / 'instance').mkdir()
        (target / 'instance/private.txt').write_text('keep personal data')
        (self.root / 'instance/service-settings.json').write_text(pack({'disabled': ['generated']}))
        (self.directory / 'app.py').write_text('raise RuntimeError("updated without importing")\n')
        previous = source_revision(discover_services(self.root / 'services')['generated'])
        self.publish(previous)
        self.assertEqual(self.restarts, [True, True], self.store.snapshot())
        self.assertIn('updated without importing', (target / 'app.py').read_text())
        self.assertEqual((target / 'instance/private.txt').read_text(), 'keep personal data')
        self.assertEqual(json.loads((self.root / 'instance/service-settings.json').read_text())['disabled'], ['generated'])
        self.store.check()
        self.assertEqual(self.store.snapshot()['checks']['generated']['status'], 'unknown')

    def test_stale_review_and_invalid_python_do_not_publish(self):
        with self.assertRaises(StoreError):
            self.store.start_local_source(self.directory, '0' * 64)
        self.assertFalse(self.updates.maintenance)
        (self.directory / 'app.py').write_text('not valid python !')
        self.publish()
        self.assertFalse((self.root / 'services/generated').exists())
        self.assertFalse(self.restarts)


class HTTPTests(unittest.TestCase):
    def test_workspace_admin_routes_and_account_isolation(self):
        from checks.workspace_fixture import copy_workspace
        with tempfile.TemporaryDirectory(prefix='dodo-vibe-http-') as folder:
            root = Path(folder).resolve()
            copy_workspace(REPO, root, activate=False)
            shutil.copytree(REPO / 'DodoStack-service-template', root / 'DodoStack-service-template',
                dirs_exist_ok=True, ignore=shutil.ignore_patterns('.git', '.env', 'instance', '__pycache__'))
            shutil.copytree(REPO / 'builtin/vibeyourdodostack', root / 'services/vibeyourdodostack',
                ignore=shutil.ignore_patterns('instance', '.env', '__pycache__'))
            env = {key: value for key, value in os.environ.items()
                   if not key.startswith(('DODO_', '_DODO_', 'VIBE_'))
                   and key not in {'SOURCE', 'PYTHONPATH', 'DATABASE_URL', 'UPLOAD_FOLDER'}}
            env['DODO_SECRET_KEY'] = 'isolated-vibe-fixture-key'
            result = subprocess.run([sys.executable, '-c', (REPO / 'checks/vibe_http_fixture.py').read_text()],
                cwd=root, env=env, capture_output=True, text=True, timeout=60)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == '__main__':
    unittest.main()
