# Native service WebSockets

`WebApplication.websocket()` mounts an RFC 6455 endpoint on the existing
DodoStack HTTP/1.1 listener. Use `ws://` for HTTP and `wss://` for HTTPS. The
transport is TCP. It avoids repeated HTTP requests; it does not guarantee FPS,
UDP-like delivery, a continuous simulation or large-player capacity. The host
uses wsproto for handshake/framing, with compression/extensions disabled.
Install the root requirements and restart the host to enable this API.

## Route and authentication

```python
from dodo.web import WebApplication, csrf_token, current_user, jsonify, require_login
from dodo.realtime import SimulationRoom, RoomFull

app = WebApplication(__name__)

def step(state, inputs, dt):
    state['players'] = {
        str(account): max(-20, min(20, state['players'].get(str(account), 0)
                                  + controls['x'] * 4 * dt))
        for account, controls in inputs.items()
    }

room = SimulationRoom({'players': {}}, step, max_players=8)

@app.get('/api/game/token')
@require_login
def game_token():
    return jsonify(csrf_token=csrf_token())

# This example intentionally shares ONE room with every signed-in member.
# For a private room, pass authorize=can_join, where can_join(**path_values)
# checks current_user.id against trusted room membership. It must be read-only.
@app.websocket('/ws/game', max_message_bytes=8192, messages_per_second=40)
def game(ws):
    while True:
        value = ws.receive_json(timeout=.05)
        if value is None:
            continue
        if type(value.get('x')) is not int or value['x'] not in (-1, 0, 1):
            ws.close(1008)
            return
        try:
            result = room.exchange(current_user.id, value.get('sequence'),
                                   {'x': value['x']}, since=value.get('since'))
        except RoomFull:
            ws.close(1013)
            return
        except ValueError:
            ws.close(1008)
            return
        ws.send_json({'type': 'snapshot', **result})
```

The host automatically requires an active shared identity and the service
session cookie (workspace session for an existing admin mount). Admin endpoint,
permission and service-profile gates still apply. The upgrade requires a single
`Origin` matching the browser-facing scheme/Host, HTTP/1.1 GET, valid version/key
and no request body. Missing/cross-origin/null origins are rejected. A normal GET
to a socket route returns 426; an ordinary HTTP route cannot be upgraded.

After HTTP 101, the browser must send **only** `{"csrf_token":"..."}` as its
first text message, within five seconds and 4 KiB. Obtain the token from the
normal service page's `csrf_token()` or an authenticated same-origin token route.
The token is tied to the signed UI cookie and current session. Never put tokens
or credentials in a URL or subprotocol. Browser cookies are sent automatically.
An invalid/missing token closes the connection before the service handler runs.
The host sends `{"type":"ready"}` after authentication; wait for it before
sending game controls. No extra CSRF field is needed in subsequent frames.

```javascript
// Connection handshake only; supply your own renderer, input loop and UI.
const response = await fetch('/api/game/token', {credentials: 'same-origin'});
if (!response.ok) throw new Error('Sign in before connecting.');
const {csrf_token} = await response.json();
const address = new URL('/ws/game', location.href);
address.protocol = location.protocol === 'https:' ? 'wss:' : 'ws:';
const socket = new WebSocket(address);
let ready = false;
socket.addEventListener('open', () => socket.send(JSON.stringify({csrf_token})));
socket.addEventListener('message', event => {
  const message = JSON.parse(event.data);
  if (message.type === 'ready') ready = true;
  // Handle snapshots, sequence acknowledgements and interpolation separately.
});
socket.addEventListener('close', () => { ready = false; });
```

`authorize(**path_values)` runs before upgrade and on periodic rechecks. Use it
for private rooms; never trust an account ID or membership claim from a frame.
The host revalidates the original session, approval, terms, service profile and
admin permissions at most once per second while socket I/O runs. Revocation or
lost room membership closes with 1008. Service code must additionally validate
each action's current ownership/permissions and enforce authoritative collision,
speed, reach and cooldown rules. Keep one-off actions replay-protected separately
from continuously held inputs.

## Connection API and bounds

Handlers run synchronously on their existing request thread with `request` and
`current_user` available. Do not retain proxies after return, share a connection
across threads, spawn a reader/background server or perform long blocking work.
Do not hold database transactions or room locks while waiting for socket I/O.
Use a bounded `receive` loop; I/O checkpoints are how maintenance and auth expiry
close the connection. A callback that never returns or calls the socket cannot
be forcibly interrupted, just like a stuck HTTP handler. Normal before-request
hooks run; HTTP after-request/cookie updates are not applied to upgraded traffic.

