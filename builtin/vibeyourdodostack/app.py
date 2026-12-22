"""Administrator-only workspace mount. No database or threads at import time."""
from functools import wraps
import html
import io
import json
import os
from pathlib import Path
import re
import time
import zipfile

from PIL import Image, UnidentifiedImageError
from werkzeug.exceptions import abort

from dodo.auth import can_admin
from dodo.file_access import directory as open_directory
from dodo.services import discover_services, ServiceConfigError
from dodo.servicestore import source_files
from dodo.web import (WebApplication, admin_only, current_user, request, render_template,
                      verify_form_token, send_file, Response, url_for, jsonify)

from . import providers
from .engine import Engine, ACTIVE, RESUMABLE
from .filesystem import MAX_FILE, MAX_SOURCE, SourceTree, parts
from .models import Repository, Problem, identifier, pack, text
from .copilot_auth import DeviceLogin
from .publication import PROJECT_LAYOUT, project_definition
from . import limits

app = WebApplication(__name__)
app.config['MAX_CONTENT_LENGTH'] = limits.request_bytes()
app.admin_tab('VibeYourDodoStack', '/studio', prefixes=('admin_',), assets=('static',))
repo = Repository(app.instance_path)
device_login = DeviceLogin(repo)


def bind_host(*, install_source=None, **host):
    app.state['install_source'] = install_source
    app.state['engine'] = Engine(repo, **host)


app.bind_host = bind_host


def engine():
    value = app.state.get('engine')
    if not value:
        raise Problem('This service needs the DodoStack host integration. Update the host and restart.')
    return value


@app.before_request
def admin_mount_only():
    if not request.admin_mount:
        abort(404)


@app.after_request
def redact_api(response):
    if response.mimetype == 'application/json':
        response.set_data(repo.redact(response.get_data(as_text=True)))
    return response


def endpoint(view):
    @wraps(view)
    @admin_only
    def protected(*args, **kwargs):
        if request.method == 'POST':
            verify_form_token()
        try:
            return view(*args, **kwargs)
        except Problem as error:
            return jsonify({'error': str(error)}), 400
        except ServiceConfigError:
            return jsonify({'error': 'The service manifest is invalid or conflicts with another service. Review service.json.'}), 400
        except (OSError, UnicodeError, zipfile.BadZipFile):
            return jsonify({'error': 'The local file operation failed. Check source paths, file limits and available storage.'}), 400
    return protected


def body():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        raise Problem('Send a JSON object.')
    return data


def owned_project(project_id):
    try:
        return repo.project(current_user.id, project_id)
    except Problem:
        abort(404)


def owned_chat(chat_id):
    try:
        return repo.chat(current_user.id, chat_id)
    except Problem:
        abort(404)


def owned_run(run_id):
    try:
        return repo.run(current_user.id, run_id)
    except Problem:
        abort(404)


def idle_project(project_id):
    owned_project(project_id)
    with repo.store.transaction() as db:
        active = db.execute("SELECT 1 FROM runs JOIN chats ON chats.id=runs.chat_id WHERE chats.project_id=? "
                            "AND runs.state IN ('queued','running','waiting','paused','interrupted','pausing','cancelling')",
                            (project_id,)).fetchone()
    if active:
        raise Problem('Finish or cancel this project job before changing project settings or files.')


@app.get('/studio')
@endpoint
def admin_studio():
    engine()
    return render_template('studio.html', labels=providers.LABELS)


