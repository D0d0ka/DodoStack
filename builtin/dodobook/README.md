# DodoBook

DodoBook runs inside [DodoStack](../../README.md). Open [DodoBook](http://dodobook.localhost:8000) to share posts and media, manage friends and groups, and use direct and group chat.

DodoBook also includes **dodoYap**, a light chat app without the feed. Open its separate workspace card or [dodoYap](http://dodoyap.localhost:8000) to use the same friends, groups, messages, attachments and profile. On mobile it opens Chat, with Friends alongside it. Installing, updating, disabling or removing DodoBook also applies to dodoYap; both use DodoBook's visibility and admin permission. Custom domains need a `dodoyap` subdomain just like the other service hosts.

## Service Store guide

Install this bundled service through **Admin → Service Store** as a workspace owner, then open it from the workspace or its administration tab. Use **Read guide** on its store card to view this README before installation. After installation, the guide shows the installed version, including while the service is disabled.

Owners can expand **Visibility** to choose **All members** or **Admins only**. The latter permits owners and administrators explicitly granted this service's permission. Save to apply the choice through a workspace restart. Service visibility and permissions for individual records or administrative actions are separate checks.

Configuration and personal data belong in the installed `services/` copy. Install updates through Service Store so declared data paths are preserved; editing bundled source alone does not update a running installation.

## Using the service

Sign in with your shared DodoStack account. Your email comes from that account. **User settings** lets you edit your DodoBook username, bio, and profile picture.

On your first visit, DodoBook opens a welcome screen to choose your DodoBook name and an optional profile picture. Save to continue to the feed. This setup is remembered for your shared account across browsers; existing DodoBook profiles keep their current settings without repeating setup.

Open **Moderation** from the DodoBook user menu. Administrators can assign DodoBook roles and delete posts and comments. Moderators can delete posts and comments they can see. Owners and administrators with the DodoBook permission can also open **Admin → DodoBook** in the workspace.

DodoBook stores social data in `instance/dodobook.db` and files in `static/uploads/` under this directory.