- `ws.receive(timeout=1)` returns one complete text string or binary bytes;
  `None` means timeout. `ws.receive_json(timeout=1)` requires a finite JSON object.
  Timeout is 0–10 seconds; idle waits poll maintenance every .25 seconds and
  socket operations have bounded deadlines. A closed connection raises
  `dodo.websocket.WebSocketClosed`.
  The host catches it and closes/releases the request automatically.
- `ws.send(text_or_bytes)`, `ws.send_json(object)` and `ws.close(code=1000)`
  operate only on the owning request thread. Writes block for at most one second;
  slow peers disconnect. There is no unbounded outgoing queue. TCP_NODELAY is set.
  Teardown waits at most .25 seconds for a close acknowledgement.
- Per-route defaults: 64 KiB incoming/outgoing messages, 60 complete incoming
  messages/second, 30 seconds idle and one hour lifetime. Decorator options are
  `max_message_bytes` (128–65536), `messages_per_second` (1–120), `idle_timeout`
  (1–120 seconds), `max_lifetime` (1–3600 seconds). Initial CSRF uses its separate
  4 KiB limit. Fragmented messages share the same total byte limit.
- Fixed per-connection bounds: 16 queued complete messages, 256 protocol events
  and 256 KiB received bytes per one-second window. Ping/pong is handled by the
  host; it sends a ping every 15 seconds during I/O. There is no compression.
- The host admits at most 32 WebSockets total, 16 per service, two per shared
  account/service. Admission failure returns HTTP 429 before upgrade. These
  connections consume request threads; the normal listener has 64 slots. These
  are resource ceilings, not measured safe player counts or a throughput claim.
- Updates/maintenance close with 1012 and release counted requests so source
  draining can complete. Other codes include 1008 (auth/policy/rate), 1009 (size),
  1007 (invalid JSON/UTF-8), 1011 (sanitized handler failure) and 1001 (idle/lifetime).
  Unexpected TCP loss is locally reported as 1006; that code is never sent.

## Smooth 3D client contract

Use a local WebGL renderer with a perspective camera, continuous coordinates,
held key input, mouse look and `requestAnimationFrame`. Render independently of
network messages. Predict the local avatar immediately, reconcile using the
authoritative state and `processed_sequence`, and interpolate remote snapshots.
See [SimulationRoom](realtime.md) for accepted vs processed sequences and expiry.
It still advances on exchanges, not a new background clock.

Start a small prototype with 20 input samples/second and 10–20 snapshots/second;
measure and tune. Keep only the latest held controls rather than queuing every
key event. Bound `socket.bufferedAmount` (e.g. stop adding controls at 64 KiB;
disconnect/recover if the backlog persists). Never queue old snapshots. Split
revisioned terrain/assets from small live state. Bound chunk geometry, draw
calls, view distance and pixel ratio. Do not write every frame to SQLite.

On blur, hidden tabs or lost pointer lock, clear held input; close or pause the
game connection. On close/error clear input, pending prediction and ready state,
show connection status and use bounded exponential reconnect backoff. Stop
retrying auth/policy failures until access or input is corrected. Reauthenticate
on a new connection, obtain a fresh snapshot and synchronize sequence counters
before resuming prediction. Close 1012 means retry after maintenance, not replay
previous craft/attack events. Clean up sockets/timers on navigation. Browsers
allow custom application close codes 3000–4999, not arbitrary server-only codes.

A reverse proxy must preserve Host and forward HTTP/1.1 Upgrade/Connection to the
existing listener, with suitable idle timeouts. For example, inside an nginx
location already proxying the service:

```nginx
proxy_http_version 1.1;
proxy_set_header Host $http_host;
proxy_set_header Upgrade $http_upgrade;
proxy_set_header Connection "upgrade";
proxy_read_timeout 75s;
```

Keep the existing browser-facing HTTPS host configuration for TLS termination;
it also determines the allowed Origin and wss URL. The native listener remains
the small Python HTTP server, not a replacement for a dedicated production game
server. Large rooms, UDP/WebRTC, multi-worker state and always-running worlds
require a separately designed host integration.

## Verification

Run `.venv/bin/python -m unittest checks.test_websocket checks.test_realtime -v`.
The host suite uses temporary accounts/source and loopback HTTP and TLS sockets;
OpenSSL generates a disposable self-signed TLS test certificate. Protocol tests
cover masking, UTF-8, fragmentation, ping/pong, limits and authentication. Service
tests must also cover their own room rules and replay protection. Studio handler
`smoke_test` does not emulate upgraded sockets; use custom isolated unittest
fixtures for WebSocket behavior, with wsproto provisioned in the check image.
Generated games still run only in that check container. Browser FPS/frame time,
RTT, snapshot bytes, slow networks and concurrent-player load need separate tests;
do not claim a visual or capacity result from syntax/protocol checks alone.
