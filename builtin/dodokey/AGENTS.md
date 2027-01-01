# DodoKey

- Read the workspace root AGENTS.md for shared identity, CSRF, administration, storage, lifecycle and isolated-verification rules. Paths in this file are relative to the workspace root unless stated otherwise.
- The bundled source is `builtin/dodokey/`; the activated copy, when installed, is `services/dodokey/`.
- Run `.venv/bin/python -m unittest checks.test_remaining_services -v` from the workspace root for isolated vault ownership and revision-conflict coverage. Preserve compatibility between the browser crypto implementations when editing storage or crypto code.
- DodoKey encrypts and decrypts vault entries in the browser. Keep vault passwords, derived keys, and unencrypted entries out of requests, logs, and persistent browser storage. Keep scripts and styles local to DodoKey.
- DodoKey uses native Web Crypto when available and serves a local Noble fallback on HTTP. Both paths must read and write the same v1 format with PBKDF2-SHA-256 (600,000 iterations), AES-256-GCM and the same associated data. Use `crypto.getRandomValues` for randomness on both paths.

- Automatic shared-account erasure is declared in `account_deletion.json` beside the manifest and runs offline before service imports, including when disabled. Keep its reviewed schema/table list, ownership mappings, related records and file paths aligned with storage changes; verify `checks.test_account_deletion` against temporary data. Local profile soft deletion does not replace full shared-account erasure.
