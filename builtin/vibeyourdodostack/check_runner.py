"""Trusted check recipes, executed ONLY inside a disposable source-copy container.

This module never gets imported by the host. A JSON report is printed after the
ordinary check output. Fixture authentication tests the service handler, not the
host's browser ticket exchange. No listeners or external fetches are needed.
"""
import importlib
import importlib.util
from contextlib import closing
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import traceback
import types
import unittest
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit


def tests(config):
    suite = unittest.TestLoader().discover(config['directory'], pattern=config['pattern'])
    count = suite.countTestCases()
    if not count:
        return {'passed': False, 'tests': 0, 'error': 'No matching tests discovered.'}
    result = unittest.TextTestRunner(verbosity=2, stream=sys.stdout).run(suite)
    return {'passed': result.wasSuccessful() and result.testsRun > len(result.skipped), 'tests': result.testsRun,
            'failures': len(result.failures), 'errors': len(result.errors), 'skipped': len(result.skipped)}


def javascript(config):
    executable = shutil.which('node')
    if not executable:
        return {'passed': False, 'available': False, 'error': 'The provisioned check image needs Node for JavaScript syntax checks.'}
    files = sorted(path for path in Path('.').rglob('*') if path.suffix in {'.js', '.mjs', '.cjs'} and path.is_file())
    if not files:
        return {'passed': False, 'files': 0, 'error': 'No JavaScript source files found.'}
    results = []
    for path in files[:128]:
        process = subprocess.run([executable, '--check', str(path)], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=8)
        results.append({'path': str(path), 'passed': process.returncode == 0,
                        'output': process.stdout[:4000].decode('utf-8', 'replace')})
    return {'passed': len(files) <= 128 and all(item['passed'] for item in results), 'files': len(files),
            'results': results, 'limited': len(files) > 128}


class Resources(HTMLParser):
    def __init__(self):
        super().__init__()
        self.urls = []
    def handle_starttag(self, tag, attributes):
        attrs = dict(attributes)
        target = attrs.get('src') if tag in {'script', 'img', 'source'} else attrs.get('href') if tag == 'link' else None
        if target:
            self.urls.append(target)


def response_text(response):
    content = bytearray()
    try:
        for chunk in response.iter_encoded():
            content.extend(chunk[:max(0, 512 * 1024 - len(content))])
            if len(content) >= 512 * 1024:
                return content.decode('utf-8', 'replace'), True
        return content.decode('utf-8', 'replace'), False
    finally:
        response.close()


def load_app(project, entrypoint):
    # Match the host's relative service imports without importing other apps.
    parent = types.ModuleType('services')
    parent.__path__ = []
    sys.modules['services'] = parent
    package_name = 'services.vibe_project'
    if (project / '__init__.py').is_file():
        spec = importlib.util.spec_from_file_location(package_name, project / '__init__.py', submodule_search_locations=[str(project)])
        package = importlib.util.module_from_spec(spec)
        sys.modules[package_name] = package
        spec.loader.exec_module(package)
    else:
        package = types.ModuleType(package_name)
        package.__path__ = [str(project)]
        sys.modules[package_name] = package
    module, attribute = entrypoint.split(':')
    return getattr(importlib.import_module(package_name + '.' + module), attribute)


