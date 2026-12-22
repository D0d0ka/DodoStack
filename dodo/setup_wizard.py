"""Owner-only, installation-scoped onboarding using the shared account store."""
from contextlib import closing
from ipaddress import ip_address

from . import pages, security_keys
from .framework import Response, redirect, safe
from .servicestore import StoreError

STEPS = (
    ('welcome', 'Welcome to DodoStack'),
    ('network', 'Connect your other devices'),
    ('domain', 'Give your workspace a domain'),
    ('https', 'Protect connections with HTTPS'),
    ('two-factor', 'Protect your owner account with 2FA'),
    ('services', 'Install your first services'),
    ('tour', 'Learn your way around'),
)


class SetupWizard:
    def __init__(self, accounts, store, config):
        self.accounts, self.store, self.config = accounts, store, dict(config)
        with closing(accounts.connect()) as db, db:
            db.execute('CREATE TABLE IF NOT EXISTS setup_wizard (step TEXT PRIMARY KEY, status TEXT NOT NULL)')
            db.execute('''CREATE TABLE IF NOT EXISTS setup_wizard_accounts (
                account_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                step TEXT NOT NULL, status TEXT NOT NULL, PRIMARY KEY(account_id,step))''')

    def snapshot(self, user_id=None):
        with closing(self.accounts.connect()) as db:
            statuses = dict(db.execute('SELECT step,status FROM setup_wizard').fetchall())
            statuses.pop('two-factor', None)
            if user_id is not None:
                row = db.execute("SELECT status FROM setup_wizard_accounts WHERE account_id=? AND step='two-factor'", (user_id,)).fetchone()
                if row and row[0] == 'skipped':
                    statuses['two-factor'] = 'skipped'
        host = self.config.get('DODO_HOST', '127.0.0.1').strip().lower()
        network = host not in {'localhost', '127.0.0.1', '::1', ''}
        domain = False
        for entry in self.config.get('DODO_WORKSPACE_HOSTS', '').split(','):
            address = entry.strip().removeprefix('https://').split('=')[-1].split(':')[0].rstrip('.')
            try:
                ip_address(address)
            except ValueError:
                domain |= bool('.' in address and address != 'localhost' and not address.endswith('.localhost'))
        installed, builtins = self.store.catalog()
        active = set(installed) - self.store.disabled()
        detected = {'network': network, 'domain': domain,
                    'https': self.config.get('DODO_HTTPS', 'false').lower() in {'true', '1', 'yes', 'on'} or any(
                        entry.strip().startswith('https://') for entry in self.config.get('DODO_WORKSPACE_HOSTS', '').split(',')),
                    'services': bool(active),
                    'two-factor': user_id is not None and security_keys.required(self.accounts, user_id)}
        for step, done in detected.items():
            if done:
                statuses[step] = 'done'
        count = sum(statuses.get(step) in {'done', 'skipped'} for step, _ in STEPS)
        return dict(statuses=statuses, count=count, total=len(STEPS), complete=count == len(STEPS),
                    installed=installed, builtins=builtins, active=active, detected=detected)

    def record(self, step, status, user_id=None):
        if step not in dict(STEPS) or status not in {'done', 'skipped'}:
            raise ValueError('Choose a valid setup step.')
        if step == 'two-factor' and user_id is None:
            raise ValueError('Sign in with your own owner account.')
        if step in {'network', 'domain', 'https', 'services', 'two-factor'} and status == 'done' and not self.snapshot(user_id)['detected'][step]:
            raise ValueError('This setting is not enabled yet. Follow the guide, or choose to do it later.')
        with closing(self.accounts.connect()) as db, db:
            for detected_step, detected_status in self.snapshot(user_id)['statuses'].items():
                if detected_step != 'two-factor':
                    db.execute('INSERT OR IGNORE INTO setup_wizard(step,status) VALUES (?,?)', (detected_step, detected_status))
            if step == 'two-factor':
                db.execute('INSERT OR REPLACE INTO setup_wizard_accounts(account_id,step,status) VALUES (?,?,?)', (user_id, step, status))
            else:
                db.execute('INSERT OR REPLACE INTO setup_wizard(step,status) VALUES (?,?)', (step, status))

    def controls(self, request, identity, user):
        if not user.get('approved') or not user.get('is_owner'):
            return Response.text('Owner access required.', 403)
        allowed = {'GET', 'HEAD'} if request.path == '/admin/setup-wizard' else {'POST'}
        if request.method not in allowed:
            return Response(b'', 405, {'Allow': ', '.join(sorted(allowed))})
        token = identity.form_token(request)
        if request.method == 'POST' and not identity.valid_form(request, token):
            return Response.text('Invalid security token.', 403)
        if self.snapshot(user['id'])['complete']:
            return redirect('/admin')
        message, status = '', 200
        if request.method == 'POST':
            try:
                if request.path.endswith('/install'):
                    self.store.start_install('builtin', request.value('service'))
                    return redirect('/admin/servicestore/maintenance')
                if any(len(request.form.get(key, [])) != 1 for key in ('step', 'status')):
                    raise ValueError('Submit one setup step at a time.')
                self.record(request.value('step'), request.value('status'), user['id'])
                return redirect('/admin/setup-wizard')
            except (ValueError, StoreError) as error:
                message, status = str(error), 400
        state = self.snapshot(user['id'])
        response = Response.html(render(state, identity.allowed_admin_tabs(user), token, user['username'], message), status)
        response.headers.update({'Cache-Control': 'no-store', 'Referrer-Policy': 'strict-origin', 'X-Frame-Options': 'DENY'})
        return response


