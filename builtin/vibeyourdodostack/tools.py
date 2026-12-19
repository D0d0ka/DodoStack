"""Typed, bounded agent actions. There is deliberately no host shell tool."""
import hashlib
import json
import re
import unicodedata
from contextlib import contextmanager

from .filesystem import MAX_FILE, SourceTree, parts
from . import limits
from .models import Problem, text, pack


def definition(name, description, properties, required):
    return {'name': name, 'description': description, 'parameters': {'type': 'object',
        'properties': properties, 'required': required, 'additionalProperties': False}}


STRING = {'type': 'string'}
SCOPE = {'type': 'string', 'enum': ['project', 'workspace']}
PATHS = {'type': 'array', 'items': STRING, 'minItems': 1, 'maxItems': 8}
CASE = {'type': 'object', 'properties': {
    'method': {'type': 'string', 'enum': ['GET', 'POST', 'PUT', 'PATCH', 'DELETE']},
    'path': STRING, 'actor': {'type': 'string', 'enum': ['guest', 'member', 'other', 'owner']},
    'status': {'type': 'integer', 'minimum': 100, 'maximum': 599},
    'data': {'type': 'object', 'maxProperties': 40, 'additionalProperties': {'type': 'string', 'maxLength': 4000}},
    'csrf': {'type': 'string', 'enum': ['valid', 'missing', 'invalid']},
    'headers': {'type': 'object', 'maxProperties': 10, 'additionalProperties': {'type': 'string', 'maxLength': 1000}},
    'contains': {'type': 'array', 'items': {'type': 'string', 'maxLength': 2000}, 'maxItems': 8},
    'excludes': {'type': 'array', 'items': {'type': 'string', 'maxLength': 2000}, 'maxItems': 8}},
    'required': ['method', 'path', 'actor', 'status'], 'additionalProperties': False}
