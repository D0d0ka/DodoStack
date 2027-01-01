"""DodoStack main server: shared identity plus host-routed child services."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote_to_bytes, urlsplit, urlencode
from http.cookies import SimpleCookie
from contextlib import nullcontext
import argparse
import json
from ipaddress import IPv4Address
import logging
import os
import re
import secrets
import signal
import socket
import sqlite3
import ssl
import sys
from threading import BoundedSemaphore
from time import perf_counter, time, monotonic

# Keep the supervisor independent of service imports and their databases.
if __name__ == "__main__" and len(sys.argv) == 1 and "_DODO_WORKER_FD" not in os.environ:
    from dodo.runtime import supervise
    raise SystemExit(supervise(Path(__file__).resolve().parent))

# Report progress before importing frameworks or services, so an import stall
# does not leave the worker silent even when debug logging is disabled.
if __name__ == '__main__':
    from dodo.diagnostics import configure_logging
    from dodo.runtime import workspace_environment
    startup_environment = workspace_environment(Path(__file__).resolve().parent)
    configure_logging(startup_environment.get('DODO_DEBUG', 'false').strip().lower()
                      in {'true', '1', 'yes', 'on'}, root=Path(__file__).resolve().parent)
    logging.getLogger('dodo.server').info('Loading DodoStack application modules')

from dodo import federation, federation_ui
from dodo import security_keys
from dodo.account_deletion import AccountDeletion, process_pending
from dodo.notifications import PushNotifications
from dodo.auth import AccountStore, AuthRateLimit, Identity, can_admin, ADMIN_PERMISSIONS
from dodo import pages
from dodo.services import SERVICES
from dodo.diagnostics import configure_logging, request_id
from dodo.framework import Application, Response, cookie_name, redirect, request_from_handler, same_origin
from dodo.web import WebApplication, SharedProfile, Guest
from dodo.websocket import ConnectionPool, WebSocket, WebSocketClosed, authenticate, prepare_handshake
from dodo.updates import UpdateManager, UpdateError
from dodo.servicestore import ServiceStore, StoreError, UntrustedService, UntrustedUpdates, repository_url
from dodo.runtime import RESTART_EXIT, inherited_listener, maintenance_content, worker_listener, notify_ready
from dodo.service_startup import ServiceStartup
from dodo.environment import EnvironmentManager, EnvironmentError
from dodo.setup_wizard import SetupWizard
from dotenv import load_dotenv
from werkzeug.exceptions import BadRequest, HTTPException, Forbidden
from wsproto.events import AcceptConnection

BASE_DIR = Path(__file__).resolve().parent
LAUNCH_ENVIRONMENT = dict(os.environ)
load_dotenv(BASE_DIR / ".env")
PUSH_SUBJECT = os.environ.get('DODO_PUSH_SUBJECT', '')
DEBUG = os.environ.get("DODO_DEBUG", "false").strip().lower() in {"true", "1", "yes", "on"}
log = logging.getLogger("dodo.server")
if __name__ == "__main__":
    log.info("Starting DodoStack debug=%s", DEBUG)
PORT = int(os.environ.get("DODO_PORT", "8000"))
HTTPS = os.environ.get("DODO_HTTPS", "false").strip().lower()
if HTTPS not in {"true", "false", "1", "0", "yes", "no", "on", "off"}:
    raise SystemExit("DODO_HTTPS expects true or false.")
HTTPS = HTTPS in {"true", "1", "yes", "on"}
LOCALHOST_ENABLED = os.environ.get("DODO_LOCALHOST_ENABLED", "true").strip().lower()
if LOCALHOST_ENABLED not in {"true", "false", "1", "0", "yes", "no", "on", "off"}:
    raise SystemExit("DODO_LOCALHOST_ENABLED expects true or false.")
try:
    federation.configure_local_test(os.environ.get('DODO_FEDERATION_LOCAL_TEST', 'false'))
except federation.FederationError as error:
    raise SystemExit(str(error)) from None
LOCALHOST_ENABLED = LOCALHOST_ENABLED in {"true", "1", "yes", "on"}
PRIVATE = os.environ.get("DODO_PRIVATE", "false").strip().lower() in {"true", "1", "yes", "on"}
INSTANCE = BASE_DIR / "instance"
INSTANCE.mkdir(exist_ok=True)
secret_path = INSTANCE / "server.key"
if os.environ.get("DODO_SECRET_KEY"):
    secret = os.environ["DODO_SECRET_KEY"]
else:
    if not secret_path.exists():
        secret_path.write_text(secrets.token_hex(32), encoding="utf-8")
        secret_path.chmod(0o600)
    secret = secret_path.read_text(encoding="utf-8").strip()

accounts = AccountStore(
    INSTANCE / "accounts.sqlite3", secret,
    min_password_length=int(os.environ.get("DODO_MIN_PASSWORD_LENGTH", "8")),
)
# The old worker, including every service background writer, has exited before
# this worker is launched. Erase queued accounts before importing service apps.
if '_DODO_WORKER_FD' in os.environ:
    process_pending(BASE_DIR, accounts, dict(os.environ))
federation_rate_limit = AuthRateLimit(peer_limit=60, total_limit=240)
auth_rate_limit = AuthRateLimit()
security_key_begin_rate_limit = AuthRateLimit(peer_limit=20, total_limit=240)
security_key_finish_rate_limit = AuthRateLimit(peer_limit=20, total_limit=240)


def authentication_limiter(path):
    # A ceremony continuation must not spend another password attempt. Keep
    # password-verifying key management on the existing password work budget.
    if path == security_keys.PREFIX + 'begin':
        return security_key_begin_rate_limit
    if path in {security_keys.PREFIX + 'finish', security_keys.MANAGE + 'finish'}:
        return security_key_finish_rate_limit
    if path in {'/login', '/signup', '/forgot-password', '/account/password', '/account/delete',
                security_keys.MANAGE + 'begin', security_keys.MANAGE + 'mode',
                security_keys.MANAGE + 'remove', security_keys.MANAGE + 'rename'}:
        return auth_rate_limit
    return None


updates = UpdateManager(BASE_DIR, os.environ.get("SOURCE", ""),
                        int(os.environ.get("DODO_UPDATE_CHECK_SECONDS", "3600")))
servicestore = ServiceStore(BASE_DIR, updates)
environment = EnvironmentManager(BASE_DIR, updates, inherited=LAUNCH_ENVIRONMENT)
setup_wizard = SetupWizard(accounts, servicestore, os.environ)
workspace = Application("workspace", static_dir=BASE_DIR / "static")
BRAND_FILES = {"stack": BASE_DIR / "assets/server-icon.png",
               **{key: service.logo for key, service in SERVICES.items()}}
account_deletion = AccountDeletion(BASE_DIR, accounts, updates, dict(os.environ))


def workspace_static(request):
    if request.path.startswith('/static/servicestore/') and request.path.endswith('.png'):
        service_id = request.path.removeprefix('/static/servicestore/').removesuffix('.png')
        installed, builtins = servicestore.catalog()
        definition = installed.get(service_id) or builtins.get(service_id)
        if definition:
            return Response(definition.logo.read_bytes(), headers={'Content-Type': 'image/png'})
    name = request.path.removeprefix("/static/branding/").removesuffix(".png")
    logo = BRAND_FILES.get(name) if request.path.startswith("/static/branding/") else None
    if logo:
        return Response(logo.read_bytes(), headers={"Content-Type": "image/png"})
    return workspace.dispatch(request)


sys.path.insert(0, str(BASE_DIR))
service_startup = ServiceStartup(BASE_DIR)


def initialize_service(definition, action, phase):
    service_startup.begin(definition, phase)
    log.info('Starting service=%s phase=%s', definition.id, phase)
    try:
        result = action()
    except (Exception, SystemExit) as error:
        log.error('Service startup failed service=%s phase=%s type=%s',
                  definition.id, phase, type(error).__name__, exc_info=True)
        # Leave the checkpoint for the supervisor; the next worker starts clean.
        raise SystemExit(1) from None
    service_startup.clear()
    return result


def load_service(definition):
    # Services share this process. Launch/workspace values and variables loaded
    # by an earlier service keep their precedence (python-dotenv's default).
    load_dotenv(definition.directory / '.env')
    app = definition.load_app()
    if not isinstance(app, (Application, WebApplication)):
        raise ValueError('Entrypoint must expose an Application or WebApplication')
    if isinstance(app, WebApplication) and app.admin and not definition.admin_label:
        raise ValueError('admin_label is required for an administration tab')
    return app


service_apps = {}
for service_name, definition in SERVICES.items():
    started = perf_counter()
    app = initialize_service(definition, lambda: load_service(definition), 'import')
    service_apps[service_name] = app
    log.debug("Loaded service=%s entrypoint=%s duration_ms=%.2f", service_name, definition.entrypoint,
              (perf_counter() - started) * 1000)


# Publish search capabilities only after every active application has loaded.
for loaded_app in service_apps.values():
    if not isinstance(loaded_app, WebApplication):
        continue
    loaded_app.state['linked_media'] = {
        key: candidate.linked_media for key, candidate in service_apps.items()
        if callable(getattr(candidate, 'linked_media', None))
    }
    loaded_app.state['catalog_search'] = {
        key: candidate.catalog_search for key, candidate in service_apps.items()
        if callable(getattr(candidate, 'catalog_search', None))
    }


admin_tabs = {
    key: (app.admin.label, f"/admin/{key}{app.admin.entry}")
    for key, app in service_apps.items() if isinstance(app, WebApplication) and app.admin
    and not (SERVICES[key].parent_id and app is service_apps.get(SERVICES[key].parent_id))
}


def valid_hostname(host):
    return len(host) <= 253 and all(
        re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
        for label in host.split(".")
    )


def host_routes(config, *, port=PORT, https=HTTPS, localhost_enabled=LOCALHOST_ENABLED):
    local_hosts = ("localhost", "127.0.0.1", "0.0.0.0")
    workspace_addresses = {"localhost": ("localhost", port, https)} if localhost_enabled else {}
    for entry in config.lower().split(","):
        if not entry.strip():
            continue
        address, _, domain = (part.strip() for part in entry.partition("="))
        public_https = address.startswith("https://")
        if public_https:
            address = address.removeprefix("https://")
        host, separator, browser_port = address.partition(":")
        host = host.rstrip(".")
        domain = domain.rstrip(".")
        domain = domain or host
        if separator and (not re.fullmatch(r"[0-9]{1,5}", browser_port) or not 1 <= int(browser_port) <= 65535):
            raise ValueError(f"Invalid HTTP port in DODO_WORKSPACE_HOSTS: {address}")
        if not valid_hostname(host) or not valid_hostname(domain):
            raise ValueError("DODO_WORKSPACE_HOSTS expects [https://]host[:port][=service-domain]")
        try:
            IPv4Address(host)
        except ValueError:
            if host.split(".")[-1].isdigit():
                raise ValueError(f"Invalid DODO_WORKSPACE_HOSTS address: {host}")
        if domain.split(".")[-1].isdigit():
            raise ValueError(f"Set a DNS service domain for {host} using {host}=example.home.arpa")
        if host in local_hosts or domain in local_hosts or host in workspace_addresses:
            raise ValueError(f"Duplicate or reserved DodoStack workspace hostname: {host}")
        if domain.endswith(".trycloudflare.com") and host != domain:
            raise ValueError("A Quick Tunnel hostname must be configured as its own workspace.")
        # Cloudflare always presents Quick Tunnel URLs to browsers over HTTPS.
        public_https = public_https or host.endswith(".trycloudflare.com")
        default_port = 443 if public_https else port
        workspace_addresses[host] = (domain, int(browser_port) if separator else default_port, https or public_https)

    # Register each service domain as a workspace with the same browser-facing port.
    for domain, port, secure in tuple(workspace_addresses.values()):
        address = (domain, port, secure)
        if workspace_addresses.setdefault(domain, address) != address:
            raise ValueError(f"Conflicting DodoStack workspace settings for service domain: {domain}")

    routes = {host: None for host in workspace_addresses}
    for host, (domain, port, secure) in workspace_addresses.items():
        quick_tunnel = domain.endswith(".trycloudflare.com")
        services = {} if quick_tunnel else {
            name: f"{name}.{domain}" for name in SERVICES
        }
        identity = Identity(accounts, services, port, private=PRIVATE, workspace_host=host, secure=secure)
        identity.admin_tabs = admin_tabs
        identity.setup_wizard = setup_wizard
        routes[host] = (identity, None)
        if host != domain:
            continue
        for name, address in identity.services.items():
            if address in routes or not valid_hostname(address):
                raise ValueError(f"Duplicate or invalid DodoStack service hostname: {address}")
            routes[address] = (identity, name)
    if localhost_enabled:
        for host in local_hosts[1:]:
            routes[host] = routes["localhost"]
    return routes


HOST_ROUTES = host_routes(os.environ.get("DODO_WORKSPACE_HOSTS", ""))


def push_identity(service, origin):
    for identity, routed_service in HOST_ROUTES.values():
        if routed_service == service and identity.service_url(service).rstrip('/') == origin:
            return identity
    return None


notifications = PushNotifications(accounts, push_identity, subject=PUSH_SUBJECT)
for loaded_app in service_apps.values():
    if isinstance(loaded_app, WebApplication):
        loaded_app.state['notifications'] = notifications

# Optional host integration for administrative development tools. Applications
# must not import server.py (which initializes shared accounts and listeners).
bound_apps = set()
for service_id, loaded_app in service_apps.items():
    parent_id = SERVICES[service_id].parent_id
    if parent_id and loaded_app is service_apps.get(parent_id):
        continue
    if id(loaded_app) in bound_apps:
        continue
    bound_apps.add(id(loaded_app))
    bind_host = getattr(loaded_app, 'bind_host', None)
    if callable(bind_host):
        initialize_service(SERVICES[service_id],
            lambda: bind_host(root=BASE_DIR, updates=updates, accounts=accounts, service_id=service_id,
                              install_source=servicestore.start_local_source), 'bind')
environment.validate = lambda env: host_routes(env.get('DODO_WORKSPACE_HOSTS', ''),
    port=int(env.get('DODO_PORT', '8000')), https=env.get('DODO_HTTPS', 'false').strip().lower() in {'true', '1', 'yes', 'on'},
    localhost_enabled=env.get('DODO_LOCALHOST_ENABLED', 'true').strip().lower() in {'true', '1', 'yes', 'on'})
CONTROL_PATHS = {
    '/admin/setup-wizard', '/admin/setup-wizard/step', '/admin/setup-wizard/install',
    "/admin/connections",
    "/admin", "/admin/role", "/admin/password", "/admin/approve", "/admin/pending",
    "/admin/terms", "/admin/info", "/admin/review", "/admin/delete", "/account/password", "/account/email", "/account/profile",
    '/account/avatar', '/account/delete',
    "/admin/updates", "/admin/updates/check", "/admin/updates/install",
    "/admin/servicestore", "/admin/servicestore/install",
    "/admin/servicestore/toggle", "/admin/servicestore/maintenance",
    "/admin/servicestore/access",
    "/admin/servicestore/readme",
    "/admin/servicestore/remove",
    "/admin/servicestore/check", "/admin/servicestore/source",
    "/admin/servicestore/update",
    "/admin/servicestore/update-all",
    "/admin/environment", "/admin/environment/save", "/admin/environment/maintenance",
}


def store_feedback(request, identity, user, *, message='', confirmation=None, confirmation_update=None, confirmation_all=None):
    value = accounts.issue(dict(aud='servicestore-feedback', sub=user['id'], exp=int(time()) + 300,
                                message=message, confirmation=confirmation, confirmation_update=confirmation_update,
                                confirmation_all=confirmation_all))
    if len(value) > 3800:
        value = accounts.issue(dict(aud='servicestore-feedback', sub=user['id'], exp=int(time()) + 300,
                                    message='Use a shorter repository URL to display its confirmation.'))
    request.set_cookie(cookie_name('dodo_store_feedback', identity.secure), value, max_age=300)
    return redirect('/admin/servicestore')


def control_panel(request, identity):
    user = identity.main_user(request)
    path = request.path
    admin = path.startswith("/admin")
    if not user:
        return redirect("/login")
    if destination := identity.account_destination(user):
        return redirect(destination)
    if admin and not user["is_admin"]:
        return Response.text("Administrator access required.", 403)
    if path == '/admin/connections':
        return federation_ui.controls(request, identity, user)
    if path.startswith('/admin/setup-wizard'):
        return setup_wizard.controls(request, identity, user)
    if path.startswith('/admin/environment'):
        if not user['is_owner']:
            return Response.text('Owner access required.', 403)
        target = request.value('target', 'stack')
        destination = '/admin/environment?' + urlencode({'target': target})
        if path != '/admin/environment' and request.method in {'GET', 'HEAD'}:
            return redirect(destination)
        allowed = {'POST'} if path == '/admin/environment/save' else {'GET', 'HEAD'}
        if request.method not in allowed:
            return Response(b'', 405, {'Allow': ', '.join(sorted(allowed))})
        token = identity.form_token(request)
        message = environment.message()
        status = 200
        if request.method == 'POST':
            if not identity.valid_form(request, token):
                return pages.error_response(403, detail='Invalid security token. Return to Environment settings and try again.',
                                            workspace_url=identity.workspace_url)
            try:
                if any(len(request.form.get(key, [])) != 1 for key in ('target', 'content', 'revision')):
                    raise EnvironmentError('Submit the complete configuration form once.')
                changed = environment.start_save(target, request.value('content'), request.value('revision'))
                return redirect('/admin/environment/maintenance?' + urlencode({'target': target})
                                if changed else destination)
            except EnvironmentError as error:
                message, status = str(error), 400
        try:
            editor = environment.editor(target)
        except EnvironmentError as error:
            return pages.error_response(400, detail=str(error), workspace_url=identity.workspace_url)
        if request.method == 'POST':
            editor['content'] = request.value('content')
            editor['revision'] = request.value('revision')
        response = Response.html(pages.admin_environment(editor, identity.allowed_admin_tabs(user), token,
            username=user['username'], message=message, can_save=bool(updates.restart)), status)
        response.headers.update({'Cache-Control': 'no-store', 'Referrer-Policy': 'strict-origin',
                                 'X-Frame-Options': 'DENY'})
        return response
    if path.startswith("/admin/servicestore"):
        if not user["is_owner"]:
            return Response.text("Owner access required.", 403)
        if path == '/admin/servicestore/readme':
            if request.method not in {'GET', 'HEAD'}:
                return Response(b'', 405, {'Allow': 'GET, HEAD'})
            try:
                service, body, notice, installed = servicestore.readme(request.value('service'))
            except StoreError:
                return Response.text('Service not found.', 404)
            response = Response.html(pages.admin_service_readme(service, body, notice, installed,
                identity.allowed_admin_tabs(user), identity.form_token(request), username=user['username']))
            response.headers.update({'Cache-Control': 'no-store', 'Referrer-Policy': 'strict-origin',
                                     'X-Frame-Options': 'DENY'})
            return response
        if path != '/admin/servicestore' and request.method in {'GET', 'HEAD'}:
            return redirect('/admin/servicestore')
        if path == '/admin/servicestore/maintenance':
            return Response(b'', 405, {'Allow': 'GET, HEAD'})
        allowed = {"GET", "HEAD"} if path == "/admin/servicestore" else {"POST"}
        if request.method not in allowed:
            return Response(b"", 405, {"Allow": ", ".join(sorted(allowed))})
        token = identity.form_token(request)
        message = ""
        confirmation = None
        confirmation_update = None
        confirmation_all = None
        feedback_cookie = cookie_name('dodo_store_feedback', identity.secure)
        if request.cookies.get(feedback_cookie):
            feedback = accounts.read_claims(request.cookies[feedback_cookie], 'servicestore-feedback')
            request.delete_cookie(feedback_cookie)
            if feedback and feedback.get('sub') == user['id'] and request.method in {'GET', 'HEAD'}:
                message = feedback.get('message', '')
                confirmation = feedback.get('confirmation')
                confirmation_update = feedback.get('confirmation_update')
                confirmation_all = feedback.get('confirmation_all')
        if request.method == "POST":
            if not identity.valid_form(request, token):
                return Response.html(pages.document('Invalid security token',
                    pages.header(pages.account_menu(user['username'], token)) +
                    pages.admin_navigation(identity.allowed_admin_tabs(user), 'servicestore', owner=True) +
                    '''<main class="workspace">
                    <h1>Invalid security token</h1><p>Open Service Store and submit the form again.</p>
                    <a class="button" href="/admin/servicestore">Return to Service Store</a></main>'''), 403)
            try:
                if path == '/admin/servicestore/check':
                    servicestore.start_check()
                    return redirect('/admin/servicestore')
                elif path == '/admin/servicestore/source':
                    servicestore.set_source(request.value('service'), request.value('source'), request.value('repository'))
                    return redirect('/admin/servicestore')
                elif path == '/admin/servicestore/toggle':
                    if request.value('enabled') not in {'yes', 'no'}:
                        raise StoreError('Choose enable or disable.')
                    servicestore.start_activation(request.value('service'), request.value('enabled') == 'yes')
                elif path == '/admin/servicestore/access':
                    if request.value('admin_only') not in {'yes', 'no'}:
                        raise StoreError('Choose admins only or all members.')
                    servicestore.start_activation(request.value('service'), request.value('admin_only') == 'yes',
                                                  setting='admin_only')
                elif path == '/admin/servicestore/remove':
                    servicestore.start_remove(request.value('service'),
                                              confirmed=request.value('confirm_delete') == 'yes')
                elif path == '/admin/servicestore/update':
                    servicestore.start_update(request.value('service'), request.value('version'),
                                              confirmed=request.value('confirm_untrusted') == 'yes')
                elif path == '/admin/servicestore/update-all':
                    try:
                        versions = json.loads(request.value('versions'))
                    except (ValueError, TypeError):
                        raise StoreError('Review the available updates before choosing Update all.') from None
                    servicestore.start_update_all(versions, request.value('plan'),
                                                  confirmed=request.value('confirm_untrusted') == 'yes')
                elif path == '/admin/servicestore/install' and request.value('source') == 'zip':
                    servicestore.start_upload(request.files.get('archive'),
                                              confirmed=request.value('confirm_code') == 'yes',
                                              service_id=request.value('service') or None)
                else:
                    servicestore.start_install(request.value("source"), request.value("repository")
                                               if request.value("source") == "git" else request.value("service"),
                                               confirmed=request.value('confirm_untrusted') == 'yes')
                return redirect("/admin/servicestore/maintenance")
            except UntrustedUpdates as error:
                return store_feedback(request, identity, user, confirmation_all=error.plan)
            except UntrustedService as error:
                confirmation = error.repository or repository_url(request.value('repository'))
                confirmation_update = (dict(service=error.service, version=error.revision) if error.service else None)
                return store_feedback(request, identity, user, confirmation=confirmation, confirmation_update=confirmation_update)
            except StoreError as error:
                return store_feedback(request, identity, user, message=str(error))
        installed, builtins = servicestore.catalog()
        try:
            repositories = servicestore.repository_catalog()
        except StoreError as error:
            message = str(error)
            repositories = {'repositories': [], 'trusted_github_accounts': []}
        state = servicestore.snapshot()
        try:
            sources = servicestore.installations()
        except StoreError as error:
            sources = {}
            message = str(error)
        try:
            update_all = servicestore.update_all_plan()
        except StoreError as error:
            update_all = dict(versions={}, digest='', untrusted=[])
            message = str(error)
        if confirmation_all and confirmation_all != update_all['digest']:
            confirmation_all = None
            message = 'The available update selection changed. Review it and try Update all again.'
        response = Response.html(pages.admin_servicestore(state, installed, builtins,
            identity.allowed_admin_tabs(user), token, username=user["username"], message=message,
            repositories=repositories, disabled=servicestore.disabled(), confirmation=confirmation,
            confirmation_update=confirmation_update, sources=sources, update_all=update_all,
            confirmation_all=bool(confirmation_all)))
        response.headers["Cache-Control"] = "no-store"
        if (state["busy"] or state['checking']) and not confirmation and not confirmation_all:
            response.headers["Refresh"] = "3; url=/admin/servicestore"
        return response
    if path.startswith("/admin/updates"):
        if not user["is_owner"]:
            return Response.text("Owner access required.", 403)
        if path != "/admin/updates" and request.method != "POST":
            return Response(b"", 405, {"Allow": "POST"})
        if path == "/admin/updates" and request.method not in {"GET", "HEAD"}:
            return Response(b"", 405, {"Allow": "GET, HEAD"})
        token = identity.form_token(request)
        message = ""
        if request.method == "POST":
            if not identity.valid_form(request, token):
                return Response.text("Invalid security token.", 403)
            try:
                if path == "/admin/updates/check":
                    updates.start_check()
                else:
                    updates.start_update(request.value("version"))
                return redirect("/admin/updates")
            except UpdateError as error:
                message = str(error)
        response = Response.html(pages.admin_updates(updates.snapshot(), identity.allowed_admin_tabs(user),
                                                     token, username=user["username"], message=message))
        response.headers["Cache-Control"] = "no-store"
        if updates.snapshot()["busy"]:
            response.headers["Refresh"] = "3"
        return response
    if admin and path == "/admin" and not can_admin(user, "accounts"):
        tabs = identity.allowed_admin_tabs(user)
        return redirect(next(iter(tabs.values()))[1]) if tabs else Response.text("No administration permissions assigned.", 403)
    if admin and path in {"/admin/role", "/admin/terms", "/admin/info", "/admin/review", "/admin/delete"} and not user["is_owner"]:
        return Response.text("Owner access required.", 403)
    if admin and path != "/admin/role" and not can_admin(user, "accounts"):
        return Response.text("Account administration permission required.", 403)
    if path == "/admin/info":
        if request.method not in {"GET", "HEAD"}:
            return Response(b"", 405, {"Allow": "GET, HEAD"})
        account_id = request.query.get("account_id", [""])[0]
        if not re.fullmatch(r"[0-9]{1,19}", account_id) or not 0 < int(account_id) < 2**63:
            return Response.text("Account not found.", 404)
        account = accounts.admin_account_info(user["id"], int(account_id))
        if not account:
            return Response.text("Account not found.", 404)
        response = Response.html(pages.admin_account_info(account, identity.form_token(request),
            username=user["username"], tabs=identity.allowed_admin_tabs(user)))
        response.headers.update({"Cache-Control": "no-store", "Referrer-Policy": "strict-origin"})
        return response
    if path == "/admin/terms":
        return identity.terms_page(request, user, admin=True)
    token = identity.form_token(request)
    message = ""
    # Read list state only from the URL: the role-edit form also posts "role".
    account_filters = dict(search=request.query.get("q", [""])[0].strip()[:128],
                           status=request.query.get("status", [""])[0],
                           role=request.query.get("role", [""])[0])
    account_page = request.query.get('page', ['1'])[0][:18]
    if account_filters['status'] not in {'pending', 'approved', 'reset'}:
        account_filters['status'] = ''
    if account_filters['role'] not in {'owner', 'admin', 'member'}:
        account_filters['role'] = ''
    account_query = {key: value for key, value in {
        'q': account_filters['search'], 'status': account_filters['status'],
        'role': account_filters['role'], 'page': account_page,
    }.items() if value}
    account_return = '/admin?' + urlencode(account_query)
    if path in {"/admin/pending", "/admin/delete", "/admin/review"} and request.method != "POST":
        return Response(b"", 405, {"Allow": "POST"})
    if path.startswith("/account/") and request.method not in {"GET", "HEAD", "POST"}:
        return Response(b"", 405, {"Allow": "GET, HEAD, POST"})
    if path in {"/account/email", "/account/password"} and request.method in {"GET", "HEAD"}:
        return redirect("/account/profile")
    if path in {'/account/avatar', '/account/delete'} and request.method != 'POST':
        return Response(b'', 405, {'Allow': 'POST'})
    if request.method == "POST":
        if not identity.valid_form(request, token):
            return Response.text("Invalid security token.", 403)
        try:
            if path == '/account/delete':
                account_deletion.start(user['id'], user['id'], current=request.value('current'),
                                       confirmed=request.value('confirm_delete') == 'yes')
                request.delete_cookie(identity.main_session)
                request.delete_cookie(identity.form_session)
                response = Response.html(pages.document('Account deletion queued', '''<main class="auth-shell">
                  <h1>Account deletion queued</h1>
                  <p>Your account is closed and existing sessions have been revoked. DodoStack is restarting
                  to automatically erase your account and data from every installed service.</p>
                  <p>Deletion is complete only after every service succeeds. If a service cannot finish,
                  your account stays closed and the operator must fix the problem so deletion can retry.</p>
                  <p>Contact the operator about backup retention or copies held by external recipients.</p></main>'''))
                response.headers.update({'Cache-Control': 'no-store', 'Referrer-Policy': 'strict-origin',
                                         'Clear-Site-Data': '"cache", "cookies", "storage"'})
                return response
            if path == '/account/avatar':
                picture = request.files.get('picture')
                if request.value('remove') == '1':
                    accounts.set_avatar(user['id'], None)
                elif picture:
                    from dodo.avatars import MAX_BYTES
                    accounts.set_avatar(user['id'], picture.stream.read(MAX_BYTES + 1))
                else:
                    raise ValueError('Choose a JPEG, PNG or WebP picture.')
                return redirect('/account/profile?saved=avatar')
            if path == "/account/profile":
                accounts.set_profile(user["id"], request.value("real_name"), request.value("birth_date"))
                return redirect("/account/profile?saved=profile")
            if path == "/account/email":
                accounts.set_email(user["id"], request.value("email"))
                return redirect("/account/profile?saved=email")
            if path == "/admin/review":
                request_id = request.value("request_id")
                if not re.fullmatch(r"[0-9]{1,18}", request_id):
                    raise ValueError("Invalid request.")
                accounts.review_account_action(user["id"], int(request_id), request.value("decision"))
                return redirect(account_return)
            if path == "/admin/approve":
                accounts.manage_account(user["id"], request.value("username"))
                return redirect(account_return)
            if path in {"/admin/pending", "/admin/delete"}:
                account_id = request.form.get("account_id", [""])[0]
                if not re.fullmatch(r"[0-9]{1,19}", account_id) or not 0 < int(account_id) < 2**63:
                    raise ValueError("Unknown DodoStack account.")
                if path == '/admin/delete':
                    account_deletion.start(user['id'], int(account_id),
                        confirmed=request.value('confirm_delete') == 'yes')
                    return redirect(account_return)
                result = accounts.restrict_account(user["id"], int(account_id), delete=False, reason=request.value("reason"))
                return redirect(account_return + ('&requested=1' if result == 'requested' else ''))
            if path == "/admin/role":
                accounts.set_role(user["id"], request.value("username"), request.value("role"),
                                  request.form.get("permissions", []))
                return redirect(account_return)
            if path == "/admin/password":
                result = accounts.manage_account(user["id"], request.value("username"), password=request.value("password"), reason=request.value("reason"))
                return redirect(account_return + ('&requested=1' if result == 'requested' else ''))
            if path == "/account/password":
                if not accounts.authenticate(user["username"], request.value("current")):
                    raise ValueError("The current password is incorrect.")
                accounts.reset_password(user["username"], request.value("password"))
                return redirect("/login")
        except ValueError as error:
            message = str(error)
        except PermissionError:
            return Response.text("Administrator access required.", 403)
        except sqlite3.IntegrityError:
            message = "That email is already in use."
    if admin:
        account_rows, pagination = accounts.account_page(**account_filters, page=account_page)
        info = accounts.admin_account_infos(user['id'], [row['id'] for row in account_rows]) if user['is_owner'] else {}
        reviews = accounts.account_action_requests(user['id']) if user['is_owner'] else []
        if not message and request.query.get('requested') == ['1']:
            message = 'Request sent to workspace owners for approval. The account has not changed.'
        response = Response.html(pages.admin_accounts(account_rows, identity.allowed_admin_tabs(user), token, message,
                                                      owner=user["is_owner"], permissions=ADMIN_PERMISSIONS, info=info, reviews=reviews,
                                                      username=user["username"],
                                                      filters=account_filters, pagination=pagination,
                                                      min_password_length=accounts.min_password_length))
    else:
        if not message:
            message = {"profile": "Personal details saved.", "email": "Email address saved.", "avatar": "Profile picture saved."}.get(request.value("saved"), "")
        response = Response.html(pages.profile_page(token, accounts.profile(user["id"]), message,
                                                     min_password_length=accounts.min_password_length,
                                                     security_keys_html=security_keys.settings(identity, user, token)))
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "strict-origin"
    return response


class DodoHandler(BaseHTTPRequestHandler):
    server_version = "DodoStack"
    sys_version = ""

    def dispatch(self):
        self.run_request(self.route_request)

    def interactive_access(self):
        job = updates.interactive_job
        if not updates.maintenance or not job:
            return False
        service, account_id, _ = job
        try:
            target = urlsplit(self.path)
            host = self.headers.get('Host', '').lower().partition(':')[0].rstrip('.')
            route = HOST_ROUTES.get(host)
            if not route or route[1] is not None:
                return False
            if not (target.path.startswith(f'/admin/{service}/')
                    or (self.command in {'GET', 'HEAD'} and target.path in {
                        '/static/account-menu.css', '/static/admin-navigation.css'})):
                return False
            identity = route[0]
            cookies = SimpleCookie(self.headers.get('Cookie', ''))
            session = cookies.get(identity.main_session)
            user = identity.session_user(session.value if session else None, 'server')
            return job if (user and user['id'] == account_id and can_admin(user, service)
                           and not identity.account_destination(user)) else False
        except (ValueError, KeyError):
            return False

    def run_request(self, handler):
        token = request_id.set(secrets.token_hex(8))
        self.status = None
        self.headers_sent = False
        self.workspace_url = ""
        self.secure = HTTPS
        self.service = None
        self.api = False
        self.route_name = "http"
        started = perf_counter()
        try:
            with updates.request_slot(interactive=self.interactive_access()) as allowed:
                if allowed:
                    handler()
                else:
                    self.api = (self.path.split("?", 1)[0].startswith("/api")
                                or "application/json" in self.headers.get("Accept", "").lower()
                                or self.headers.get("X-Requested-With", "").lower() == "xmlhttprequest")
                    body, headers = maintenance_content(self.api)
                    if self.command in {"GET", "HEAD"} and not self.api:
                        headers["Refresh"] = "5"
                    self.close_connection = True
                    headers["Connection"] = "close"
                    self.send_result(Response(body, 503, headers))
        except (BrokenPipeError, ConnectionResetError, TimeoutError) as error:
            log.debug("Client connection interrupted type=%s", type(error).__name__)
            self.close_connection = True
        except HTTPException as error:
            if self.headers_sent:
                self.close_connection = True
                log.exception("HTTP error after response started")
            else:
                if error.code and error.code >= 500:
                    log.exception("HTTP server error status=%s type=%s", error.code, type(error).__name__)
                else:
                    log.debug("HTTP error status=%s type=%s", error.code, type(error).__name__)
                self.close_connection = True
                try:
                    self.send_failure(error.code)
                except (BrokenPipeError, ConnectionResetError, TimeoutError):
                    log.debug("Client disconnected before the error response")
        except Exception:
            log.exception("Request failed route=%s", self.route_name)
            self.close_connection = True
            if not self.headers_sent:
                try:
                    self.send_failure(500)
                except (BrokenPipeError, ConnectionResetError, TimeoutError):
                    log.debug("Client disconnected before the error response")
        finally:
            level = logging.ERROR if self.status and self.status >= 500 else logging.INFO
            log.log(level, "Response route=%s status=%s duration_ms=%.2f", self.route_name,
                    self.status, (perf_counter() - started) * 1000)
            request_id.reset(token)

    def route_request(self):
        try:
            target = urlsplit(self.path)
        except ValueError as error:
            raise BadRequest() from error
        if not target.path.startswith("/") and target.path != "*":
            raise BadRequest()
        host = self.headers.get("Host", "localhost").lower()
        length = self.headers.get("Content-Length", "0").strip()
        if (self.headers.get("Transfer-Encoding") is not None
                or len(self.headers.get_all("Content-Length", [])) > 1
                or len(self.headers.get_all("Host", [])) > 1
                or not re.fullmatch(r"[0-9]{1,20}", length)
                or not re.fullmatch(r"[a-z0-9.-]+(?::[0-9]{1,5})?", host)):
            raise BadRequest()
        hostname = host.partition(":")[0].rstrip(".")
        self.api = (target.path.startswith("/api/") or target.path == "/api"
                    or self.headers.get('Upgrade', '').lower() == 'websocket'
                    or "application/json" in self.headers.get("Accept", "").lower()
                    or self.headers.get("X-Requested-With", "").lower() == "xmlhttprequest")
        route = HOST_ROUTES.get(hostname)
        log.debug("Request method=%r host=%s client=%s query_present=%s",
                  self.command, hostname if route else "<unregistered>",
                  self.client_address[0], bool(target.query))
        if route is None:
            self.route_name = "unknown_host"
            # Serve the generic error page's assets even for unregistered hosts.
            if self.command in {"GET", "HEAD"} and target.path in {"/static/workspace.css", "/static/branding/stack.png"}:
                return self.send_result(workspace_static(request_from_handler(self)))
            return self.send_failure(404, title="Unknown DodoStack service",
                                     detail="This hostname is not registered as a DodoStack service.")
        identity, service = route
        self.workspace_url = identity.workspace_url if service else ""
        self.secure = identity.secure
        self.service = service
        self.route_name = service or "workspace"
        host_port = host.partition(":")[2]
        default_port = "443" if identity.secure else "80"
        origin_host = hostname if not host_port or host_port == default_port else f"{hostname}:{host_port}"
        if not same_origin(self.command, self.headers, f"{identity.scheme}://{origin_host}"):
            log.debug("Rejected browser request with a mismatched origin")
            return self.send_failure(403, detail="This form must be submitted from the configured DodoStack address.")
        log.debug("Routed request service=%s content_length=%s", self.route_name, length)
        main = service is None
        if accounts.needs_start_code():
            signup_request = main and target.path in {'/signup', '/signup/address'}
            signup_resource = main and self.command in {'GET', 'HEAD'} and (
                target.path.startswith('/static/') or target.path == '/terms')
            if not signup_request and not signup_resource:
                # The body has not been consumed. Do not reuse this connection
                # for a redirected POST or an attempted upgraded connection.
                self.close_connection = True
                return self.send_result(redirect(identity.workspace_url + '/signup' if service else '/signup'))
        if self.command in {"GET", "HEAD"} and target.path == "/static/account-menu.css":
            return self.send_result(workspace_static(request_from_handler(self)))
        key_endpoint = target.path in {
            security_keys.PREFIX + action for action in ('begin', 'finish')
        } | {security_keys.MANAGE + action for action in ('begin', 'finish', 'mode', 'remove', 'rename')}
        if main and key_endpoint:
            # Fixed route names identify key failures without logging supplied
            # paths, query strings, usernames or credentials.
            self.route_name = 'workspace' + target.path
        limiter = authentication_limiter(target.path) if main and self.command == 'POST' else None
        if limiter is not None:
            delay = limiter.retry_after(self.client_address[0])
            if delay:
                log.warning("Authentication rate limit reached")
                if key_endpoint:
                    response = security_keys.json_response({
                        'error': f'Too many attempts. Try again in {delay} seconds.',
                        'retry_after': delay}, 429)
                else:
                    response = pages.error_response(429, detail="Wait a minute and try again.",
                                                    workspace_url=self.workspace_url, api=self.api)
                response.headers["Retry-After"] = str(delay)
                return self.send_result(response)
        if main and target.path == federation.PATH:
            self.close_connection = True
            self.api = True
            if self.command != 'POST':
                return self.send_result(Response(b'', 405, {'Allow': 'POST'}))
            if (not federation.workspace_transport_allowed(identity, self.client_address[0], host)
                    or 'dodomail' not in service_apps):
                return self.send_result(Response.text('Unavailable', 403))
            delay = federation_rate_limit.retry_after(self.client_address[0])
            if delay or int(length) > federation.MAX_WIRE:
                self.close_connection = True
                return self.send_result(Response(b'', 429 if delay else 413,
                    {'Connection': 'close', 'Retry-After': str(delay or 60)}))
            if (self.headers.get('Content-Type', '') != 'application/x-www-form-urlencoded'
                    or target.query or self.headers.get('Cookie') or self.headers.get('Origin')):
                return self.send_result(Response.text('Invalid transport request', 400))
            incoming = request_from_handler(self)
            status = federation.receive(accounts, incoming.form, incoming.headers.get('authorization',''),
                federation.workspace_authority(identity))
            return self.send_result(Response(b'{"ok":true}' if status == 200 else b'{"ok":false}',status,
                {'Content-Type':'application/json', 'Cache-Control':'no-store', 'Retry-After':'60'}))
        app = service_apps.get(service)
        parts = target.path.split("/", 3)
        if main and len(parts) >= 3 and parts[1] == "admin" and parts[2] in identity.admin_tabs:
            service = parts[2]
            self.route_name = f"admin/{service}"
            self.api = self.api or (len(parts) == 4 and parts[3].startswith("api/"))
            cookies = SimpleCookie(self.headers.get("Cookie", ""))
            session = cookies.get(identity.main_session)
            user = identity.session_user(session.value if session else None, "server")
            if not user:
                log.debug("Admin gate requires a session")
                response = (Response.text("Sign in with an approved account.", 401)
                            if self.headers.get('Upgrade', '').lower() == 'websocket' else redirect("/login"))
            elif destination := identity.account_destination(user):
                log.debug("Admin gate requires account approval")
                response = redirect(destination)
            elif not can_admin(user, service):
                log.debug("Admin gate denied a non-admin account")
                response = Response.text("Administrator access required.", 403)
            elif len(parts) == 3 or not parts[3]:
                response = redirect(identity.admin_tabs[service][1])
            else:
                return self.serve_web(service_apps[service], service, "/" + parts[3], target, user, identity, admin=True)
            return self.send_result(response)
        if service and not target.path.startswith("/_auth/"):
            cookies = SimpleCookie(self.headers.get("Cookie", ""))
            session = cookies.get(identity.service_session)
            user = identity.get_service_user(service, session.value if session else None)
            log.debug("Service gate service=%s authenticated=%s", service, bool(user))
            if user and not identity.can_access_service(service, user):
                return self.send_failure(403, detail='Administrator access required.')
            auth_pages = {"/login", "/signup", "/register", "/forgot-password"}
            if not user and not (self.command in {"GET", "HEAD"} and target.path.rstrip("/") in auth_pages):
                if self.command not in {"GET", "HEAD"} or self.api:
                    return self.send_result(Response.text("Sign in with an approved account.", 401))
                request = request_from_handler(self)
                request.secure = identity.secure
                response = identity.authorize_redirect(service, request)
                return self.send_result(response, request.response_cookies)
            if isinstance(app, WebApplication):
                return self.serve_web(app, service, target.path, target, user, identity)
        request = request_from_handler(self)
        try:
            request.secure = identity.secure
            if main:
                known_path = request.path in CONTROL_PATHS | {"/", "/login", "/signup", "/logout",
                             "/forgot-password", "/auth/authorize", "/signup/address", "/account/pending"}
                endpoint = "static" if request.path.startswith("/static/") else "<unmatched>"
                log.debug("Workspace endpoint=%s", request.path if known_path else endpoint)
                if request.path.startswith("/static/"):
                    response = workspace_static(request)
                elif request.path in CONTROL_PATHS:
                    response = control_panel(request, identity)
                else:
                    response = identity.handle_main(request, api=self.api)
            elif service:
                response = identity.handle_service(service, request)
                if response is None:
                    response = app.dispatch(request, auth=identity) if isinstance(app, Application) else Response.text("Not found", 404)
            self.send_result(response, request.response_cookies)
        finally:
            if request.files:
                for _, uploads in request.files.lists():
                    for upload in uploads:
                        upload.close()

    do_GET = do_HEAD = do_POST = do_PUT = do_PATCH = do_DELETE = do_OPTIONS = dispatch

    def serve_web(self, app, service, path, target, user, identity, *, admin=False):
        def decode(value):
            return unquote_to_bytes(value).decode("latin1")

        environ = {
            "REQUEST_METHOD": self.command, "SCRIPT_NAME": "",
            "PATH_INFO": decode(target.path), "QUERY_STRING": target.query,
            "SERVER_NAME": self.server.server_name, "SERVER_PORT": str(self.server.server_port),
            "SERVER_PROTOCOL": self.request_version, "REMOTE_ADDR": self.client_address[0],
            "wsgi.version": (1, 0), "wsgi.url_scheme": identity.scheme,
            "wsgi.input": self.rfile, "wsgi.errors": sys.stderr,
            "wsgi.multithread": True, "wsgi.multiprocess": False, "wsgi.run_once": False,
        }
        def serve_socket(incoming, view, limits, allowed):
            host = self.headers['Host'].lower()
            default_port = '443' if identity.secure else '80'
            if host.endswith(':' + default_port):
                host = host.rsplit(':', 1)[0]
            handshake = prepare_handshake(self, f'{identity.scheme}://{host}')
            session = incoming.cookies.get(identity.main_session if admin else identity.service_session, '')
            checked = [0.0]
            def checkpoint():
                if updates.maintenance or updates.stopped.is_set():
                    return 1012
                now = monotonic()
                if now - checked[0] >= 1:
                    refreshed = identity.session_user(session, 'server' if admin else service)
                    if (not refreshed or refreshed['id'] != user['id'] or identity.account_destination(refreshed)
                            or not identity.can_access_service(service, refreshed)
                            or (app.is_admin_endpoint(incoming.endpoint) and not can_admin(refreshed, service))):
                        return 1008
                    incoming.shared_user = refreshed
                    incoming.profile = (app.profile_loader(refreshed) or Guest()) if app.profile_loader else SharedProfile(
                        refreshed['id'], refreshed['username'], can_admin(refreshed, service))
                    if not incoming.profile.is_authenticated or not incoming.profile.is_active or not allowed():
                        return 1008
                    checked[0] = now
                return None
            with self.server.websockets.slot(service, user['id']):
                if checkpoint():
                    raise Forbidden()
                # HTTP's buffered reader may already hold a pipelined first
                # frame. Drain it once without blocking, then use raw socket
                # reads. select()/bounded recv avoid poisoned timed-out buffers.
                self.connection.setblocking(False)
                try:
                    prefix = self.rfile.read1(16384)
                except (BlockingIOError, ssl.SSLWantReadError):
                    prefix = b''
                finally:
                    self.connection.settimeout(1)
                self.connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                headers = [(b'cache-control', b'no-store'), (b'x-content-type-options', b'nosniff'),
                           (b'referrer-policy', b'strict-origin'), (b'x-frame-options', b'DENY'),
                           (b'x-request-id', request_id.get().encode('ascii'))]
                if identity.secure:
                    headers.append((b'strict-transport-security', b'max-age=86400'))
                data = handshake.send(AcceptConnection(extra_headers=headers))
                self.close_connection = True
                self.status, self.headers_sent = 101, True
                self.connection.sendall(data)
                ws = WebSocket(self.connection, handshake.connection, checkpoint=checkpoint, prefix=prefix, **limits)
                try:
                    authenticate(ws, incoming.ui.get('csrf'))
                    ws.send_json({'type': 'ready'})
                    view(ws)
                except WebSocketClosed:
                    pass
                except Exception:
                    app.logger.exception('WebSocket handler failed endpoint=%s', incoming.endpoint)
                    ws.close(1011)
                finally:
                    ws.close()
                    ws._finish_close()
        environ['dodo.websocket'] = serve_socket
        for key, value in self.headers.items():
            # WSGI normalizes dashes to underscores. Ignore aliases that could override trusted headers.
            if "_" not in key:
                key = key.upper().replace("-", "_")
                environ[key if key in {"CONTENT_TYPE", "CONTENT_LENGTH"} else "HTTP_" + key] = value

        def start_response(status, headers):
            self.send_response(int(status.split()[0]))
            for key, value in headers:
                if key.lower() not in {"x-request-id", "x-content-type-options"}:
                    self.send_header(key, value)
            self.end_headers()
            return self.wfile.write

        chunks = app.serve(environ, start_response, path=unquote_to_bytes(path).decode("utf-8", "replace"),
                           identity=identity, user=user, service=service, admin=admin, api=self.api)
        try:
            for chunk in chunks:
                if self.command != "HEAD":
                    self.wfile.write(chunk)
        finally:
            if hasattr(chunks, "close"):
                chunks.close()

    def send_failure(self, status, **kwargs):
        self._headers_buffer = []
        self.send_result(pages.error_response(status, workspace_url=self.workspace_url,
                                              service=self.service, api=self.api, **kwargs))

    def send_result(self, response, cookies=()):
        if response.status >= 400 and response.headers.get("Content-Type", "").startswith("text/plain"):
            detail = response.body.decode("utf-8") if response.status < 500 else None
            if detail == "Not found":
                detail = None
            error = pages.error_response(response.status, detail=detail, workspace_url=self.workspace_url,
                                         service=self.service, api=self.api)
            response.headers.update(error.headers)
            response.body = error.body
        self.send_response(response.status)
        for key, value in response.headers.items():
            if key.lower() == "set-cookie":
                for cookie in value.split("\n"):
                    self.send_header("Set-Cookie", cookie)
            else:
                self.send_header(key, value)
        for cookie in cookies:
            self.send_header("Set-Cookie", cookie)
        self.send_header("Content-Length", str(len(response.body)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(response.body)

    def end_headers(self):
        self.send_header("X-Request-ID", request_id.get())
        self.send_header("X-Content-Type-Options", "nosniff")
        if not any(line.lower().startswith(b"referrer-policy:") for line in getattr(self, "_headers_buffer", ())):
            self.send_header("Referrer-Policy", "strict-origin")
        if not any(line.lower().startswith(b"x-frame-options:") for line in getattr(self, "_headers_buffer", ())):
            self.send_header("X-Frame-Options", "DENY")
        if self.secure:
            self.send_header("Strict-Transport-Security", "max-age=86400")
        self.headers_sent = True
        super().end_headers()

    def send_error(self, code, message=None, explain=None):
        self.close_connection = True
        # A malformed request can fail before a protocol version is recognized.
        if self.request_version == self.default_request_version:
            self.request_version = "HTTP/1.0"
        self.run_request(lambda: self.send_failure(code))

    def log_request(self, code="-", size="-"):
        self.status = int(code)

    def log_error(self, fmt, *args):
        # The base handler includes raw protocol input in some messages.
        log.debug("HTTP connection error client=%s", self.client_address[0])


class DodoServer(ThreadingHTTPServer):
    request_queue_size = 64

    def handle_error(self, request, client_address):
        # socketserver catches handler failures itself, including disconnects
        # while reading the request line, before run_request() is reached.
        error = sys.exc_info()[1]
        if isinstance(error, (BrokenPipeError, ConnectionResetError, TimeoutError)):
            log.debug("Client connection interrupted type=%s", type(error).__name__)
        else:
            log.exception("Unhandled HTTP connection error")

    def __init__(self, address, tls):
        self.tls = tls
        self.slots = BoundedSemaphore(64)
        self.websockets = ConnectionPool()
        descriptor = os.environ.get("_DODO_WORKER_FD") if __name__ == "__main__" else None
        super().__init__(address, DodoHandler, bind_and_activate=descriptor is None)
        if descriptor is not None:
            inherited_listener(self, worker_listener())

    def process_request(self, request, address):
        if not self.slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, address)
        except BaseException:
            self.slots.release()
            raise

    def process_request_thread(self, request, address):
        try:
            request.settimeout(15)
            if self.tls:
                request = self.tls.wrap_socket(request, server_side=True)
            super().process_request_thread(request, address)
        except OSError:
            self.shutdown_request(request)
            log.debug("Connection closed before request handling")
        finally:
            self.slots.release()


def tls_context():
    if not HTTPS:
        return None
    certificate = os.environ.get("DODO_TLS_CERT_FILE", "").strip()
    private_key = os.environ.get("DODO_TLS_KEY_FILE", "").strip()
    if not certificate or not private_key:
        raise SystemExit("DODO_HTTPS=true requires DODO_TLS_CERT_FILE and DODO_TLS_KEY_FILE.")
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.set_alpn_protocols(["http/1.1"])
    try:
        context.load_cert_chain(BASE_DIR / certificate, BASE_DIR / private_key, password="")
    except (OSError, ValueError) as error:
        raise SystemExit(f"Could not load the configured DodoStack TLS certificate and key ({type(error).__name__}).") from None
    return context


def main():
    parser = argparse.ArgumentParser(description="Run or configure DodoStack")
    commands = parser.add_subparsers(dest="command")
    role = commands.add_parser("set-admin", help="Set an admin role (the first administrator becomes owner)")
    role.add_argument("username")
    role.add_argument("--remove", action="store_true")
    owner = commands.add_parser("set-owner", help="Set an existing shared account's owner role")
    owner.add_argument("username")
    service_commands = {}
    for service_id, definition in SERVICES.items():
        for command, settings in definition.commands.items():
            commands.add_parser(command, help=settings["help"])
            service_commands[command] = (service_id, definition, settings["handler"])
    args = parser.parse_args()
    if args.command in service_commands:
        service_id, definition, handler = service_commands[args.command]
        app = service_apps[service_id]
        with app.app_context() if isinstance(app, WebApplication) else nullcontext():
            result = definition.import_target(handler)()
        if result is not None:
            print(result)
        return
    if args.command in {"set-admin", "set-owner"}:
        try:
            if args.command == "set-owner":
                accounts.set_owner(args.username)
            else:
                accounts.set_admin(args.username, not args.remove)
            account = next(account for account in accounts.list_accounts()
                           if account["username"].lower() == args.username.lower())
            role_name = "owner" if account["is_owner"] else "administrator" if account["is_admin"] else "member"
            print(f"{args.username}: {role_name}")
        except ValueError as error:
            parser.error(str(error))
        return
    server = DodoServer((os.environ.get("DODO_HOST", "127.0.0.1"), PORT), tls_context())
    restarting = False

    def restart():
        nonlocal restarting
        restarting = True
        server.shutdown()

    notifications.start()

    # Only the supervised entrypoint can restart while retaining the listener.
    updates.start(restart if "_DODO_WORKER_FD" in os.environ else None)
    from dodo.certificates import CertificateRenewal
    CertificateRenewal(BASE_DIR, updates, os.environ).start()
    servicestore.start()
    for host, (identity, service) in HOST_ROUTES.items():
        if service is None and host == identity.workspace_host:
            print(f"DodoStack is running at {identity.workspace_url}")
            for name in identity.services:
                print(f"  {name.title()}: {identity.service_url(name)}")
    previous_interrupt = signal.getsignal(signal.SIGINT)
    try:
        notify_ready()
        server.serve_forever()
    except KeyboardInterrupt:
        # The supervisor may forward the terminal's interrupt a second time.
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        print("\nExiting DodoStack...", flush=True)
    finally:
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        try:
            updates.stopped.set()
            try:
                notifications.stop()
            finally:
                server.server_close()
        finally:
            signal.signal(signal.SIGINT, previous_interrupt)
    return RESTART_EXIT if restarting else 0


if __name__ == "__main__":
    raise SystemExit(main())
