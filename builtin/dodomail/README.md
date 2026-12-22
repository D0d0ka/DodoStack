# DodoMail

DodoStack's mailbox for personal messages, workspace announcements, service messages and calendar invitations. Sign in with your shared DodoStack account; your DodoMail address belongs to that account.

## Get started

1. As an owner, install **DodoMail** from **Admin → Service Store**.
2. Open the DodoMail workspace card to read your inbox.
3. Choose **Compose** and enter up to five recipients, separated by commas, semicolons or whitespace.
4. Read delivery feedback and check Sent. If only some recipients receive the message, keep the remaining recipients in the draft and retry them.

You can reply to personal mail, respond to calendar invitations, and contact workspace Support. Unconfirmed external deliveries can be retried from Sent.

## Connected servers

Owners pair DodoStack servers through **Admin → Server connections**. Enabled connections permit mail to active accounts on the paired server. **Contacts** lists enabled servers; recipients do not need to approve each external contact separately.

DodoMail is a DodoStack messaging system, not a general SMTP/IMAP email client. Internet email addresses are not automatically reachable unless they are valid addresses on a paired DodoStack server.

## Administration and data

Administrators with the DodoMail permission can use workspace administration for Support and announcements. Announcements are delivered to shared accounts, including pending accounts.

Owners control service **Visibility** in Service Store. Restricting access to admins does not grant access to members' private inboxes.

Messages live in DodoStack's shared account database, not a separate service mailbox database. Include workspace accounts in backups to preserve mail. Removing the service preserves shared messages.

Run the workspace from its root with `.venv/bin/python server.py`.