@app.get('/api/state')
@endpoint
def admin_state():
    account = current_user.id
    with repo.store.transaction() as db:
        projects = [dict(row) for row in db.execute('SELECT * FROM projects WHERE account_id=? ORDER BY created DESC LIMIT 200', (account,))]
        connections = [dict(row) for row in db.execute('SELECT connections.id,name,provider,endpoint,models,connection_auth.expires AS auth_expires,'
            "(SELECT client_id FROM copilot_logins WHERE copilot_logins.connection_id=connections.id AND state='connected' ORDER BY created DESC LIMIT 1) AS auth_client_id "
            'FROM connections LEFT JOIN connection_auth ON connection_auth.connection_id=connections.id '
            'WHERE account_id=? AND removed=0 ORDER BY name LIMIT 100', (account,))]
        active_run = db.execute("SELECT runs.id,runs.state,runs.chat_id,chats.project_id FROM runs JOIN chats ON "
            "chats.id=runs.chat_id WHERE runs.account_id=? AND runs.state IN ('queued','running','waiting','pausing','cancelling') "
            "ORDER BY runs.created DESC LIMIT 1", (account,)).fetchone()
    for connection in connections:
        connection['models'] = json.loads(connection['models'])
    installed = [{'id': service.id, 'name': service.name} for service in discover_services(engine().workspace.root / 'services').values()
                 if service.id != request.service]
    return {'projects': projects, 'connections': connections, 'installed': installed,
            'providers': providers.LABELS, 'defaults': providers.DEFAULTS, 'active_run': dict(active_run) if active_run else None,
            'templates': providers.templates(), 'copilot_login': device_login.pending(account),
            'copilot_client_id': device_login.configured_client(),
            'can_install': bool(request.shared_user.get('is_owner')),
            'sandbox': engine().sandbox.status()}


@app.post('/api/connections')
@endpoint
def admin_connection_save():
    data = body()
    provider = data.get('provider')
    address = providers.endpoint(provider, data.get('endpoint', ''))
    name = repo.redact(text(data.get('name'), 100))
    key = text(data.get('key', ''), 4096, empty=True)
    connection_id = data.get('id') or identifier()
    if not isinstance(connection_id, str) or not re.fullmatch('[a-f0-9]{32}', connection_id):
        raise Problem('Invalid connection reference.')
    if data.get('id'):
        repo.connection(current_user.id, connection_id)
    with repo.store.transaction() as db:
        if db.execute("SELECT 1 FROM runs WHERE connection_id=? AND state IN ('queued','running','waiting','paused','interrupted','pausing','cancelling')",
                      (connection_id,)).fetchone():
            raise Problem('Finish or cancel jobs using this connection before changing it.')
    old_ref = None
    with repo.store.transaction() as db:
        old = db.execute('SELECT secret_ref,provider FROM connections WHERE id=? AND account_id=? AND removed=0', (connection_id, current_user.id)).fetchone()
    if data.get('id') and not old:
        raise Problem('Connection not found.')
    if old and not key and old['provider'] != provider:
        raise Problem('Supply a new credential when changing the provider.')
    if provider != 'ollama' and not key and not old:
        raise Problem('This connection requires a server-side provider credential.')
    ref = repo.save_secret(key) if key or not old else old['secret_ref']
    try:
        with repo.store.transaction() as db:
            if old:
                changed = db.execute("UPDATE connections SET name=?,provider=?,endpoint=?,secret_ref=?,models='[]' WHERE id=? AND account_id=? AND removed=0",
                    (name, provider, address, ref, connection_id, current_user.id)).rowcount
                if not changed:
                    raise Problem('Connection not found.')
                if ref != old['secret_ref']:
                    old_ref = old['secret_ref']
                if key:
                    db.execute('DELETE FROM connection_auth WHERE connection_id=?', (connection_id,))
            else:
                if db.execute('SELECT count(*) FROM connections WHERE account_id=? AND removed=0', (current_user.id,)).fetchone()[0] >= 100:
                    raise Problem('Connection limit reached.')
                db.execute('INSERT INTO connections(id,account_id,name,provider,endpoint,secret_ref) VALUES (?,?,?,?,?,?)',
                           (connection_id, current_user.id, name, provider, address, ref))
    except Exception:
        if not old or ref != old['secret_ref']:
            (repo.instance / 'credentials' / ref).unlink(missing_ok=True)
        raise
    if old_ref:
        (repo.instance / 'credentials' / old_ref).unlink(missing_ok=True)
    return {'id': connection_id}


@app.post('/api/connections/<connection_id>/remove')
@endpoint
def admin_connection_remove(connection_id):
    if body().get('confirmed') is not True:
        raise Problem('Confirm removal of this saved connection.')
    with device_login.lock, engine().lock:
        repo.remove_connection(current_user.id, connection_id)
    return {'message': 'Connection and its saved credential removed. Projects and conversations are preserved.'}


