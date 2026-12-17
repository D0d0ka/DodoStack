"""A starting point with shared identity, isolated data and CSRF."""
from pathlib import Path
from dodo.storage import SQLiteStore
from dodo.web import (WebApplication, current_user, require_login, request,
                      render_template, verify_form_token, redirect, url_for)

app = WebApplication(__name__)
store = SQLiteStore(Path(app.instance_path) / 'notes.sqlite3', migrations=(
    ('CREATE TABLE notes(account_id INTEGER PRIMARY KEY,body TEXT NOT NULL)',),
))


@app.get('/')
@require_login
def index():
    with store.transaction() as db:
        row = db.execute('SELECT body FROM notes WHERE account_id=?', (current_user.id,)).fetchone()
    return render_template('index.html', note=row['body'] if row else '', error='')


@app.post('/')
@require_login
def save():
    verify_form_token()
    note = request.form.get('note', '')
    if len(note) > 10000:
        return render_template('index.html', note=note, error='Use at most 10,000 characters.'), 400
    with store.transaction() as db:
        db.execute('INSERT INTO notes VALUES (?,?) ON CONFLICT(account_id) DO UPDATE SET body=excluded.body',
                   (current_user.id, note))
    return redirect(url_for('index'), 303)
