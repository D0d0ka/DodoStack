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

Click a post or comment author’s name to open their profile and see their visible posts. From there you can send or respond to a friend request and follow or unfollow them. Profiles show their follower count. Switch between **All posts**, **Following** posts and **Followed profiles** above the feed; the last tab lists the profiles you follow. When creating a post, choose **Everyone**, **Friends only** or **Followers only**. Followers-only posts and attachments are visible to the author and current followers; unfollowing removes access. Following is separate from friendship; friends-only posts still require an accepted friendship, and friendship alone does not grant follower-only access.

Open **Moderation** from the DodoBook user menu. Administrators can assign DodoBook roles and delete posts and comments. Moderators can delete posts and comments they can see. Owners and administrators with the DodoBook permission can also open **Admin → DodoBook** in the workspace.

DodoBook stores social data in `instance/dodobook.db` and files in `static/uploads/` under this directory.

In **DodoBook**, open the user menu or **User settings → Enable notifications** to opt in on this browser. New posts from profiles you follow can notify you while the tab is hidden or closed. Friends-only posts also require an accepted friendship. Delivery and display recheck following and visibility; unfollowing or deleting a post cancels pending notifications. Notifications use generic text, and clicking opens that post. DodoBook and dodoYap notification choices are separate.

In **dodoYap**, open your profile menu or **User settings → Enable notifications**
to opt in on this browser. New private and group messages can notify you while the
tab is hidden or closed; a focused, visible dodoYap page suppresses notifications.
Clicking a notification opens its chat. Message content is not included in the
notification. You can turn notifications off from the same control.

Use HTTPS and allow notifications in your browser. On iPhone/iPad, add DodoBook or dodoYap to
the Home Screen and enable notifications from that app. Delivery depends on your
browser/OS background settings and a valid signed-in session. Logout requires an
explicit opt-in again. Update the installed DodoBook package through Service Store
after updating the host to receive this integration.