@app.post('/api/copilot/login')
@endpoint
def admin_copilot_login():
    data = body()
    target_id = data.get('connection_id', '')
    if not isinstance(target_id, str) or (target_id and not re.fullmatch('[a-f0-9]{32}', target_id)):
        raise Problem('Invalid connection reference.')
    return device_login.begin(current_user.id, request.identity.accounts.session_version(current_user.id),
                              data.get('name'), data.get('client_id', ''), target_id)


@app.post('/api/copilot/login/<flow_id>/poll')
@endpoint
def admin_copilot_poll(flow_id):
    account = current_user.id
    version = request.identity.accounts.session_version(account)
    return device_login.poll(account, version, flow_id,
        authorized=lambda: engine().authorized(account, version))


@app.post('/api/copilot/login/<flow_id>/cancel')
@endpoint
def admin_copilot_cancel(flow_id):
    return device_login.cancel(current_user.id, flow_id)


@app.post('/api/connections/<connection_id>/test')
@endpoint
def admin_connection_test(connection_id):
    connection = repo.connection(current_user.id, connection_id, secret=True)
    result = [item for item in providers.models(connection) if repo.redact(item['id']) == item['id']]
    with repo.store.transaction() as db:
        changed = db.execute('UPDATE connections SET models=? WHERE id=? AND account_id=? AND removed=0', (pack(result), connection_id, current_user.id)).rowcount
        if not changed:
            raise Problem('Connection not found.')
    return {'models': result, 'message': 'Model listing succeeded. No inference request was made.'}


@app.post('/api/connections/<connection_id>/capabilities')
@endpoint
def admin_capabilities(connection_id):
    connection = repo.connection(current_user.id, connection_id, secret=True)
    return providers.capabilities(connection, text(body().get('model'), 180))


@app.post('/api/projects')
@endpoint
def admin_project_create():
    data = body()
    name = repo.redact(text(data.get('name'), 100))
    instructions = repo.redact(text(data.get('instructions', ''), 20000, empty=True))
    project_id = identifier()
    root = repo.project_dir(project_id)
    tree = SourceTree(root)
    source_id = data.get('source_id', '')
    if not isinstance(source_id, str):
        raise Problem('Invalid source service reference.')
    if source_id:
        source = discover_services(engine().workspace.root / 'services').get(source_id)
        if not source or source.id == request.service:
            raise Problem('Choose an installed service to copy. Live service data is never copied.')
        for file in source_files(source):
            relative = file.relative_to(source.directory).as_posix()
            try:
                parts(relative)
            except Problem:
                continue
            content = SourceTree(source.directory).read(relative)
            if Path(relative).suffix.lower() not in {'.png', '.jpg', '.jpeg', '.gif', '.webp', '.ico', '.woff', '.woff2'}:
                content = repo.redact(content.decode('utf-8')).encode('utf-8')
            tree.write(relative, content)
    else:
        service_id = text(data.get('service_id'), 63)
        if not re.fullmatch(r'[a-z][a-z0-9]*(?:-[a-z0-9]+)*', service_id) or service_id in {'stack', 'accounts', 'updates', 'environment', 'servicestore', request.service}:
            raise Problem('Choose a unique lowercase service ID, starting with a letter.')
        template_root = engine().workspace.root / 'DodoStack-service-template'
        if not (template_root / 'service.json').is_file():
            template_root = Path(__file__).parent / 'scaffold'
        template = SourceTree(template_root)
        for path in template.files():
            if path in {'foragentsdevelopingaservice.md', 'service.json', 'README.md'}:
                continue
            content = template.read(path)
            if path.endswith('.html'):
                content = content.replace(b'Example Notes', html.escape(name).encode('utf-8'))
            tree.write(path, content)
        manifest = json.loads(template.read('service.json'))
        manifest.update(id=service_id, name=name, description='A DodoStack service built with VibeYourDodoStack.')
        tree.write('service.json', (json.dumps(manifest, indent=2) + '\n').encode())
        tree.write('README.md', ('# ' + name + '\n\nDescribe this service, configuration, storage and isolated checks here.\n').encode())
    try:
        instructions_file = tree.read('AGENTS.md').decode('utf-8')
    except Problem:
        instructions_file = ''
    tree.write('AGENTS.md', (instructions_file + '\n\n## VibeYourDodoStack project layout\n\n' + PROJECT_LAYOUT + '\n').encode('utf-8'))
    with repo.store.transaction() as db:
        if db.execute('SELECT count(*) FROM projects WHERE account_id=?', (current_user.id,)).fetchone()[0] >= 200:
            raise Problem('Project limit reached.')
        db.execute('INSERT INTO projects(id,account_id,name,instructions,created) VALUES (?,?,?,?,?)',
                   (project_id, current_user.id, name, instructions, time.time()))
    return {'id': project_id}


