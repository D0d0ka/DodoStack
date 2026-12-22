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
                    outgoing = request.value('outgoing').strip()
                    if not outgoing:
                        outgoing = db.execute('SELECT outgoing_token FROM federation_peers WHERE authority=?', (remote,)).fetchone()[0]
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
        peers = db.execute("SELECT authority,local_authority,enabled,(outgoing_token != '') AS has_key FROM federation_peers ORDER BY authority").fetchall()
    csrf = f'<input type="hidden" name="csrf" value="{safe(token)}">'
    cards = []
    for peer in peers:
        remote = f'<input type="hidden" name="remote" value="{safe(peer["authority"])}">'
        state = 'Enabled' if peer['enabled'] else 'Disabled' if peer['has_key'] else 'Awaiting key'
        required = '' if peer['has_key'] else ' required'
        key_help = 'Leave blank to reuse the saved key, or paste a replacement.' if peer['has_key'] else 'Paste the receive key supplied by the other owner.'
        disable = (f'<form method="post">{csrf}{remote}<button class="button" name="action" value="disable">Disable connection</button></form>' if peer['enabled'] else '')
        cards.append(f'''<article class="settings-card connection-card"><div class="settings-card-heading"><h2>{safe(peer['authority'])}</h2><span class="settings-badge {'is-enabled' if peer['enabled'] else ''}">{state}</span></div>
<p class="settings-hint">Your users' address domain: <code>{safe(peer['local_authority'])}</code></p>
<details {'open' if not peer['enabled'] else ''}><summary>{'Change connection key' if peer['enabled'] else 'Finish or re-enable connection'}</summary>
<form method="post" autocomplete="off">{csrf}{remote}<input type="hidden" name="action" value="enable">
<label>Other server's receive key<input type="password" name="outgoing" maxlength="43" autocomplete="off" spellcheck="false"{required}></label>
<p class="settings-hint">{key_help} Saved keys are never displayed.</p><button class="button primary">{'Save connection key' if peer['enabled'] else 'Enable DodoMail'}</button></form></details>
<div class="settings-actions">{disable}</div><details class="connection-revoke"><summary>Replace this server's receive key</summary>
<p>This revokes the old key and disables the connection. Give the new key to the other owner before enabling it again.</p>
<form method="post">{csrf}{remote}<button class="button danger" name="action" value="rotate">Revoke and replace receive key</button></form></details></article>''')
    rows = ''.join(cards) or '<p class="settings-empty">No servers connected yet. Add a server to create your first receive key.</p>'
    local_notice = ('<p class="settings-notice" role="status">Local testing is enabled: localhost connections use HTTP over loopback. Use separate browser profiles for the two instances because cookies are shared across ports.</p>' if f.LOCAL_TEST else '')
    notice = f'<p class="settings-notice" role="{ "alert" if status >= 400 else "status" }">{safe(message)}</p>' if message else ''
    key_field = (f'<label>Your new receive key — shown only now<textarea class="connection-secret" rows="2" readonly spellcheck="false" autocomplete="off">{safe(secret)}</textarea></label>' if request.method == 'POST' and status == 200 and request.value('action') in {'pair', 'rotate'} else '')
    body = f'''{pages.header(pages.account_menu(user['username'],token))}
{pages.admin_navigation(identity.allowed_admin_tabs(user),'connections',owner=True)}
<main class="settings-page"><header class="settings-heading"><p class="settings-eyebrow">Workspace administration</p><h1>Server connections</h1><p>Connect trusted DodoStack servers to exchange DodoMail.</p></header>
{local_notice}{notice}{key_field}<div class="connections-layout"><section class="settings-card"><h2>Add a server</h2>
<ol class="connection-steps"><li>Add the other workspace hostname.</li><li>Exchange receive keys privately with its owner.</li><li>Enter their key and enable DodoMail on both sides.</li></ol>
<form method="post">{csrf}<input type="hidden" name="action" value="pair">
<label for="connection-remote">Other workspace hostname</label><input id="connection-remote" name="remote" maxlength="259" placeholder="anotherdodostack.duckdns.org:8000" required autocapitalize="off" spellcheck="false">
<p class="settings-hint">Use the workspace hostname and optional port, without a scheme or path. Public connections require HTTPS; localhost HTTP needs the explicit local test setting.</p>
<button class="button primary">Add server and create receive key</button></form>
<details><summary>Who can send mail?</summary><p>Enabling DodoMail allows all users on both connected servers to exchange mail within the existing limits. Other integrations require separate implementation and permission.</p></details></section>
<section aria-label="Existing connections"><h2>Connected servers <span class="settings-count">{len(peers)}</span></h2><div class="connection-list">{rows}</div></section></div></main>'''
    response = Response.html(pages.document('Server connections',body).replace('</head>', '<link rel="stylesheet" href="/static/environment.css"></head>'), status)
    response.headers.update({'Cache-Control':'no-store', 'Referrer-Policy':'strict-origin',
        'Content-Security-Policy':"default-src 'none'; style-src 'self'; img-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'"})
    return response