def smoke(config):
    from dodo.auth import AccountStore, Identity
    from dodo.framework import cookie_name
    from dodo.web import WebApplication
    from itsdangerous import URLSafeTimedSerializer
    from jinja2 import StrictUndefined
    from werkzeug.test import Client
    from werkzeug.wrappers import Response
    project = Path.cwd()
    manifest = json.loads((project / 'service.json').read_text())
    service = manifest['id']
    app = load_app(project, manifest['entrypoint'])
    if not isinstance(app, WebApplication):
        return {'passed': False, 'available': False, 'error': 'smoke_test supports dodo.web.WebApplication. Test other frameworks with run_tests/run_checks.'}
    app.templates.undefined = StrictUndefined
    with tempfile.TemporaryDirectory(prefix='vibe-smoke-') as folder:
        database = Path(folder) / 'accounts.sqlite3'
        # A fixed fixture terms row avoids requiring the host's excluded seed
        # file. The ordinary account-store constructor owns every other schema.
        with closing(sqlite3.connect(database)) as db, db:
            db.execute('CREATE TABLE terms_versions(id INTEGER PRIMARY KEY AUTOINCREMENT,body TEXT NOT NULL,created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,author_id INTEGER)')
            db.execute("INSERT INTO terms_versions(body) VALUES ('Isolated fixture terms')")
        accounts = AccountStore(database, 'isolated-smoke-fixture-secret')
        users = {'guest': None}
        for role in ('owner', 'member', 'other'):
            account = accounts.register('fixture_' + role, 'fixture-password-123', role + '@example.com',
                birth_date='2000-01-01', first_name='Fixture', last_name=role, dmail_local='fixture_' + role,
                approved=True, terms_version=1)
            users[role] = accounts.account(account['id'])
        identity = Identity(accounts, {service: 'project.test'}, 80, workspace_host='workspace.test')
        identity.admin_tabs = {service: ('Fixture', '/admin/' + service)}
        admin = bool(manifest.get('admin_only'))
        clients = {}
        for role, user in users.items():
            def application(environ, start_response, current=user):
                return app.serve(environ, start_response, path=environ['PATH_INFO'], identity=identity,
                    user=current, service=service, admin=admin, api=environ['PATH_INFO'].startswith('/api/'))
            client = clients[role] = Client(application, Response)
            token = accounts.issue({'sub': user['id'], 'name': user['username'], 'aud': service,
                'ver': accounts.session_version(user['id']), 'exp': int(time.time()) + 600}) if user else ''
            client.set_cookie(identity.main_session if admin else identity.service_session, token, domain='project.test')
            serializer = URLSafeTimedSerializer(accounts.secret, salt=f'dodo-web:{service}:{admin}:{token}')
            client.set_cookie(cookie_name('dodo_ui_' + service + ('_admin' if admin else ''), False),
                serializer.dumps({'csrf': 'fixture-csrf-token'}), domain='project.test')
        results = []
        for case in config['cases']:
            client = clients[case['actor']]
            headers = {'Origin': 'http://project.test'}
            if case.get('csrf', 'missing') != 'missing':
                headers['X-CSRFToken'] = 'fixture-csrf-token' if case['csrf'] == 'valid' else 'invalid-fixture-token'
            data = dict(case.get('data', {}))
            if case.get('csrf', 'missing') == 'missing':
                data.pop('csrf_token', None)
            response = client.open(case['path'], method=case['method'], data=data,
                                   headers=headers, base_url='http://project.test')
            status, content_type = response.status_code, response.content_type
            header_failures = [name for name, value in case.get('headers', {}).items() if response.headers.get(name) != value]
            body, truncated = response_text(response)
            failures = []
            if status != case['status']:
                failures.append(f'Expected HTTP {case["status"]}, received {status}.')
            failures.extend('Unexpected or missing response header: ' + name[:100] for name in header_failures)
            for value in case.get('contains', []):
                if value not in body:
                    failures.append('Expected response text missing: ' + value[:200])
            for value in case.get('excludes', []):
                if value in body:
                    failures.append('Unexpected response text present: ' + value[:200])
            if truncated:
                failures.append('Response exceeded the 512 KiB inspection limit.')
            missing = []
            if 'text/html' in content_type and status == 200 and not truncated:
                parser = Resources()
                parser.feed(body)
                urls = list(dict.fromkeys(parser.urls))
                if len(urls) > 64:
                    failures.append('Page exceeds the 64-resource inspection limit.')
                for url in urls[:64]:
                    path = urlsplit(urljoin('http://project.test' + case['path'], url))
                    if path.scheme != 'http' or path.netloc != 'project.test':
                        continue
                    relative = Path(path.path.removeprefix('/'))
                    # The normal host supplies shared static assets separately.
                    if relative.as_posix() in {'static/account-menu.css', 'static/account-menu.js'}:
                        if not (Path('/source/workspace') / relative).is_file():
                            missing.append(path.path)
                        continue
                    asset = client.get(path.path + ('?' + path.query if path.query else ''), base_url='http://project.test')
                    if asset.status_code != 200:
                        missing.append(path.path)
                    asset.close()
                    if len(missing) >= 20:
                        break
            if missing:
                failures.append('Missing local assets: ' + ', '.join(missing))
            results.append({'method': case['method'], 'path': case['path'], 'actor': case['actor'],
                'status': status, 'passed': not failures, 'failures': failures,
                **({'response_excerpt': body[:2000]} if failures else {})})
        return {'passed': all(item['passed'] for item in results), 'cases': results, 'strict_templates': True,
                'limitations': 'Fixture-authenticated service handlers only. Host session/ticket/origin enforcement, external downloads and browser layout are not tested.'}


def main(config):
    if os.environ.get('VIBE_CHECK_CONTAINER') != 'source-copy':
        return {'passed': False, 'error': 'Check recipes require the disposable source-copy container.'}
    try:
        return {'run_tests': tests, 'check_javascript': javascript, 'smoke_test': smoke}[config['kind']](config)
    except Exception as error:
        locations = []
        for frame in traceback.extract_tb(error.__traceback__):
            path = Path(frame.filename)
            if path.is_relative_to(Path.cwd()):
                locations.append({'path': str(path.relative_to(Path.cwd())), 'line': frame.lineno})
        return {'passed': False, 'error_type': type(error).__name__, 'locations': locations[-8:],
                **({'missing_module': error.name} if isinstance(error, ModuleNotFoundError) else {})}


if __name__ == '__main__':
    report = main(json.loads(Path(sys.argv[1]).read_text(encoding='utf-8')))
    print('\nVIBE_CHECK_RESULT=' + json.dumps(report, ensure_ascii=False))
    raise SystemExit(0 if report.get('passed') else 1)