@app.get('/api/projects/<project_id>')
@endpoint
def admin_project(project_id):
    project = owned_project(project_id)
    with repo.store.transaction() as db:
        chats = [dict(row) for row in db.execute('SELECT * FROM chats WHERE project_id=? ORDER BY created DESC LIMIT 200', (project_id,))]
    return {'project': project, 'chats': chats, 'files': SourceTree(repo.project_dir(project_id)).files()}


@app.post('/api/projects/<project_id>/remove')
@endpoint
def admin_project_remove(project_id):
    with engine().lock:
        owned_project(project_id)
        engine().ensure_idle()
        if body().get('confirmed') is not True:
            raise Problem('Confirm deletion of this project and all its conversations and source files.')
        repo.remove_workspace_item(current_user.id, project_id=project_id)
    return {'deleted': True}


@app.post('/api/chats/<chat_id>/remove')
@endpoint
def admin_chat_remove(chat_id):
    with engine().lock:
        owned_chat(chat_id)
        engine().ensure_idle()
        if body().get('confirmed') is not True:
            raise Problem('Confirm deletion of this conversation and its attachments and job history.')
        repo.remove_workspace_item(current_user.id, chat_id=chat_id)
    return {'deleted': True}


@app.post('/api/projects/<project_id>/settings')
@endpoint
def admin_project_settings(project_id):
    data = body()
    name = repo.redact(text(data.get('name'), 100))
    instructions = repo.redact(text(data.get('instructions', ''), 20000, empty=True))
    with engine().lock:
        idle_project(project_id)
        with repo.store.transaction() as db:
            db.execute('UPDATE projects SET name=?,instructions=? WHERE id=? AND account_id=?',
                       (name, instructions, project_id, current_user.id))
    return {'saved': True}


@app.post('/api/projects/<project_id>/chats')
@endpoint
def admin_chat_create(project_id):
    with engine().lock:
        owned_project(project_id)
        name = repo.redact(text(body().get('name'), 100))
        chat_id = identifier()
        with repo.store.transaction() as db:
            if db.execute('SELECT count(*) FROM chats WHERE project_id=?', (project_id,)).fetchone()[0] >= 200:
                raise Problem('Conversation limit reached.')
            db.execute('INSERT INTO chats(id,project_id,name,created) VALUES (?,?,?,?)', (chat_id, project_id, name, time.time()))
        return {'id': chat_id}


@app.get('/api/chats/<chat_id>')
@endpoint
def admin_chat(chat_id):
    chat = owned_chat(chat_id)
    with repo.store.transaction() as db:
        rows = db.execute('SELECT id,body FROM messages WHERE chat_id=? ORDER BY id LIMIT 500', (chat_id,)).fetchall()
        runs = [dict(row) for row in db.execute('SELECT id,state,model,connection_id,created,code,approval FROM runs WHERE chat_id=? ORDER BY created DESC LIMIT 40', (chat_id,))]
        attachments = [dict(row) for row in db.execute('SELECT id,name,mime,size FROM attachments WHERE chat_id=? ORDER BY created', (chat_id,))]
    messages = []
    for row in rows:
        value = json.loads(row['body'])
        value.pop('images', None)
        value.pop('_gemini', None)
        value.pop('_openai', None)
        value.pop('_chat', None)
        messages.append({'id': row['id'], **value})
    return {'chat': chat, 'messages': messages, 'runs': runs, 'attachments': attachments}


