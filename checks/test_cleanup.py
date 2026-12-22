"""Cleanup regression checks; all files/databases live in temporary directories."""
from contextlib import closing, redirect_stdout, redirect_stderr
from datetime import datetime, timezone
import io
import json
import os
from pathlib import Path
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from dodo.cleanup import Cleanup, compact_only
from builtin.dodobook.cleanup import cleanup as book_cleanup, FIELDS as BOOK_FIELDS
from builtin.DodoTV.cleanup import cleanup as tv_cleanup, FIELDS as TV_FIELDS

NOW = 1_800_000_000
OLD = NOW - 3 * 86400


class CleanupTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name).resolve()

    def file(self, path, age=OLD):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b'preserve or collect me')
        os.utime(path, (age, age))
        return path

    def schema(self, path, fields):
        path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(path)) as db, db:
            for table, columns in fields.items():
                db.execute(f'CREATE TABLE "{table}" (' + ', '.join(f'"{c}" TEXT' for c in columns) + ')')
        return path

    def run_quietly(self, callback, context, **kwargs):
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            callback(context, **kwargs)

    def test_book_preserves_all_reference_types_and_fresh_files(self):
        db_path = self.schema(self.base / 'instance/dodobook.db', BOOK_FIELDS)
        categories = ['usericons', 'chaticons', 'postpictures', 'postfiles', 'chatfiles', 'chatfiles']
        keep = []
        with closing(sqlite3.connect(db_path)) as db, db:
            for (table, columns), category in zip(BOOK_FIELDS.items(), categories):
                relative = f'uploads/{category}/{table}.png'
                keep.append(self.file(self.base / 'static' / relative))
                db.execute(f'INSERT INTO "{table}" ("{columns[0]}") VALUES (?)', (relative,))
        orphan = self.file(self.base / 'static/uploads/postpictures/deleted-post.png')
        fresh = self.file(self.base / 'static/uploads/postmedia/in-flight.mp4', NOW)
        bundled = self.file(self.base / 'static/default-avatar.svg')
        unrelated = self.file(self.base / 'static/uploads/not-managed/backup.bin')
        snapshot = db_path.read_bytes()
        preview = Cleanup(now=NOW)
        self.run_quietly(book_cleanup, preview, base=self.base)
        self.assertEqual(preview.files, 1)
        self.assertTrue(orphan.exists())
        self.assertEqual(db_path.read_bytes(), snapshot)
        self.run_quietly(book_cleanup, Cleanup(apply=True, now=NOW), base=self.base)
        self.assertFalse(orphan.exists())
        self.assertTrue(all(p.exists() for p in keep + [fresh, bundled, unrelated]))
        second = Cleanup(apply=True, now=NOW)
        self.run_quietly(book_cleanup, second, base=self.base)
        self.assertEqual(second.files, 0)

    def test_missing_database_and_incomplete_schema_never_delete_files(self):
        orphan = self.file(self.base / 'static/uploads/postpictures/orphan.png')
        self.run_quietly(book_cleanup, Cleanup(apply=True, now=NOW), base=self.base)
        self.assertFalse((self.base / 'instance').exists())
        self.schema(self.base / 'instance/dodobook.db', {'user': ('profile_pic',)})
        with self.assertRaises(ValueError):
            self.run_quietly(book_cleanup, Cleanup(apply=True, now=NOW), base=self.base)
        self.assertTrue(orphan.exists())

    def test_symlinks_and_symlinked_parents_are_not_followed(self):
        db_path = self.schema(self.base / 'instance/dodobook.db', BOOK_FIELDS)
        external = self.file(self.base / 'outside/precious.png')
        uploads = self.base / 'static/uploads'
        uploads.mkdir(parents=True)
        (uploads / 'postpictures').symlink_to(external.parent, target_is_directory=True)
        (uploads / 'postfiles').mkdir()
        (uploads / 'postfiles/link.png').symlink_to(external)
        self.run_quietly(book_cleanup, Cleanup(apply=True, now=NOW), base=self.base)
        self.assertTrue(external.exists())
        self.assertTrue((uploads / 'postfiles/link.png').is_symlink())
        real_db = db_path.with_name('real.db')
        db_path.rename(real_db)
        db_path.symlink_to(real_db)
        with self.assertRaises(ValueError):
            self.run_quietly(book_cleanup, Cleanup(apply=True, now=NOW), base=self.base)

    def tv_schema(self):
        path = self.schema(self.base / 'tv.db', TV_FIELDS)
        with closing(sqlite3.connect(path)) as db, db:
            db.execute('CREATE TABLE episode_uploads (id TEXT PRIMARY KEY, extension TEXT, state TEXT, created_at TEXT)')
        return path, self.base / 'uploads'

    def job(self, db_path, upload, number, state, created=OLD, file_age=OLD):
        job_id = f'{number:032x}'
        with closing(sqlite3.connect(db_path)) as db, db:
            db.execute('INSERT INTO episode_uploads VALUES (?, ?, ?, ?)',
                       (job_id, '.mp4', state, datetime.fromtimestamp(created, timezone.utc).isoformat()))
        source = self.file(upload / f'temp/episode_uploads/{job_id}.mp4', file_age)
        output = self.file(upload / f'episodes/uploads/{job_id}/work.mp4', file_age)
        frame = self.file(upload / f'generated_frames/upload_{job_id}_abc/1.jpg', file_age)
        return job_id, source, output, frame

    def test_tv_protects_active_jobs_and_every_media_reference(self):
        db_path, upload = self.tv_schema()
        preserved = []
        for number, (state, created) in enumerate([
                ('queued', OLD), ('processing', OLD), ('receiving', NOW), ('failed', NOW)]):
            preserved.extend(self.job(db_path, upload, number, state, created)[1:])
        with closing(sqlite3.connect(db_path)) as db, db:
            for table, columns in TV_FIELDS.items():
                for column in columns:
                    relative = f'subtitles/{table}-{column}.bin'
                    preserved.append(self.file(upload / relative))
                    db.execute(f'INSERT INTO "{table}" ("{column}") VALUES (?)', (relative,))
        abandoned = self.file(upload / 'movies/abandoned-conversion.mp4')
        orphan_input = self.file(upload / 'temp/episode_uploads/orphan.mp4')
        fresh = self.file(upload / 'trailers/new.mp4', NOW)
        self.run_quietly(tv_cleanup, Cleanup(apply=True, now=NOW), db_path=db_path, upload=upload)
        self.assertTrue(all(p.exists() for p in preserved + [fresh]))
        self.assertFalse(abandoned.exists())
        self.assertFalse(orphan_input.exists())

    def test_tv_expiry_retry_inputs_and_completed_media(self):
        db_path, upload = self.tv_schema()
        jobs = [self.job(db_path, upload, n, state, created) for n, state, created in (
            (1, 'failed', OLD), (2, 'receiving', OLD),
            (3, 'complete', NOW - 8 * 86400), (4, 'complete', OLD))]
        fresh_job = self.job(db_path, upload, 5, 'failed', OLD, NOW)
        completed_video = jobs[2][2]
        with closing(sqlite3.connect(db_path)) as db, db:
            db.execute('INSERT INTO episodes (video_path) VALUES (?)',
                       (completed_video.relative_to(upload).as_posix(),))
        before = db_path.read_bytes()
        preview = Cleanup(now=NOW)
        self.run_quietly(tv_cleanup, preview, db_path=db_path, upload=upload)
        self.assertEqual(preview.rows, 3)
        self.assertTrue(all(job[1].exists() for job in jobs))
        self.assertEqual(before, db_path.read_bytes())
        actual = Cleanup(apply=True, now=NOW)
        self.run_quietly(tv_cleanup, actual, db_path=db_path, upload=upload)
        self.assertEqual(actual.rows, preview.rows)
        self.assertTrue(completed_video.exists())
        self.assertTrue(all(p.exists() for p in fresh_job[1:]))
        self.assertFalse(any(job[1].exists() for job in jobs))
        with closing(sqlite3.connect(db_path)) as db:
            remaining = {row[0] for row in db.execute('SELECT id FROM episode_uploads')}
        self.assertEqual(remaining, {jobs[3][0], fresh_job[0]})

    def test_tv_unknown_states_and_unsafe_metadata_fail_before_deletion(self):
        db_path, upload = self.tv_schema()
        orphan = self.file(upload / 'movies/orphan.mp4')
        job_id = self.job(db_path, upload, 1, 'future-state')[0]
        with self.assertRaises(ValueError):
            self.run_quietly(tv_cleanup, Cleanup(apply=True, now=NOW), db_path=db_path, upload=upload)
        self.assertTrue(orphan.exists())
        with closing(sqlite3.connect(db_path)) as db, db:
            db.execute('UPDATE episode_uploads SET state=?, id=? WHERE id=?', ('failed', '../outside', job_id))
        with self.assertRaises(ValueError):
            self.run_quietly(tv_cleanup, Cleanup(apply=True, now=NOW), db_path=db_path, upload=upload)
        self.assertTrue(orphan.exists())

    def test_sqlite_compaction_preserves_records_and_dry_run_is_read_only(self):
        path = self.base / 'compact.db'
        with closing(sqlite3.connect(path)) as db, db:
            db.execute('CREATE TABLE records (data TEXT)')
            db.executemany('INSERT INTO records VALUES (?)', [('x' * 10000,)] * 100)
            db.execute('DELETE FROM records WHERE rowid > 1')
        before = path.read_bytes()
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            compact_only(path, Cleanup())
        self.assertEqual(before, path.read_bytes())
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            compact_only(path, Cleanup(apply=True))
        self.assertLess(path.stat().st_size, len(before))
        with closing(sqlite3.connect(path)) as db:
            self.assertEqual(db.execute('SELECT data FROM records').fetchall(), [('x' * 10000,)])

    def runner_workspace(self):
        shutil.copy(ROOT / 'data.py', self.base)
        (self.base / 'dodo').mkdir()
        for filename in ('__init__.py', 'cleanup.py', 'data_cleanup.py', 'services.py', 'service_startup.py'):
            shutil.copy(ROOT / 'dodo' / filename, self.base / 'dodo')
        for manifest in (ROOT / 'builtin').glob('*/service.json'):
            base = self.base / 'services' / manifest.parent.name
            base.mkdir(parents=True)
            shutil.copy(manifest, base)
            shutil.copy(manifest.parent / 'cleanup.py', base)
            data = json.loads(manifest.read_text())
            logo = base / data['logo']
            logo.parent.mkdir(parents=True, exist_ok=True)
            logo.write_bytes(b'png')
            for target in [data['entrypoint']] + [v['handler'] for v in data.get('commands', {}).values()]:
                module = base.joinpath(*target.split(':')[0].split('.')).with_suffix('.py')
                module.parent.mkdir(parents=True, exist_ok=True)
                module.write_text('raise RuntimeError("Cleanup must not start applications")\n')

    def test_root_runs_all_services_without_initializing_data_or_apps(self):
        self.runner_workspace()
        service_count = len(list((self.base / 'services').glob('*/service.json')))
        env = {k: v for k, v in os.environ.items() if k not in ('DATABASE_URL', 'UPLOAD_FOLDER', 'PYTHONPATH')}
        for flag in ('--dry-run', '--apply'):
            result = subprocess.run([sys.executable, str(self.base / 'data.py'), 'cleanup', flag],
                                    cwd=self.base, env=env, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual(result.stdout.count('Database absent'), service_count)
            self.assertIn(f'{service_count}/{service_count} (100%)', result.stderr)
            self.assertFalse(list(self.base.rglob('*.db')))
            self.assertFalse(list(self.base.rglob('*.sqlite3')))

    def test_root_applies_each_service_to_its_own_store_and_preserves_user_data(self):
        self.runner_workspace()
        paths = {
            'dodobook': self.base / 'services/dodobook/instance/dodobook.db',
            'dodotv': self.base / 'services/DodoTV/instance/dodotv.db',
            'dodokey': self.base / 'services/dodokey/instance/vaults.sqlite3',
            'todo': self.base / 'services/todo/instance/todos.sqlite3',
            'dodocalender': self.base / 'services/dodocalender/instance/calendar.sqlite3',
            'dodomail': self.base / 'instance/accounts.sqlite3',
            'doodle': self.base / 'services/doodle/doodle.db',
        }
        for name, path in paths.items():
            self.schema(path, BOOK_FIELDS if name == 'dodobook' else TV_FIELDS if name == 'dodotv' else {})
            with closing(sqlite3.connect(path)) as db, db:
                db.execute('CREATE TABLE personal_data (data TEXT)')
                db.execute('INSERT INTO personal_data VALUES (?)', ('keep this data',))
                if name == 'dodotv':
                    db.execute('CREATE TABLE episode_uploads (id TEXT, extension TEXT, state TEXT, created_at TEXT)')
                if name == 'dodomail':
                    db.execute('CREATE TABLE redeemed_tickets (nonce TEXT, expires INTEGER)')
                    db.executemany('INSERT INTO redeemed_tickets VALUES (?, ?)', [('expired', 0), ('valid', 9999999999)])
        book_orphan = self.file(self.base / 'services/dodobook/static/uploads/postpictures/orphan.png', 0)
        tv_orphan = self.file(self.base / 'services/DodoTV/uploads/movies/orphan.mp4', 0)
        root_video = self.file(self.base / 'video.mp4', 0)
        env = {k: v for k, v in os.environ.items() if k not in ('DATABASE_URL', 'UPLOAD_FOLDER', 'PYTHONPATH')}
        result = subprocess.run([sys.executable, str(self.base / 'data.py'), 'cleanup', '--apply'],
                                cwd=self.base, env=env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('Checking upload files', result.stderr)
        self.assertIn('Reading file references', result.stderr)
        self.assertIn('SQLite space check', result.stderr)
        self.assertFalse(book_orphan.exists())
        self.assertFalse(tv_orphan.exists())
        self.assertTrue(root_video.exists())
        for path in paths.values():
            with closing(sqlite3.connect(path)) as db:
                self.assertEqual(db.execute('SELECT data FROM personal_data').fetchall(), [('keep this data',)])
        with closing(sqlite3.connect(paths['dodomail'])) as db:
            self.assertEqual(db.execute('SELECT nonce FROM redeemed_tickets').fetchall(), [('valid',)])

    def test_tv_honors_external_database_and_upload_environment(self):
        self.runner_workspace()
        db_path, upload = self.tv_schema()
        orphan = self.file(upload / 'movies/external-orphan.mp4', 0)
        env = dict(os.environ, DATABASE_URL=f'sqlite:///{db_path}', UPLOAD_FOLDER=str(upload))
        result = subprocess.run([sys.executable, str(self.base / 'services/DodoTV/cleanup.py'), '--apply'],
                                cwd=self.base, env=env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse(orphan.exists())

    def test_root_continues_after_failure_and_discovers_new_service(self):
        self.runner_workspace()
        extra = self.base / 'services' / 'added'
        extra.mkdir()
        (extra / 'app.py').write_text('raise RuntimeError("Do not import")')
        (extra / 'logo.png').write_bytes(b'png')
        (extra / 'service.json').write_text(json.dumps(dict(
            id='added', name='Added', description='Test', entrypoint='app:app', logo='logo.png', order=999)))
        (extra / 'cleanup.py').write_text('print("Additional service checked")')
        (self.base / 'services/dodomail/cleanup.py').write_text('raise SystemExit(3)')
        result = subprocess.run([sys.executable, str(self.base / 'data.py'), 'cleanup'], cwd=self.base,
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 1)
        self.assertIn('Additional service checked', result.stdout)

    def test_interrupted_real_vacuum_keeps_database_intact(self):
        from dodo.cleanup import database

        path = self.base / 'vacuum.db'
        with closing(sqlite3.connect(path)) as db, db:
            db.execute('CREATE TABLE records (id INTEGER PRIMARY KEY, data BLOB)')
            db.executemany('INSERT INTO records (data) VALUES (?)', [(b'x' * 10000,)] * 300)
            db.execute('DELETE FROM records WHERE id > 150')
        context = Cleanup(apply=True)
        calls = 0

        def interrupt():
            nonlocal calls
            calls += 1
            if calls >= 100:
                context.cancelled.set()
                return 1
            return 0

        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()) as output:
            with self.assertRaisesRegex(sqlite3.OperationalError, 'interrupted'):
                with database(path, context) as db:
                    db.set_progress_handler(interrupt, 1)
        self.assertIn('SQLite VACUUM', output.getvalue())
        self.assertIn('interrupted', output.getvalue())
        with closing(sqlite3.connect(path)) as db:
            self.assertEqual(db.execute('PRAGMA integrity_check').fetchone()[0], 'ok')
            self.assertEqual(db.execute('SELECT count(*) FROM records').fetchone()[0], 150)

    def test_root_ctrl_c_interrupts_sqlite_and_stops_remaining_services(self):
        self.runner_workspace()
        # A long SQLite statement exercises SIGINT delivery during native code.
        script = self.base / 'services/dodomail/cleanup.py'
        script.write_text('''from pathlib import Path
import sys
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from dodo.cleanup import database, main
def cleanup(context):
    with database(ROOT / 'interrupt.db', context) as db:
        with context.progress('Long SQLite operation'):
            print('READY', flush=True)
            db.execute('WITH RECURSIVE n(x) AS (VALUES(0) UNION ALL SELECT x+1 FROM n WHERE x<1000000000) SELECT sum(x) FROM n').fetchone()
raise SystemExit(main(cleanup, 'Interrupt check'))
''')
        path = self.base / 'interrupt.db'
        with closing(sqlite3.connect(path)) as db, db:
            db.execute('CREATE TABLE records (data TEXT)')
            db.execute("INSERT INTO records VALUES ('keep')")
        with subprocess.Popen([sys.executable, '-u', str(self.base / 'data.py'), 'cleanup', '--apply'],
                              cwd=self.base, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              text=True, start_new_session=True) as process:
            try:
                # Bound readiness waiting as well as cancellation, even on a broken child.
                import selectors
                ready = False
                received = b''
                with selectors.DefaultSelector() as selector:
                    selector.register(process.stdout, selectors.EVENT_READ)
                    for _ in range(10):
                        if not selector.select(timeout=1):
                            continue
                        chunk = os.read(process.stdout.fileno(), 65536)
                        received += chunk
                        if b'\nREADY\n' in received:
                            ready = True
                            break
                        if not chunk:
                            break
                self.assertTrue(ready, 'Child did not start its SQLite operation')
                process.send_signal(signal.SIGINT)
                stdout, stderr = process.communicate(timeout=10)
            finally:
                if process.poll() is None:
                    os.killpg(process.pid, signal.SIGKILL)
                    process.wait()
        self.assertEqual(process.returncode, 130, stdout + stderr)
        self.assertIn('Cleanup interrupted', stdout)
        self.assertNotIn('Traceback', stderr)
        self.assertNotIn('Database absent', stdout)
        with closing(sqlite3.connect(path)) as db:
            self.assertEqual(db.execute('PRAGMA integrity_check').fetchone()[0], 'ok')
            self.assertEqual(db.execute('SELECT data FROM records').fetchall(), [('keep',)])


if __name__ == '__main__':
    unittest.main()
