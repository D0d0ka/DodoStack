"""A member library with private account-owned files and a shared public shelf."""
from functools import wraps
from pathlib import Path
from base64 import b64decode
import json
import os
import sqlite3
import tempfile
import uuid

from werkzeug.utils import secure_filename

from dodo.auth import can_admin
from dodo.pagination import paginate
from dodo.storage import SQLiteStore
from dodo.web import (WebApplication, Response, abort, current_user, jsonify, redirect, render_template,
                      request, require_login, send_file, url_for, verify_form_token)
from .processing import inspect_file

app = WebApplication(__name__)
MAX_BYTES = 64 * 1024 * 1024
EXTENSIONS = {'pdf', 'epub', 'mobi', 'azw', 'azw3', 'fb2', 'txt', 'rtf', 'doc',
              'docx', 'odt', 'djvu', 'cbz', 'cbr'}
app.config['MAX_CONTENT_LENGTH'] = MAX_BYTES + 1024 * 1024
MEDIA = Path(app.instance_path) / 'books'
store = SQLiteStore(Path(app.instance_path) / 'books.sqlite3', migrations=[(
    """CREATE TABLE books (
        id INTEGER PRIMARY KEY AUTOINCREMENT, owner_id INTEGER NOT NULL,
        title TEXT NOT NULL, author TEXT NOT NULL DEFAULT '',
        description TEXT NOT NULL DEFAULT '',
        visibility TEXT NOT NULL CHECK(visibility IN ('private','public')),
        filename TEXT NOT NULL, storage_name TEXT NOT NULL UNIQUE,
        format TEXT NOT NULL, size INTEGER NOT NULL,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)""",
    'CREATE INDEX books_owner ON books(owner_id, id)',
    'CREATE INDEX books_visibility ON books(visibility, id)',
), ('ALTER TABLE books ADD COLUMN metadata_json TEXT NOT NULL DEFAULT \'{}\'',)])
app.admin_tab('Dodo Books', '/library', prefixes=('admin_',), assets=('static',))


@app.before_request
def protect_forms():
    if current_user.is_authenticated:
        verify_form_token()


@app.after_request
def private_headers(response):
    response.headers['Cache-Control'] = 'no-store'
    response.headers['Referrer-Policy'] = 'strict-origin'
    response.headers['X-Content-Type-Options'] = 'nosniff'
    request.close()
    return response


@app.context_processor
def common():
    return {'can_manage': can_admin(request.shared_user, 'dodobooks'),
            'formats': ', '.join(sorted(ext.upper() for ext in EXTENSIONS)),
            'file_size': lambda size: f'{size / (1024 * 1024):.1f} MB' if size >= 1024 * 1024 else f'{max(1, (size + 1023) // 1024)} KB'}


