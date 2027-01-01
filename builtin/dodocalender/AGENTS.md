# Dodo Calender

- Read the workspace root AGENTS.md for shared identity, CSRF, administration, storage, lifecycle and isolated-verification rules. Paths in this file are relative to the workspace root unless stated otherwise.
- The manifest/service ID and package spelling is `dodocalender`; do not rename it to `dodocalendar`. Bundled source lives in `builtin/dodocalender/`; the activated copy, when installed, is `services/dodocalender/`.
- The calendar imports trusted delivery from `dodo.mail`, keeping account/mail integration independent of the DodoMail app. Read `builtin/dodomail/AGENTS.md` when changing invitation responses.
- Run `.venv/bin/python -m unittest checks.test_remaining_services -v` from the workspace root for isolated calendar event ownership, CSRF and unused-holiday-provider checks; never use personal stores.
- Calendar invitation creation, cancellation and responses use one SQLite transaction across the calendar and account databases via `ATTACH DATABASE`. Keep both databases on disk with rollback journaling for atomic commits across files.
- Account erasure's `shared_mail_events` declaration removes invitations for deleted owned events from every recipient in that same attached-database transaction; do not erase event IDs before removing their shared-mail references.
- The calendar should not enumerate holiday providers when no holiday country is enabled.

- Automatic shared-account erasure is declared in `account_deletion.json` beside the manifest and runs offline before service imports, including when disabled. Keep its reviewed schema/table list, ownership mappings, related records and file paths aligned with storage changes; verify `checks.test_account_deletion` against temporary data. Local profile soft deletion does not replace full shared-account erasure.
