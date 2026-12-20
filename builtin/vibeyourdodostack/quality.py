"""Bounded source-only diagnostics. Never import or execute a project module."""
import ast
import json
import re
from pathlib import PurePosixPath
from urllib.parse import unquote, urlsplit

from jinja2 import Environment, TemplateSyntaxError, meta, nodes

from dodo.services import ServiceConfigError
from .filesystem import MAX_SOURCE, parts
from .models import Problem
from .publication import project_definition

GLOBALS = {'admin_navigation', 'url_for', 'request', 'current_user', 'get_flashed_messages',
           'csrf_token', 'request_id', 'admin_base', 'admin_preview', 'workspace_url', 'account_menu'}


def literal(node):
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def exported(source):
    names = set()
    for node in ast.parse(source).body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            names.update(item.asname or item.name.split('.')[0] for item in node.names)
        elif isinstance(node, ast.Assign):
            names.update(target.id for target in node.targets if isinstance(target, ast.Name))
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            names.add(node.target.id)
    return names


def audit(tree, workspace, checkpoint):
    files = set(tree.files())
    issues, syntax, contexts, endpoints, host_symbols = [], {}, {}, set(), {}
    javascript = {}
    total = 0
    counts = {'error': 0, 'warning': 0}
    dynamic_context = False
    def report(level, code, path, message, line=None):
        counts[level] += 1
        if len(issues) < 100:
            issues.append({'level': level, 'code': code, 'path': path[:400], 'message': message[:600],
                           **({'line': line} if line else {})})
    try:
        project_definition(tree.root)
    except (Problem, ServiceConfigError) as error:
        report('error', 'project_validation', 'service.json', str(error).replace(str(tree.root), '.'))
    for path in sorted(files):
        checkpoint()
        if not path.endswith(('.py', '.html', '.htm', '.jinja', '.jinja2', '.j2', '.json', '.css', '.js', '.mjs', '.cjs')):
            continue
        data = tree.read(path)
        total += len(data)
        if total > MAX_SOURCE:
            raise Problem('Project audit exceeds the source size limit.')
        try:
            source = data.decode('utf-8')
        except UnicodeDecodeError:
            report('error', 'source_encoding', path, 'Expected UTF-8 source.')
            continue
        if path.endswith(('.js', '.mjs', '.cjs')):
            javascript[path] = source
        elif path.endswith('.py'):
            try:
                syntax[path] = ast.parse(source, filename=path)
            except SyntaxError as error:
                report('error', 'python_syntax', path, 'Invalid Python syntax.', error.lineno)
        elif path.endswith('.json'):
            try:
                json.loads(source)
            except ValueError:
                report('error', 'json_syntax', path, 'Invalid JSON source.')

    roots = {'static': {'static'}, 'templates': {'templates'}}
    for path, module in syntax.items():
        for node in ast.walk(module):
            if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Name) or node.func.id != 'WebApplication':
                continue
            for kind, keyword in (('static', 'static_folder'), ('templates', 'template_folder')):
                option = next((arg.value for arg in node.keywords if arg.arg == keyword), None)
                folder = literal(option) if option is not None else kind
                if folder is not None and not folder.startswith('/') and all(part not in {'', '.', '..'} for part in folder.split('/')):
                    roots[kind].add(str(PurePosixPath(path).parent / folder))
                else:
                    report('warning', 'dynamic_layout', path, 'Resolve ' + keyword + ' through smoke_test; its folder cannot be checked statically.', node.lineno)

    def template_exists(name):
        return any(root + '/' + name in files for root in roots['templates'])

    def asset(filename, path, line=None):
        try:
            parts('static/' + filename)
        except Problem:
            report('error', 'asset_path', path, 'Static asset needs a normalized local source path.', line)
            return
        if not any(root + '/' + filename in files for root in roots['static']):
            report('error', 'missing_asset', path, 'Missing static asset ' + filename, line)

    for path, module in syntax.items():
        for node in ast.walk(module):
            checkpoint()
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                for decorator in node.decorator_list:
                    if isinstance(decorator, ast.Attribute) and decorator.attr == 'context_processor':
                        dynamic_context = True
                    if (isinstance(decorator, ast.Call) and isinstance(decorator.func, ast.Attribute)
                            and decorator.func.attr in {'get', 'post', 'route', 'delete', 'websocket'} and decorator.args):
                        if literal(decorator.args[0]) is not None:
                            endpoint = next((literal(arg.value) for arg in decorator.keywords if arg.arg == 'endpoint'), None)
                            endpoints.add(endpoint or node.name)
            if isinstance(node, ast.ImportFrom):
                if node.level and node.module:
                    base = PurePosixPath(path).parent.parts
                    count = node.level - 1
                    parent = base[:len(base) - count] if count <= len(base) else ()
                    target = '/'.join((*parent, *node.module.split('.')))
                    exists = bool({target + '.py', target + '/__init__.py'} & files) or any(item.startswith(target + '/') for item in files)
                    if count > len(base) or not exists:
                        report('error', 'missing_local_import', path, 'Missing relative module: ' + '.' * node.level + node.module, node.lineno)
                elif not node.level and node.module and node.module.startswith('dodo.') and node.module.count('.') == 1:
                    if node.module not in host_symbols:
                        try:
                            host_symbols[node.module] = exported(workspace.read(node.module.replace('.', '/') + '.py').decode('utf-8'))
                        except (Problem, SyntaxError, UnicodeError):
                            host_symbols[node.module] = None
                    known = host_symbols[node.module]
                    if known is not None:
                        for item in node.names:
                            if item.name != '*' and item.name not in known:
                                report('error', 'unknown_dodo_import', path, node.module + ' does not declare ' + item.name, node.lineno)
            if isinstance(node, ast.Call):
                function = node.func.id if isinstance(node.func, ast.Name) else ''
                if function == 'render_template' and node.args and literal(node.args[0]) is not None:
                    template = literal(node.args[0])
                    if not template_exists(template):
                        report('error', 'missing_template', path, 'Missing templates/' + template, node.lineno)
                    contexts.setdefault(template, set()).update(arg.arg for arg in node.keywords if arg.arg)
                    if any(arg.arg is None for arg in node.keywords):
                        dynamic_context = True
                if function == 'url_for' and node.args and literal(node.args[0]) == 'static':
                    filename = next((literal(arg.value) for arg in node.keywords if arg.arg == 'filename'), None)
                    if filename is not None:
                        asset(filename, path, node.lineno)

    environment = Environment()
    for path in sorted(files):
        root = next((root for root in sorted(roots['templates'], key=len, reverse=True) if path.startswith(root + '/')), None)
        if root is None or not path.endswith(('.html', '.htm', '.jinja', '.jinja2', '.j2')):
            continue
        checkpoint()
        try:
            source = tree.read(path).decode('utf-8')
        except UnicodeDecodeError:
            continue  # Already reported during the source pass.
        try:
            template = environment.parse(source)
        except TemplateSyntaxError as error:
            report('error', 'template_syntax', path, 'Invalid Jinja syntax.', error.lineno)
            continue
        for dependency in meta.find_referenced_templates(template):
            if dependency is not None and not template_exists(dependency):
                report('error', 'missing_template', path, 'Missing templates/' + dependency)
        for call in template.find_all(nodes.Call):
            if isinstance(call.node, nodes.Name) and call.node.name == 'url_for' and call.args and isinstance(call.args[0], nodes.Const):
                endpoint = call.args[0].value
                if endpoint == 'static':
                    filename = next((arg.value.value for arg in call.kwargs if arg.key == 'filename' and isinstance(arg.value, nodes.Const)), None)
                    if isinstance(filename, str):
                        asset(filename, path, call.lineno)
                elif endpoints and isinstance(endpoint, str) and endpoint not in endpoints:
                    report('warning', 'unknown_endpoint', path, 'Confirm endpoint ' + endpoint + '; it may be registered dynamically.', call.lineno)
        for filter_node in template.find_all(nodes.Filter):
            environment.filters.setdefault(filter_node.name, lambda value: value)
        for test_node in template.find_all(nodes.Test):
            environment.tests.setdefault(test_node.name, lambda value: True)
        name = path.removeprefix(root + '/')
        if name in contexts and not dynamic_context:
            missing = meta.find_undeclared_variables(template) - GLOBALS - contexts[name] - set(environment.globals)
            for variable in sorted(missing):
                report('warning', 'template_context', path, 'Render calls do not explicitly supply ' + variable + '; check with smoke_test.')
        if 'A private note for' in source and 'Your note' in source:
            report('warning', 'starter_interface', path, 'Starter notes interface remains. Confirm it implements the requested service.')
        # Literal /static URLs are also common, including shared host assets.
        for match in re.finditer(r'''(?:src|href)=["'](/static/[^"'?#]+)''', source):
            target = unquote(urlsplit(match.group(1)).path).removeprefix('/')
            if target in {'static/account-menu.css', 'static/account-menu.js'}:
                try:
                    workspace.read(target)
                except Problem:
                    report('error', 'missing_asset', path, 'Missing ' + target)
            else:
                asset(target.removeprefix('static/'), path)
    # A heuristic warning, not a syntax error or proof of browser performance.
    # Consider all scripts so split input/render modules do not trigger it.
    scripts = '\n'.join(javascript.values())
    keyboard = re.search(r'''addEventListener\s*\(\s*["']key(?:down|up)["']''', scripts)
    animated = 'requestAnimationFrame' in scripts
    if keyboard and not animated:
        for path, source in javascript.items():
            if re.search(r'''\.getContext\s*\(\s*["'](?:2d|webgl2?)["']''', source):
                report('warning', 'game_render_loop', path,
                       'Keyboard-controlled canvas has no requestAnimationFrame in project scripts. '
                       'Check that drawing/local movement run independently of fetch responses; '
                       'review dodo/realtime.md. This heuristic does not measure FPS.')
    for required in ('README.md', 'cleanup.py'):
        if required not in files:
            report('warning', 'missing_delivery_file', required, 'Add setup/verification documentation or standalone cleanup as applicable.')
    if not any(PurePosixPath(path).name.startswith('test_') and path.endswith('.py') for path in files):
        report('warning', 'missing_tests', '', 'No test_*.py source found. Add isolated behavior/security tests and run_tests.')
    return {'valid': counts['error'] == 0, 'errors': counts['error'], 'warnings': counts['warning'], 'issues': issues,
            'issues_truncated': sum(counts.values()) > len(issues),
            'files_scanned': len(files), 'runtime_tested': False,
            'limitations': 'Static checks cannot prove behavior, dynamic imports/routes, account isolation or visual layout. Use runtime tests too.'}
