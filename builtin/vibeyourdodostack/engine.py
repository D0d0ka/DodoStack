"""One exclusive, supervised agent job; durable actions and explicit recovery."""
import hashlib
import json
from pathlib import Path
import sqlite3
from threading import Event, Lock, Thread
import time

from dodo.auth import can_admin
from dodo.updates import UpdateError

from . import providers
from .filesystem import WorkspaceSource
from .models import Problem, identifier, pack, text
from .sandbox import Sandbox
from .publication import PROJECT_LAYOUT
from .tools import Tools, DEFINITIONS, MUTATIONS, validate, guard_keys, read_targets

ACTIVE = {'queued', 'running', 'waiting', 'pausing', 'cancelling'}
RESUMABLE = {'paused', 'interrupted'}
MAX_STEPS = 60
MAX_COPILOT_CALLS = 240
MAX_JOB_SECONDS = 45 * 60
IDLE_SECONDS = 5 * 60


class Stopped(BaseException):
    def __init__(self, state):
        self.state = state


class Engine:
    def __init__(self, repo, *, root, updates, accounts, service_id):
        self.repo, self.updates, self.accounts, self.service_id = repo, updates, accounts, service_id
        self.workspace = WorkspaceSource(root)
        self.sandbox = Sandbox()
        self.lock = Lock()
        self.worker = None
        self.stop = Event()
        self.stop_state = 'cancelled'
        self.current = None
        self.repo.prepare()
        self.repo.recover()

    def authorized(self, account_id, version):
        return (can_admin(self.accounts.account(account_id), self.service_id)
                and self.accounts.session_version(account_id) == version
                and not self.accounts.needs_terms(account_id))

    def start(self, account_id, chat_id, connection_id, model, prompt, approval='mutations', verified=None, attachment_ids=()):
        chat = self.repo.chat(account_id, chat_id)
        connection = self.repo.connection(account_id, connection_id, secret=True)
        with self.repo.store.transaction() as db:
            previous = db.execute('SELECT runs.model,runs.capabilities,connections.provider FROM runs JOIN connections ON '
                'connections.id=runs.connection_id WHERE runs.chat_id=? ORDER BY runs.created LIMIT 1', (chat_id,)).fetchone()
        if previous and (previous['model'] != model or
                         json.loads(previous['capabilities']).get('provider', previous['provider']) != connection['provider']):
            raise Problem('Start a new conversation to change provider or model; native tool and reasoning histories belong to their original model.')
        if not isinstance(model, str) or self.repo.redact(model) != model:
            raise Problem('Invalid model identifier.')
        prompt = self.repo.redact(text(prompt, 32000))
        if not isinstance(approval, str) or approval not in {'all', 'mutations', 'auto'}:
            raise Problem('Invalid approval policy.')
        caps = providers.capabilities(connection, model)
        if caps['tools'] is None and verified:
            caps = {**caps, 'tools': True, 'images': bool(verified.get('images')), 'source': 'Explicitly verified by this administrator.'}
        if caps['tools'] is not True:
            raise Problem('This model has no verified tool support. Verify its capabilities before starting an agent.')
        if connection['provider'] == 'opencode' and not caps.get('protocol'):
            raise Problem('OpenCode did not report a supported chat protocol. Refresh its model list and select a text model.')
        caps['provider'] = connection['provider']
        if len(attachment_ids) > 8 or len(set(attachment_ids)) != len(attachment_ids):
            raise Problem('Choose at most eight attachments.')
        tools = Tools(self.repo, chat['project_id'], chat_id, self.workspace, self.sandbox)
        images = []
        attached = []
        for attachment_id in attachment_ids:
            row = tools.context_entry('context/' + attachment_id)
            attached.append({'id': row['id'], 'name': row['name'], 'mime': row['mime']})
            prompt += '\nContext file (read on demand with read_context/search_context): ' + pack({
                'path': 'context/' + row['id'], 'name': row['name'], 'mime': row['mime'], 'bytes': row['size']})
        if len(prompt.encode('utf-8')) > 600_000:
            raise Problem('Attached text exceeds the context limit.')
        prompt = self.repo.redact(prompt)
        version = self.accounts.session_version(account_id)
        if not self.authorized(account_id, version):
            raise Problem('Current administrative access is required.')
        run_id = identifier()
        now = time.time()
        with self.lock:
            self.ensure_idle()
            self.repo.chat(account_id, chat_id)
            with self.repo.store.transaction() as db:
                if not db.execute('SELECT 1 FROM connections WHERE id=? AND account_id=? AND removed=0', (connection_id, account_id)).fetchone():
                    raise Problem('Connection not found. Choose another saved connection.')
                unfinished = db.execute("SELECT 1 FROM runs JOIN chats ON chats.id=runs.chat_id "
                    "WHERE chats.project_id=? AND runs.state IN ('queued','running','waiting','paused','interrupted','pausing','cancelling')",
                    (chat['project_id'],)).fetchone()
                if unfinished:
                    raise Problem('Finish, resume or cancel the existing project job first.')
                db.execute('INSERT INTO runs(id,chat_id,account_id,connection_id,model,capabilities,session_version,state,approval,created,heartbeat) '
                    'VALUES (?,?,?,?,?,?,?,?,?,?,?)', (run_id, chat_id, account_id, connection_id, model, pack(caps), version, 'queued', approval, now, now))
                self.repo.message(db, chat_id, run_id, {'role': 'user', 'text': prompt, 'images': images, 'attachments': attached})
            self.launch(run_id, account_id)
        return run_id

    def ensure_idle(self):
        if self.worker and self.worker.is_alive():
            raise Problem('Another agent job is active. Finish or pause it first.')

    def launch(self, run_id, account_id):
        self.stop = Event()
        self.stop_state = 'cancelled'
        self.current = run_id
        self.worker = Thread(target=self.work, args=(account_id, run_id), daemon=True, name='vibe-agent')
        try:
            self.worker.start()
        except RuntimeError:
            self.current = None
            self.finish(self.repo.run(account_id, run_id), 'failed', 'worker_unavailable')
            raise Problem('The agent worker could not start.') from None

    def control(self, account_id, run_id, action):
        run = self.repo.run(account_id, run_id)
        if action == 'resume':
            with self.lock:
                self.ensure_idle()
                if run['state'] not in RESUMABLE:
                    raise Problem('This job cannot be resumed.')
                if not self.authorized(account_id, run['session_version']):
                    raise Problem('This job lost its original authorization. Cancel it and start a new job.')
                with self.repo.store.transaction() as db:
                    if db.execute("SELECT 1 FROM calls WHERE run_id=? AND state='uncertain'", (run_id,)).fetchone():
                        raise Problem('An action may have completed before interruption. Review files, cancel this job and start a new one.')
                    db.execute("UPDATE runs SET state='queued',code='',heartbeat=? WHERE id=?", (time.time(), run_id))
                    db.execute("UPDATE calls SET state='pending' WHERE run_id=? AND state='approved'", (run_id,))
                self.launch(run_id, account_id)
            return
        if action not in {'pause', 'cancel'}:
            raise Problem('Unknown job control action.')
        with self.lock:
            if self.current == run_id and self.worker and self.worker.is_alive():
                self.stop_state = 'paused' if action == 'pause' else 'cancelled'
                self.stop.set()
                with self.repo.store.transaction() as db:
                    db.execute('UPDATE runs SET state=? WHERE id=?', ('pausing' if action == 'pause' else 'cancelling', run_id))
            elif run['state'] in RESUMABLE | ACTIVE and action == 'cancel':
                self.finish(run, 'cancelled', 'user_cancelled')
            elif run['state'] in ACTIVE | RESUMABLE:
                raise Problem('Wait for the current state change.')

    def decision(self, account_id, run_id, call_id, action, answer=''):
        run = self.repo.run(account_id, run_id)
        if not self.authorized(account_id, run['session_version']):
            raise Problem('This job no longer has current authorization.')
        if run['state'] != 'waiting':
            raise Problem('The job is not waiting for a decision.')
        with self.repo.store.transaction() as db:
            call = db.execute('SELECT * FROM calls WHERE id=? AND run_id=?', (call_id, run_id)).fetchone()
            if not call or call['state'] != 'pending':
                raise Problem('This action was already answered or is unavailable.')
            if call['name'] == 'ask_user':
                if action != 'answer':
                    raise Problem('Answer this question, or cancel the job.')
                # Redact outside this open transaction (separate connection).
                state, result = 'answered', text(answer, 16000)
            elif action in {'approve', 'deny'}:
                state, result = ('approved', '') if action == 'approve' else ('denied', 'User denied this target for the remainder of this job. Do not retry it.')
            else:
                raise Problem('Choose approve or deny.')
        result = self.repo.redact(result)
        with self.repo.store.transaction() as db:
            changed = db.execute("UPDATE calls SET state=?,result=? WHERE id=? AND run_id=? AND state='pending'",
                (state, result, call_id, run_id)).rowcount
            if not changed:
                raise Problem('This action was already answered.')
        self.repo.event(run_id, 'decision', {'call_id': call_id, 'decision': action})

    def approve_pending(self, account_id, run_id, call_ids):
        run = self.repo.run(account_id, run_id)
        if not self.authorized(account_id, run['session_version']):
            raise Problem('This job no longer has current authorization.')
        if (not isinstance(call_ids, list) or not 1 <= len(call_ids) <= 8
                or any(not isinstance(item, str) for item in call_ids) or len(set(call_ids)) != len(call_ids)):
            raise Problem('Choose the displayed tool requests to approve.')
        with self.repo.store.transaction() as db:
            current = db.execute('SELECT state FROM runs WHERE id=?', (run_id,)).fetchone()
            if current['state'] != 'waiting':
                raise Problem('The job is not waiting for a decision.')
            for call_id in call_ids:
                call = db.execute('SELECT name,state FROM calls WHERE id=? AND run_id=?', (call_id, run_id)).fetchone()
                if not call or call['state'] != 'pending' or call['name'] == 'ask_user':
                    raise Problem('The displayed requests changed. Review them again; questions need an answer.')
            for call_id in call_ids:
                db.execute("UPDATE calls SET state='approved' WHERE id=? AND run_id=?", (call_id, run_id))
                db.execute('INSERT INTO events(run_id,kind,body,created) VALUES (?,?,?,?)',
                    (run_id, 'decision', pack({'call_id': call_id, 'decision': 'approve'}), time.time()))

    def finish(self, run, state, code=''):
        with self.repo.store.transaction() as db:
            if state in RESUMABLE:
                db.execute("UPDATE calls SET state='uncertain' WHERE run_id=? AND state='executing'", (run['id'],))
            if state not in RESUMABLE:
                for call in db.execute("SELECT * FROM calls WHERE run_id=? AND state NOT IN ('complete')", (run['id'],)).fetchall():
                    self.repo.message(db, run['chat_id'], run['id'], {'role': 'tool', 'call_id': call['provider_id'],
                        'name': call['name'], 'text': 'Job ended; this action was not acknowledged as completed. Review the project before retrying.'})
                    db.execute("UPDATE calls SET state='complete',result=? WHERE id=?",
                        ('Job ended without a completed action acknowledgement.', call['id']))
            db.execute('UPDATE runs SET state=?,code=? WHERE id=?', (state, code, run['id']))
        self.repo.event(run['id'], 'state', {'state': state, 'code': code})

    def work(self, account_id, run_id):
        run = self.repo.run(account_id, run_id)
        started = time.monotonic()
        try:
            with self.updates.interactive_operation(self.service_id, account_id, run_id):
                def checkpoint():
                    if self.stop.is_set():
                        raise Stopped(self.stop_state)
                    if self.updates.stopped.is_set():
                        raise Stopped('interrupted')
                    if time.monotonic() - started > MAX_JOB_SECONDS:
                        raise Problem('The job reached its time limit. Review progress before starting another job.')
                    state = self.repo.run(account_id, run_id)
                    if time.time() - state['heartbeat'] > IDLE_SECONDS:
                        raise Stopped('paused')
                    if not self.authorized(account_id, run['session_version']):
                        raise Problem('The initiating account lost access or its session was revoked.')
                checkpoint()
                chat = self.repo.chat(account_id, run['chat_id'])
                tools = Tools(self.repo, chat['project_id'], run['chat_id'], self.workspace, self.sandbox)
                connection = self.repo.connection(account_id, run['connection_id'], secret=True)
                if connection['provider'] == 'opencode':
                    connection['protocol'] = json.loads(run['capabilities']).get('protocol')
                system = (Path(__file__).parent / 'docs' / 'agent.md').read_text(encoding='utf-8')
                for path in ('AGENTS.md', 'DodoStack-service-template/foragentsdevelopingaservice.md'):
                    try:
                        system += '\n\n' + path + ':\n' + self.workspace.read(path).decode('utf-8')[:100_000]
                    except Problem:
                        pass
                # This comes after the host guide so its workspace-relative
                # examples cannot be mistaken for project write destinations.
                system += '\n\nVibeYourDodoStack project layout:\n' + PROJECT_LAYOUT
                system += '\n\nProject instructions:\n' + chat['instructions']
                system = self.repo.redact(system)
                for step in range(MAX_STEPS):
                    checkpoint()
                    self.set_state(run_id, 'running')
                    self.process_calls(run, tools, checkpoint)
                    checkpoint()
                    with self.repo.store.transaction() as db:
                        total = db.execute('SELECT count(*) FROM messages WHERE chat_id=?', (run['chat_id'],)).fetchone()[0]
                        rows = db.execute('SELECT body FROM messages WHERE chat_id=? ORDER BY id LIMIT 500', (run['chat_id'],)).fetchall()
                    if total > 500:
                        raise Problem('This conversation reached its history limit. Start another conversation in this project.')
                    # A credential could have been configured after an older
                    # user message was saved. Recheck the whole outbound context.
                    history = json.loads(self.repo.redact(pack([json.loads(row[0]) for row in rows])))
                    if len(pack(history).encode('utf-8')) > 6 * 1024 * 1024:
                        raise Problem('Conversation context is too large. Start another conversation in this project.')
                    self.repo.event(run_id, 'activity', {'message': 'Requesting model response', 'step': step + 1})
                    buffer = ''
                    def delta(value):
                        nonlocal buffer
                        buffer += value
                        # Keep a complete maximum-length credential back so a
                        # secret split between streaming chunks cannot leak.
                        if len(buffer) > 8192:
                            cut = len(buffer) - 4096
                            # Do not split any configured credential at the cut.
                            with self.repo.store.transaction() as db:
                                refs = [row[0] for row in db.execute('SELECT secret_ref FROM connections')]
                            for ref in refs:
                                key = self.repo.read_secret(ref)
                                if key:
                                    index = buffer.find(key, max(0, cut - len(key)))
                                    if index >= 0 and index < cut < index + len(key):
                                        cut = index
                            if cut:
                                self.repo.event(run_id, 'delta', {'text': buffer[:cut]})
                                buffer = buffer[cut:]
                    options = {}
                    if connection['provider'] == 'copilot':
                        options['on_tool'] = lambda call: self.copilot_tool(run, tools, call, checkpoint)
                    result = providers.complete(connection, run['model'], system, history, DEFINITIONS, delta, checkpoint, **options)
                    checkpoint()
                    result = json.loads(self.repo.redact(pack(result)))
                    if buffer:
                        self.repo.event(run_id, 'delta', {'text': buffer})
                    self.record_response(run, result, tools)
                    if not result.get('calls'):
                        self.finish(run, 'done')
                        return
                raise Problem('The job reached its model-turn limit. Review progress before continuing in another job.')
        except Stopped as error:
            self.finish(run, error.state, 'user_or_connection_interrupted')
        except (Problem, UpdateError) as error:
            self.repo.event(run_id, 'error', {'message': str(error)})
            self.finish(run, 'failed', 'job_failed')
        except Exception:
            # Provider/command/file exceptions can carry sensitive contents.
            self.repo.event(run_id, 'error', {'message': 'The job failed unexpectedly. Review its last action and the project files.'})
            self.finish(run, 'failed', 'unexpected_failure')
        finally:
            with self.lock:
                self.current = None

    def set_state(self, run_id, state):
        with self.repo.store.transaction() as db:
            db.execute('UPDATE runs SET state=? WHERE id=?', (state, run_id))

    def copilot_tool(self, run, tools, call, checkpoint):
        """A live SDK turn uses exactly the same durable approval path."""
        checkpoint()
        if (not isinstance(call, dict) or set(call) != {'id', 'name', 'args'}
                or not isinstance(call['id'], str) or not 1 <= len(call['id']) <= 200
                or not isinstance(call['name'], str)):
            raise Problem('Copilot returned an invalid local tool request.')
        call = json.loads(self.repo.redact(pack(call)))
        with self.repo.store.transaction() as db:
            count = db.execute('SELECT count(*) FROM calls WHERE run_id=?', (run['id'],)).fetchone()[0]
            duplicate = db.execute('SELECT 1 FROM calls WHERE run_id=? AND provider_id=?', (run['id'], call['id'])).fetchone()
            messages = db.execute('SELECT count(*) FROM messages WHERE chat_id=?', (run['chat_id'],)).fetchone()[0]
        if duplicate:
            raise Problem('Copilot repeated a tool reference. No action was replayed.')
        if count >= MAX_COPILOT_CALLS or messages >= 497:
            raise Problem('This job reached its local action/history limit. Review progress before continuing.')
        self.record_response(run, {'role': 'assistant', 'text': '', 'calls': [call]}, tools)
        self.process_calls(run, tools, checkpoint)
        checkpoint()
        with self.repo.store.transaction() as db:
            row = db.execute("SELECT result FROM calls WHERE run_id=? AND provider_id=? AND state='complete'",
                (run['id'], call['id'])).fetchone()
        if row is None:
            raise Problem('The local tool did not finish. No action was replayed.')
        return self.repo.redact(row['result'])

    def record_response(self, run, result, tools):
        calls = []
        invalid = []
        seen = set()
        for call in result.get('calls', []):
            if not isinstance(call.get('id'), str) or not call['id'] or call['id'] in seen:
                raise Problem('The model returned duplicate or invalid tool references.')
            seen.add(call['id'])
            try:
                guard = validate(call['name'], call['args'])
                error = None
            except Problem as failure:
                guard, error = 'invalid', str(failure)
            record = (identifier(), run['id'], call['id'], call['name'], pack(call['args']),
                      'pending', guard, time.time())
            calls.append(record)
            if error:
                invalid.append(({'id': record[0], 'provider_id': call['id'], 'name': call['name']}, error))
        with self.repo.store.transaction() as db:
            self.repo.message(db, run['chat_id'], run['id'], result)
            for record in calls:
                db.execute('INSERT INTO calls(id,run_id,provider_id,name,args,state,guard,created) VALUES (?,?,?,?,?,?,?,?)', record)
        self.repo.event(run['id'], 'assistant', {'text': result.get('text', '')})
        for call, error in invalid:
            self.complete_call(run, call, pack({'error': error, 'ok': False,
                'message': 'Correct the tool arguments and retry with a new call ID.'}))

    def process_calls(self, run, tools, checkpoint):
        with self.repo.store.transaction() as db:
            calls = [dict(row) for row in db.execute("SELECT * FROM calls WHERE run_id=? AND state!='complete' ORDER BY created,id", (run['id'],))]
            denied = {key for row in db.execute("SELECT guard FROM calls WHERE run_id=? AND state IN ('denied','complete') AND result LIKE 'User denied%'", (run['id'],)) for key in guard_keys(row[0])}
            denied_reads = db.execute("SELECT name,args FROM calls WHERE run_id=? AND name IN ('read_file','read_files','read_file_slice','read_context','search_context','validate_svg') AND "
                "state IN ('denied','complete') AND result LIKE 'User denied%'", (run['id'],)).fetchall()
        tools.blocked_reads.update(target for row in denied_reads for target in read_targets(row['name'], json.loads(row['args'])))
        for call in calls:
            checkpoint()
            args = json.loads(call['args'])
            name = call['name']
            if call['state'] == 'uncertain':
                raise Problem('An interrupted action has an unknown outcome. Review and cancel this job before continuing.')
            if guard_keys(call['guard']) & denied:
                tools.blocked_reads.update(read_targets(name, args))
                self.complete_call(run, call, 'User denied this target for the remainder of this job. Do not retry it.')
                continue
            auto = name != 'ask_user' and (run['approval'] == 'auto' or
                (run['approval'] == 'mutations' and name not in MUTATIONS))
            if call['state'] == 'pending' and not auto:
                try:
                    preview = tools.preview(name, args)
                except Exception as error:
                    self.complete_call(run, call, self.tool_error(error))
                    continue
                self.repo.event(run['id'], 'approval', {'call_id': call['id'], 'name': name, 'args': args, 'preview': preview})
                self.set_state(run['id'], 'waiting')
                while True:
                    checkpoint()
                    with self.repo.store.transaction() as db:
                        call = dict(db.execute('SELECT * FROM calls WHERE id=?', (call['id'],)).fetchone())
                    if call['state'] != 'pending':
                        break
                    time.sleep(0.2)
                self.set_state(run['id'], 'running')
            if call['state'] == 'denied':
                denied.update(guard_keys(call['guard']))
                tools.blocked_reads.update(read_targets(name, args))
                self.complete_call(run, call, call['result'])
                continue
            if call['state'] == 'answered':
                self.complete_call(run, call, call['result'])
                continue
            checkpoint()
            with self.repo.store.transaction() as db:
                db.execute("UPDATE calls SET state='executing' WHERE id=?", (call['id'],))
            try:
                output = tools.execute(name, args, checkpoint)
                if isinstance(output, dict) and not output.get('error'):
                    path = output.get('saved') or output.get('copied') or output.get('destination')
                    if isinstance(path, str) and Path(path).suffix.lower() in {'.svg', '.png'}:
                        try:
                            revision = hashlib.sha256(tools.tree.read(path)).hexdigest()
                            output['preview'] = {'path': path, 'revision': revision}
                        except (Problem, OSError):
                            pass
                result = self.repo.redact(pack(output))
            except Exception as error:
                result = self.tool_error(error)
            self.complete_call(run, call, result)
            if name == 'request_host_change':
                raise Problem('The agent needs a host change. Review its explanation and use a separate trusted developer task.')

    def tool_error(self, error):
        message = str(error) if isinstance(error, Problem) else 'Local tool operation failed. Check paths, revisions, file format and available storage.'
        return pack({'ok': False, 'error': message,
                     'message': 'Inspect the current state, correct the request and retry with a new call ID. Do not assume changes were rolled back.'})

    def complete_call(self, run, call, result):
        result = self.repo.redact(result)
        if len(result) > 180_000:
            excerpt = result[:80000]
            result = pack({'truncated': True, 'excerpt': excerpt,
                'message': 'Tool output exceeded the result limit. Read source slices or narrow check output before continuing.'})
            while len(result) > 180_000:
                excerpt = excerpt[:len(excerpt) // 2]
                result = pack({'truncated': True, 'excerpt': excerpt, 'message': 'Tool output exceeded the result limit.'})
        with self.repo.store.transaction() as db:
            db.execute("UPDATE calls SET state='complete',result=? WHERE id=?", (result, call['id']))
            self.repo.message(db, run['chat_id'], run['id'], {'role': 'tool', 'call_id': call['provider_id'],
                               'name': call['name'], 'text': result})
        self.repo.event(run['id'], 'tool_result', {'call_id': call['id'], 'name': call['name'], 'args': json.loads(call.get('args', '{}')), 'result': result})
