"""Update checks use local temporary Git repositories, never the live checkout."""
import http.client
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from urllib.parse import urlencode

from dodo.updates import UpdateError, UpdateManager, source_url
from dodo.runtime import MaintenanceHandler, MaintenanceServer


class UpdateTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="dodo-updates-")
        self.addCleanup(self.temp.cleanup)
        base = Path(self.temp.name)
        self.remote = base / "remote"
        self.local = base / "local"
        self.remote.mkdir()
        self.git(self.remote, "init", "-b", "main")
        self.git(self.remote, "config", "user.name", "Fixture")
        self.git(self.remote, "config", "user.email", "fixture@example.invalid")
        (self.remote / ".gitignore").write_text(".env\n.venv/\ninstance/\n")
        (self.remote / "version.py").write_text("VERSION = 1\n")
        (self.remote / "requirements.txt").write_text("# fixture\n")
        self.commit("initial")
        self.git(base, "clone", str(self.remote), str(self.local))
        self.old = self.git(self.local, "rev-parse", "HEAD")
        self.manager = UpdateManager(self.local, "https://example.invalid/repo.git")
        self.source = patch("dodo.updates.source_url", return_value=str(self.remote))
        self.source.start()
        self.addCleanup(self.source.stop)
        self.manager.restart = lambda: None
        self.pip_commands = []
        real_run = self.manager.run
        def run_without_packages(args, **kwargs):
            if args[:3] == [sys.executable, '-m', 'pip']:
                self.pip_commands.append(args)
                self.assertTrue(self.manager.maintenance)
                return subprocess.CompletedProcess(args, 0, stdout='', stderr='')
            return real_run(args, **kwargs)
        runner = patch.object(self.manager, 'run', side_effect=run_without_packages)
        runner.start()
        self.addCleanup(runner.stop)

    def git(self, root, *args):
        return subprocess.check_output(["git", *args], cwd=root, stderr=subprocess.PIPE, text=True).strip()

    def commit(self, message):
        self.git(self.remote, "add", "--all")
        self.git(self.remote, "commit", "-m", message)
        return self.git(self.remote, "rev-parse", "HEAD")

    def advance(self, source="VERSION = 2\n"):
        (self.remote / "version.py").write_text(source)
        return self.commit("new version")

    def apply(self, target):
        self.manager.operation.acquire()
        self.manager.apply(target)

    def test_check_does_not_change_checkout_and_logs_versions(self):
        target = self.advance()
        with self.assertLogs("dodo.updates", level="INFO") as logs:
            self.manager.check()
        state = self.manager.snapshot()
        self.assertEqual(state["current"], self.old)
        self.assertEqual(state["latest"], target)
        self.assertTrue(state["available"])
        self.assertEqual(state["current_subject"], "initial")
        self.assertEqual(state["latest_subject"], "new version")
        self.assertEqual(state["commits"], [dict(hash=target, subject="new version")])
        self.assertNotEqual(state["checked"], "Never")
        self.assertEqual(self.git(self.local, "rev-parse", "HEAD"), self.old)
        self.assertIn(self.old, " ".join(logs.output))
        self.assertIn(target, " ".join(logs.output))

    def test_commit_titles_are_escaped_and_cleared_on_failed_check(self):
        from dodo.pages import admin_updates
        (self.remote / 'version.py').write_text('VERSION = 3')
        self.commit('<script>commit title</script>')
        self.manager.check()
        html = admin_updates(self.manager.snapshot(), {}, 'csrf', username='owner')
        self.assertNotIn('<script>', html)
        self.assertIn('&lt;script&gt;commit title&lt;/script&gt;', html)
        self.assertIn('Incoming commits', html)
        with patch.object(self.manager, 'local_version', side_effect=UpdateError('Unavailable')):
            self.manager.check()
        state = self.manager.snapshot()
        self.assertEqual(state['latest_subject'], '')
        self.assertEqual(state['commits'], [])

    def test_clean_update_preserves_local_data_and_restarts_in_maintenance(self):
        target = self.advance()
        (self.local / ".env").write_text("SECRET=fixture")
        (self.local / "instance").mkdir()
        (self.local / "instance" / "account.db").write_bytes(b"local data")
        called = []
        self.manager.restart = lambda: called.append(self.manager.maintenance)
        self.apply(target)
        self.assertEqual(called, [True])
        self.assertEqual(self.pip_commands, [[sys.executable, '-m', 'pip', 'install', '--upgrade',
                                              '--disable-pip-version-check', 'pip']])
        self.assertEqual(self.git(self.local, "rev-parse", "HEAD"), target)
        self.assertEqual((self.local / ".env").read_text(), "SECRET=fixture")
        self.assertEqual((self.local / "instance" / "account.db").read_bytes(), b"local data")

    def test_dirty_and_untracked_checkout_refused(self):
        target = self.advance()
        for name in ("version.py", "local-only.py"):
            with self.subTest(name=name):
                path = self.local / name
                original = path.read_text() if path.exists() else None
                path.write_text("LOCAL = True\n")
                self.apply(target)
                self.assertEqual(self.git(self.local, "rev-parse", "HEAD"), self.old)
                self.assertEqual(path.read_text(), "LOCAL = True\n")
                self.assertFalse(self.manager.maintenance)
                self.assertIn("Local changes", self.manager.snapshot()["message"])
                self.assertEqual(self.pip_commands, [])
                if original is None:
                    path.unlink()
                else:
                    path.write_text(original)

    def test_divergence_and_stale_review_refused(self):
        target = self.advance()
        newer = self.advance("VERSION = 3\n")
        self.apply(target)
        self.assertIn("version changed", self.manager.snapshot()["message"])
        self.assertEqual(self.git(self.local, "rev-parse", "HEAD"), self.old)
        self.git(self.local, "config", "user.name", "Fixture")
        self.git(self.local, "config", "user.email", "fixture@example.invalid")
        (self.local / "extra.py").write_text("EXTRA = True\n")
        self.git(self.local, "add", "extra.py")
        self.git(self.local, "commit", "-m", "local commit")
        self.apply(newer)
        self.assertIn("diverged", self.manager.snapshot()["message"])
        self.assertTrue((self.local / "extra.py").exists())

    def test_invalid_source_and_protected_paths_refused(self):
        target = self.advance("this is invalid Python syntax !\n")
        self.apply(target)
        self.assertIn("invalid Python", self.manager.snapshot()["message"])
        (self.remote / "version.py").write_text("VERSION = 2\n")
        (self.remote / ".env").write_text("REMOTE=must-not-overwrite")
        self.git(self.remote, "add", "--force", ".env")
        target = self.commit("protected path")
        self.apply(target)
        self.assertIn("protected", self.manager.snapshot()["message"])
        self.assertFalse((self.local / ".env").exists())

    def test_dependency_failure_rolls_back_source(self):
        (self.remote / "requirements.txt").write_text("fixture-missing-package==0\n")
        target = self.advance()
        original = self.manager.run
        def run(args, **kwargs):
            if args[0] == sys.executable:
                self.assertTrue(self.manager.maintenance)
                if "--upgrade" in args:
                    return original(args, **kwargs)
                raise UpdateError("Dependency installation failed.")
            return original(args, **kwargs)
        with patch.object(self.manager, "run", side_effect=run):
            self.apply(target)
        self.assertEqual(self.git(self.local, "rev-parse", "HEAD"), self.old)
        self.assertTrue(self.manager.maintenance)
        self.assertIn("restarting the previous installation", self.manager.snapshot()["message"])
        self.assertIn("previous DodoStack update failed", UpdateManager(self.local).snapshot()["last_error"])

    def test_pip_upgrade_failure_restores_source_and_restarts(self):
        target = self.advance()
        original = self.manager.run
        restarts = []
        def run(args, **kwargs):
            if args[:3] == [sys.executable, '-m', 'pip']:
                self.assertIn('--upgrade', args)
                self.assertTrue(self.manager.maintenance)
                raise UpdateError('Pip upgrade failed.')
            return original(args, **kwargs)
        def restart():
            self.assertTrue(self.manager.maintenance)
            self.assertEqual(self.git(self.local, 'rev-parse', 'HEAD'), self.old)
            restarts.append(True)
        self.manager.restart = restart
        with patch.object(self.manager, 'run', side_effect=run):
            self.apply(target)
        self.assertEqual(restarts, [True])
        self.assertFalse(self.manager.operation.locked())
        self.assertIn('restarting the previous installation', self.manager.snapshot()['message'])

    def test_pip_upgrade_precedes_changed_requirements(self):
        (self.remote / 'requirements.txt').write_text('# changed requirements\n')
        target = self.advance()
        self.apply(target)
        self.assertEqual(self.git(self.local, 'rev-parse', 'HEAD'), target)
        self.assertEqual([command[3:] for command in self.pip_commands], [
            ['install', '--upgrade', '--disable-pip-version-check', 'pip'],
            ['install', '--dry-run', '--disable-pip-version-check', '-r', 'requirements.txt'],
            ['install', '--disable-pip-version-check', '-r', 'requirements.txt']])

    def test_partial_dependency_failure_restarts_restored_checkout(self):
        (self.remote / 'requirements.txt').write_text('fixture-package==0\n')
        target = self.advance()
        original = self.manager.run
        restarts = []
        def run(args, **kwargs):
            if args[0] == sys.executable:
                if '--dry-run' in args or '--upgrade' in args:
                    return original(args, **kwargs)
                raise UpdateError('Dependency installation failed.')
            return original(args, **kwargs)
        def restart():
            self.assertTrue(self.manager.maintenance)
            self.assertEqual(self.git(self.local, 'rev-parse', 'HEAD'), self.old)
            restarts.append(True)
        self.manager.restart = restart
        with patch.object(self.manager, 'run', side_effect=run):
            self.apply(target)
        self.assertEqual(restarts, [True])
        self.assertFalse(self.manager.operation.locked())
        fresh = UpdateManager(self.local)
        self.assertFalse(fresh.maintenance)
        self.assertIn('previous DodoStack update failed', fresh.snapshot()['last_error'])

    def test_failed_restart_keeps_committed_source_and_reports_failure(self):
        target = self.advance()
        with patch.object(self.manager, 'restart', side_effect=RuntimeError('private restart error')):
            self.apply(target)
        self.assertEqual(self.git(self.local, 'rev-parse', 'HEAD'), target)
        self.assertTrue(self.manager.maintenance)
        self.assertIn('manually', self.manager.snapshot()['message'])
        self.assertNotIn('private restart error', self.manager.snapshot()['message'])
        self.assertFalse(self.manager.operation.locked())

    def test_network_failure_is_safe_and_does_not_leave_stale_install(self):
        self.advance()
        self.manager.check()
        self.assertTrue(self.manager.snapshot()["available"])
        with patch.object(self.manager, "git", side_effect=UpdateError("Repository is unavailable.")):
            self.manager.check()
        state = self.manager.snapshot()
        self.assertFalse(state["available"])
        self.assertFalse(state["busy"])
        self.assertEqual(state["latest"], "")

    def test_periodic_startup_check_and_exclusion(self):
        called = threading.Event()
        self.assertGreaterEqual(self.manager.interval, 60)
        self.manager.interval = .02
        checks = []
        def check():
            checks.append(True)
            if len(checks) >= 2:
                called.set()
        with patch.object(self.manager, "check", side_effect=check):
            self.manager.start(lambda: None)
            self.assertTrue(called.wait(3))
            self.manager.stopped.set()
            self.manager.thread.join(3)
        self.manager.operation.acquire()
        try:
            self.assertFalse(self.manager.start_check())
            with self.assertRaisesRegex(UpdateError, "already in progress"):
                self.manager.start_update(self.old)
        finally:
            self.manager.operation.release()

    def test_active_requests_drain_and_block_new_requests(self):
        entered = threading.Event()
        release = threading.Event()
        drained = threading.Event()
        def active():
            with self.manager.request_slot() as allowed:
                self.assertTrue(allowed)
                entered.set()
                release.wait(5)
        request = threading.Thread(target=active)
        request.start()
        self.assertTrue(entered.wait(2))
        drain = threading.Thread(target=lambda: (self.manager.drain(3), drained.set()))
        drain.start()
        deadline = time.monotonic() + 2
        while not self.manager.maintenance and time.monotonic() < deadline:
            time.sleep(.01)
        with self.manager.request_slot() as allowed:
            self.assertFalse(allowed)
        self.assertFalse(drained.is_set())
        release.set()
        request.join(3)
        drain.join(3)
        self.assertTrue(drained.is_set())
        self.assertEqual(self.manager.active_requests, 0)