DEFINITIONS = [
    definition('report_progress', 'Publish one concise completed-action or completed-planning summary to the live user timeline. No private reasoning.', {'summary': {'type': 'string', 'maxLength': 500}}, ['summary']),
    definition('create_svg', 'Build a self-contained SVG with a viewBox from layered shapes/groups/gradients. elements is a JSON array of {tag, attrs: {name: string}, text?, children?}. Supports svg,g,defs,path,rect,circle,ellipse,line,polyline,polygon,text,tspan,title,desc,linearGradient,radialGradient,stop. Edit using replace_text and revalidate.',
               {'path': STRING, 'expected': STRING, 'width': {'type': 'integer', 'minimum': 1, 'maximum': 2048}, 'height': {'type': 'integer', 'minimum': 1, 'maximum': 2048}, 'elements': STRING}, ['path','expected','width','height','elements']),
    definition('validate_svg', 'Validate a self-contained project SVG and report element count and viewBox.', {'path': STRING}, ['path']),
    definition('svg_to_png', 'Rasterize a reviewed self-contained SVG into a project PNG. Requires resvg_py. No scripts or external resources.',
               {'source': STRING, 'path': STRING, 'expected': STRING, 'source_revision': STRING, 'width': {'type': 'integer', 'minimum': 1, 'maximum': 2048}, 'height': {'type': 'integer', 'minimum': 1, 'maximum': 2048}}, ['source','path','expected','source_revision','width','height']),
    definition('list_context', 'List this conversation\'s private context files (metadata only). Files are not sent automatically to the model.', {}, []),
    definition('read_context', 'Read a bounded UTF-8 context excerpt by character offset. Follow next_offset; images return metadata only.',
               {'path': STRING, 'offset': {'type': 'integer', 'minimum': 0, 'maximum': 2**53-1},
                'limit': {'type': 'integer', 'minimum': 1, 'maximum': 32000}}, ['path', 'offset', 'limit']),
    definition('search_context', 'Search one UTF-8 context file for literal text, scanning from a character offset. Returns bounded excerpts and next_offset.',
               {'path': STRING, 'query': STRING, 'offset': {'type': 'integer', 'minimum': 0, 'maximum': 2**53-1}}, ['path', 'query', 'offset']),
    definition('list_files', 'List project source, or the sanitized DodoStack source inventory.',
               {'scope': {'type': 'string', 'enum': ['project', 'workspace']}}, ['scope']),
    definition('read_file', 'Read bounded UTF-8 source. Returns the SHA-256 revision required for writes/deletes.',
               {'scope': {'type': 'string', 'enum': ['project', 'workspace']}, 'path': STRING}, ['scope', 'path']),
    definition('read_files', 'Read up to eight source files together, including revisions. Large files return excerpts; '
               'continue with read_file_slice using next_offset.', {'scope': SCOPE, 'paths': PATHS}, ['scope', 'paths']),
    definition('read_file_slice', 'Read a UTF-8 source slice by character offset, retaining the whole-file revision. '
               'Follow next_offset until truncated=false.', {'scope': SCOPE, 'path': STRING,
               'offset': {'type': 'integer', 'minimum': 0, 'maximum': MAX_FILE},
               'limit': {'type': 'integer', 'minimum': 1, 'maximum': 32000}}, ['scope', 'path', 'offset', 'limit']),
    definition('search_files', 'Find literal text in sanitized UTF-8 source. Up to 50 matches.',
               {'scope': {'type': 'string', 'enum': ['project', 'workspace']}, 'query': STRING}, ['scope', 'query']),
    definition('write_file', 'Create or replace a project source file. Read first; use expected="new" only for new files.',
               {'path': STRING, 'content': STRING, 'expected': STRING}, ['path', 'content', 'expected']),
    definition('replace_text', 'Replace exactly one literal occurrence in a project file using its current revision. '
               'Preserves unrelated source; ambiguous, missing or stale matches do not write.',
               {'path': STRING, 'expected': STRING, 'old': STRING, 'new': STRING}, ['path', 'expected', 'old', 'new']),
    definition('delete_file', 'Delete one reviewed project source file using its current SHA-256 revision.',
               {'path': STRING, 'expected': STRING}, ['path', 'expected']),
    definition('move_file', 'Move/rename a reviewed project file to a new relative path; never overwrites a destination.',
               {'source': STRING, 'path': STRING, 'expected': STRING}, ['source', 'path', 'expected']),
    definition('copy_file', 'Copy a reviewed project file to a new relative path; never overwrites a destination.',
               {'source': STRING, 'path': STRING, 'expected': STRING}, ['source', 'path', 'expected']),
    definition('copy_attachment', 'Copy a conversation attachment into this project as an application asset.',
               {'attachment_id': STRING, 'path': STRING, 'expected': STRING}, ['attachment_id', 'path', 'expected']),
    definition('validate_project', 'Statically validate the root manifest, Python and Jinja source without executing it. '
               'Use before finishing; this works even when the check container is unavailable. Not a runtime test.', {}, []),
    definition('audit_project', 'Find missing templates/assets/local imports, unknown Dodo API imports, starter leftovers '
               'and template-context/endpoint warnings without executing generated code. Reports errors and warnings separately.', {}, []),
    definition('check_environment', 'Report availability of the isolated check image and supported checks. No generated code runs.', {}, []),
    definition('run_tests', 'Discover and run project unittest tests in the disposable networkless container. Zero tests is a failure.',
               {'directory': STRING, 'pattern': STRING}, ['directory', 'pattern']),
    definition('check_javascript', 'Check syntax of all project .js/.mjs/.cjs files with Node inside the isolated container. '
               'Reports unavailable when Node is missing; does not execute scripts.', {}, []),
    definition('smoke_test', 'Run ordered service-handler HTTP cases in an isolated container using fresh guest/member/other/owner '
               'fixtures. Checks status/text, CSRF, StrictUndefined templates and referenced local assets. No live server/network. '
               'Supports dodo.web.WebApplication; host sign-in ticket exchange is outside this check.',
               {'cases': {'type': 'array', 'items': CASE, 'minItems': 1, 'maxItems': 12}}, ['cases']),
    definition('run_checks', 'Run a shell command in a disposable, networkless container containing source copies only. '
               'Changes made by checks are discarded. No host shell or dependency downloads.', {'command': STRING}, ['command']),
    definition('ask_user', 'Ask the initiating user a question and wait for their answer.', {'question': STRING}, ['question']),
    definition('request_host_change', 'Explain a missing DodoStack host capability. This cannot grant host write access.',
               {'reason': STRING}, ['reason']),
]
BY_NAME = {tool['name']: tool for tool in DEFINITIONS}
MUTATIONS = {'create_svg', 'svg_to_png', 'write_file', 'replace_text', 'delete_file', 'copy_attachment', 'move_file', 'copy_file', 'run_checks',
             'run_tests', 'check_javascript', 'smoke_test'}
