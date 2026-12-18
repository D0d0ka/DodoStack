"""Typed, bounded agent actions. There is deliberately no host shell tool."""
import hashlib
import json
import unicodedata

from .filesystem import MAX_FILE, SourceTree, parts
from .models import Problem, text, pack


def definition(name, description, properties, required):
    return {'name': name, 'description': description, 'parameters': {'type': 'object',
        'properties': properties, 'required': required, 'additionalProperties': False}}


STRING = {'type': 'string'}
DEFINITIONS = [
    definition('list_files', 'List project source, or the sanitized DodoStack source inventory.',
               {'scope': {'type': 'string', 'enum': ['project', 'workspace']}}, ['scope']),
    definition('read_file', 'Read bounded UTF-8 source. Returns the SHA-256 revision required for writes/deletes.',
               {'scope': {'type': 'string', 'enum': ['project', 'workspace']}, 'path': STRING}, ['scope', 'path']),
    definition('search_files', 'Find literal text in sanitized UTF-8 source. Up to 50 matches.',
               {'scope': {'type': 'string', 'enum': ['project', 'workspace']}, 'query': STRING}, ['scope', 'query']),
    definition('write_file', 'Create or replace a project source file. Read first; use expected="new" only for new files.',
               {'path': STRING, 'content': STRING, 'expected': STRING}, ['path', 'content', 'expected']),
    definition('delete_file', 'Delete one reviewed project source file using its current SHA-256 revision.',
               {'path': STRING, 'expected': STRING}, ['path', 'expected']),
    definition('copy_attachment', 'Copy a conversation attachment into this project as an application asset.',
               {'attachment_id': STRING, 'path': STRING, 'expected': STRING}, ['attachment_id', 'path', 'expected']),
    definition('run_checks', 'Run a shell command in a disposable, networkless container containing source copies only. '
               'Changes made by checks are discarded. No host shell or dependency downloads.', {'command': STRING}, ['command']),
    definition('ask_user', 'Ask the initiating user a question and wait for their answer.', {'question': STRING}, ['question']),
    definition('request_host_change', 'Explain a missing DodoStack host capability. This cannot grant host write access.',
               {'reason': STRING}, ['reason']),
]
BY_NAME = {tool['name']: tool for tool in DEFINITIONS}
MUTATIONS = {'write_file', 'delete_file', 'copy_attachment', 'run_checks'}


def canonical(path):
    # Be conservative on case-insensitive/Unicode-normalizing filesystems too.
    return unicodedata.normalize('NFC', path).casefold()


def validate(name, args):
    definition = BY_NAME.get(name)
    if not definition or not isinstance(args, dict):
        raise Problem('Unknown tool or invalid tool arguments.')
    schema = definition['parameters']
    if set(args) != set(schema['required']) or any(not isinstance(value, str) for value in args.values()):
        raise Problem('Tool arguments do not match the declared schema.')
    if len(pack(args)) > MAX_FILE + 8000:
        raise Problem('Tool arguments exceed the size limit.')
    if 'scope' in args and args['scope'] not in {'project', 'workspace'}:
        raise Problem('Invalid source scope.')
    if 'path' in args:
        parts(args['path'])
    if name in {'write_file', 'copy_attachment'} and args.get('path', '').endswith('/service.json'):
        raise Problem('Write service.json at the project root. This project already IS the service package; '
                      'do not create services/<name>/ or another nested service. Update root app.py/templates/static instead.')
    if 'expected' in args and args['expected'] != 'new':
        if len(args['expected']) != 64 or any(c not in '0123456789abcdef' for c in args['expected']):
            raise Problem('A source revision is required.')
    if name == 'write_file' and len(args['content'].encode('utf-8')) > MAX_FILE:
        raise Problem('Source file is too large.')
    if name == 'run_checks':
        text(args['command'], 4000)
    if name in {'ask_user', 'request_host_change'}:
        text(next(iter(args.values())), 4000)
    if name == 'search_files':
        text(args['query'], 200)
    # Denial applies to the target, not just the spelling/content of one call.
    if name in {'write_file', 'delete_file', 'copy_attachment'}:
        return 'path:' + canonical(args['path'])
    return name + ':' + (args.get('scope', '') + ':' + canonical(args.get('path', '')) if name != 'run_checks' else 'all')


