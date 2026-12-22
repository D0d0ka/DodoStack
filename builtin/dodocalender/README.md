# Dodo Calender

A personal calendar for events, shared invitations, public holidays and custom days. Sign in with your shared DodoStack account; your personal events belong to that account.

## Get started

1. As a workspace owner, install **Dodo Calender** from **Admin → Service Store**.
2. Open its card on the workspace and choose a date to create an event.
3. Add a title and time, then save. Open an event to edit it or manage its participants.
4. Owners and administrators with the Dodo Calender permission can use **Admin → Dodo Calender** to choose shared holiday countries and custom days.

## Share events

Share an event with other workspace accounts. Invitations arrive in DodoMail, where recipients can respond. Event management checks the signed-in account; an invitation does not grant general access to another person's calendar.

DodoMail's app is optional for calendar storage: invitation messages use DodoStack's shared mailbox. Installing DodoMail provides the mailbox interface.

## Administration and data

The owner controls service availability and **Visibility** in Service Store. **All members** allows signed-in members; **Admins only** allows owners and administrators with this service's permission. Saving visibility restarts the workspace.

The installed service stores events, invitations and calendar settings in `instance/calendar.sqlite3`. Include both service data and shared workspace accounts in backups to retain invitation mail. Make configuration changes in the installed copy, not bundled source.

Run the workspace from its root with `.venv/bin/python server.py`.
