# DodoTodo

- Read the workspace root AGENTS.md for shared identity, CSRF, administration, storage, lifecycle and isolated-verification rules. Paths in this file are relative to the workspace root unless stated otherwise.
- The bundled source is `builtin/todo/`; the manifest ID is `todo` and the activated copy, when installed, is `services/todo/`.
- Run `.venv/bin/python -m unittest checks.test_remaining_services -v` from the workspace root for isolated task ownership and mutation checks.
- DodoTodo renders its live pages in `services/todo/app.py`. Its SQLite `user_version` migration preserves existing tasks as Inbox entries. Child tasks inherit the parent’s project and section. Recurring tasks advance past the current day on completion and retain their original calendar-day anchor.

- Automatic shared-account erasure is declared in `account_deletion.json` beside the manifest and runs offline before service imports, including when disabled. Keep its reviewed schema/table list, ownership mappings, related records and file paths aligned with storage changes; verify `checks.test_account_deletion` against temporary data. Local profile soft deletion does not replace full shared-account erasure.