def storage_errors(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        try:
            return view(*args, **kwargs)
        except (OSError, sqlite3.Error):
            app.logger.exception('Book storage operation failed')
            return render_template('error.html', message='The library is temporarily unavailable. Please try again.'), 503
    return wrapped


def field(name, maximum, required=False):
    value = request.form.get(name, '').strip()
    if len(value) > maximum or '\x00' in value or (required and not value):
        abort(400)
    return value


def visibility():
    value = request.form.get('visibility', 'private')
    if value not in {'public', 'private'}:
        abort(400)
    return value


def stored_info(book):
    try:
        return json.loads(book['metadata_json'])
    except (ValueError, KeyError):
        return {}


def book_path(book):
    path = MEDIA / book['storage_name']
    if path.parent != MEDIA or not path.is_file() or path.is_symlink():
        abort(404)
    return path


def selected_upload():
    upload = request.files.get('file')
    filename = secure_filename(upload.filename or '') if upload else ''
    extension = filename.rsplit('.', 1)[-1].lower() if '.' in filename else ''
    if not filename or len(filename) > 240 or extension not in EXTENSIONS:
        abort(400)
    return upload, filename, extension


def copy_upload(upload, destination):
    descriptor = os.open(destination, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    size = 0
    with os.fdopen(descriptor, 'wb') as output:
        while chunk := upload.stream.read(1024 * 1024):
            size += len(chunk)
            if size > MAX_BYTES:
                abort(413)
            output.write(chunk)
    if not size:
        abort(400)
    return size


def inspect_upload():
    upload, filename, extension = selected_upload()
    with tempfile.TemporaryDirectory(prefix='dodobooks-inspect-') as directory:
        path = Path(directory) / ('upload.' + extension)
        copy_upload(upload, path)
        info = inspect_file(path, extension)
    metadata = info.get('metadata', {})
    metadata['title'] = metadata.get('title') or Path(filename).stem.replace('_', ' ')
    return jsonify(metadata=metadata, readable=info.get('readable', False), error=info.get('error'))


@app.post('/inspect')
@require_login
@storage_errors
def inspect():
    return inspect_upload()


@app.post('/library/inspect')
@require_login
@storage_errors
def admin_inspect():
    return inspect_upload()


def book_row(db, book_id, *, own=False, public=False):
    if public:
        predicate, args = "visibility='public'", ()
    elif own:
        predicate, args = 'owner_id=?', (current_user.id,)
    else:
        predicate, args = "(visibility='public' OR owner_id=?)", (current_user.id,)
    row = db.execute(f'SELECT * FROM books WHERE id=? AND {predicate}', (book_id, *args)).fetchone()
    if row is None:
        abort(404)
    return row


def library(*, admin=False):
    mine = not admin and request.args.get('view', 'mine') != 'public'
    query = request.args.get('q', '').strip()
    if len(query) > 200:
        abort(400)
    where, args = ('owner_id=?', [current_user.id]) if mine else ("visibility='public'", [])
    if query:
        where += ' AND (instr(lower(title),lower(?))>0 OR instr(lower(author),lower(?))>0)'
        args += [query, query]
    with store.transaction() as db:
        total = db.execute('SELECT count(*) FROM books WHERE ' + where, args).fetchone()[0]
        paging = paginate(total, page=request.args.get('page'), per_page=24, max_per_page=24)
        rows = db.execute('SELECT * FROM books WHERE ' + where + ' ORDER BY id DESC LIMIT ? OFFSET ?',
                          (*args, paging.per_page, paging.offset)).fetchall()
    return render_template('library.html', books=rows, paging=paging, query=query, mine=mine, admin=admin,
                           stored_info=stored_info)


@app.get('/')
@require_login
@storage_errors
def index():
    return library()


@app.get('/library')
@require_login
@storage_errors
def admin_library():
    return library(admin=True)


@app.get('/upload')
@require_login
def upload():
    return render_template('form.html', book=None, admin=False)


@app.get('/library/upload')
@require_login
def admin_upload():
    return render_template('form.html', book=None, admin=True)


def save_upload(*, admin=False):
    title, author, description = field('title', 200), field('author', 200), field('description', 4000)
    access = 'public' if admin else visibility()
    upload, filename, extension = selected_upload()
    MEDIA.mkdir(parents=True, exist_ok=True)
    name = uuid.uuid4().hex + '.' + extension
    destination = MEDIA / name
    try:
        size = copy_upload(upload, destination)
        info = inspect_file(destination, extension)
        metadata = info.get('metadata', {})
        title = title or metadata.get('title', '')[:200] or Path(filename).stem.replace('_', ' ')[:200]
        author = author or metadata.get('author', '')[:200]
        description = description or metadata.get('description', '')[:4000]
        info.pop('chapters', None)
        with store.transaction() as db:
            book_id = db.execute('''INSERT INTO books
                (owner_id,title,author,description,visibility,filename,storage_name,format,size,metadata_json)
                VALUES (?,?,?,?,?,?,?,?,?,?)''',
                (current_user.id, title, author, description, access, filename, name, extension, size,
                 json.dumps(info, ensure_ascii=False))).lastrowid
    except BaseException:
        destination.unlink(missing_ok=True)
        raise
    return redirect(url_for('admin_library') if admin else url_for('detail', book_id=book_id), 303)


@app.post('/upload')
@require_login
@storage_errors
def create():
    return save_upload()


@app.post('/library/upload')
@require_login
@storage_errors
def admin_create():
    return save_upload(admin=True)


@app.get('/book/<int:book_id>')
@require_login
@storage_errors
def detail(book_id):
    with store.transaction() as db:
        book = book_row(db, book_id)
    info = stored_info(book) or inspect_file(book_path(book), book['format'])
    return render_template('detail.html', book=book, info=info)


@app.get('/book/<int:book_id>/edit')
@require_login
@storage_errors
def edit(book_id):
    with store.transaction() as db:
        book = book_row(db, book_id, own=True)
    return render_template('form.html', book=book, admin=False)


@app.post('/book/<int:book_id>/save')
@require_login
@storage_errors
def update(book_id):
    title, author, description = field('title', 200, True), field('author', 200), field('description', 4000)
    access = visibility()
    with store.transaction() as db:
        book_row(db, book_id, own=True)
        db.execute('UPDATE books SET title=?,author=?,description=?,visibility=? WHERE id=? AND owner_id=?',
                   (title, author, description, access, book_id, current_user.id))
    return redirect(url_for('detail', book_id=book_id), 303)


def delete_book(book_id, *, admin=False):
    if request.form.get('confirm_delete') != 'yes':
        abort(400)
    with store.transaction() as db:
        book = book_row(db, book_id, own=not admin, public=admin)
        db.execute('DELETE FROM books WHERE id=?', (book_id,))
    # Metadata is removed first; a failed unlink never leaves a visible broken row.
    (MEDIA / book['storage_name']).unlink(missing_ok=True)
    return redirect(url_for('admin_library') if admin else url_for('index'), 303)


@app.post('/book/<int:book_id>/delete')
@require_login
@storage_errors
def delete(book_id):
    return delete_book(book_id)


@app.post('/library/<int:book_id>/delete')
@require_login
@storage_errors
def admin_delete(book_id):
    return delete_book(book_id, admin=True)


@app.get('/book/<int:book_id>/file')
@require_login
@storage_errors
def download(book_id):
    with store.transaction() as db:
        book = book_row(db, book_id)
    path = book_path(book)
    preview = request.args.get('preview') == '1' and book['format'] == 'pdf'
    response = send_file(path, as_attachment=not preview, download_name=book['filename'],
                         mimetype='application/pdf' if preview else 'application/octet-stream',
                         conditional=True, etag=False)
    response.headers['Content-Security-Policy'] = "sandbox; default-src 'none'; frame-ancestors 'self'"
    response.headers['X-Frame-Options'] = 'SAMEORIGIN'
    return response


READER_ERRORS = {
    'legacy': 'This format needs an additional server-side reader or a different encoding. You can download it, or convert a copy to EPUB, PDF or CBZ.',
    'protected': 'This file is protected and cannot be opened by the browser reader.',
    'limited': 'This document exceeds the browser reader’s processing limits. You can still download it.',
    'invalid': 'The browser reader could not open this document. It may be damaged or use an unsupported variant.',
    'unavailable': 'The browser reader is temporarily unavailable. Please try again.',
}


@app.get('/book/<int:book_id>/read')
@require_login
@storage_errors
def read(book_id):
    from bs4 import BeautifulSoup
    from markupsafe import Markup
    with store.transaction() as db:
        book = book_row(db, book_id)
    path = book_path(book)
    raw_section = request.args.get('section', '0')
    if not raw_section.isascii() or not raw_section.isdigit() or len(raw_section) > 5:
        abort(400)
    section = int(raw_section)
    if book['format'] == 'pdf':
        return render_template('reader.html', book=book, pdf=True, info={}, section=0, content='')
    info = inspect_file(path, book['format'], 'read', section)
    if info.get('error') == 'section':
        abort(404)
    chapters = info.get('chapters', [])
    if chapters and section >= len(chapters):
        abort(404)
    soup = BeautifulSoup(info.get('html', ''), 'html.parser')
    for image in soup.find_all('img', attrs={'data-book-image': True}):
        key = image.attrs.pop('data-book-image')
        image['src'] = url_for('resource', book_id=book_id, key=key)
    message = READER_ERRORS.get(info.get('error', 'invalid')) if not info.get('readable') else None
    return render_template('reader.html', book=book, pdf=False, info=info, section=section,
                           content=Markup(str(soup)), message=message)


def book_image(book_id, *, cover=False):
    with store.transaction() as db:
        book = book_row(db, book_id)
    key = request.args.get('key', '')
    if len(key) > 1000 or '\x00' in key:
        abort(400)
    return image_response(book, key=key, cover=cover)


def image_response(book, *, key='', cover=False):
    result = inspect_file(book_path(book), book['format'], 'cover' if cover else 'image', resource=key)
    if 'image' not in result:
        abort(404)
    return Response(b64decode(result['image']), mimetype='image/jpeg',
                    headers={'Content-Security-Policy': "default-src 'none'; sandbox",
                             'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff'})


@app.get('/book/<int:book_id>/resource')
@require_login
@storage_errors
def resource(book_id):
    return book_image(book_id)


@app.get('/book/<int:book_id>/cover')
@require_login
@storage_errors
def cover(book_id):
    return book_image(book_id, cover=True)


def catalog_search(query, account_id, limit=12):
    """Project visible book metadata using the caller's shared account ID."""
    if type(account_id) is not int or account_id <= 0 or not isinstance(query, str):
        return []
    query = query.strip()[:512].casefold()
    if not query:
        return []
    limit = min(24, max(1, limit)) if type(limit) is int else 12
    with store.transaction() as db:
        db.create_function('books_casefold', 1, lambda value: value.casefold(), deterministic=True)
        rows = db.execute('''SELECT id,title,author,description,format,metadata_json FROM books
            WHERE (visibility='public' OR owner_id=?)
              AND (instr(books_casefold(title),?)>0 OR instr(books_casefold(author),?)>0
                   OR instr(books_casefold(description),?)>0)
            ORDER BY title COLLATE NOCASE,id LIMIT ?''', (account_id, query, query, query, limit)).fetchall()
    return [dict(id=row['id'], title=row['title'], kind='book', path=f"/book/{row['id']}",
                 snippet=' · '.join(filter(None, (row['author'], row['format'].upper(), row['description'][:300]))),
                 has_cover=bool(stored_info(row).get('has_cover'))) for row in rows]


def linked_media(kind, content_id, account_id, action='stream'):
    """Provide search artwork without borrowing Doodle's service profile."""
    if kind != 'book' or action not in {'cover', 'metadata'} or type(account_id) is not int or account_id <= 0:
        abort(404)
    with store.transaction() as db:
        book = db.execute("SELECT * FROM books WHERE id=? AND (visibility='public' OR owner_id=?)",
                          (content_id, account_id)).fetchone()
    if book is None:
        abort(404)
    if action == 'metadata':
        return dict(title=book['title'], has_cover=bool(stored_info(book).get('has_cover')))
    return image_response(book, cover=True)


app.catalog_search = catalog_search
app.linked_media = linked_media
