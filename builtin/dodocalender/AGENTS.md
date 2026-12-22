# Dodo Calender

- Read the workspace root AGENTS.md for shared identity, CSRF, administration, storage, lifecycle and isolated-verification rules. Paths in this file are relative to the workspace root unless stated otherwise.
- The manifest/service ID and package spelling is `dodocalender`; do not rename it to `dodocalendar`. Bundled source lives in `builtin/dodocalender/`; the activated copy, when installed, is `services/dodocalender/`.
- The calendar imports trusted delivery from `dodo.mail`, keeping account/mail integration independent of the DodoMail app. Read `builtin/dodomail/AGENTS.md` when changing invitation responses.
- Run `.venv/bin/python -m unittest checks.test_remaining_services -v` from the workspace root for isolated calendar event ownership, CSRF and unused-holiday-provider checks; never use personal stores.
- Calendar invitation creation, cancellation and responses use one SQLite transaction across the calendar and account databases via `ATTACH DATABASE`. Keep both databases on disk with rollback journaling for atomic commits across files.
- The calendar should not enumerate holiday providers when no holiday country is enabled.