@app.post('/api/chats/<chat_id>/attachments')
@endpoint
def admin_attachment_upload(chat_id):
    with engine().lock:
        owned_chat(chat_id)
        file = request.files.get('file')
        if not file or not file.filename:
            raise Problem('Choose a file.')
        maximum = limits.upload_bytes()
        content = file.stream.read(maximum + 1 if maximum else -1)
        if maximum and len(content) > maximum:
            raise Problem(f'Input attachment exceeds the configured limit ({maximum} bytes).')
        name = repo.redact(text(Path(file.filename.replace('\\', '/')).name, 150))
        suffix = Path(name).suffix.lower()
        if suffix in {'.png', '.jpg', '.jpeg', '.webp', '.gif'}:
            try:
                with Image.open(io.BytesIO(content)) as image:
                    if image.width * image.height > 16_000_000:
                        raise Problem('Image dimensions exceed the limit.')
                    image.seek(0)
                    image = image.convert('RGBA' if image.mode in {'RGBA', 'P'} else 'RGB')
                    image.thumbnail((1600, 1600))
                    output = io.BytesIO()
                    image.save(output, format='PNG', optimize=True)
                    content = output.getvalue()
            except (UnidentifiedImageError, Image.DecompressionBombError):
                raise Problem('Upload a valid bounded image.') from None
            mime = 'image/png'
        elif suffix in {'.txt', '.md', '.py', '.json', '.html', '.css', '.js', '.csv', '.svg'}:
            content = repo.redact(content.decode('utf-8')).encode('utf-8')
            if b'\x00' in content:
                raise Problem('Upload UTF-8 text without null characters.')
            mime = 'text/plain'
        else:
            raise Problem('Supported attachments: images, UTF-8 text, Markdown, code, SVG, JSON and CSV.')
        maximum = limits.attachment_bytes()
        if maximum and len(content) > maximum:
            raise Problem(f'The optimized attachment exceeds the configured limit ({maximum} bytes).')
        attachment_id = identifier()
        directory = repo.instance / 'context'
        directory.mkdir(mode=0o700, exist_ok=True)
        if directory.is_symlink():
            raise Problem('Invalid attachment storage directory.')
        with repo.store.transaction() as db:
            maximum = limits.attachment_count()
            if maximum and db.execute('SELECT count(*) FROM attachments WHERE chat_id=?', (chat_id,)).fetchone()[0] >= maximum:
                raise Problem('Attachment limit reached for this conversation.')
            with open_directory(directory) as folder:
                descriptor = folder.open(attachment_id, os.O_WRONLY | os.O_CREAT | os.O_EXCL)
                with os.fdopen(descriptor, 'wb') as stream:
                    stream.write(content)
            db.execute('INSERT INTO attachments(id,chat_id,name,mime,size,created) VALUES (?,?,?,?,?,?)',
                       (attachment_id, chat_id, name, mime, len(content), time.time()))
        return {'id': attachment_id, 'name': name, 'mime': mime, 'size': len(content)}


@app.get('/api/chats/<chat_id>/attachments/<attachment_id>')
@endpoint
def admin_attachment_download(chat_id, attachment_id):
    chat = owned_chat(chat_id)
    from .tools import Tools
    row, content = Tools(repo, chat['project_id'], chat_id, engine().workspace, engine().sandbox).attachment(attachment_id)
    response = Response(content, mimetype=row['mime'])
    response.headers['Content-Disposition'] = 'attachment' if row['mime'] == 'text/plain' else 'inline'
    response.headers['X-Content-Type-Options'] = 'nosniff'
    response.headers['Content-Security-Policy'] = "default-src 'none'; sandbox"
    return response


