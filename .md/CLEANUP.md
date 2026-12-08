# DodoStack cleanup

Run from the repository root using the workspace Python environment:

```sh
.venv/bin/python cleanup.py
```

The default is a read-only preview. It reports disposable file counts, their
total size, expired upload-job counts, and reusable SQLite pages. It never
starts services, creates missing databases, or reads file contents.

Stop DodoStack and any independently running services before applying cleanup:

```sh
.venv/bin/python cleanup.py --apply
```

Applying cleanup while services are running is unsupported: file creation and
database commits are separate operations. The 48-hour grace period is an extra
protection, not a substitute for stopping the workspace. Do not start it again
until cleanup has finished. Failures produce a nonzero exit status; the root
runner still checks the remaining services.

Each service can also be cleaned separately:

```sh
.venv/bin/python services/dodobook/cleanup.py --dry-run
.venv/bin/python services/DodoTV/cleanup.py --apply
```

- **DodoBook:** remove unreferenced files older than 48 hours from its six upload
  categories. References from profiles, groups, posts and both kinds of chat
  are preserved. Bundled static assets are outside the cleanup scope.
- **DodoTV:** remove unreferenced uploaded media, previews and temporary files
  older than 48 hours. Keep every database-referenced media file, including
  unpublished films/episodes and subtitles. Protect queued/processing episode
  jobs regardless of age, and receiving/failed jobs younger than two days.
  Expire older receiving/failed jobs and completed metadata older than seven
  days after their staging input is gone. Also collect staging inputs left
  behind after successful jobs or deleted jobs/shows. Unknown job states or
  incomplete schemas cause cleanup to stop for that service.
- **DodoKey, DodoTodo, Dodo Calender, Doodle:** preserve all records;
  these services have no disposable uploaded files. Reclaim SQLite free pages.
- **DodoMail:** expire redeemed sign-in tickets only after their expiry time,
  and reclaim free pages in the shared account database. Accounts, messages and
  invitations are retained, including messages in Trash.

All services reclaim unused SQLite pages with `VACUUM` in apply mode when free
pages exist. This can temporarily require space for another database copy.
No database, WAL/journal file, signing key, backup, root-level video, indexed
page, mailbox folder, vault, task or calendar entry is expired by age.

DodoTV honors `DATABASE_URL` and `UPLOAD_FOLDER` with the same environment and
root/service `.env` precedence as the server. Relative upload paths are relative
to the working directory, so run from the root as for `server.py`. Non-file or
non-SQLite database configurations are rejected. Missing databases skip file
cleanup; missing reference tables/columns fail closed. Symlinks and symlinked
directories are never followed, and empty upload directories are retained.

The root runner discovers service folders through `service.json`. New services
should supply their own `cleanup.py` accepting `--dry-run` and `--apply`.
