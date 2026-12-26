# Web Push notifications

`dodo.notifications` provides opt-in notifications for `WebApplication` services.
The host creates and persists one VAPID key pair in the shared account database,
injects a shared manager into `app.state['notifications']`, and runs one bounded
background sender. No Firebase account, API key or manual key generation is needed.
Install the root `requirements.txt` dependencies and restart the host after updating.
`DODO_PUSH_SUBJECT` optionally sets a public HTTPS contact URL or `mailto:` address.
With a local workspace, the default is the DodoStack project URL: Safari rejects
`https://localhost` as a VAPID contact even when subscribing locally succeeds.

## Add notifications to a service

Register the shared routes once, beside your other app routes:

```python
from dodo import notifications

def notification_allowed(account_id, data):
    # Read-only: resolve the shared account's local profile, check current
    # membership/ownership and, where useful, unread state for this record.
    return can_read_unread_record(account_id, int(data.get('record_id', 0)))

notifications.install(app, services={'myservice'}, authorize=notification_allowed)
```

Use the shared control on a signed-in page, outside other forms:

```html
<button type="button" id="notifications" disabled>Enable notifications</button>
<p id="notification-status" role="status">Off by default.</p>
<script src="/_push/client.js"></script>
<script>
DodoNotifications.mount({
  button: document.getElementById('notifications'),
  status: document.getElementById('notification-status'),
  csrfToken: {{ csrf_token() | tojson }},
  name: 'My service'
});
</script>
```

After successfully committing the service transaction, enqueue a notification:

```python
notifications.notify(app, 'myservice', recipient_shared_account_ids,
    title='My service', body='You have a new update.',
    url='/inbox', data={'record_id': record.id})
```

Recipient IDs are **shared account IDs**, not local profile IDs. `data` should
contain small, flat record identifiers; the worker passes them as query arguments
to the service's read-only authorization callback. It also runs before sending and
when revisiting a visibility-delayed message. The callback receives the shared
account ID and data mapping in an app context; it must not use request/current-user
globals or create profiles, and must handle untrusted input. The default callback permits
any opted-in active account, so supply a callback for private records. Use generic
notification text: do not include message bodies, credentials or private details.
Links must be local paths and the service must recheck access on navigation.

The integration reserves `/_push/` on the selected service hosts. It installs a
root-scope worker through `Service-Worker-Allowed: /` and claims open clients.
It has no fetch handler and never caches pages or media. A service that already
has a root-scope worker must merge the push handlers into that worker rather than
installing a competing registration. Do not mount these routes as workspace admin
endpoints. Existing shared Host, Origin, identity, approval, terms, service access
and CSRF checks continue to apply. POSTs are limited to 8 KiB.

## Delivery and user choices

No browser prompt, subscription creation or re-enabling occurs on page load. The
user enables each browser explicitly and may disable it from the same control.
The choice is scoped to the current account, service and configured origin, with
at most ten browser subscriptions per account/service. Enabling another account
in the same browser explicitly transfers that browser subscription. Logout,
password changes and other session revocations invalidate its opt-in; enabling
again is an explicit action. Account deletion cascades to its subscriptions.

The client sends short-lived visibility heartbeats while enabled. The server
skips delivery to a device while a service page is focused and visible; the worker
also checks visible windows to handle races. Tabs that are hidden or closed allow
notifications. A message held for a visible browser is revisited when its short
visibility lease expires, so an abrupt browser close cannot discard that push.
Other subscribed devices proceed independently. Before display the worker uses the current session to recheck the
subscription, account, session revision, service permissions and optional record
authorization. A missing session or failed check suppresses display. A click
focuses an existing window or opens the supplied local link.

The sender uses standard `pywebpush` encryption and VAPID authentication. Provider
connections use public-IP-pinned HTTPS with certificate validation, fixed port 443,
timeouts, no redirects and no environment proxies. Endpoints/keys and provider
error text must never be logged. HTTP 404/410 removes an expired subscription;
other errors leave it available for later notifications. Delivery is best effort:
the in-memory queue is capped at 256 recipients, messages expire after five
minutes, failures are not retried, and queued events do not survive a host restart.
Subscriptions and VAPID keys survive restarts and are included in account backups.
The service's own unread records remain the source of truth.

The optional `testButton` argument to `DodoNotifications.mount` provides an
explicit current-browser test (one per minute). It bypasses focused-page
suppression so the user can see the test immediately, while retaining identity,
service access and opt-in checks. The user sees whether the provider accepted or
rejected the send; acceptance does not prove that the OS displayed it. Provider
HTTP failures are recorded as fixed codes in subscription status and sanitized
error logs, without endpoints, keys or provider response text.

## Browser requirements

Use HTTPS on the browser-facing service address. Browsers can also treat localhost
as a secure development context. A working browser push service and outbound
Internet access from the host are needed; closed-tab delivery depends on the
browser and OS allowing background notifications. It does not depend on an open
WebSocket, polling page or workspace tab.

On Android, the browser can be woken to handle Web Push even when its windows are
closed. Browser/system notification permissions, background restrictions and
force-stop settings still apply. The phone must reach the server through its
HTTPS address; `localhost` on the phone refers to the phone itself.

On Mac, Chrome can receive pushes with its windows closed while the Chrome
process remains running. Quitting with Command-Q stops that background delivery.
Safari on supported macOS versions also supports delivery when Safari is not
running. Check macOS notification permissions and Focus if the provider accepts
the test but nothing appears.

On iPhone/iPad, use a supported iOS/iPadOS version (16.4 or newer), add the service
to the Home Screen, open that app and enable notifications from its button.
Supply a web app manifest with `display: standalone`, a same-origin start URL and
icons. dodoYap includes this manifest and its existing app icon. If the browser
blocks permission, the user must change the site's browser settings before
enabling again. A new hostname/origin requires a new browser opt-in.
Authenticated manifest links must specify `crossorigin="use-credentials"` so the
browser sends the shared service session; keep the existing sign-in gates.

References: [Push API](https://developer.mozilla.org/en-US/docs/Web/API/Push_API),
[pywebpush](https://github.com/web-push-libs/pywebpush), and
[WebKit Web Push for web apps](https://webkit.org/blog/13878/web-push-for-web-apps-on-ios-and-ipados/).
See also [Chrome background delivery](https://web.dev/articles/push-notifications-faq)
and [Safari background delivery](https://webkit.org/blog/12945/meet-web-push/).

Verification uses temporary stores and mocked providers:

```sh
.venv/bin/python -m unittest checks.test_notifications checks.test_dodoyap_notifications -v
node --test checks/test_notifications_client.cjs
```