CHECKS = {'run_checks', 'run_tests', 'check_javascript', 'smoke_test'}


def schema_value(value, schema):
    """Validate the small JSON-schema subset used by local tools, recursively."""
    kind = schema['type']
    if kind == 'object':
        if not isinstance(value, dict) or set(schema.get('required', ())) - value.keys() or len(value) > schema.get('maxProperties', 100):
            raise Problem('Tool arguments do not match the declared schema.')
        for key, item in value.items():
            child = schema.get('properties', {}).get(key, schema.get('additionalProperties', False))
            if not isinstance(key, str) or not isinstance(child, dict):
                raise Problem('Tool arguments do not match the declared schema.')
            schema_value(item, child)
    elif kind == 'array':
        if not isinstance(value, list) or not schema.get('minItems', 0) <= len(value) <= schema.get('maxItems', 100):
            raise Problem('Tool arguments do not match the declared schema.')
        for item in value:
            schema_value(item, schema['items'])
    elif kind == 'integer':
        if type(value) is not int or not schema.get('minimum', 0) <= value <= schema.get('maximum', MAX_FILE):
            raise Problem('Tool arguments do not match the declared schema.')
    elif kind == 'string':
        if not isinstance(value, str) or len(value) > schema.get('maxLength', MAX_FILE):
            raise Problem('Tool arguments do not match the declared schema.')
    else:
        raise Problem('Unsupported tool argument schema.')
    if 'enum' in schema and value not in schema['enum']:
        raise Problem('Tool arguments do not match the declared schema.')


def read_targets(name, args):
    if name == "validate_svg":
        return [("project", canonical(args["path"]))]
    if name in {'read_context', 'search_context'}:
        return [('context', canonical(args['path']))]
    if name in {'read_file', 'read_file_slice', 'read_files'}:
        return [(args['scope'], canonical(path)) for path in (args['paths'] if name == 'read_files' else [args['path']])]
    return []


def guard_keys(guard):
    return set(json.loads(guard)) if guard.startswith('[') else {guard}


def canonical(path):
    # Be conservative on case-insensitive/Unicode-normalizing filesystems too.
    return unicodedata.normalize('NFC', path).casefold()


def validate(name, args):
    definition = BY_NAME.get(name) if isinstance(name, str) else None
    if not definition or not isinstance(args, dict):
        raise Problem('Unknown tool or invalid tool arguments.')
    schema = definition['parameters']
    schema_value(args, schema)
    if len(pack(args)) > MAX_FILE + 8000:
        raise Problem('Tool arguments exceed the size limit.')
    if 'scope' in args and args['scope'] not in {'project', 'workspace'}:
        raise Problem('Invalid source scope.')
    if name in {'read_context', 'search_context'}:
        if not re.fullmatch(r'context/[a-f0-9]{32}', args['path']):
            raise Problem('Choose a context path returned by list_context.')
    elif 'path' in args:
        parts(args['path'])
    if name == 'svg_to_png':
        parts(args['source'])
    if name in {'create_svg', 'validate_svg'} and not args['path'].endswith('.svg'):
        raise Problem('Choose an .svg destination.')
    if name == 'svg_to_png' and (not args['path'].endswith('.png') or not args['source'].endswith('.svg')):
        raise Problem('Choose an .svg source and .png destination.')
    if name in {'move_file', 'copy_file'}:
        parts(args['source'])
        if canonical(args['source']) == canonical(args['path']) or args['expected'] == 'new':
            raise Problem('Choose a different destination and an existing source revision.')
    if name == 'read_files':
        for path in args['paths']:
            parts(path)
        if len(set(map(canonical, args['paths']))) != len(args['paths']):
            raise Problem('Choose distinct source paths.')
    if name in {'write_file', 'replace_text', 'copy_attachment', 'move_file', 'copy_file'} and args.get('path', '').endswith('/service.json'):
        raise Problem('Write service.json at the project root. This project already IS the service package; '
                      'do not create services/<name>/ or another nested service. Update root app.py/templates/static instead.')
    if 'expected' in args and args['expected'] != 'new':
        if len(args['expected']) != 64 or any(c not in '0123456789abcdef' for c in args['expected']):
            raise Problem('A source revision is required.')
    if name == 'write_file' and len(args['content'].encode('utf-8')) > MAX_FILE:
        raise Problem('Source file is too large.')
    if name == 'run_checks':
        text(args['command'], 4000)
    if name == 'replace_text' and (not args['old'] or args['expected'] == 'new'):
        raise Problem('Replacement needs a nonempty exact match and an existing source revision.')
    if name == 'run_tests':
        directory = args['directory']
        if (directory != '.' and (not re.fullmatch(r'[A-Za-z0-9_/-]{1,200}', directory)
                or any(item in {'', '.', '..'} or item in {'instance', 'uploads', 'data'} for item in directory.split('/')))):
            raise Problem('Choose a relative source test directory.')
        if not re.fullmatch(r'[A-Za-z0-9_*?-]{1,100}\.py', args['pattern']):
            raise Problem('Choose a Python unittest filename pattern.')
    if name == 'smoke_test':
        for case in args['cases']:
            path = case['path']
            if (not path.startswith('/') or path.startswith('//') or len(path) > 2000
                    or any(char in path for char in ('\\', '\x00', '\r', '\n', '#'))):
                raise Problem('Smoke tests need local service paths.')
    if name in {'ask_user', 'request_host_change'}:
        text(next(iter(args.values())), 4000)
    if name in {'search_files', 'search_context'}:
        text(args['query'], 200)
    # Denial applies to the target, not just the spelling/content of one call.
    if name in {'write_file', 'replace_text', 'delete_file', 'copy_attachment', 'create_svg', 'svg_to_png'}:
        return 'path:' + canonical(args['path'])
    if name in {'move_file', 'copy_file'}:
        return pack(['path:' + canonical(args[key]) for key in ('source', 'path')])
    targets = read_targets(name, args)
    if targets:
        guards = ['read_file:' + scope + ':' + path for scope, path in targets]
        return pack(guards) if name == 'read_files' else guards[0]
    if name in CHECKS:
        return 'run_checks:all'
    return name + ':' + args.get('scope', '') + ':' + canonical(args.get('path', ''))


