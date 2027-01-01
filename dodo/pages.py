"""English-language pages for the DodoStack workspace and shared sign-in."""
from http import HTTPStatus
import json
import re
import mistune
from urllib.parse import urlencode

from .diagnostics import request_id
from .framework import Response, safe
from .services import SERVICES

SERVICE_DESCRIPTIONS = {key: service.description for key, service in SERVICES.items()}
SERVICE_NAMES = {key: service.name for key, service in SERVICES.items()}


def service_name(key):
    if key == "stack":
        return "DodoStack"
    return SERVICE_NAMES.get(key, key.title())


def brand_logo(service, css_class="service-logo"):
    name = service if service in SERVICE_NAMES else "stack"
    return f'<img class="{css_class}" src="/static/branding/{name}.png" alt="" width="52" height="52">'


def document(title, body, origin="", icon="stack"):
    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <meta name="theme-color" content="#f7f6ee">
  <title>{safe(title)} · DodoStack</title>
  <link rel="icon" type="image/png" href="{safe(origin)}/static/branding/{safe(icon)}.png">
  <link rel="stylesheet" href="{safe(origin)}/static/workspace.css">
  <link rel="stylesheet" href="/static/account-menu.css">
</head>
<body>{body}</body>
</html>"""


def header(account="", origin=""):
    return f"""
<header class="site-header">
  <div class="header-inner">
    <a class="wordmark" href="{safe(origin)}/">
      <img src="{safe(origin)}/static/branding/stack.png" width="38" height="38" alt="">
      <span>Dodo<span>Stack</span></span>
    </a>
    {account}
  </div>
