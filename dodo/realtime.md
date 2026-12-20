# Small multiplayer games

DodoStack supplies accounts, service routing, static assets and persistence. It
is not a 3D engine or a dedicated low-latency game server. Its HTTP listener now
supports native [WebSocket routes](websocket.md) through `app.websocket()`;
use this integration instead of starting another listener/thread. For large rooms, a
continuously running world or fast competitive gameplay, request a separately
designed host integration. There is no measured player-capacity guarantee.

For a small shared-room prototype, `dodo.realtime.SimulationRoom` supplies a
thread-safe, bounded, in-memory authoritative simulation over ordinary POSTs or
authenticated WebSocket messages.
It does no I/O at construction, starts no worker, and advances lazily when inputs
arrive. A default 30 Hz step is a simulation interval, not a promise of 30 network
updates per second. It supports latest continuous controls, monotonic sequences,
processed-input acknowledgements, idle expiry, limited catch-up and optional
unchanged-state omission. Live room state is lost on restart. Save checkpoints
and durable build/inventory actions separately using `SQLiteStore`; do not store
each frame or position in SQLite. Rooms are process-local, not shared across
multiple workers. Keep a fixed/bounded room collection; the helper limits players
per room, not the number of rooms created by an application.

## Server integration

The service owns game rules and room authorization. This minimal example has
one **deliberately shared room** for all approved signed-in service members.
Private/invite-only games must check membership on every exchange before calling
the helper. Do not use this shared-room example for private account data.

```python
from dodo.realtime import SimulationRoom, RoomFull
from dodo.web import current_user, jsonify, request, require_login, verify_form_token

def step(state, inputs, dt):
    # Current inputs contain only active players. Remove disconnected avatars.
    state['players'] = {
        str(account): {
            'x': max(-20, min(20, state['players'].get(str(account), {}).get('x', 0)
                             + controls['move_x'] * 4 * dt)),
        }
        for account, controls in inputs.items()
    }
    # A real game also validates collision, acceleration, attack reach, etc.

room = SimulationRoom({'players': {}}, step, max_players=8)

@app.post('/api/game/input')
@require_login
def game_input():
    verify_form_token()
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify(error='Expected a JSON object.'), 400
    # Accept intent, never a browser-supplied position, speed or account ID.
    move = data.get('move_x')
    if type(move) is not int or move not in (-1, 0, 1):
        return jsonify(error='Invalid movement.'), 400
    try:
        return jsonify(room.exchange(current_user.id, data.get('sequence'),
                                     {'move_x': move}, since=data.get('since')))
    except RoomFull:
        return jsonify(error='Room full.'), 409
    except ValueError:
        return jsonify(error='Invalid input.'), 400
```

`step` mutates a disposable JSON copy. A failing/oversized/nonfinite step does
not commit that step's state or acknowledgements. Earlier successful steps remain
committed. Keep callbacks short and without I/O, external side effects or calls
back into the room; execution holds its lock. Keep JSON state small (default
64 KiB). Terrain/assets belong in separately loaded, revisioned chunks, not every
snapshot. The helper does not enforce a room's gameplay rules, rate limits or
membership. Add account-scoped admission/rate limits in the service where needed.

Inputs apply from the **next** step, after elapsed time has advanced using the
previous controls. `accepted_sequence` means received, `processed_sequence`
means used by the last step. Repeated/older sequences cannot replace held input
or keep an active slot alive. Sequences are scoped to one account and room; share
one controller/sequence across tabs or enforce one active controller. After
reload, bootstrap with neutral controls, read `accepted_sequence`, then send
larger sequences. After idle expiry a newly admitted player starts a new input
lifetime. Do not put non-idempotent craft/attack events into held controls; use
separate CSRF-protected commands with replay protection and server cooldowns.

## Browser requirements

- For a requested real 3D game, use a local WebGL renderer/library, a perspective
  camera, continuous coordinates and mouse look (Pointer Lock with a usable
  fallback). Canvas2D raycasting over a flat grid is a different game; agree on
  that scope instead of calling it a full 3D voxel world.
- Render every `requestAnimationFrame`, independently of fetch. Read held input
  using keydown/keyup; integrate movement with a bounded frame delta in seconds.
  Clear input on blur, hidden tab and pointer-lock loss. Handle WebGL failure.
- Predict the local avatar immediately; reconcile against authoritative state and
  `processed_sequence`. Interpolate remote avatars between snapshots. Do not
  wait for a POST before rendering the next camera/movement frame.
- For a small prototype, start with 10–15 input exchanges/second, at most one
  fetch in flight, request timeouts, retry backoff and an explicit disconnected
  state. Stop the loop while hidden and clear controls on resume. This is a
  starting configuration, not a throughput guarantee. Increment sequences for
  heartbeats too. Send the previous `version` as `since`; retain the previous
  state when `state` is null. A changed epoch/version after restart supplies a
  fresh state. Do not let an old response overwrite a newer snapshot.
- Use `X-CSRFToken`, same-origin credentials, bounded payloads and shared login.
  Keep local assets; don't rely on a remote CDN or fetch engine dependencies at
  runtime. The studio has no general asset-download tool: ask for a supplied
  library asset or write the bounded renderer, without pretending imports exist.
- For voxel terrain, mesh only exposed chunk faces, reuse geometry/materials,
  cull distant chunks, cap pixel ratio and view distance. Avoid a draw call per
  block and rebuilding the world, minimap or DOM on each frame.

Test game rules with an injected fake monotonic clock. Test two users, stale
sequences, expiry, collisions, speed bounds, reconnect and rejected access/CSRF
through the actual service routes. Measure browser frame time, request RTT,
snapshot bytes and concurrent-player load separately. Static syntax checks and
handler smoke tests do not establish visual quality, FPS or network capacity.
