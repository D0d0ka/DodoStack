# DodoKey

A personal password vault inside DodoStack. Vault entries are encrypted and decrypted in your browser; the server stores an encrypted vault for each shared account.

## Get started

1. As a workspace owner, install **DodoKey** from **Admin → Service Store**.
2. Sign in to DodoStack and open the DodoKey workspace card.
3. Choose a vault password when setting up your vault, then add your entries.
4. Use that vault password to unlock your saved vault on later visits.

Your DodoStack sign-in and vault password have separate purposes. Keep the vault password somewhere safe: a workspace password reset does not decrypt the vault or recover a forgotten vault password.

## Privacy and saving

Vault passwords, encryption keys and decrypted entries stay in the browser. DodoKey uses native Web Crypto when available and a bundled local fallback on HTTP. No external script service is required.

Updates include a vault revision. If another tab or device saves first, reload the current vault before retrying instead of overwriting newer changes. Lock the vault when finished, especially on shared devices.

## Administration and data

Owners can change service **Visibility** in Service Store. **All members** gives each signed-in member access to their own vault. **Admins only** limits service access to owners and administrators with the DodoKey permission; it does not reveal other people's decrypted entries.

Encrypted vaults and revisions are stored in the installed service's `instance/vaults.sqlite3`. Back up service data together with shared workspace accounts. A backup still requires the vault password to decrypt its contents.

Run the workspace from its root with `.venv/bin/python server.py`.