@app.post('/api/chats/<chat_id>/runs')
@endpoint
def admin_run_start(chat_id):
    owned_chat(chat_id)
    data = body()
    attachments = data.get('attachments', [])
    if not isinstance(attachments, list) or any(not isinstance(item, str) for item in attachments):
        raise Problem('Invalid attachment selection.')
    verified = data.get('verified')
    if verified is not None and (not isinstance(verified, dict) or set(verified) != {'images'} or type(verified['images']) is not bool):
        raise Problem('Invalid explicit capability verification.')
    run_id = engine().start(current_user.id, chat_id, data.get('connection_id'), data.get('model'),
        data.get('prompt'), data.get('approval', 'mutations'), verified, attachments)
    return {'id': run_id}


@app.get('/api/runs/<run_id>')
@endpoint
def admin_run_state(run_id):
    run = owned_run(run_id)
    try:
        after = max(0, int(request.args.get('after', '0')))
    except ValueError:
        raise Problem('Invalid event cursor.') from None
    with repo.store.transaction() as db:
        events = [{'id': row['id'], 'kind': row['kind'], 'body': json.loads(row['body'])} for row in db.execute(
            'SELECT * FROM events WHERE run_id=? AND id>? ORDER BY id LIMIT 100', (run_id, after))]
        pending = [dict(row) for row in db.execute("SELECT id,name,args,state FROM calls WHERE run_id=? AND state='pending' ORDER BY created,id", (run_id,))]
    for call in pending:
        call['args'] = json.loads(call['args'])
    return {'run': {'id': run_id, 'state': run['state'], 'code': run['code'], 'model': run['model']},
            'events': events, 'pending': pending}


@app.post('/api/runs/<run_id>/heartbeat')
@endpoint
def admin_run_heartbeat(run_id):
    run = owned_run(run_id)
    if run['state'] in ACTIVE:
        with repo.store.transaction() as db:
            db.execute('UPDATE runs SET heartbeat=? WHERE id=? AND account_id=?', (time.time(), run_id, current_user.id))
    return {'accepted': True}


@app.post('/api/runs/<run_id>/control')
@endpoint
def admin_run_control(run_id):
    owned_run(run_id)
    engine().control(current_user.id, run_id, body().get('action'))
    return {'accepted': True}


@app.post('/api/runs/<run_id>/decisions/<call_id>')
@endpoint
def admin_run_decision(run_id, call_id):
    owned_run(run_id)
    data = body()
    engine().decision(current_user.id, run_id, call_id, data.get('action'), data.get('answer', ''))
    return {'accepted': True}


@app.post('/api/runs/<run_id>/approve-pending')
@endpoint
def admin_run_approve_pending(run_id):
    owned_run(run_id)
    engine().approve_pending(current_user.id, run_id, body().get('call_ids'))
    return {'accepted': True}


@app.get('/api/projects/<project_id>/file')
@endpoint
def admin_file(project_id):
    owned_project(project_id)
    path = request.args.get('path', '')
    content = SourceTree(repo.project_dir(project_id)).read(path)
    try:
        value = content.decode('utf-8')
    except UnicodeDecodeError:
        raise Problem('Use the exported project to inspect binary assets.') from None
    import hashlib
    return {'path': path, 'content': repo.redact(value), 'revision': hashlib.sha256(content).hexdigest()}


@app.get('/api/projects/<project_id>/preview')
@endpoint
def admin_image_preview(project_id):
    owned_project(project_id)
    path = request.args.get('path', '')
    if Path(path).suffix.lower() not in {'.svg', '.png'}:
        raise Problem('Only SVG and PNG previews are supported.')
    content = SourceTree(repo.project_dir(project_id)).read(path)
    import hashlib
    revision = request.args.get('revision')
    if revision and revision != hashlib.sha256(content).hexdigest():
        abort(409)
    if path.lower().endswith('.svg'):
        from .svg_tools import render_png
        content = render_png(content, 640, 640)
    else:
        try:
            with Image.open(io.BytesIO(content)) as image:
                if image.format != 'PNG' or image.width * image.height > 4_194_304:
                    raise Problem('PNG preview must be at most 2048 × 2048 pixels in area.')
                image.verify()
        except (UnidentifiedImageError, Image.DecompressionBombError, SyntaxError):
            raise Problem('Invalid PNG preview.') from None
    response = Response(content, mimetype='image/png')
    response.headers['Cache-Control'] = 'no-store'
    response.headers['X-Content-Type-Options'] = 'nosniff'
    response.headers['Content-Security-Policy'] = "default-src 'none'; sandbox"
    return response


