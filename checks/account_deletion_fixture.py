"""Only run in test_account_deletion's temporary full-source installation."""
from contextlib import closing
import http.client
from pathlib import Path
import re
import sqlite3
import threading
import time
from urllib.parse import urlencode

import server
from dodo.account_deletion import plans, process_pending
from services.todo import app as todo
from services.dodokey import app as vault
from services.dodocalender import app as calendar
from services.dodobooks import app as books
from services.dodomusic import app as music
from services.dodobook import server as book
from services.vibeyourdodostack import app as vibe
from services.DodoTV.app.extensions import db as tvdb
from services.DodoTV.app.models import User as TVUser

root = Path.cwd().resolve()
users = [server.accounts.register(name, 'fixture-password', name + '@example.com',
    birth_date='2000-01-01', first_name='Test', last_name='User', dmail_local=name,
    approved=True, terms_version=server.accounts.current_terms()['id']) for name in ('owner', 'member', 'other')]
identity = server.HOST_ROUTES['localhost'][0]
sessions = [server.accounts.issue(dict(sub=user['id'], name=user['username'], aud='server',
    ver=server.accounts.session_version(user['id']), exp=int(time.time()) + 600)) for user in users]

with closing(todo.get_db()) as db, db:
    db.executemany('INSERT INTO todos(title,user_id) VALUES (?,?)', [('Private task', users[1]['id']), ('Other task', users[2]['id'])])
with vault.vault_database() as db:
    db.execute('INSERT INTO vaults VALUES (?,1,1,?,?,?)', (users[1]['id'], b'salt', b'nonce', b'ciphertext'))
with calendar.calendar_database() as db:
    event_id = db.execute("INSERT INTO events(owner_id,title,event_date,event_time,notes,repeat,step,until_date) "
               "VALUES (?,'Private event','2027-01-01','','','',1,'')", (users[1]['id'],)).lastrowid
with closing(server.accounts.connect()) as db, db:
    db.execute("INSERT INTO mail_messages(recipient_id,sender,subject,body,event_id) "
               "VALUES (?,'dodocalender','Private invitation','Private event content',?)", (users[2]['id'], event_id))
with books.store.transaction() as db:
    books.MEDIA.mkdir(parents=True, exist_ok=True)
    (books.MEDIA / 'fixture.txt').write_text('Private document')
    db.execute("INSERT INTO books(owner_id,title,visibility,filename,storage_name,format,size) "
               "VALUES (?,'Private book','private','book.txt','fixture.txt','txt',16)", (users[1]['id'],))
with music.store.transaction() as db:
    music.MEDIA.mkdir(parents=True, exist_ok=True)
    (music.MEDIA / 'fixture.m4a').write_bytes(b'private fixture bytes')
    channel = db.execute("INSERT INTO channels(owner_id,name) VALUES (?,'Private channel')", (users[1]['id'],)).lastrowid
    db.execute("INSERT INTO tracks(owner_id,channel_id,title,visibility,audio,duration) "
               "VALUES (?,?,'Private track','private','fixture.m4a',2)", (users[1]['id'], channel))
for index in (1, 2):
    profile = book.profiles(server.accounts.account(users[index]['id']))
    book.db.session.add(book.Post(user_id=profile.id, title='Fixture post', content='Private social content'))
    book.db.session.commit()
picture = root / 'services/dodobook/static/uploads/usericons/private.png'
picture.parent.mkdir(parents=True, exist_ok=True)
picture.write_bytes(b'private fixture picture')
profile = book.profiles(server.accounts.account(users[1]['id']))
profile.profile_pic = 'uploads/usericons/private.png'
book.db.session.commit()
with server.service_apps['dodotv'].app_context():
    from services.DodoTV.app import profiles as tvprofiles
    profile = TVUser(username='private-member', email='private@example.com', password_hash='unused')
    tvdb.session.add(profile)
    tvdb.session.flush()
    tvdb.session.execute(tvprofiles.links.insert().values(account_id=users[1]['id'], profile_id=profile.id))
    tvdb.session.commit()
    tvdb.session.remove()
seeds = root / 'services/DodoTV/uploads/torrent_seeds'
import json
for index in (1, 2):
    seed = seeds / ('fixture-' + str(index))
    seed.mkdir(parents=True)
    (seed / 'sharing.json').write_text(json.dumps(dict(account_id=users[index]['id'], index=0, enabled=False)))
    (seed / 'private-data').write_bytes(b'fixture seed')
credential = vibe.repo.save_secret('fixture-provider-credential')
with vibe.repo.store.transaction() as db:
    db.execute("INSERT INTO projects VALUES ('fixture-project',?,'Private project','',0)", (users[1]['id'],))
    db.execute("INSERT INTO connections(id,account_id,name,provider,endpoint,secret_ref) "
               "VALUES ('fixture-connection',?,'Provider','openai','',?)", (users[1]['id'], credential))
    db.execute("INSERT INTO chats VALUES ('fixture-chat','fixture-project','Private chat',0)")
    db.execute("INSERT INTO attachments VALUES ('fixture-attachment','fixture-chat','Private attachment','text/plain',8,0)")
