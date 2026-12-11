"""Bounded account-scoped, in-memory progress for synchronous studio saves."""
from contextlib import contextmanager
from contextvars import ContextVar
from threading import RLock
from time import monotonic
import uuid

from dodo.web import abort, request

_reporter = ContextVar('dodotv_processing_reporter', default=None)
STAGES = {'preparing', 'copying', 'probing', 'converting', 'verifying', 'previews', 'saving', 'complete', 'failed'}


def reporter():
    return _reporter.get()


def report(stage, **values):
    callback = reporter()
    if callback:
        callback(stage, **values)


@contextmanager
def reporting(callback):
    token = _reporter.set(callback)
    try:
        yield
    finally:
        _reporter.reset(token)


class ProcessingProgress:
    def __init__(self):
        self.lock = RLock()
        self.jobs = {}

    def create(self, account):
        with self.lock:
            now = monotonic()
            self.jobs = {k: v for k, v in self.jobs.items() if now - v['updated'] < 24 * 3600}
            owned_keys = [k for k, v in self.jobs.items() if v['account'] == account]
            if len(owned_keys) >= 20:
                finished = next((k for k in owned_keys if self.jobs[k]['status']['stage'] in {'complete', 'failed'}), None)
                if finished:
                    self.jobs.pop(finished)
                    owned_keys.remove(finished)
            if len(self.jobs) >= 1024 or len(owned_keys) >= 20:
                abort(429)
            key = uuid.uuid4().hex
            self.jobs[key] = dict(account=account, claimed=False, updated=now,
                                  status=dict(stage='preparing', percent=None, elapsed_seconds=0))
            return key

    def owned(self, key, account):
        job = self.jobs.get(key)
        if not job or job['account'] != account:
            abort(404)
        return job

    def claim(self, key, account):
        with self.lock:
            job = self.owned(key, account)
            if job['claimed']:
                abort(409)
            job['claimed'] = True
            job['started'] = monotonic()

    def update(self, key, account, stage, **values):
        if stage not in STAGES:
            return
        with self.lock:
            job = self.owned(key, account)
            job['updated'] = monotonic()
            # Only fixed stage names and numerical timing data are exposed.
            job['status'] = dict(stage=stage, percent=values.get('percent'), **{
                k: values[k] for k in ('processed_seconds', 'duration_seconds', 'speed', 'eta_seconds') if k in values})

    def status(self, key, account):
        with self.lock:
            job = self.owned(key, account)
            result = dict(job['status'])
            result['elapsed_seconds'] = max(0, monotonic() - job.get('started', job['updated']))
            return result

    def install(self, app):
        @app.before_request
        def begin_processing():
            key = request.headers.get('X-Upload-ID')
            if not key or request.method != 'POST' or not request.endpoint.startswith('admin.'):
                return
            account = request.shared_user['id']
            self.claim(key, account)
            callback = lambda stage, **values: self.update(key, account, stage, **values)
            request.environ['dodotv.processing'] = (key, account, _reporter.set(callback))

        @app.after_request
        def finish_processing(response):
            tracked = request.environ.get('dodotv.processing')
            if tracked:
                key, account, token = tracked
                failed = response.status_code >= 400 or self.status(key, account)['stage'] == 'failed'
                self.update(key, account, 'failed' if failed else 'complete', percent=None if failed else 100)
            return response

        def reset_processing():
            if request:
                tracked = request.environ.pop('dodotv.processing', None)
                if tracked:
                    _reporter.reset(tracked[2])
        app.teardown.append(reset_processing)