@app.post('/api/projects/<project_id>/file')
@endpoint
def admin_file_save(project_id):
    data = body()
    content = data.get('content')
    if not isinstance(content, str) or '\x00' in content or len(content.encode('utf-8')) > MAX_FILE:
        raise Problem('Use bounded UTF-8 source without null characters.')
    expected = data.get('expected')
    if expected != 'new' and (not isinstance(expected, str) or not re.fullmatch('[a-f0-9]{64}', expected)):
        raise Problem('Read the file and supply its current source revision.')
    with engine().lock:
        idle_project(project_id)
        SourceTree(repo.project_dir(project_id)).write(data.get('path'), repo.redact(content).encode('utf-8'), expected)
    return {'saved': True}


@app.get('/api/projects/<project_id>/export')
@endpoint
def admin_export(project_id):
    owned_project(project_id)
    # Export an immutable review while idle; no executing agent can race it.
    idle_project(project_id)
    tree = SourceTree(repo.project_dir(project_id))
    output = io.BytesIO()
    total = 0
    with zipfile.ZipFile(output, 'w', compression=zipfile.ZIP_DEFLATED) as archive:
        for path in tree.files():
            content = tree.read(path)
            total += len(content)
            if total > MAX_SOURCE:
                raise Problem('Project source exceeds the export limit.')
            archive.writestr(path, content)
    output.seek(0)
    return send_file(output, mimetype='application/zip', as_attachment=True, download_name='service-source.zip', max_age=0)


@app.get('/api/projects/<project_id>/review')
@endpoint
def admin_publish_review(project_id):
    if not request.shared_user.get('is_owner'):
        abort(403)
    idle_project(project_id)
    from dodo.servicestore import source_revision
    directory = repo.project_dir(project_id)
    definition = project_definition(directory)
    if definition.id == request.service:
        raise Problem('The development service cannot publish itself.')
    previous = discover_services(engine().workspace.root / 'services').get(definition.id)
    files = {path.relative_to(directory).as_posix(): path.read_bytes() for path in source_files(definition)}
    old_files = ({path.relative_to(previous.directory).as_posix(): path.read_bytes() for path in source_files(previous)}
                 if previous else {})
    import difflib
    diff = []
    for path in sorted(set(files) | set(old_files)):
        if files.get(path) == old_files.get(path):
            continue
        try:
            diff.append(''.join(difflib.unified_diff(old_files.get(path, b'').decode('utf-8').splitlines(True),
                files.get(path, b'').decode('utf-8').splitlines(True), fromfile='installed/' + path, tofile='project/' + path)))
        except UnicodeDecodeError:
            diff.append(path + ': binary asset changed\n')
    return {'service': definition.id, 'revision': source_revision(definition),
            'installed_fingerprint': source_revision(previous) if previous else '',
            'action': 'update' if previous else 'install', 'diff': repo.redact('\n'.join(diff))[:300_000],
            'requirements': repo.redact(files.get('requirements.txt', b'').decode('utf-8')),
            'warning': 'Published Python and dependencies run with host privileges after restart. Review the full source and back up your installation first.'}


@app.post('/api/projects/<project_id>/publish')
@endpoint
def admin_publish(project_id):
    if not request.shared_user.get('is_owner'):
        abort(403)
    data = body()
    if data.get('reviewed') is not True:
        raise Problem('Explicitly acknowledge the reviewed source and dependency execution before publishing.')
    callback = app.state.get('install_source')
    if not callback:
        raise Problem('The host does not support local project publication. Export the source instead.')
    from dodo.servicestore import StoreError
    with engine().lock:
        idle_project(project_id)
        definition = project_definition(repo.project_dir(project_id))
        if definition.id == request.service:
            raise Problem('The development service cannot publish itself.')
        try:
            callback(repo.project_dir(project_id), data.get('revision'), data.get('installed_fingerprint', ''))
        except StoreError as error:
            raise Problem(str(error)) from None
    return {'redirect': '/admin/servicestore/maintenance'}