context_file = vibe.repo.instance / 'context/fixture-attachment'
context_file.parent.mkdir(parents=True, exist_ok=True)
context_file.write_text('Private context')
project = vibe.repo.instance / 'projects/fixture-project'
project.mkdir(parents=True)
(project / 'private.txt').write_text('Private source')

# Real schemas, including all initialized built-ins, must pass before queuing.
plans(root, users[1]['id'], server.account_deletion.inherited)
httpd = server.DodoServer(('127.0.0.1', 0), None)
thread = threading.Thread(target=httpd.serve_forever, daemon=True)
thread.start()
restarted = threading.Event()
server.updates.restart = restarted.set


def call(path='/account/profile', *, user=1, form=None, method=None, origin='http://localhost'):
    connection = http.client.HTTPConnection('127.0.0.1', httpd.server_address[1], timeout=10)
    try:
        connection.request(method or ('POST' if form is not None else 'GET'), path,
            body=urlencode(form) if form is not None else None,
            headers={'Host': 'localhost', 'Origin': origin,
                     'Cookie': identity.main_session + '=' + sessions[user] if user is not None else '',
                     'Content-Type': 'application/x-www-form-urlencoded'})
        response = connection.getresponse()
        return response.status, response.read().decode(), dict(response.getheaders())
    finally:
        connection.close()


try:
    assert call('/account/delete')[0] == 405
    assert call('/account/delete', user=None, form={})[2]['Location'] == '/login'
    _, body, headers = call()
    assert 'Delete my account and data' in body and headers['Referrer-Policy'] == 'strict-origin'
    csrf = re.search(r'name="csrf" value="([^"]+)"', body).group(1)
    assert call('/account/delete', form=dict(current='fixture-password', confirm_delete='yes'))[0] == 403
    assert call('/account/delete', form=dict(csrf=csrf, current='fixture-password', confirm_delete='yes'), origin='https://evil.example')[0] == 403
    assert 'Confirm permanent deletion' in call('/account/delete', form=dict(csrf=csrf, current='fixture-password'))[1]
    assert 'current password is incorrect' in call('/account/delete', form=dict(csrf=csrf, current='wrong', confirm_delete='yes'))[1]
    _, owner_body, _ = call(user=0)
    owner_csrf = re.search(r'name="csrf" value="([^"]+)"', owner_body).group(1)
    assert 'Keep at least one approved owner' in call('/account/delete', user=0,
        form=dict(csrf=owner_csrf, current='fixture-password', confirm_delete='yes'))[1]
    status, body, headers = call('/account/delete', form=dict(csrf=csrf, current='fixture-password', confirm_delete='yes', account_id=users[2]['id']))
    assert status == 200 and 'Account deletion queued' in body
    assert headers['Cache-Control'] == 'no-store' and 'Clear-Site-Data' in headers
    assert server.accounts.account(users[1]['id']) is None
    assert server.accounts.account(users[2]['id']) is not None
    assert restarted.wait(10)
finally:
    httpd.shutdown()
    httpd.server_close()
    thread.join()

# Production does this in the next worker, before service imports. Close every
# fixture ORM connection before testing the offline erasure path.
book.db.session.remove()
book.db.engine.dispose()
with server.service_apps['dodotv'].app_context():
    tvdb.session.remove()
    tvdb.engine.dispose()
process_pending(root, server.accounts, server.account_deletion.inherited)
with closing(server.accounts.connect()) as db:
    assert db.execute('SELECT 1 FROM users WHERE id=?', (users[1]['id'],)).fetchone() is None
    assert db.execute('SELECT 1 FROM account_deletions').fetchone() is None
    assert db.execute("SELECT 1 FROM mail_messages WHERE subject='Private invitation'").fetchone() is None
with closing(sqlite3.connect(todo.DATABASE)) as db, db:
    assert db.execute('SELECT title FROM todos').fetchall() == [('Other task',)]
with closing(sqlite3.connect(vault.DATABASE)) as db, db:
    assert not db.execute('SELECT 1 FROM vaults').fetchall()
with closing(sqlite3.connect(calendar.DATABASE)) as db, db:
    assert not db.execute('SELECT 1 FROM events').fetchall()
with closing(sqlite3.connect(book.db.path if hasattr(book.db, 'path') else root / 'services/dodobook/instance/dodobook.db')) as db, db:
    assert db.execute('SELECT count(*) FROM post').fetchone()[0] == 1
assert not (books.MEDIA / 'fixture.txt').exists()
assert not (music.MEDIA / 'fixture.m4a').exists()
assert not project.exists()
assert not picture.exists()
assert not context_file.exists()
assert not (vibe.repo.instance / 'credentials' / credential).exists()
assert not (seeds / 'fixture-1').exists()
assert (seeds / 'fixture-2/private-data').exists()
print('Account erasure: all bundled schemas, account isolation, files, password, CSRF and HTTP gates passed')