GUIDES = {
    'welcome': '''<p>DodoStack brings your services together with one shared account. You choose which services to install;
    each keeps its own data. This guide helps you connect devices, secure access and find your first services.</p>
    <p>Changes to network settings are optional. Keep this installation local if that suits you.
    Installation progress is shared by owners and survives restarts. The 2FA step applies to your own account.</p>''',
    'network': '''<p>Recommended for use from a phone or another computer: allow connections on all network interfaces.</p>
    <details><summary>How to enable network access</summary><ol>
    <li>Open <a href="/admin/environment?target=stack">Environment → DodoStack</a>.</li>
    <li>Set <code>DODO_HOST=0.0.0.0</code> and keep your chosen <code>DODO_PORT</code>, for example 8000.</li>
    <li>Register the browser address in <code>DODO_WORKSPACE_HOSTS</code>. For a LAN IP use a service domain mapping,
    for example <code>192.168.1.20=dodostack.home.arpa</code>. Configure local DNS for service names.</li>
    <li>Save and wait for the restart. Allow the chosen TCP port in your firewall only for the networks you intend to use.
    Open the server's IP or domain from your other device; 0.0.0.0 is a listener setting, not a browser address.</li></ol>
    <p>For public access, also configure your router/firewall and HTTPS. You can keep a local reverse proxy listener instead.</p></details>''',
    'domain': '''<p>A domain gives your workspace and services memorable addresses. A local DNS name also works on a private network.</p>
    <details><summary>How to set up a domain</summary><ol>
    <li>Get a domain from a registrar or a dynamic DNS provider, or configure a local name such as dodostack.home.arpa.</li>
    <li>Point the workspace and service subdomains to your server using DNS records. Only publish an IPv6 record if IPv6 access works.</li>
    <li>In <a href="/admin/environment?target=stack">Environment</a>, set
    <code>DODO_WORKSPACE_HOSTS=dodo.example.com</code>. Use the actual domain you control.</li>
    <li>Keep the server port independent: a server on port 8000 opens at <code>http://dodo.example.com:8000</code>.
    For a TLS-terminating reverse proxy, register its browser address, e.g. <code>https://dodo.example.com:8000</code>,
    and preserve the browser Host header.</li></ol></details>''',
    'https': '''<p>Recommended before sending passwords or personal data across a network: encrypt browser connections with HTTPS.
    HTTPS works on your chosen port, including 8000.</p>
    <details><summary>How to get HTTPS with only port 8000 open</summary><ol>
    <li>Use a domain you control. Stop DodoStack first. On the server, run <code>.venv/bin/python setup/configure.py --configure-https</code>
    (Windows: <code>.venv\\Scripts\\python.exe setup\\configure.py --configure-https</code>).</li>
    <li>Choose DNS validation. Add the TXT records shown by lego at your DNS provider, then continue.
    This needs no inbound port 80 or 443. Include a wildcard certificate for service subdomains if wanted.</li>
    <li>Restart DodoStack after the command finishes. Open <code>https://your-domain:8000</code> using your actual port.</li>
    <li>Renew periodically with <code>setup/configure.py --renew-https</code> using the .venv Python, then restart.
    Manual DNS validation can ask for new TXT records; no renewal scheduler is installed.</li></ol>
    <p>Alternatively configure TLS at your reverse proxy and register its HTTPS browser address in Environment.
    A publicly trusted certificate cannot be issued for localhost.</p></details>''',
    'two-factor': '''<p>Recommended: require your password and a passkey or security key for new sign-ins to your owner account.</p>
    <p><a class="button primary" href="/account/profile#passkeys-heading">Set up 2FA for my account</a></p>
    <details><summary>How to enable two-factor authentication</summary><ol>
    <li>Open your profile using the button above, on HTTPS or localhost.</li>
    <li>Under Passkeys, add a passkey on your device, phone or password manager, or register a physical security key.
    Confirm using your current password and the browser prompt.</li>
    <li>Add a spare method if possible. Then expand Enable 2FA, enter your current password and select Enable.</li>
    <li>Return to this wizard. This step completes automatically when 2FA is enabled for your account.</li></ol>
    <p>Adding a passkey alone does not enable 2FA. Keep a backup sign-in method: resetting your password does not remove 2FA.
    Each owner sets up their own 2FA; another owner's setting does not complete this step for you.</p></details>''',
    'services': '''<p>Choose your first service below. Installation uses the Service Store and restarts DodoStack;
    return to this tab afterwards to install more. Existing services and their data are preserved.</p>
    <p>Examples: Todo for tasks, DodoMail for mail, Dodo TV for video, and DodoMusic for music.
    Dodo TV uploads also need FFmpeg/FFprobe installed on the server.</p>''',
    'tour': '''<details open><summary>A quick tour (optional)</summary><ul>
    <li><strong>Home:</strong> open installed services and use the shared account menu for your profile and sign-out.</li>
    <li><strong>Accounts:</strong> approve members and give each administrator only the permissions they need.</li>
    <li><strong>Service Store:</strong> add services, check updates, or disable a service while retaining its data.</li>
    <li><strong>Updates:</strong> owners review and install host updates. Keep a backup before updating.</li>
    <li><strong>Backups:</strong> stop DodoStack and run <code>.venv/bin/python data.py create_backup</code>.
    Store the .bak safely: it contains private data and secrets. Restore offline with <code>data.py restore_backup FILE.bak</code>.</li>
    <li><strong>Server connections:</strong> optionally pair another DodoStack server for DodoMail.</li></ul></details>
    <p>You can skip this tour. All these pages remain available after the wizard disappears.</p>''',
}