class Tools:
    def __init__(self, repository, project_id, chat_id, workspace, sandbox):
        self.repo = repository
        self.tree = SourceTree(repository.project_dir(project_id))
        self.chat_id = chat_id
        self.workspace = workspace
        self.sandbox = sandbox
        self.blocked_reads = set()

    def attachment(self, attachment_id):
        with self.repo.store.transaction() as db:
            row = db.execute('SELECT * FROM attachments WHERE id=? AND chat_id=?', (attachment_id, self.chat_id)).fetchone()
        if not row:
            raise Problem('Attachment not found in this conversation.')
        # Storage identifiers never come from the model's filename.
        import re
        if not re.fullmatch('[a-f0-9]{32}', row['id']):
            raise Problem('Invalid attachment reference.')
        path = self.repo.instance / 'attachments' / row['id']
        import os
        import stat
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(descriptor, 'rb') as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > MAX_FILE:
                raise Problem('Attachment is not a bounded regular file.')
            return dict(row), stream.read(MAX_FILE + 1)

    def preview(self, name, args):
        validate(name, args)
        if name == 'write_file':
            return self.tree.diff(args['path'], args['content'].encode('utf-8'))
        if name == 'delete_file':
            return self.tree.diff(args['path'], b'')
        if name == 'copy_attachment':
            attachment, data = self.attachment(args['attachment_id'])
            return {'name': attachment['name'], 'bytes': len(data), 'destination': args['path']}
        return args

    def execute(self, name, args, checkpoint):
        validate(name, args)
        checkpoint()
        if name == 'list_files':
            return self.tree.files() if args['scope'] == 'project' else self.workspace.inventory()
        if name == 'read_file':
            if (args['scope'], canonical(args['path'])) in self.blocked_reads:
                raise Problem('The user denied reading this source target for this job.')
            content = (self.tree if args['scope'] == 'project' else self.workspace).read(args['path'])
            revision = hashlib.sha256(content).hexdigest()
            try:
                body = content.decode('utf-8')
            except UnicodeDecodeError:
                return {'kind': 'binary', 'bytes': len(content), 'revision': revision,
                        'message': 'Use copy_attachment with this revision to replace an image asset.'}
            return {'content': body, 'revision': revision}
        if name == 'search_files':
            tree = self.tree if args['scope'] == 'project' else self.workspace
            files = tree.files() if args['scope'] == 'project' else tree.inventory()
            matches = []
            for path in files:
                if (args['scope'], canonical(path)) in self.blocked_reads:
                    continue
                checkpoint()
                try:
                    content = tree.read(path).decode('utf-8')
                except (Problem, UnicodeDecodeError):
                    continue
                for number, line in enumerate(content.splitlines(), 1):
                    if args['query'].casefold() in line.casefold():
                        matches.append({'path': path, 'line': number, 'text': line[:500]})
                        if len(matches) >= 50:
                            return matches
            return matches
        if name == 'write_file':
            self.tree.write(args['path'], args['content'].encode('utf-8'), args['expected'])
            return {'saved': args['path']}
        if name == 'delete_file':
            self.tree.delete(args['path'], args['expected'])
            return {'deleted': args['path']}
        if name == 'copy_attachment':
            row, data = self.attachment(args['attachment_id'])
            if row['mime'] == 'image/png' and not args['path'].lower().endswith('.png'):
                raise Problem('Normalized image attachments must be copied to a .png asset path.')
            self.tree.write(args['path'], data, args['expected'])
            return {'copied': args['path']}
        if name == 'run_checks':
            if self.blocked_reads:
                raise Problem('Checks cannot run after a source read was denied in this job; they could indirectly read the denied file.')
            return self.sandbox.run(self.tree, self.workspace, args['command'], checkpoint)
        if name == 'request_host_change':
            return {'blocked': True, 'message': 'Host changes require a separate trusted developer task. No host access was granted.'}
        raise Problem('This tool requires a user answer.')
