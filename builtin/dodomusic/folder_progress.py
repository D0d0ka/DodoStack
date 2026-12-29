"""Bounded, account-owned counters for synchronous folder conversion requests."""
from contextlib import contextmanager
import secrets
import threading
import time


class ProgressError(Exception):
    def __init__(self, status):
        self.status = status


class FolderProgress:
    def __init__(self):
        self._lock = threading.Lock()
        self._jobs = {}

    def _prune(self):
        now = time.monotonic()
        for key, job in list(self._jobs.items()):
            if not job['active'] and now - job['updated'] > 600:
                del self._jobs[key]

    def create(self, owner, total):
        with self._lock:
            self._prune()
            if sum(job['owner'] == owner and job['state'] in {'queued', 'processing', 'saving'}
                   for job in self._jobs.values()) >= 2:
                raise ProgressError(429)
            if len(self._jobs) >= 32:
                terminal = next((key for key, job in self._jobs.items()
                                 if job['state'] in {'done', 'failed'}), None)
                if terminal is None:
                    raise ProgressError(429)
                del self._jobs[terminal]
            key = secrets.token_hex(16)
            self._jobs[key] = dict(owner=owner, total=total, completed=0, state='queued',
                                   active=False, updated=time.monotonic())
            return key

    def _owned(self, owner, key):
        job = self._jobs.get(key)
        if job is None or job['owner'] != owner:
            raise ProgressError(404)
        return job

    def snapshot(self, owner, key):
        with self._lock:
            self._prune()
            job = self._owned(owner, key)
            return dict(total=job['total'], completed=job['completed'],
                        remaining=job['total'] - job['completed'], state=job['state'])

    @contextmanager
    def processing(self, owner, key):
        if key is None:
            yield lambda **changes: None
            return
        with self._lock:
            self._prune()
            job = self._owned(owner, key)
            if job['state'] != 'queued':
                raise ProgressError(409)
            job.update(active=True, state='processing', updated=time.monotonic())

        def report(**changes):
            with self._lock:
                job.update(changes, updated=time.monotonic())

        try:
            yield report
        except BaseException:
            report(state='failed', active=False)
            raise
        else:
            report(state='done', active=False)