class SourceTests(unittest.TestCase):
    def test_https_and_dotenv_escape(self):
        self.assertEqual(source_url(r"https\://github.com/D0d0ka/DodoStack.git"),
                         "https://github.com/D0d0ka/DodoStack.git")
        for value in ("file:///repo", "http://example.com/repo", "--upload-pack=bad", "https://user:token@example.com/repo",
                      "https://example.com/repo?secret=token", "https://example.com/repo\nother", "https://example.com:bad/repo"):
            with self.subTest(value=value), self.assertRaises(UpdateError):
                source_url(value)


def get(port, path="/", method="GET", headers=None):
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
    try:
        connection.request(method, path, headers=headers or {})
        response = connection.getresponse()
        return response.status, response.read(), dict(response.getheaders())
    finally:
        connection.close()


class MaintenanceTests(unittest.TestCase):
    def test_real_admin_update_and_supervised_application_restart(self):
        repo = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory(prefix="dodo-update-e2e-") as temp:
            base = Path(temp)
            remote = base / "remote"
            local = base / "local"
            remote.mkdir()
            from checks.workspace_fixture import copy_workspace
            copy_workspace(repo, remote)
            def git(root, *args):
                return subprocess.check_output(["git", *args], cwd=root, stderr=subprocess.PIPE, text=True).strip()
            git(remote, "init", "-b", "main")
            git(remote, "config", "gc.auto", "0")
            git(remote, "config", "user.name", "Fixture")
            git(remote, "config", "user.email", "fixture@example.invalid")
            asset = "static/update-version.txt"
            (remote / asset).write_text("old")
            git(remote, "add", "--all")
            git(remote, "commit", "-m", "initial")
            # A full source commit can auto-pack in the background. Use the
            # local upload-pack transport instead of racing hardlinked objects.
            git(base, "clone", "--no-local", str(remote), str(local))
            source_url = "https://updates.example.invalid/repo.git"
            # HTTPS input still goes through production validation; Git rewrites
            # only this fixture URL to a local repository, avoiding all network.
            git(local, "config", "url." + str(remote) + ".insteadOf", source_url)
            with socket.socket() as reservation:
                reservation.bind(("127.0.0.1", 0))
                port = reservation.getsockname()[1]
            env = {k: v for k, v in os.environ.items() if not k.startswith(("DODO_", "_DODO_"))
                   and k not in {"DATABASE_URL", "UPLOAD_FOLDER", "PYTHONPATH", "SOURCE"}}
            shims = base / 'python-shims'
            shims.mkdir()
            (shims / 'pip.py').write_text("import sys\nfrom pathlib import Path\n"
                "assert sys.argv[1:] == ['install', '--upgrade', '--disable-pip-version-check', 'pip']\n"
                "Path('instance/pip-upgraded').write_text('fixture')\n")
            env.update(DODO_HOST="127.0.0.1", DODO_PORT=str(port), DODO_SECRET_KEY="isolated-e2e-key",
                       SOURCE=source_url, PYTHONPATH=str(shims))
            setup = subprocess.run([sys.executable, "-c", '''
import json, time, server
user = server.accounts.register('owner', 'strongfixturepassword', 'owner@example.com', birth_date='2000-01-01',
    first_name='Test', last_name='Fixture', dmail_local='owner', approved=True,
    terms_version=server.accounts.current_terms()['id'])
server.accounts.set_owner('owner')
identity = server.HOST_ROUTES['localhost'][0]
value = server.accounts.issue(dict(sub=user['id'], name='owner', aud='server',
    ver=server.accounts.session_version(user['id']), exp=int(time.time())+600))
print(json.dumps(dict(cookie=identity.main_session+'='+value, csrf=identity.csrf_token(value, 'workspace'))))
'''], cwd=local, env=env, capture_output=True, text=True, timeout=30)
            self.assertEqual(setup.returncode, 0, setup.stdout + setup.stderr)
            credentials = json.loads(setup.stdout)
            def call(path, form=None):
                client = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
                try:
                    client.request("POST" if form is not None else "GET", path,
                                   body=urlencode(form) if form is not None else None,
                                   headers={"Host": f"localhost:{port}", "Cookie": credentials["cookie"],
                                            "Origin": f"http://localhost:{port}",
                                            "Content-Type": "application/x-www-form-urlencoded"})
                    response = client.getresponse()
                    return response.status, response.read()
                finally:
                    client.close()
            with tempfile.TemporaryFile() as logs:
                process = subprocess.Popen([sys.executable, "server.py"], cwd=local, env=env, stdout=logs, stderr=logs)
                def wait_for(predicate, timeout=20):
                    deadline = time.monotonic() + timeout
                    while time.monotonic() < deadline and process.poll() is None:
                        try:
                            result = predicate()
                            if result:
                                return result
                        except OSError:
                            pass
                        time.sleep(.05)
                    logs.seek(0)
                    self.fail("Application condition timed out:\n" + logs.read().decode()[-6000:])
                try:
                    wait_for(lambda: call("/" + asset) == (200, b"old"))
                    wait_for(lambda: b'type="submit">Check for updates</button>' in call("/admin/updates")[1])
                    (remote / asset).write_text("new")
                    git(remote, "add", asset)
                    git(remote, "commit", "-m", "updated asset")
                    target = git(remote, "rev-parse", "HEAD")
                    call("/admin/updates/check", {"csrf": credentials["csrf"]})
                    def check_available():
                        status, body = call("/admin/updates")
                        return status == 200 and target.encode() in body and b"An update is available" in body
                    wait_for(check_available)
                    status, _ = call("/admin/updates/install", {"csrf": credentials["csrf"], "version": target})
                    self.assertEqual(status, 303)
                    observed = []
                    def ready():
                        status, body = call("/" + asset)
                        observed.append(status)
                        return (status, body) == (200, b"new")
                    wait_for(ready)
                    self.assertIn(503, observed)
                    self.assertEqual(git(local, "rev-parse", "HEAD"), target)
                    self.assertEqual((local / "instance/pip-upgraded").read_text(), "fixture")
                    status, body = call("/admin/updates")
                    self.assertEqual(status, 200)
                    self.assertIn(target.encode(), body)
                    logs.seek(0)
                    self.assertIn(("Installed DodoStack version=" + target).encode(), logs.read())
                finally:
                    process.terminate()
                    process.wait(timeout=20)

    def test_workspace_owner_csrf_and_service_routes(self):
        repo = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory(prefix="dodo-update-http-") as temp:
            root = Path(temp)
            from checks.workspace_fixture import copy_workspace
            copy_workspace(repo, root)
            env = {k: v for k, v in os.environ.items() if not k.startswith(("DODO_", "_DODO_"))
                   and k not in {"DATABASE_URL", "UPLOAD_FOLDER", "PYTHONPATH", "SOURCE"}}
            env["DODO_SECRET_KEY"] = "isolated-update-test-key"
            result = subprocess.run([sys.executable, "-c", (repo / "checks/updates_http_fixture.py").read_text()],
                                    cwd=root, env=env, capture_output=True, text=True, timeout=45)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_html_head_post_and_api_maintenance(self):
        server = MaintenanceServer(("127.0.0.1", 0), MaintenanceHandler)
        server.tls = None
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        try:
            port = server.server_port
            status, body, headers = get(port)
            self.assertEqual(status, 503)
            self.assertIn(b"Maintenance break", body)
            self.assertEqual(headers["Cache-Control"], "no-store")
            self.assertEqual(headers["Retry-After"], "10")
            self.assertEqual(headers["Refresh"], "5")
            self.assertNotIn(b"/static/", body)
            self.assertEqual(get(port, method="HEAD")[1], b"")
            self.assertNotIn("Refresh", get(port, method="POST")[2])
            status, body, headers = get(port, "/api/test")
            self.assertEqual(status, 503)
            self.assertEqual(headers["Content-Type"], "application/json")
            self.assertIn(b'"status": 503', body)
        finally:
            server.shutdown()
            server.server_close()
            thread.join()

    def test_supervisor_keeps_socket_during_worker_restart(self):
        with tempfile.TemporaryDirectory(prefix="dodo-restart-") as temp:
            root = Path(temp)
            with socket.socket() as reservation:
                reservation.bind(("127.0.0.1", 0))
                port = reservation.getsockname()[1]
            (root / "server.py").write_text('''
import os, time, threading
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from dodo.runtime import inherited_listener, RESTART_EXIT, worker_listener, notify_ready
marker = Path('restarted')
if marker.exists():
    time.sleep(1.5)
class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b'new' if marker.exists() else b'old')
        if self.path == '/restart':
            marker.touch()
            threading.Thread(target=server.shutdown).start()
    def log_message(self, *args): pass
server = ThreadingHTTPServer(('127.0.0.1', 0), Handler, bind_and_activate=False)
inherited_listener(server, worker_listener())
notify_ready()
server.serve_forever()
server.server_close()
raise SystemExit(RESTART_EXIT)
''')
            env = {k: v for k, v in os.environ.items() if not k.startswith("DODO_") and not k.startswith("_DODO_")}
            env.update(DODO_PORT=str(port), DODO_HOST="127.0.0.1", PYTHONPATH=str(Path(__file__).resolve().parents[1]))
            with tempfile.TemporaryFile() as logs:
                process = subprocess.Popen([sys.executable, "-c", "from pathlib import Path; from dodo.runtime import supervise; "
                                            f"raise SystemExit(supervise(Path({temp!r})))"],
                                           cwd=root, env=env, stdout=logs, stderr=logs)
                try:
                    deadline = time.monotonic() + 10
                    while True:
                        try:
                            if get(port)[:2] == (200, b"old"):
                                break
                        except OSError:
                            pass
                        if time.monotonic() > deadline or process.poll() is not None:
                            logs.seek(0)
                            self.fail(logs.read().decode())
                        time.sleep(.05)
                    get(port, "/restart")
                    saw_maintenance = False
                    deadline = time.monotonic() + 10
                    while time.monotonic() < deadline:
                        status, body, _ = get(port)
                        saw_maintenance |= status == 503
                        if (status, body) == (200, b"new"):
                            break
                        time.sleep(.05)
                    else:
                        self.fail("New worker did not start")
                    self.assertTrue(saw_maintenance)
                    self.assertIsNone(process.poll())
                finally:
                    process.terminate()
                    process.wait(timeout=10)


if __name__ == "__main__":
    unittest.main()