class Tools:
    def __init__(self, repository, project_id, chat_id, workspace, sandbox):
        self.repo = repository
        self.tree = SourceTree(repository.project_dir(project_id))
        self.chat_id = chat_id
        self.workspace = workspace
        self.sandbox = sandbox
        self.blocked_reads = set()

    def source(self, scope, path, *, offset=0, limit=MAX_FILE, budget=120000):
        if (scope, canonical(path)) in self.blocked_reads:
            raise Problem('The user denied reading this source target for this job.')
        content = (self.tree if scope == 'project' else self.workspace).read(path)
        revision = hashlib.sha256(content).hexdigest()
        try:
            body = content.decode('utf-8')
        except UnicodeDecodeError:
            return {'kind': 'binary', 'bytes': len(content), 'revision': revision,
                    'message': 'Use copy_attachment with this revision to replace an image asset.'}
        if offset > len(body):
            raise Problem('Source offset is past the end of the file.')
        excerpt = body[offset:offset + limit]
        result = {'content': excerpt, 'revision': revision}
        while len(pack(result)) > budget:
            excerpt = excerpt[:len(excerpt) // 2]
            result['content'] = excerpt
        result.update(offset=offset, next_offset=offset + len(excerpt), total_characters=len(body),
                      truncated=offset + len(excerpt) < len(body))
        return result

    def replacement(self, args):
        if ('project', canonical(args['path'])) in self.blocked_reads:
            raise Problem('The user denied reading this source target for this job.')
        content = self.tree.read(args['path'])
        if hashlib.sha256(content).hexdigest() != args['expected']:
            raise Problem('Source changed after review. Read and review it again.')
        try:
            body = content.decode('utf-8')
        except UnicodeDecodeError:
            raise Problem('Text replacement requires UTF-8 source.') from None
        if body.count(args['old']) != 1:
            raise Problem('Replacement must match exactly once. Read the file and choose a unique literal block.')
        result = body.replace(args['old'], args['new'], 1).encode('utf-8')
        if len(result) > MAX_FILE:
            raise Problem('Source file is too large.')
        return result

    def context_entry(self, path):
        if not isinstance(path, str) or not re.fullmatch(r'context/[a-f0-9]{32}', path):
            raise Problem('Choose a context path returned by list_context.')
        if ('context', canonical(path)) in self.blocked_reads:
            raise Problem('The user denied reading this context file for this job.')
        with self.repo.store.transaction() as db:
            row = db.execute('SELECT * FROM attachments WHERE id=? AND chat_id=?', (path.split('/')[1], self.chat_id)).fetchone()
        if not row:
            raise Problem('Context file not found in this conversation.')
        return dict(row)

    @contextmanager
    def context_stream(self, row):
        import os
        import stat
        # Open the directory too: never follow replaced context/legacy folders.
        for folder in ('context', 'attachments'):
            try:
                directory = os.open(self.repo.instance / folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            except FileNotFoundError:
                continue
            try:
                try:
                    descriptor = os.open(row['id'], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
                except FileNotFoundError:
                    continue
            finally:
                os.close(directory)
            break
        else:
            raise Problem('Context file is unavailable.')
        with os.fdopen(descriptor, 'rb') as stream:
            info = os.fstat(stream.fileno())
            maximum = limits.attachment_bytes()
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or (maximum and info.st_size > maximum):
                raise Problem('Context file is not a permitted regular file.')
            yield stream

    def attachment(self, attachment_id):
        row = self.context_entry('context/' + attachment_id)
        with self.context_stream(row) as stream:
            maximum = limits.attachment_bytes()
            content = stream.read(maximum + 1 if maximum else -1)
            if maximum and len(content) > maximum:
                raise Problem('Attachment exceeds the configured size limit.')
            return row, content

    def context_excerpt(self, args, checkpoint, *, search=False):
        import io
        row = self.context_entry(args['path'])
        if row['mime'] != 'text/plain':
            return {'path': args['path'], 'mime': row['mime'], 'bytes': row['size'],
                    'message': 'Binary context file; use copy_attachment to install it as an asset.'}
        with self.context_stream(row) as raw:
            stream = io.TextIOWrapper(raw, encoding='utf-8')
            remaining = args['offset']
            while remaining:
                checkpoint()
                chunk = stream.read(min(remaining, 32000))
                if not chunk:
                    raise Problem('Context offset is past the end of the file.')
                remaining -= len(chunk)
            offset = args['offset']
            if not search:
                content = stream.read(args['limit'])
                more = bool(stream.read(1))
                while len(pack(content)) > 100000:
                    content = content[:len(content)//2]
                    more = True
                return {'content': self.repo.redact(content), 'offset': offset,
                        'next_offset': offset + len(content), 'truncated': more}
            matches = []
            # Bound work/output even for a single enormous HTML line. Overlap
            # windows so a literal spanning a window boundary can still match.
            query = args['query']
            tail = ''
            for _ in range(32):
                checkpoint()
                data = stream.read(32000)
                if not data:
                    return {'matches': matches, 'next_offset': offset + len(tail), 'truncated': False}
                chunk = tail + data
                start = 0
                while len(matches) < 20:
                    index = chunk.find(query, start)
                    if index < 0:
                        break
                    matches.append({'offset': offset + index,
                                    'excerpt': self.repo.redact(chunk[max(0,index-120):index+len(query)+240])})
                    start = index + max(1, len(query))
                if len(matches) >= 20:
                    return {'matches': matches, 'next_offset': offset + start, 'truncated': True}
                advance = len(chunk) - min(len(query)-1, len(chunk)-1)
                offset += advance
                tail = chunk[advance:]
            return {'matches': matches, 'next_offset': offset, 'truncated': True}

    def preview(self, name, args):
        validate(name, args)
        if name == 'write_file':
            return self.tree.diff(args['path'], args['content'].encode('utf-8'))
        if name == 'replace_text':
            try:
                return self.tree.diff(args['path'], self.replacement(args))
            except Problem as error:
                return {'error': str(error), 'message': 'No replacement can be applied until this is corrected.'}
        if name == 'delete_file':
            return self.tree.diff(args['path'], b'')
        if name in {'move_file', 'copy_file'}:
            return {'source': args['source'], 'destination': args['path'], 'expected': args['expected']}
        if name == 'copy_attachment':
            attachment, data = self.attachment(args['attachment_id'])
            return {'name': attachment['name'], 'bytes': len(data), 'destination': args['path']}
        return args

    def execute(self, name, args, checkpoint):
        validate(name, args)
        checkpoint()
        if name == 'report_progress':
            return {'summary': args['summary']}
        if name in {'create_svg', 'validate_svg', 'svg_to_png'}:
            from .svg_tools import create_svg, validate_svg, render_png
            for path in (args['path'], args.get('source', args['path'])):
                if ('project', canonical(path)) in self.blocked_reads:
                    raise Problem('The user denied this source target for this job.')
            if name == 'create_svg':
                content = create_svg(args['width'], args['height'], args['elements'])
            elif name == 'validate_svg':
                root = validate_svg(self.tree.read(args['path']))
                return {'valid': True, 'elements': len(list(root.iter())), 'viewBox': root.get('viewBox')}
            else:
                source = self.tree.read(args['source'])
                if hashlib.sha256(source).hexdigest() != args['source_revision']:
                    raise Problem('Source changed after review. Read it again.')
                content = render_png(source, args['width'], args['height'])
            checkpoint()
            self.tree.write(args['path'], content, args['expected'])
            return {'saved': args['path'], 'bytes': len(content), 'revision': hashlib.sha256(content).hexdigest()}
        if name == 'list_context':
            with self.repo.store.transaction() as db:
                return [dict(row, path='context/' + row['id']) for row in db.execute(
                    'SELECT id,name,mime,size FROM attachments WHERE chat_id=? ORDER BY created,id', (self.chat_id,))]
        if name in {'read_context', 'search_context'}:
            return self.context_excerpt(args, checkpoint, search=name == 'search_context')
        if name in {'move_file', 'copy_file'}:
            for path in (args['source'], args['path']):
                if ('project', canonical(path)) in self.blocked_reads:
                    raise Problem('The user denied this source target for this job.')
            self.tree.transfer(args['source'], args['path'], args['expected'], move=name == 'move_file')
            return {'source': args['source'], 'destination': args['path'], 'moved': name == 'move_file'}
        if name == 'list_files':
            return self.tree.files() if args['scope'] == 'project' else self.workspace.inventory()
        if name in {'read_file', 'read_file_slice'}:
            return self.source(args['scope'], args['path'], offset=args.get('offset', 0), limit=args.get('limit', MAX_FILE))
        if name == 'read_files':
            result = {}
            for path in args['paths']:
                checkpoint()
                try:
                    result[path] = self.source(args['scope'], path, limit=16000, budget=18000)
                except Problem as error:
                    result[path] = {'error': str(error)}
            return result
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
        if name == 'replace_text':
            content = self.replacement(args)
            self.tree.write(args['path'], content, args['expected'])
            return {'saved': args['path'], 'revision': hashlib.sha256(content).hexdigest()}
        if name == 'delete_file':
            self.tree.delete(args['path'], args['expected'])
            return {'deleted': args['path']}
        if name == 'copy_attachment':
            row, data = self.attachment(args['attachment_id'])
            if row['mime'] == 'image/png' and not args['path'].lower().endswith('.png'):
                raise Problem('Normalized image attachments must be copied to a .png asset path.')
            self.tree.write(args['path'], data, args['expected'])
            return {'copied': args['path']}
        if name in CHECKS:
            if self.blocked_reads:
                raise Problem('Checks cannot run after a source read was denied in this job; they could indirectly read the denied file.')
            if name == 'run_checks':
                return self.sandbox.run(self.tree, self.workspace, args['command'], checkpoint)
            return self.sandbox.probe(self.tree, self.workspace, name, args, checkpoint)
        if name == 'check_environment':
            return {'sandbox': self.sandbox.status(), 'static_checks': ['validate_project', 'audit_project'],
                    'isolated_checks': ['run_tests', 'check_javascript', 'smoke_test', 'run_checks'],
                    'message': 'A provisioned image needs the service dependencies; JavaScript syntax checks also need Node. No packages are installed by these tools.'}
        if name == 'audit_project':
            if self.blocked_reads:
                raise Problem('Project audit cannot read source after a read was denied in this job.')
            from .quality import audit
            return audit(self.tree, self.workspace, checkpoint)
        if name == 'validate_project':
            if self.blocked_reads:
                raise Problem('Project validation cannot read source after a read was denied in this job.')
            from dodo.services import ServiceConfigError
            from .publication import project_definition
            try:
                service = project_definition(self.tree.root)
            except (Problem, ServiceConfigError) as error:
                return {'valid': False, 'error': str(error), 'runtime_tested': False}
            return {'valid': True, 'service_id': service.id, 'runtime_tested': False,
                    'message': 'Root manifest, Python and Jinja syntax are valid. Check requested behavior and runtime separately.'}
        if name == 'request_host_change':
            return {'blocked': True, 'message': 'Host changes require a separate trusted developer task. No host access was granted.'}
        raise Problem('This tool requires a user answer.')
