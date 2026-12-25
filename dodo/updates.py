"""Explicit, owner-initiated fast-forward updates from the configured SOURCE."""
from contextlib import contextmanager
from datetime import datetime, timezone
import logging
import json
import tempfile
import os
from pathlib import Path
import re
import subprocess
import sys
from threading import Condition, Event, Lock, Thread
import time
from urllib.parse import urlsplit

log = logging.getLogger("dodo.updates")
UPDATE_REF = "refs/dodostack/update"


class UpdateError(Exception):
    """Only classified, public-safe messages belong in this exception."""


def source_url(value):
    # Also accept the escaped colon used in some existing dotenv files.
    value = value.strip().replace("https\\://", "https://", 1)
    try:
        parts = urlsplit(value)
        valid = (parts.scheme == "https" and parts.hostname and parts.path not in {"", "/"}
                 and not parts.username and not parts.password and not parts.query and not parts.fragment
                 and not any(char.isspace() or ord(char) < 32 for char in value))
        _ = parts.port
    except ValueError:
        valid = False
    if not valid:
        raise UpdateError("SOURCE must be an HTTPS Git repository URL without credentials or query parameters.")
    return value


class UpdateManager:
    def __init__(self, root, source="", interval=3600):
        self.root = Path(root).resolve()
        self.source = source
        self.interval = max(60, int(interval))
        self.operation = Lock()
        self.lock = Lock()
        self.requests = Condition()
        self.active_requests = 0
        self.maintenance = False
        self.interactive_job = None
        self.stopped = Event()
        self.restart = None
        self.thread = None
        self.offline = False
        self.state = dict(current="Unknown", current_subject="", latest="", latest_subject="", commits=[], checked="Never", available=False,
                          busy=False, message="No update check has run yet.", blocked="", last_error="")
        try:
            if json.loads((self.root / 'instance/update-result.json').read_text()) == {'failed': True}:
                self.state['last_error'] = 'The previous DodoStack update failed. The requested update was not completed; check the current version before retrying.'
        except (OSError, ValueError):
            pass

    def record_result(self, failed):
        message = 'The previous DodoStack update failed. The requested update was not completed; check the current version before retrying.' if failed else ''
        self.set_state(last_error=message)
        directory = self.root / 'instance'
        temporary = None
        try:
            directory.mkdir(exist_ok=True)
            with tempfile.NamedTemporaryFile(mode='w', dir=directory, prefix='.update-result-', delete=False) as stream:
                temporary = Path(stream.name)
                json.dump({'failed': bool(failed)}, stream)
            os.replace(temporary, directory / 'update-result.json')
        except OSError:
            log.warning('Could not save update result')
        finally:
            if temporary is not None:
                try:
                    temporary.unlink(missing_ok=True)
                except OSError:
                    log.warning('Could not remove temporary update result')

    def snapshot(self):
        with self.lock:
            return {**self.state, "interval": self.interval, "enabled": bool(self.source),
                    "can_update": bool(self.restart)}

    def set_state(self, **values):
        with self.lock:
            self.state.update(values)

    def run(self, args, *, timeout=60, valid=(0,)):
        try:
            result = subprocess.run(args, cwd=self.root, capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=timeout,
                                    env={**os.environ, "GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "never"})
        except subprocess.TimeoutExpired:
            raise UpdateError("The update command timed out. Check connectivity and try again.") from None
        except OSError:
            raise UpdateError("An update command could not start. Check Git and Python availability.") from None
        if result.returncode not in valid:
            log.warning("Update command failed tool=%s exit=%s", Path(args[0]).name, result.returncode)
            raise UpdateError("An update command failed. Check repository access, disk space and the Python environment.")
        return result

    def git(self, *args, **kwargs):
        return self.run(["git", "-c", f"core.hooksPath={os.devnull}", *args], **kwargs).stdout.strip()

    def commit_subject(self, commit):
        try:
            return self.git("show", "--no-patch", "--no-show-signature", "--format=%s", commit)[:200]
        except UpdateError:
            # Display metadata must never change update/rollback decisions.
            return ""

    def local_version(self):
        if Path(self.git("rev-parse", "--show-toplevel")).resolve() != self.root:
            raise UpdateError("Updates require DodoStack to be the root of its own Git checkout.")
        commit = self.git("rev-parse", "HEAD")
        dirty = bool(self.git("status", "--porcelain", "--untracked-files=normal"))
        self.set_state(current=commit, current_subject=self.commit_subject(commit), blocked="Local changes must be committed or moved before updating." if dirty else "")
        return commit, dirty

    def check_locked(self):
        current, dirty = self.local_version()
        if not self.source:
            self.set_state(message="Set SOURCE in .env to enable update checks.", available=False, latest="", latest_subject="", commits=[])
            log.info("DodoStack version=%s dirty=%s update_checks=disabled", current, dirty)
            return
        source = source_url(self.source)
        self.git("fetch", "--no-tags", "--no-recurse-submodules", source, f"HEAD:{UPDATE_REF}", timeout=120)
        latest = self.git("rev-parse", UPDATE_REF)
        ancestor = self.run(["git", "merge-base", "--is-ancestor", current, latest], valid=(0, 1)).returncode == 0
        available = latest != current and ancestor
        blocked = "Local changes must be committed or moved before updating." if dirty else ""
        if not ancestor:
            blocked = "This checkout is ahead of SOURCE or has diverged. Reconcile its history manually."
        message = "An update is available." if available else "DodoStack is up to date." if latest == current else blocked
        commits = []
        if available:
            for line in self.git("log", "--no-show-signature", "--format=%H%x09%s", "-20", f"{current}..{latest}").splitlines():
                sha, separator, subject = line.partition('\t')
                if separator and re.fullmatch(r'[0-9a-f]{40,64}', sha):
                    commits.append(dict(hash=sha, subject=subject[:200]))
        self.set_state(latest=latest, latest_subject=self.commit_subject(latest), commits=commits,
                       available=available, blocked=blocked, message=message,
                       checked=datetime.now(timezone.utc).isoformat(timespec="seconds"))
        log.info("DodoStack version=%s latest=%s update_available=%s dirty=%s", current, latest, available, dirty)

    def check(self):
        if not self.operation.acquire(blocking=False):
            return False
        self.set_state(busy=True)
        try:
            self.check_locked()
        except UpdateError as error:
            self.set_state(message=str(error), available=False, latest="", latest_subject="", commits=[],
                           checked=datetime.now(timezone.utc).isoformat(timespec="seconds"))
            log.warning("Version check failed: %s", error)
        finally:
            self.set_state(busy=False)
            self.operation.release()
        return True

    def start_check(self):
        if not self.operation.acquire(blocking=False):
            return False
        self.set_state(busy=True, message="Checking for updates…")

        def work():
            try:
                self.check_locked()
            except UpdateError as error:
                self.set_state(message=str(error), available=False, latest="", latest_subject="", commits=[],
                               checked=datetime.now(timezone.utc).isoformat(timespec="seconds"))
                log.warning("Version check failed: %s", error)
            finally:
                self.set_state(busy=False)
                self.operation.release()
        Thread(target=work, daemon=True, name="dodo-update-check").start()
        return True

    def start(self, restart):
        self.restart = restart
        try:
            current, dirty = self.local_version()
            log.info("Running DodoStack version=%s dirty=%s", current, dirty)
        except UpdateError as error:
            self.set_state(message=str(error))
            log.warning("Running DodoStack version=unknown: %s", error)
        if not self.source:
            self.set_state(message="Set SOURCE in .env to enable update checks.")
            return

        def watch():
            while not self.stopped.is_set():
                self.check()
                if self.stopped.wait(self.interval):
                    break
        self.thread = Thread(target=watch, daemon=True, name="dodo-version-watch")
        self.thread.start()

    @contextmanager
    def request_slot(self, *, interactive=False):
        with self.requests:
            counted = not self.maintenance
            allowed = counted or bool(interactive and interactive == self.interactive_job)
            if counted:
                self.active_requests += 1
        try:
            yield allowed
        finally:
            if counted:
                with self.requests:
                    self.active_requests -= 1
                    self.requests.notify_all()

    @contextmanager
    def interactive_operation(self, service, account_id, job_id):
        """An authenticated controller may poll while an exclusive job drains traffic.

        The HTTP host verifies the controller on every request. Bypass requests
        are not counted in the drain, and cannot access other workspace routes.
        The lease is process-local: a crashed worker never strands maintenance.
        """
        if not self.operation.acquire(blocking=False):
            raise UpdateError("Another workspace operation is in progress. Try again shortly.")
        try:
            with self.requests:
                self.interactive_job = (service, int(account_id), str(job_id))
                self.maintenance = True
            self.drain(timeout=30)
            yield
        finally:
            with self.requests:
                self.interactive_job = None
                self.maintenance = False
                self.requests.notify_all()
            self.operation.release()

    def drain(self, timeout=300):
        deadline = time.monotonic() + timeout
        with self.requests:
            self.maintenance = True
            while self.active_requests:
                remaining = deadline - time.monotonic()
                if remaining <= 0 or self.stopped.is_set():
                    raise UpdateError("Active requests did not finish in time. Try updating again later.")
                self.requests.wait(min(remaining, 1))

    def validate_files(self, current, latest):
        changes = self.git("diff", "--name-only", "--diff-filter=ACMR", "-z", current, latest).split("\0")
        for name in filter(None, changes):
            # Never let a fetched tree take over ignored configuration, data or the venv.
            ignored = self.run(["git", "check-ignore", "--no-index", "--", name], valid=(0, 1)).returncode == 0
            if ignored or any(part in {".git", ".venv", "instance"} for part in Path(name).parts) or name == ".env":
                raise UpdateError("The update includes a protected local configuration or data path.")
            if name.endswith(".py"):
                try:
                    compile(self.git("show", f"{latest}:{name}"), name, "exec")
                except (SyntaxError, ValueError):
                    raise UpdateError("The update contains invalid Python source and was not installed.") from None

    def launch(self, target, args=(), *, name):
        """Run CLI operations synchronously; HTTP operations use background workers."""
        if self.offline:
            target(*args)
        else:
            Thread(target=target, args=args, daemon=True, name=name).start()

    def start_update(self, expected):
        if not self.restart:
            raise UpdateError("Automatic restart is unavailable. Start DodoStack with python server.py.")
        if not re.fullmatch(r"[0-9a-f]{40,64}", expected or ""):
            raise UpdateError("Check for updates before installing one.")
        if not self.operation.acquire(blocking=False):
            raise UpdateError("An update or service installation is already in progress.")
        self.set_state(busy=True, message="Preparing update…")
        with self.requests:
            self.maintenance = True
        self.launch(self.apply, (expected,), name="dodo-update-install")

    def apply(self, expected):
        current = None
        merged = False
        dependencies_started = False
        restarting = False
        recover_restart = False
        committed = False
        try:
            self.check_locked()
            state = self.snapshot()
            if state["blocked"]:
                raise UpdateError(state["blocked"])
            if not state["available"] or state["latest"] != expected:
                raise UpdateError("The available version changed. Review the latest check before updating.")
            current = state["current"]
            self.validate_files(current, expected)
            self.drain()
            # Recheck after draining; never overwrite edits made during the fetch.
            now, dirty = self.local_version()
            if now != current or dirty:
                raise UpdateError("The local checkout changed while preparing the update. Check again.")
            self.set_state(message="Installing update…")
            self.git("merge", "--ff-only", "--no-edit", "--no-overwrite-ignore", expected, timeout=120)
            merged = True
            # pip mutates the shared environment too: recover through a fresh
            # worker if its upgrade or a later dependency operation fails.
            dependencies_started = True
            self.run([sys.executable, "-m", "pip", "install", "--upgrade", "--disable-pip-version-check", "pip"],
                     timeout=900)
            if self.git("diff", current, expected, "--", "requirements.txt"):
                self.run([sys.executable, "-m", "pip", "install", "--dry-run", "--disable-pip-version-check", "-r", "requirements.txt"],
                         timeout=900)
                self.run([sys.executable, "-m", "pip", "install", "--disable-pip-version-check", "-r", "requirements.txt"],
                         timeout=900)
            self.set_state(current=expected, current_subject=self.commit_subject(expected), commits=[], available=False,
                           message="DodoStack updated." if self.offline else "Restarting DodoStack…")
            log.info("Installed DodoStack version=%s; restarting", expected)
            self.record_result(False)
            committed = True
            self.stopped.set()
            self.restart()
            restarting = True
        except Exception as error:
            self.record_result(True)
            if committed:
                restarting = True
            if merged and not committed:
                try:
                    self.git("reset", "--keep", current)
                    log.warning("Restored DodoStack source version=%s after failed update", current)
                except Exception:
                    log.error("Source rollback failed; manual repair is required")
                    # Do not expose a potentially inconsistent installation.
                    restarting = True
            if dependencies_started and not restarting:
                restarting = True
                recover_restart = True
            message = str(error) if isinstance(error, UpdateError) else 'The update failed unexpectedly. The requested update was not completed.'
            if restarting and not recover_restart:
                message += ' Automatic recovery could not restore service; restart or repair DodoStack manually.'
            self.set_state(message=message, available=False)
            log.warning('Update failed type=%s', type(error).__name__)
        finally:
            if recover_restart:
                self.set_state(message='Update failed. Source was restored; restarting the previous installation.')
                try:
                    self.stopped.set()
                    self.restart()
                except Exception:
                    self.set_state(message='Update failed and automatic recovery could not restart DodoStack. Restart manually; maintenance remains active.')
                    log.error('Recovery restart failed')
            if not restarting:
                with self.requests:
                    self.maintenance = False
            self.set_state(busy=False)
            self.operation.release()