def render(state, tabs, token, username, message=''):
    csrf = f'<input type="hidden" name="csrf" value="{safe(token)}">'
    cards = []
    first = next((key for key, _ in STEPS if key not in state['statuses']), None)
    for index, (key, title) in enumerate(STEPS, 1):
        status = state['statuses'].get(key, '')
        badge = {'done': 'Completed', 'skipped': 'Deferred / skipped'}.get(status, 'To do')
        content = GUIDES[key]
        if key == 'services':
            content += '<div class="wizard-services">'
            for service_id, service in state['builtins'].items():
                installed = service_id in state['installed']
                action = '<span>Installed</span>' if installed else f'''<form method="post" action="/admin/setup-wizard/install">{csrf}
                <input type="hidden" name="service" value="{safe(service_id)}"><button class="button" type="submit">Install {safe(service.name)}</button></form>'''
                content += f'<article class="settings-card"><h3>{safe(service.name)}</h3><p>{safe(service.description)}</p>{action}</article>'
            content += '</div><p><a href="/admin/servicestore">Open the full Service Store</a></p>'
        actions = ''
        if not status:
            if key in {'welcome', 'tour'}:
                actions += f'<button class="button primary" name="status" value="done">{"Continue" if key == "welcome" else "Finish tour"}</button>'
            else:
                actions += '<button class="button" name="status" value="done">Check again</button>'
            if key != 'welcome':
                actions += f'<button class="button" name="status" value="skipped">{"Skip tour" if key == "tour" else "Do this later"}</button>'
            actions = f'<form class="settings-actions" method="post" action="/admin/setup-wizard/step">{csrf}<input type="hidden" name="step" value="{key}">{actions}</form>'
        cards.append(f'''<details class="settings-card" {'open' if key == first else ''} id="step-{key}">
        <summary>{index}. {title} <span class="settings-badge">{badge}</span></summary>{content}{actions}</details>''')
    alert = f'<p class="settings-notice" role="alert">{safe(message)}</p>' if message else ''
    html = pages.document('Setup wizard', f'''{pages.header(pages.account_menu(username, token))}
    {pages.admin_navigation(tabs, 'setup-wizard', owner=True)}<main class="workspace settings-page wizard-page">
    <h1>Setup wizard <span>{state['count']}/{state['total']}</span></h1>
    <p>Complete or defer each step. This tab disappears when every step is resolved.</p>
    <progress max="{state['total']}" value="{state['count']}" aria-label="Setup progress">{state['count']}/{state['total']}</progress>
    {alert}{''.join(cards)}</main>''')
    return html.replace('</head>', '<link rel="stylesheet" href="/static/environment.css"><link rel="stylesheet" href="/static/setup-wizard.css"></head>')