</header>"""


ERROR_MESSAGES = {
    400: "Check the request and try again.",
    401: "Sign in with an approved DodoStack account to continue.",
    403: "You do not have access to this page or action.",
    404: "The page may have moved or the address may be incorrect.",
    405: "This address does not accept that HTTP method.",
    413: "The request exceeds the allowed size.",
    500: "DodoStack could not complete the request. Try again in a moment.",
    501: "DodoStack does not support this HTTP method.",
    503: "This service is temporarily unavailable. Try again in a moment.",
}


def error_response(status, *, title=None, detail=None, workspace_url="", service=None, api=False):
    reason = HTTPStatus(status) if status in HTTPStatus else None
    title = title or (reason.phrase if reason else "Request failed")
    detail = detail or ERROR_MESSAGES.get(status) or (reason.description if reason else "Try again later.")
    reference = request_id.get()
    if api:
        payload = {"error": detail, "status": status, "request_id": reference}
        response = Response(json.dumps(payload).encode(), status, {"Content-Type": "application/json"})
    else:
        logo = f"{workspace_url}/static/branding/stack.png"
        stylesheet = f"{workspace_url}/static/workspace.css"
        if service == "dodokey":
            logo = "/static/dodokey.png"
            stylesheet = "/static/vault.css"
        response = Response.html(f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{status} {safe(title)} · DodoStack</title>
  <link rel="icon" type="image/png" href="{safe(logo)}">
  <link rel="stylesheet" href="{safe(stylesheet)}">
</head>
<body>
<main class="error-page">
  <section class="error-card">
    <img src="{safe(logo)}" width="56" height="56" alt="DodoStack">
    <h1><span>{status}</span> {safe(title)}</h1>
    <p>{safe(detail)}</p>
    <a class="error-home" href="{safe(workspace_url)}/">Back to workspace</a>
    <p class="error-reference">Request ID <code>{safe(reference)}</code></p>
  </section>
</main>
</body>
</html>""", status)
    response.headers.update({"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})
    return response


def account_menu(username, token, *, workspace_url="", logout="/logout", placement=""):
    parts = re.findall(r'[^\W_]+', username)
    initials = ''.join(part[0] for part in (parts[:1] + parts[-1:] if len(parts) > 1 else parts))
    initials = (initials or username[:1]).upper()[:2]
    return f"""<details class="dodo-account-menu {safe(placement)}">
  <summary aria-label="Account menu: {safe(username)}" title="{safe(username)}">
    <span aria-hidden="true">{safe(initials)}</span>
    <img src="/_auth/avatar" alt="" width="44" height="44">
  </summary>
  <div class="dodo-account-options">
    <strong class="dodo-account-name">{safe(username)}</strong>
    <a href="{safe(workspace_url)}/account/profile">Profile settings</a>
    <a href="{safe(workspace_url)}/">Back to DodoStack</a>
    <form action="{safe(logout)}" method="post">
      <input type="hidden" name="csrf" value="{safe(token)}">
      <button type="submit">Sign out</button>
    </form>
  </div>
</details>"""


def dashboard(user, services, *, private=False, token="", terms_update=False):
    if user:
        account = f"""<div class="account">
  {'<a class="button primary" href="/admin">Admin</a>' if user["is_admin"] else ''}
  {account_menu(user["username"], token)}
</div>"""
    else:
        account = """<div class="account">
  <a class="button" href="/login">Sign in</a>
  <a class="button primary" href="/signup">Create account</a>
</div>"""

    cards = []
    for service, url in services.items():
        if service in SERVICES and SERVICES[service].admin_only:
            from .auth import can_admin
            if not can_admin(user, service):
                continue
        name = safe(service_name(service))
        content = f"""
  {brand_logo(service)}
  <div><h3>{name}</h3><p>{safe(SERVICE_DESCRIPTIONS.get(service, 'Open this service with your Dodo account.'))}</p></div>"""
        if not user or url:
            destination = url if user else '/login'
            cards.append(f"""<a class="service-card" href="{safe(destination)}">{content}
  <span class="arrow" aria-hidden="true">→</span>
</a>""")
        else:
            cards.append(f'<div class="service-card">{content}</div>')

    service_list = ""
    if cards:
        availability = ('<p>Service links require a workspace with configured service hostnames.</p>'
                        if user and not any(services.values()) else "")
        service_list = f"""
<section class="services" aria-labelledby="services-heading">
  <h2 id="services-heading">{'Your services' if user else 'Services'}</h2>
  {availability}
  <div class="service-grid">{''.join(cards)}</div>
</section>"""
    if user:
        intro = "One account for all your Dodo services."
    elif private:
        intro = "Sign in with an approved account to open the services."
    else:
        intro = "Sign in to open the services."
    return document("Workspace", f"""
{header(account)}
<main class="workspace">
  {terms_update_notice() if terms_update else ''}
  <section class="hero">
    <div>
      <h1>Your Dodo<br>workspace</h1>
      <p>{intro}</p>
    </div>
    <img src="/static/dodo.png" width="190" height="190" alt="">
  </section>
  {service_list}
</main>""")


def nav_link(label, url, current):
    active = ' aria-current="page"' if current else ""
    return f'<a href="{safe(url)}"{active}>{label}</a>'


def passkey_signin_choice():
    return '''<label for="passkey-device">Use passkey from</label>
<select id="passkey-device" name="passkey_device">
<option value="any">Any device or security key</option>
<option value="internal">This device (fingerprint, face or PIN)</option>
</select>'''


def auth_page(mode, error=None, service=None, target="/", *, private=False,
              min_password_length=8, fields=None, token="", state="", terms_version="", needs_start_code=False):
    fields = fields or {}
    signup = mode == "signup"
    title = "Create your account" if signup else "Sign in"
    other = "login" if signup else "signup"
    other_url = f"/{other}?" + urlencode({"service": service or "", "path": target, "state": state})
    password_type = "new-password" if signup else "current-password"
    confirmation = f"""
<label for="confirmation">Confirm password</label>
<input id="confirmation" name="password_confirmation" type="password"
       autocomplete="new-password" minlength="{min_password_length}" maxlength="255" required>""" if signup else ""
    email = f"""
<label for="email">Email address</label>
<input id="email" name="email" type="email" autocomplete="email" maxlength="254"
       value="{safe(fields.get('email', ''))}" required>""" if signup else ""
    address_ready = all(fields.get(key, "").strip() for key in ("first_name", "last_name", "dmail_local"))
    profile = f"""
<label for="first-name">First name</label>
<input id="first-name" name="first_name" autocomplete="given-name" maxlength="60"
       value="{safe(fields.get('first_name', ''))}" required>
<label for="last-name">Last name</label>
<input id="last-name" name="last_name" autocomplete="family-name" maxlength="60"
       value="{safe(fields.get('last_name', ''))}" required>
<label for="dmail-local">DodoMail address</label>
<div class="dmail-address">
  <input id="dmail-local" name="dmail_local" autocomplete="off" autocapitalize="none" spellcheck="false"
         pattern="[A-Za-z0-9]+(?:[._\\-][A-Za-z0-9]+)*" maxlength="64" aria-describedby="dmail-domain"
         value="{safe(fields.get('dmail_local', ''))}" {'readonly' if not address_ready else ''} required>
  <span id="dmail-domain">@dmail</span>
</div>
<label for="birth-date">Date of birth</label>
<input id="birth-date" name="birth_date" type="date" autocomplete="bday"
       value="{safe(fields.get('birth_date', ''))}" required>""" if signup else ""
    signup_script = '<script src="/static/signup.js" defer></script>' if signup else ""
    password_limits = f'minlength="{min_password_length}" maxlength="255"' if signup else 'maxlength="255"'
    approval_note = '<p>New accounts need approval from a DodoStack administrator.</p>' if signup and private else ""
    alert = f'<p class="error" role="alert">{safe(error)}</p>' if error else ""
    return document(title, f"""
{header()}
<main class="auth-layout">
  <div class="auth-art" aria-hidden="true"><img src="/static/dodo.png" width="190" height="190" alt=""></div>
  <section class="auth-card">
    <h1>{title}</h1>
    <p>{f'Continue to {safe(service_name(service))} with your Dodo account.' if service else 'One account for all your Dodo services.'}</p>
    {approval_note}
    {alert}
    <form method="post" action="/{mode}">
      <input type="hidden" name="csrf" value="{safe(token)}">
      <input type="hidden" name="state" value="{safe(state)}">
      <input type="hidden" name="service" value="{safe(service or '')}">
      <input type="hidden" name="path" value="{safe(target)}">
      <label for="username">{'Username' if signup else 'Username, email address or DodoMail address'}</label>
      <input id="username" name="username" autocomplete="username" {'minlength="3" maxlength="24"' if signup else 'maxlength="254"'}
             value="{safe(fields.get('username', ''))}" required>
      {email}
      {profile}
      {'<label for="start-code">Start code</label><input id="start-code" name="start_code" type="password" autocomplete="off" maxlength="128" required><p>Use the code printed by the local setup. It is required only for the first account.</p>' if signup and needs_start_code else ''}
      <label for="password">Password</label>
      <input id="password" name="password" type="password" autocomplete="{password_type}" {password_limits} required>
      {confirmation}
      {terms_agreement(terms_version) if signup else ''}
      <button class="button primary" type="submit">{title}</button>
      {'' if signup else passkey_signin_choice() + '<button class="button" type="button" id="security-key-signin">Sign in with passkey</button><p id="security-key-status" role="status"></p><p>Passkey: choose your account in the browser, or enter your email first. To use a fingerprint instead of a USB key, select This device. Security key or 2FA: enter your account details first.</p>'}
    </form>
    {'' if signup and needs_start_code else f'''<p class="auth-switch">{'Already have an account?' if signup else 'New to Dodo?'}
      <a href="{safe(other_url)}">{'Sign in' if signup else 'Create an account'}</a>
    </p>'''}
    {'' if signup else '<p><a href="/forgot-password">Request a password reset</a></p>'}
  </section>
</main>{signup_script}{'' if signup else '<script src="/static/security-keys.js" defer></script>'}""")


def sign_in_problem(service, message, service_url, origin):
    return document("Sign-in interrupted", f"""
{header(origin=origin)}
<main class="workspace">
  <section class="service-detail">
    <h1>Sign-in interrupted</h1>
    <p>{safe(message)}</p>
    <a class="button primary" href="{safe(service_url)}">Return to {safe(service_name(service))}</a>
    <p class="error-reference">Request ID <code>{safe(request_id.get())}</code></p>
  </section>
</main>""", origin=origin)


def terms_update_notice(*, stylesheet=True):
    css = '<link rel="stylesheet" href="/static/admin-navigation.css">' if stylesheet else ''
    return css + '''<aside class="dodo-terms-update" aria-label="Terms update available">
<strong>Updated DodoStack terms are available.</strong>
<p>Review the bundled changes before publishing. Your current terms remain in effect.</p>
<a href="/admin/terms">Review terms update →</a></aside>'''


def admin_navigation(tabs, selected="", *, accounts=True, owner=False):
    links = [nav_link("Accounts", "/admin", selected == "accounts")] if accounts else []
    if owner:
        label, url = tabs.get('terms', ('Terms and Conditions', '/admin/terms'))
        links.append(nav_link(safe(label), url, selected == "terms"))
    links.extend(nav_link(safe(label), url, selected == key) for key, (label, url) in tabs.items() if key != 'terms')
    return f"""
<link rel="stylesheet" href="/static/admin-navigation.css">
<nav class="dodo-admin-tabs" aria-label="DodoStack administration">
  <a href="/">DodoStack</a>{''.join(links)}
</nav>{terms_update_notice(stylesheet=False) if owner and 'terms' in tabs else ''}"""


def admin_accounts(accounts, tabs, token, message="", *, username, owner=False, permissions=None,
                   min_password_length=8, filters=None, pagination=None, info=None, reviews=None):
    filters = filters or {}
    query = {key: value for key, value in {
        'q': filters.get('search', ''), 'status': filters.get('status', ''),
        'role': filters.get('role', ''), 'page': pagination.page if pagination else 1,
    }.items() if value}

    def action(path):
        return safe(path + '?' + urlencode(query))

    def select_options(items, selected):
        return ''.join(f'<option value="{key}"{" selected" if key == selected else ""}>{label}</option>'
                       for key, label in items)

    rows = []
    for account in accounts:
        name = safe(account["username"])
        role_key = "owner" if account["is_owner"] else "admin" if account["is_admin"] else "member"
        role = {"owner": "Owner", "admin": "Administrator", "member": "Member"}[role_key]
        state = ('Deletion failed — repair service support and retry deletion' if account.get('deletion_status') == 'failed'
                 else 'Deletion queued' if account.get('deletion_status')
                 else 'Approved' if account['approved'] else 'Awaiting approval')
        badge_class = 'approved' if account['approved'] else 'pending'
        heading = f'''<div class="account-overview"><h2>{name}{' <small>(you)</small>' if account['username'] == username else ''}</h2>
          <div class="account-badges"><span class="account-badge">{role}</span>
          <span class="account-badge {badge_class}">{state}</span>
          {'<span class="account-badge pending">Password reset requested</span>' if account['password_reset_requested'] else ''}</div></div>'''
        about_section = f'<details class="account-about"><summary class="button">About<span class="visually-hidden"> {name}</span></summary><p>{safe(account.get("about", "")) or "No introduction provided."}</p></details>'
        info_section = f'<details class="account-action"><summary>Info</summary><dl>{account_info_fields(info[account["id"]])}</dl></details>' if owner and info and account['id'] in info else ''
        if not owner and (account["is_admin"] or account["is_owner"]):
            rows.append(f'<section class="account-row">{heading}<div class="account-quick-actions">{about_section}</div><p class="account-readonly">Managed by owners</p></section>')
            continue
        reason_field = '<label>Reason for this request<textarea name="reason" rows="3" maxlength="2000" style="width:100%;box-sizing:border-box"></textarea></label><small>Visible to workspace owners reviewing this request.</small>'
        role_form = ""
        if owner:
            options = select_options((("member", "Member"), ("admin", "Administrator"), ("owner", "Owner")), role_key)
            checks = ''.join(f'<label><input type="checkbox" name="permissions" value="{safe(key)}" '
                             f'{"checked" if key in account["admin_permissions"] else ""}> {safe(label)}</label>'
                             for key, label in (permissions or {}).items())
            role_form = f'''<details class="account-action"><summary>Role and permissions</summary>
              <form method="post" action="{action('/admin/role')}">
                <input type="hidden" name="csrf" value="{safe(token)}">
                <input type="hidden" name="username" value="{name}">
                <label>Role<select name="role">{options}</select></label>
                <fieldset class="admin-permissions"><legend>Administrator permissions</legend>
                  <p>Apply to the Administrator role. Owners have all permissions.</p>{checks}</fieldset>
                <button class="button" type="submit">Save role and permissions</button>
              </form></details>'''
        if not account['approved']:
            approval = f'''<form method="post" action="{action('/admin/approve')}">
              <input type="hidden" name="csrf" value="{safe(token)}">
              <input type="hidden" name="username" value="{name}">
              <button class="button primary" type="submit">Approve account</button></form>'''
        else:
            approval = f'''<details class="account-action"><summary>Return to approval pending</summary>
              <p>{"This blocks access and signs the account out of existing sessions." if owner else "A workspace owner must approve this request before access is blocked."}</p>
              <form method="post" action="{action('/admin/pending')}">
                <input type="hidden" name="csrf" value="{safe(token)}">
                <input type="hidden" name="account_id" value="{account['id']}">
                {reason_field if not owner else ""}
                <button class="button" type="submit">{"Return to approval pending" if owner else "Request owner approval"}</button></form></details>'''
        deletion = f'''<details class="account-action delete-account"><summary>Delete account</summary>
          <p>Permanently delete {name}, their messages and their data and files in every installed service, including disabled services? DodoStack will restart to complete deletion. This cannot be undone.</p>
          <form method="post" action="{action('/admin/delete')}">
            <input type="hidden" name="csrf" value="{safe(token)}">
            <input type="hidden" name="account_id" value="{account['id']}">
            <label><input type="checkbox" name="confirm_delete" value="yes" required> Permanently delete this account and all service data</label>
            <button class="button account-danger" type="submit">Permanently delete {name}</button>
          </form></details>''' if owner else ''
        rows.append(f'''<section class="account-row">
          {heading}
          <div class="account-quick-actions">{approval if not account['approved'] else ''}{about_section}</div>
          <details class="account-manage"><summary>Manage account <span class="visually-hidden">{name}</span></summary>
            {info_section}
            {role_form}
            <details class="account-action"><summary>Reset password</summary>
              {'<p>A workspace owner must approve this reset because the user has not requested it.</p>' if not owner and not account['password_reset_requested'] else ''}
              <form method="post" action="{action('/admin/password')}">
                <input type="hidden" name="csrf" value="{safe(token)}">
                <input type="hidden" name="username" value="{name}">
                <label>New password for {name}
                  <input type="password" name="password" autocomplete="new-password" minlength="{min_password_length}" maxlength="255" required>
                </label>
                {reason_field if not owner and not account["password_reset_requested"] else ""}
                <button class="button" type="submit">{"Request owner approval" if not owner and not account["password_reset_requested"] else "Reset password"}</button>
              </form></details>
            {approval if account['approved'] else ''}
            {deletion}
          </details></section>''')
    status_options = select_options((('', 'All statuses'), ('pending', 'Awaiting approval'),
        ('reset', 'Password reset requested'), ('approved', 'Approved')), filters.get('status', ''))
    role_options = select_options((('', 'All roles'), ('member', 'Member'), ('admin', 'Administrator'),
        ('owner', 'Owner')), filters.get('role', ''))
    total = pagination.total if pagination else len(accounts)
    results = f'{total} account{"s" if total != 1 else ""} found'
    pager = ''
    if pagination and pagination.pages > 1:
        links = []
        for label, page, show in (('Previous', pagination.page - 1, pagination.has_previous),
                                  ('Next', pagination.page + 1, pagination.has_next)):
            if show:
                url = safe('/admin?' + urlencode(dict(query, page=page)))
                links.append(f'<a class="button" href="{url}">{label}</a>')
        pager = f'<nav class="account-pagination" aria-label="Account pages"><span>Page {pagination.page} of {pagination.pages}</span>{"".join(links)}</nav>'
    review_rows = []
    for item in (reviews or []) if owner else []:
        label = 'Reset password' if item['action'] == 'password' else 'Return to approval pending'
        review_rows.append(f'''<article class="account-row"><p><strong>{safe(label)}</strong> for {safe(item['target'])}
          — requested by {safe(item['actor'])} · {safe(item['created_at'])}</p>
          <p><strong>Reason</strong></p><p style="white-space:pre-wrap;overflow-wrap:anywhere">{safe(item['reason']) if item['reason'] else 'No reason provided.'}</p>
          <form method="post" action="{action('/admin/review')}">
          <input type="hidden" name="csrf" value="{safe(token)}">
          <input type="hidden" name="request_id" value="{item['id']}">
          <button class="button primary" name="decision" value="approve">Approve request</button>
          <button class="button" name="decision" value="reject">Reject request</button></form></article>''')
    review_section = '<section><h2>Requests awaiting your approval</h2>' + ''.join(review_rows) + '</section>' if review_rows else ''
    alert = f'<p class="account-alert" role="alert">{safe(message)}</p>' if message else ""
    return document("Administration", f'''
{header(account_menu(username, token))} {admin_navigation(tabs, "accounts", owner=owner)}
<main class="workspace accounts-workspace">
  <h1>Accounts</h1>
  {alert}
  {review_section}
  <form class="account-filters" method="get" action="/admin" role="search">
    <label class="account-search">Username<input type="search" name="q" value="{safe(filters.get('search', ''))}" maxlength="128" placeholder="Search accounts" autocomplete="off"></label>
    <label>Status<select name="status">{status_options}</select></label>
    <label>Role<select name="role">{role_options}</select></label>
    <button class="button primary" type="submit">Search</button>
    <a class="button" href="/admin">Clear</a>
  </form>
  <p class="account-results" role="status">{results}</p>
  <div class="admin-accounts">{''.join(rows) if rows else '<p class="account-empty">No matching accounts. Try another username or clear the filters.</p>'}</div>
  {pager}
</main>''')


class ServiceReadmeRenderer(mistune.HTMLRenderer):
    """Treat service documentation as untrusted text; never load embedded media."""

    def image(self, text, url, title=None):
        return f'<span class="store-image-alt">{text or "Image"}</span>'

    def link(self, text, url, title=None):
        from urllib.parse import urlsplit
        try:
            parts = urlsplit(url)
            allowed = (parts.scheme in {'http', 'https'} and parts.hostname
                       and not parts.username and not parts.password)
        except ValueError:
            allowed = False
        if not allowed:
            return text
        return f'<a href="{safe(url)}" target="_blank" rel="noopener noreferrer">{text}</a>'


def admin_service_readme(service, body, notice, installed, tabs, token, *, username):
    markdown = mistune.create_markdown(renderer=ServiceReadmeRenderer(escape=True),
                                      plugins=['table', 'strikethrough'])
    content = (f'<p class="store-readme-empty">{safe(notice)}</p>' if notice else markdown(body))
    html = document(service.name + ' guide', f'''
{header(account_menu(username, token))}{admin_navigation(tabs, "servicestore", owner=True)}
<main class="workspace store-reader">
  <a class="store-back" href="/admin/servicestore">← Service Store</a>
  <section class="store-reader-heading">
    <img class="store-logo" src="/static/servicestore/{safe(service.id)}.png" alt="" width="56" height="56">
    <div><span class="store-eyebrow">Service guide</span><h1>{safe(service.name)}</h1>
      <p>{safe(service.description)}</p></div>
    <span class="store-badge">{'Installed version' if installed else 'Built-in version'}</span>
  </section>
  <div class="store-reader-meta"><span>README.md</span><span>Images and relative links are shown as text.</span></div>
  <article class="store-readme">{content}</article>
  <a class="store-back" href="/admin/servicestore">← Back to services</a>
</main>''')
    return html.replace('</head>', '<link rel="stylesheet" href="/static/servicestore.css"></head>')


def admin_servicestore(state, installed, builtins, tabs, token, *, username, message="",
                       repositories=None, disabled=None, confirmation=None, confirmation_update=None, sources=None,
                       update_all=None, confirmation_all=False):
    from .servicestore import github_repository
    from urllib.parse import urlsplit
    repositories = repositories or {'repositories': [], 'trusted_github_accounts': []}
    disabled = disabled or set()
    sources = sources or {}
    checks = state.get('checks', {})
    update_all = update_all or dict(versions={}, digest='', untrusted=[])
    versions_field = safe(json.dumps(update_all['versions'], sort_keys=True))
    all_fields = (f'<input type="hidden" name="versions" value="{versions_field}">'
                  f'<input type="hidden" name="plan" value="{safe(update_all["digest"])}">')
    inactive = ' disabled' if state['busy'] or state.get('checking') or not state['can_install'] else ''
    all_disabled = inactive or (' disabled' if not update_all['versions'] else '')
    check_inactive = ' disabled' if state['busy'] or state.get('checking') else ''
    csrf = f'<input type="hidden" name="csrf" value="{safe(token)}">'
    alert = f'<p class="store-alert" role="alert">{safe(message)}</p>' if message else ''
    cards = []

    def update_details(service):
        check = checks.get(service.id, {})
        result = ''
        if check:
            message = check.get('message', 'Not checked')
            versions = (f'<span>Installed: <code>{safe(check["current"][:12])}</code> · Latest: <code>{safe(check["latest"][:12])}</code></span>'
                        if check.get('current') and check.get('latest') else '')
            result = f'<p class="store-update-status" role="status">{safe(message)}{versions}</p>'
        source = sources.get(service.id, {})
        kind = source.get('kind', 'builtin' if service.id in builtins else 'git')
        url = source.get('source', '') if kind == 'git' else ''
        builtin_option = (f'<option value="builtin"{" selected" if kind == "builtin" else ""}>Built-in</option>'
                          if service.id in builtins else '')
        if kind == 'zip':
            result += f'''<details class="store-update-source"><summary>Update from ZIP</summary>
              <p>Upload a new ZIP for this service. Service data and activation settings are preserved.
              Updating installs dependencies and restarts DodoStack.</p>
              <form method="post" action="/admin/servicestore/install" enctype="multipart/form-data">{csrf}
                <input type="hidden" name="source" value="zip">
                <input type="hidden" name="service" value="{safe(service.id)}">
                <label>Updated service ZIP<input type="file" name="archive" accept=".zip,application/zip" required></label>
                <label><input type="checkbox" name="confirm_code" value="yes" required>
                  I trust this ZIP source. Its code and dependency build steps run with the server's permissions.</label>
                <button class="button primary" type="submit"{inactive}>Update ZIP</button>
              </form></details>'''
        return result + f'''<details class="store-update-source"><summary>Update source</summary>
          <form method="post" action="/admin/servicestore/source">{csrf}
            <input type="hidden" name="service" value="{safe(service.id)}">
            <label>Source<select name="source">{builtin_option}<option value="git"{' selected' if kind == 'git' else ''}>Git repository</option></select></label>
            <label>Repository URL (Git only)<input type="url" name="repository" value="{safe(url)}" maxlength="2048" placeholder="https://github.com/owner/service.git"></label>
            <button class="button store-secondary" type="submit"{check_inactive}>Save source &amp; check</button>
          </form></details>'''

    def installed_action(service):
        enabled = service.id not in disabled
        check = checks.get(service.id, {})
        update = ''
        if check.get('status') == 'available':
            update_disabled = inactive
            update = f'''<form method="post" action="/admin/servicestore/update">{csrf}
              <input type="hidden" name="service" value="{safe(service.id)}">
              <input type="hidden" name="version" value="{safe(check.get('latest', ''))}">
              <button class="button primary" type="submit" aria-label="Update {safe(service.name)}"{update_disabled}>Update</button></form>'''
        return f'''<div class="store-card-actions">{update}<form method="post" action="/admin/servicestore/toggle">{csrf}
          <input type="hidden" name="service" value="{safe(service.id)}">
          <input type="hidden" name="enabled" value="{'no' if enabled else 'yes'}">
          <button class="button {'store-secondary' if enabled else 'primary'}" type="submit"{inactive}>{'Disable' if enabled else 'Enable'}</button>
        </form></div>'''

    def visibility(service):
        return f'''<details class="store-visibility"><summary><span>Visibility</span>
          <strong>{'Admins only' if service.admin_only else 'All members'}</strong></summary>
          <form method="post" action="/admin/servicestore/access">{csrf}
            <input type="hidden" name="service" value="{safe(service.id)}">
            <fieldset{inactive}><legend>Who can access {safe(service.name)}?</legend>
              <label class="store-audience"><input type="radio" name="admin_only" value="no"{' checked' if not service.admin_only else ''}>
                <span><strong>All members</strong><small>Everyone signed in to this workspace.</small></span></label>
              <label class="store-audience"><input type="radio" name="admin_only" value="yes"{' checked' if service.admin_only else ''}>
                <span><strong>Admins only</strong><small>Owners and administrators with this service's permission.</small></span></label>
            </fieldset><p class="store-access-note">Saving restarts the workspace to apply access changes.</p>
            <button class="button store-secondary" type="submit"{inactive}>Save visibility</button>
          </form></details>'''

    def remove_action(service):
        return f'''<details class="store-remove"><summary>Remove service</summary>
          <p>Deletes this service and all data inside its installation directory.
          Shared accounts, shared mail and configured external data remain.</p>
          <form method="post" action="/admin/servicestore/remove">{csrf}
            <input type="hidden" name="service" value="{safe(service.id)}">
            <label><input type="checkbox" name="confirm_delete" value="yes" required>
              I confirm permanent deletion of {safe(service.name)} and its local data.</label>
            <button class="button store-danger" type="submit"{inactive}>Delete service</button>
          </form></details>'''

    def local_card(service, builtin):
        present = service.id in installed
        has_update = present and checks.get(service.id, {}).get('status') == 'available'
        status = 'Disabled' if present and service.id in disabled else 'Installed' if present else 'Built-in'
        action = installed_action(service) if present else f'''<form method="post" action="/admin/servicestore/install">{csrf}
          <input type="hidden" name="source" value="builtin"><input type="hidden" name="service" value="{safe(service.id)}">
          <button class="button primary" type="submit"{inactive}>Install {safe(service.name)}</button></form>'''
        tags = ('builtin ' if builtin else 'community ') + ('installed ' if present else '') + ('updates' if has_update else '')
        return f'''<article class="store-card" tabindex="0" aria-label="{safe(service.name)}" data-store-tags="{tags}" data-store-search="{safe(service.name + ' ' + service.description)}">
          <div class="store-card-top"><img class="store-logo" src="/static/servicestore/{safe(service.id)}.png" alt="" width="56" height="56">
          <span class="store-badge {'store-badge-muted' if status == 'Disabled' else ''}">{status}</span></div>
          <h3>{safe(service.name)}</h3><p class="store-description">{safe(service.description)}</p>
          {'<span class="store-update-badge">Update available</span>' if has_update else ''}
          <div class="store-card-expand"><div class="store-card-content">
          <a class="store-readme-link" href="/admin/servicestore/readme?{safe(urlencode({'service': service.id}))}">Read guide <span aria-hidden="true">↗</span><span class="sr-only"> for {safe(service.name)}</span></a>
          {update_details(service) if present else ''}
          {visibility(service) if present else ''}
          <footer><span>{'By DodoStack' if builtin else 'Installed service'}</span>{action}</footer>
          {remove_action(service) if present else ''}</div></div></article>'''

    for service in builtins.values():
        cards.append(local_card(installed.get(service.id, service), True))
    for service in installed.values():
        if service.id not in builtins:
            cards.append(local_card(service, False))
    for url in repositories['repositories']:
        github = github_repository(url)
        parts = urlsplit(url)
        owner = github[0] if github else parts.hostname
        name = github[1] if github else parts.path.rstrip('/').split('/')[-1].removesuffix('.git')
        trusted = bool(github and owner.lower() in repositories['trusted_github_accounts'])
        badge = 'Trusted publisher' if trusted else 'Community'
        cards.append(f'''<article class="store-card" tabindex="0" aria-label="{safe(name)}" data-store-tags="community" data-store-search="{safe(name + ' ' + owner)}">
          <div class="store-card-top"><span class="store-git-icon" aria-hidden="true">↗</span><span class="store-badge {'store-badge-muted' if not trusted else ''}">{badge}</span></div>
          <h3>{safe(name)}</h3><p class="store-description">From {safe(owner)}. Add this service to your workspace from its Git repository.</p>
          <div class="store-card-expand"><div class="store-card-content">
          <a class="store-repository" href="{safe(url)}" target="_blank" rel="noopener noreferrer">View repository ↗</a>
          <footer><span>{safe(owner)}</span><form method="post" action="/admin/servicestore/install">{csrf}
          <input type="hidden" name="source" value="git"><input type="hidden" name="repository" value="{safe(url)}">
          <button class="button primary" type="submit"{inactive}>{'Install' if trusted else 'Review &amp; install'}</button></form></footer></div></div></article>''')
    warning = ''
    if confirmation:
        update_fields = (f'<input type="hidden" name="service" value="{safe(confirmation_update["service"])}">'
                         f'<input type="hidden" name="version" value="{safe(confirmation_update["version"])}">'
                         if confirmation_update else '')
        verb = 'updating' if confirmation_update else 'installing'
        warning = f'''<section class="store-warning" role="alert" id="publisher-warning">
          <span class="store-eyebrow">Review before {verb}</span><h2>This service may be unsafe</h2>
          <p>This repository is not from a trusted GitHub account in your catalog. Its code and dependencies
          can access this server and its data. Review the source and publisher before continuing.</p>
          <p class="store-url">{safe(confirmation)}</p>
          <form method="post" action="/admin/servicestore/{'update' if confirmation_update else 'install'}">{csrf}{update_fields}
            <input type="hidden" name="source" value="git"><input type="hidden" name="repository" value="{safe(confirmation)}">
            <label class="store-confirm"><input type="checkbox" name="confirm_untrusted" value="yes" required>
              I understand the risk and want to {'update from' if confirmation_update else 'install'} this repository.</label>
            <div class="store-warning-actions"><button class="button primary" type="submit"{inactive}>{'Update' if confirmation_update else 'Install'} anyway</button>
            <a class="button store-secondary" href="/admin/servicestore">Cancel</a></div>
          </form></section>'''
    if confirmation_all:
        publishers = ''.join(f'<li><strong>{safe(item["service"])}</strong>: {safe(item["repository"])}</li>'
                             for item in update_all['untrusted'])
        warning = f'''<section class="store-warning" role="alert" id="publisher-warning">
          <span class="store-eyebrow">Review before updating all</span><h2>Some services may be unsafe</h2>
          <p>These repositories are outside your trusted GitHub accounts list. Their updated code and dependencies
          can access this server and its data. Review each publisher before continuing.</p><ul class="store-url">{publishers}</ul>
          <form method="post" action="/admin/servicestore/update-all">{csrf}{all_fields}
            <label class="store-confirm"><input type="checkbox" name="confirm_untrusted" value="yes" required>
              I understand the risk and want to update all {len(update_all['versions'])} ready services.</label>
            <div class="store-warning-actions"><button class="button primary" type="submit"{all_disabled}>Update all anyway</button>
            <a class="button store-secondary" href="/admin/servicestore">Cancel</a></div>
          </form></section>'''
    unavailable = ('' if state['can_install'] else
        '<p class="store-alert">Start DodoStack with <code>python server.py</code> to enable installation.</p>')
    trusted_names = ', '.join(repositories['trusted_github_accounts']) or 'No trusted accounts configured'
    html = document('Service Store', f'''
{header(account_menu(username, token))} {admin_navigation(tabs, "servicestore", owner=True)}
<main class="workspace service-store">
  <section class="store-hero"><div><span class="store-eyebrow">DodoStack marketplace</span>
    <h1>Service Store</h1><p>Your workspace, your services. Discover something useful and make it your own.</p>
    <a class="store-hero-link" href="#install-from-git">Have a repository? Install from Git ↗</a></div>
    <div class="store-stat"><strong>{len(installed) - len(disabled.intersection(installed))}</strong><span>active services</span></div></section>
  {alert}{unavailable}{warning}
  <p class="store-status" role="status">{safe(state['message'])}</p>
  <div class="store-update-toolbar"><div><strong>Service updates</strong>
    <p>{'Checking service sources…' if state.get('checking') else 'Last checked (UTC): ' + safe(state.get('checked', 'Never'))}
    · Automatic checks every {state.get('check_interval', 3600) / 60:g} minutes</p></div>
    <div class="store-update-actions"><form method="post" action="/admin/servicestore/check">{csrf}
      <button class="button store-secondary" type="submit"{check_inactive}>Check for updates</button></form>
      <form method="post" action="/admin/servicestore/update-all">{csrf}{all_fields}
        <button class="button primary" type="submit"{all_disabled}>Update all</button></form>
      <span>{len(update_all['versions'])} ready to update</span></div></div>
  <section class="store-discover" aria-labelledby="store-discover-title">
    <div class="store-heading"><div><span class="store-eyebrow">Find your next service</span><h2 id="store-discover-title">Explore the collection</h2></div>
      <label class="store-search">Search services<input type="search" id="store-search" placeholder="Search services…" autocomplete="off"></label></div>
    <div class="store-filters" aria-label="Filter services">
      <button type="button" data-store-filter="all" aria-pressed="true">All services</button>
      <button type="button" data-store-filter="builtin" aria-pressed="false">Built-in services</button>
      <button type="button" data-store-filter="community" aria-pressed="false">Community</button>
      <button type="button" data-store-filter="installed" aria-pressed="false">Installed services</button>
      <button type="button" data-store-filter="updates" aria-pressed="false">Updates ({sum(check.get('status') == 'available' for key, check in checks.items() if key in installed)})</button></div>
    <div class="store-grid">{''.join(cards) or '<p>No services in this collection yet.</p>'}</div>
    <p id="store-empty" hidden>No services match your search.</p>
  </section>
  <section class="store-git-panel" id="install-from-git"><div><span class="store-eyebrow">Bring your own</span>
    <h2>Install from Git</h2><p>Paste an HTTPS clone URL from GitHub, GitLab, Codeberg or another Git host.
    Your services stay on this server. Installation includes dependencies and an automatic restart.</p>
    <p>Disable a service at any time to hide it and stop it running. Its files and data stay in place.</p></div>
    <form method="post" action="/admin/servicestore/install">{csrf}<input type="hidden" name="source" value="git">
      <label for="service-repository">Repository URL</label><input id="service-repository" type="url" name="repository"
        placeholder="https://github.com/owner/service.git" maxlength="2048" required>
      <button class="button primary" type="submit"{inactive}>Continue</button></form></section>
  <section class="store-git-panel" id="install-from-zip"><div><span class="store-eyebrow">Upload a service</span>
    <h2>Install from ZIP</h2><p>Upload a ZIP containing service.json at its root or inside one top-level folder.
    Maximum upload: 64 MiB; expanded files: 256 MiB. Local configuration and personal data are excluded.</p>
    <p>Installation includes dependencies and an automatic restart. Update ZIP installs by uploading a new ZIP, or choose a Git or built-in update source.</p></div>
    <form method="post" action="/admin/servicestore/install" enctype="multipart/form-data">{csrf}
      <input type="hidden" name="source" value="zip">
      <label for="service-archive">Service ZIP file</label>
      <input id="service-archive" type="file" name="archive" accept=".zip,application/zip" required>
      <label class="store-upload-confirm"><input type="checkbox" name="confirm_code" value="yes" required>
        I trust this ZIP source. Its code and dependency build steps run with the server's permissions.</label>
      <button class="button primary" type="submit"{inactive}>Install ZIP</button></form></section>
  <p class="store-trust-note">Trusted GitHub accounts: {safe(trusted_names)}. Trust is configured by the workspace owner.</p>
</main><script src="/static/servicestore.js" defer></script>''')
    return html.replace('</head>', '<link rel="stylesheet" href="/static/servicestore.css"></head>')


def admin_environment(editor, tabs, token, *, username, message='', can_save=False):
    options = ''.join(f'<option value="{safe(key)}"{" selected" if key == editor["target"] else ""}>{safe(name)}</option>'
                      for key, name in editor['targets'])
    example = (f'<details class="settings-card"><summary>Example configuration</summary><pre>{safe(editor["example"])}</pre></details>'
               if editor['example'] else '')
    disabled = '' if can_save else ' disabled'
    unavailable = '' if can_save else '<p class="settings-notice">Start DodoStack with python server.py to enable saving and automatic restart.</p>'
    notice = f'<p class="settings-notice" role="alert">{safe(message)}</p>' if message else ''
    html = document('Environment settings', f'''
{header(account_menu(username, token))}{admin_navigation(tabs, 'environment', owner=True)}
<main class="settings-page environment-page"><header class="settings-heading"><p class="settings-eyebrow">Workspace administration</p><h1>Environment settings</h1>
<p>Edit workspace and service configuration. Only approved owners can access these files.</p></header>
{notice}<div class="environment-layout"><aside class="settings-sidebar"><section class="settings-card"><h2>Choose configuration</h2>
<form method="get" action="/admin/environment">
  <label for="environment-target">Workspace or service</label>
  <select id="environment-target" name="target">{options}</select>
  <button class="button" type="submit">Open configuration</button>
</form><p class="settings-hint">Save your changes before opening another configuration. Disabled services are included.</p></section>
{example}<details class="settings-card"><summary>How settings are applied</summary>
<p>Changed files are saved before an automatic DodoStack restart. All services briefly show the maintenance page. Unchanged files do not trigger a restart.</p>
<p>Launch and workspace variables take priority over service files. Services share an environment; the first loaded value wins when service variable names overlap.</p>
<p>If you change the address, port or HTTPS settings, reopen DodoStack at its new address after saving. Changing data paths selects a different store; existing files are not moved.</p></details></aside>
<section class="settings-card environment-editor" aria-labelledby="editor-title"><div class="settings-card-heading"><div><h2 id="editor-title">{safe(editor['name'])}</h2><p class="settings-hint">.env · {'Existing configuration' if editor['exists'] else 'New file — created on save'}</p></div><span class="settings-badge">Owner only</span></div>
<p class="settings-hint">Values may contain passwords and keys. Keep them private.</p>
{unavailable}<form method="post" action="/admin/environment/save" autocomplete="off">
  <input type="hidden" name="csrf" value="{safe(token)}">
  <input type="hidden" name="target" value="{safe(editor['target'])}">
  <input type="hidden" name="revision" value="{safe(editor['revision'])}">
  <label for="environment-content">.env contents (KEY=value)</label>
  <textarea id="environment-content" name="content" rows="22" spellcheck="false" autocomplete="off" autocapitalize="off" autocorrect="off" wrap="off">\n{safe(editor['content'])}</textarea>
  <div class="settings-actions environment-actions"><button class="button primary" type="submit"{disabled}>Save and restart</button>
  <a class="button" href="/admin/environment?{safe(urlencode({'target': editor['target']}))}">Reload saved file</a>
  <span class="settings-hint">Saving changed values restarts all services.</span></div>
</form></section></div></main>''')
    return html.replace('</head>', '<link rel="stylesheet" href="/static/environment.css"></head>')


def admin_updates(state, tabs, token, *, username, message=""):
    disabled = ' disabled' if state["busy"] else ''
    install_disabled = (' disabled' if state["busy"] or not state["available"] or state["blocked"]
                        or not state["can_update"] else '')
    alert = f'<p role="alert">{safe(message)}</p>' if message else ''
    blocked = f'<p role="alert">{safe(state["blocked"])}</p>' if state["blocked"] else ''
    history = ''.join(f'<li><strong>{safe(row["subject"])}</strong><br><code>{safe(row["hash"][:12])}</code></li>' for row in state.get('commits', []))
    history = f'<section><h2>Incoming commits</h2><p>Up to 20 newest commits in this update.</p><ol class="update-commits">{history}</ol></section>' if history else ''
    return document("Updates", f"""
{header(account_menu(username, token))} {admin_navigation(tabs, "updates", owner=True)}
<main class="workspace">
  <h1>DodoStack updates</h1>
  <section class="service-detail">
    {alert}<p role="status">{safe(state["message"])}</p>{blocked}
    {'<p role="alert">' + safe(state['last_error']) + '</p>' if state.get('last_error') else ''}
    <dl class="update-versions"><dt>Current version</dt><dd><strong>{safe(state.get("current_subject") or "Commit title unavailable")}</strong><br><code>{safe(state["current"])}</code></dd>
    <dt>Latest version</dt><dd><strong>{safe(state.get("latest_subject") or "Not checked")}</strong><br><code>{safe(state["latest"] or 'Not checked')}</code></dd>
    <dt>Last check (UTC)</dt><dd>{safe(state["checked"])}</dd>
    <dt>Automatic check interval</dt><dd>{state["interval"]} seconds</dd></dl>
    <form method="post" action="/admin/updates/check">
      <input type="hidden" name="csrf" value="{safe(token)}">
      <button class="button" type="submit"{disabled}>Check for updates</button>
    </form>
    <p>Installing updates briefly makes all services unavailable. Visitors see a maintenance page
    until DodoStack restarts. Local code changes must be committed or moved first.</p>
    <form method="post" action="/admin/updates/install">
      <input type="hidden" name="csrf" value="{safe(token)}">
      <input type="hidden" name="version" value="{safe(state["latest"])}">
      <button class="button primary" type="submit"{install_disabled}>Install update and restart</button>
    </form>
    {history}
  </section>
</main>""").replace('</head>', '<link rel="stylesheet" href="/static/environment.css"></head>')


def profile_page(token, profile, message="", *, min_password_length=8, security_keys_html=""):
    alert = f'<p role="status">{safe(message)}</p>' if message else ""
    html = document("Profile settings", f"""
{header(account_menu(profile['username'], token))}
<main class="profile-settings">
  <h1>Profile settings</h1>
  {alert}
  <section class="auth-card">
    <h2>Profile picture</h2>
    <p>Shown in your shared account menu. JPEG, PNG or WebP, up to 800 KB.</p>
    <form method="post" action="/account/avatar" enctype="multipart/form-data">
      <input type="hidden" name="csrf" value="{safe(token)}">
      <label for="profile-picture">Choose a picture</label>
      <input id="profile-picture" name="picture" type="file" accept="image/jpeg,image/png,image/webp" required>
      <button class="button primary" type="submit">Upload picture</button>
    </form>
    <form method="post" action="/account/avatar">
      <input type="hidden" name="csrf" value="{safe(token)}">
      <button class="button" type="submit" name="remove" value="1">Remove picture</button>
    </form>
  </section>
  <section class="auth-card">
    <h2>Personal details</h2>
    <p>Username: <strong>{safe(profile['username'])}</strong><br>
    DodoMail address: <strong>{safe(profile['dmail_address'])}</strong></p>
    <p>Your shared account details. Service profiles are managed in each service.</p>
    <form method="post" action="/account/profile">
      <input type="hidden" name="csrf" value="{safe(token)}">
      <label for="real-name">Full name</label>
      <input id="real-name" name="real_name" autocomplete="name" maxlength="121" value="{safe(profile['real_name'])}" required>
      <label for="birth-date">Date of birth</label>
      <input id="birth-date" name="birth_date" type="date" autocomplete="bday" value="{safe(profile['birth_date'])}" required>
      <button class="button primary" type="submit">Save personal details</button>
    </form>
  </section>
  <section class="auth-card">
    <h2>Email address</h2>
    <form method="post" action="/account/email">
      <input type="hidden" name="csrf" value="{safe(token)}">
      <label for="email">Email address</label>
      <input id="email" name="email" type="email" autocomplete="email" maxlength="254" value="{safe(profile['email'] or '')}" required>
      <button class="button primary" type="submit">Save email</button>
    </form>
  </section>
  <section class="auth-card">
    <h2>Password</h2>
    <p>After changing your password, sign in again on your devices.</p>
    <form method="post" action="/account/password">
      <input type="hidden" name="csrf" value="{safe(token)}">
      <label for="current-password">Current password</label>
      <input id="current-password" type="password" name="current" autocomplete="current-password" required>
      <label for="new-password">New password</label>
      <input id="new-password" type="password" name="password" autocomplete="new-password" minlength="{min_password_length}" maxlength="255" required>
      <button class="button primary" type="submit">Change password</button>
    </form>
  </section>
{security_keys_html}
  <section class="auth-card">
    <h2>Delete account</h2>
    <p>Close your account and automatically delete your profile, sign-in credentials, messages,
    and account-associated data and files from every installed service, including disabled services.</p>
    <p>This cannot be undone. Save anything you want to keep first. DodoStack will restart to erase
    your data while services are stopped. If any installed service does not support deletion,
    the request is blocked until the operator updates it.</p>
    <p>Backups and copies already held by other people or external providers need separate handling
    by the operator. See <a href="/terms">Data Deletion in the terms</a> for retention and contact details.</p>
    <p>The last approved owner must first arrange another approved owner.</p>
    <details class="delete-account"><summary>Delete my account and data</summary>
      <form method="post" action="/account/delete">
        <input type="hidden" name="csrf" value="{safe(token)}">
        <label for="delete-password">Current password</label>
        <input id="delete-password" name="current" type="password" autocomplete="current-password" maxlength="255" required>
        <label><input type="checkbox" name="confirm_delete" value="yes" required> I understand that my account and all service data will be permanently deleted</label>
        <button class="button account-danger" type="submit">Permanently delete my account</button>
      </form>
    </details>
  </section>
</main>""")

    return html.replace('</head>', '<link rel="stylesheet" href="/static/passkeys.css"></head>')


def reset_request_page(submitted, token):
    if submitted:
        content = "<p>If this account exists, its reset request is now visible to a DodoStack administrator.</p>"
    else:
        content = f"""
<form action="/forgot-password" method="post">
  <input type="hidden" name="csrf" value="{safe(token)}">
  <label for="username">DodoStack username</label>
  <input id="username" name="username" autocomplete="username" maxlength="24" required>
  <button class="button primary" type="submit">Request reset</button>
</form>"""
    return document("Request a password reset", f"""
{header()}
<main class="auth-layout">
  <section class="auth-card">
    <h1>Request a password reset</h1>
    {content}
    <p><a href="/login">Back to sign in</a></p>
  </section>
</main>""")



def account_info_fields(account):
    fields = (("Username", "username"), ("Full name", "real_name"), ("Email", "email"),
              ("Birth date", "birth_date"), ("DodoMail address", "dmail_address"),
              ("Created", "created_at"), ("About", "about"))
    details = ''.join(f'<dt>{label}</dt><dd style="white-space:pre-wrap;overflow-wrap:anywhere">{safe(str(account[key])) or "—"}</dd>'
                      for label, key in fields)
    return details


def admin_account_info(account, token, *, username, tabs=None):
    details = account_info_fields(account)
    return document("Account info", f"""{header(account_menu(username, token))}
{admin_navigation(tabs or {}, "accounts", owner=True)}
<main class="workspace"><section class="service-detail"><h1>Info: {safe(account['username'])}</h1>
<dl>{details}</dl><a class="button" href="/admin">Back to accounts</a></section></main>""")


def pending_page(token, username, about="", message=""):
    return document("Approval pending", f"""
{header(account_menu(username, token))}
<main class="workspace">
  <section class="service-detail">
    <h1>Approval pending</h1>
    <p>A DodoStack administrator needs to approve your account before you can open the services.</p>
    <p>Tell the administrators about yourself and why you would like access.</p>
    {f'<p role="status">{safe(message)}</p>' if message else ''}
    <form method="post" action="/account/pending">
      <input type="hidden" name="csrf" value="{safe(token)}">
      <label for="about">About you (visible to account administrators and workspace owners)</label>
      <textarea id="about" name="about" rows="6" maxlength="4000" style="width:100%;box-sizing:border-box">{safe(about)}</textarea>
      <button class="button primary" type="submit">Save information</button>
    </form>
    <a class="button" href="/account/pending">Check approval status</a>
  </section>
</main>""")


def terms_agreement(version):
    return f"""<input type="hidden" name="terms_version" value="{safe(str(version))}">
<label class="terms-agreement"><input type="checkbox" name="accept_terms" value="yes" required>
<span>I have read and agree to the <a href="/terms" target="_blank" rel="noopener">Terms and Conditions</a>.</span></label>"""


def terms_markdown(body):
    return '<article class="terms-content">' + mistune.create_markdown(
        escape=True, plugins=["table", "strikethrough"])(body) + '</article>'


def terms_page(terms, token, *, accepting=False, admin=False, error="", tabs=None, username="", message="",
               preview=None, source_revision="", source_update=False):
    form = preview_html = update_choice = ""
    if accepting or admin:
        if admin:
            fields = f'''<input type="hidden" name="terms_version" value="{safe(str(terms['id']))}">
<input type="hidden" name="source_revision" value="{safe(source_revision)}">
<label for="terms-body">Terms (Markdown)</label>
<textarea id="terms-body" name="body" rows="30" maxlength="100000" required>{safe(terms['body'])}</textarea>
<p>Publishing changed terms requires every account, including yours, to accept again. Publishing also marks the bundled terms update as reviewed.</p>'''
            actions = '''<div class="terms-actions">
<button class="button primary" name="action" value="publish">Publish terms</button>
<button class="button" name="action" value="preview" formnovalidate formaction="/admin/terms#terms-preview">Preview</button>
<button class="button" type="submit" name="action" value="original" formnovalidate>Load original terms</button>
</div><p>Load original terms replaces the editor text with the version bundled with DodoStack. Preview and loading do not publish changes.</p>
<p>Before publishing, complete the Operator Information and Privacy Policy fields with this server's operator name, monitored contact, processing purposes, providers and retention periods. Explain how account deletion is completed in every installed service and in backups.</p>'''
            if source_update:
                update_choice = f'''<form method="post" class="terms-keep">
<input type="hidden" name="csrf" value="{safe(token)}">
<input type="hidden" name="source_revision" value="{safe(source_revision)}">
<p>Prefer your existing terms? Keep the published text and dismiss this update. Future bundled changes will be offered again.</p>
<button class="button" name="action" value="keep">Keep current terms</button></form>'''
            if preview is not None:
                preview_html = '<section class="terms-preview" id="terms-preview" aria-labelledby="terms-preview-heading"><h2 id="terms-preview-heading">Draft preview</h2><p>This is a preview. Changes have not been published.</p>' + terms_markdown(preview) + '</section>'
        else:
            fields = terms_agreement(terms['id'])
            actions = '<button class="button primary">Agree and continue</button>'
        form = f'<form method="post"><input type="hidden" name="csrf" value="{safe(token)}">{fields}{actions}</form>'
    notice = f'<p role="status">{safe(message)}</p>' if message else ""
    alert = f'<p role="alert">{safe(error)}</p>' if error else ''
    navigation = admin_navigation(tabs or {}, "terms", owner=True) if admin else ""
    page_header = header(account_menu(username, token)) if admin else header()
    acceptance = '''<section class="terms-accept-notice" aria-labelledby="terms-accept-heading">
<h2 id="terms-accept-heading">Your agreement is required</h2>
<p><strong>Please accept the current terms before continuing to DodoStack.</strong></p>
<p>Read the terms below, then select the agreement checkbox and choose Agree and continue.</p>
<a class="button" href="#terms-agreement">Go to agreement</a></section>''' if accepting else ''
    if accepting:
        form = '<div id="terms-agreement">' + form + '</div>'
    content = '' if admin else terms_markdown(terms['body'])
    return document("Terms and Conditions", page_header + navigation + f'''<main class="terms-page">
<h1>Terms and Conditions</h1><p>Version {safe(str(terms['id']))}</p>{alert}{notice}{acceptance}
{preview_html}{content}{form}{update_choice}<p><a href="/">DodoStack</a></p></main>''')
