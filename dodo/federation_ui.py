"""Workspace owner controls for reusable server connections."""
import hashlib
import secrets
import sqlite3
from contextlib import closing
from . import federation as f, pages
from .framework import Response, safe


def controls(request, identity, user):
    if not user.get('approved') or not user.get('is_owner'):
        return Response.text('Approved owner access required.',403)
    if request.method not in {'GET','HEAD','POST'}:
        return Response(b'',405,{'Allow':'GET, HEAD, POST'})
    token = identity.form_token(request)
    message, status = '', 200
    if request.method == 'POST':
        if not identity.valid_form(request,token):
            return Response.text('Invalid security token.',403)
        if any(len(request.form.get(key, [])) != 1 for key in ('csrf', 'remote', 'action')):
            return Response.text('Submit the complete connection form once.', 400)
        try:
            with closing(identity.accounts.connect()) as db, db:
                db.execute('BEGIN IMMEDIATE')
                remote = f.authority(request.value('remote'))
                action = request.value('action')
                if action in {'pair', 'enable', 'rotate'} and not f.workspace_transport_allowed(identity, request.remote_addr, request.headers.get('host', '')):
                    raise f.FederationError('Use the public HTTPS workspace, or enable DODO_FEDERATION_LOCAL_TEST on both localhost instances.')
                if action != 'pair' and not db.execute('SELECT 1 FROM federation_peers WHERE authority=?', (remote,)).fetchone():
                    raise f.FederationError('Unknown server connection.')
                if action == 'pair':
                    local = f.workspace_authority(identity)
                    secret = f.pair(db,remote,local)
                    message = 'Give this receive key to the other owner over a trusted private channel. It is shown only once: ' + secret
                elif action == 'enable':
                    outgoing = request.value('outgoing')
                    if not f.TOKEN.fullmatch(outgoing):
                        raise f.FederationError('Enter the 43-character receive key supplied by the other owner.')
                    db.execute('UPDATE federation_peers SET outgoing_token=?, enabled=1 WHERE authority=?', (outgoing,remote))
                    message = 'Connection enabled for DodoMail. The other owner must also enable their connection.'
                elif action == 'disable':
                    db.execute('UPDATE federation_peers SET enabled=0 WHERE authority=?', (remote,))
                    message = 'Connection disabled in both directions.'
                elif action == 'rotate':
                    secret = secrets.token_urlsafe(32)
                    db.execute('UPDATE federation_peers SET enabled=0,incoming_hash=? WHERE authority=?', (hashlib.sha256(secret.encode()).hexdigest(),remote))
                    message = 'Old receive key revoked; connection disabled. New receive key (shown once): '+secret
                else:
                    raise f.FederationError('Choose a supported action.')
        except f.FederationError as exc:
            message, status = str(exc), 400
        except sqlite3.IntegrityError:
            status = 400
            message = 'Could not save. Check the hostname, HTTPS configuration and key; an existing server must be edited below.'
    with closing(identity.accounts.connect()) as db:
        peers = db.execute('SELECT authority,local_authority,enabled FROM federation_peers ORDER BY authority').fetchall()
    csrf = f'<input type="hidden" name="csrf" value="{safe(token)}">'
    rows = ''.join(f'''<section><h2>{safe(p['authority'])}</h2><p>Our address domain: {safe(p['local_authority'])} · {'Enabled' if p['enabled'] else 'Disabled'}</p>
<form method="post" autocomplete="off">{csrf}<input type="hidden" name="remote" value="{safe(p['authority'])}">
<label>Other server's receive key <input type="password" name="outgoing" maxlength="43" autocomplete="off"></label>
<button name="action" value="enable">Enable DodoMail</button>
<button name="action" value="disable">Disable connection</button>
<button name="action" value="rotate">Revoke and replace receive key</button></form></section>''' for p in peers)
    local_notice = ('<p role="status">Local testing is enabled: localhost connections use HTTP over loopback. Use separate browser profiles for the two instances because cookies are shared across ports.</p>' if f.LOCAL_TEST else '')
    body = f'''{pages.header(pages.account_menu(user['username'],token))}
{pages.admin_navigation(identity.allowed_admin_tabs(user),'connections',owner=True)}
<main class="terms-page"><h1>Server connections</h1><p>Connect only servers whose owners you trust. Public workspaces must support HTTPS. Local HTTP requires the explicit localhost test setting. Enabling DodoMail allows all users on both connected servers to exchange mail within the existing limits. DodoMail is the only enabled capability; other integrations require separate implementation and permission.</p>
{local_notice}<p role="status">{safe(message)}</p><form method="post">{csrf}<input type="hidden" name="action" value="pair">
<label>Other workspace hostname and optional HTTPS port <input name="remote" maxlength="259" placeholder="anotherdodostack.duckdns.org:8000" required></label>
<button>Add server and create receive key</button></form>{rows}</main>'''
    response = Response.html(pages.document('Server connections',body), status)
    response.headers.update({'Cache-Control':'no-store', 'Referrer-Policy':'strict-origin',
        'Content-Security-Policy':"default-src 'none'; style-src 'self'; img-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'"})
    return response
