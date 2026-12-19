"""Bounded, request-driven simulations for small single-process game rooms.

No sockets, workers, files or authentication are created here. See realtime.md
for the authenticated HTTP integration and client rendering contract.
"""
from dataclasses import dataclass
import json
import math
import secrets
from threading import Lock
import time


class RoomFull(ValueError):
    """The room has no free active-player slot."""


def _integer(value, name, maximum):
    if type(value) is not int or not 1 <= value <= maximum:
        raise ValueError(f'{name} must be a positive bounded integer')
    return value


def _json_copy(value, limit):
    try:
        encoded = json.dumps(value, allow_nan=False, separators=(',', ':'), ensure_ascii=True)
        if len(encoded) > limit:
            raise ValueError('Room JSON exceeds its size limit')
        return json.loads(encoded)
    except (TypeError, OverflowError, RecursionError) as error:
        raise ValueError('Room data must be finite JSON') from error


@dataclass
class _Player:
    controls: dict
    sequence: int
    processed: int
    seen: float


class SimulationRoom:
    """Serialize authoritative fixed steps without a database write per input.

    ``step(state, inputs, dt)`` mutates a disposable JSON state; ``inputs`` maps
    trusted shared account IDs to their latest validated control dictionaries.
    A failed step never commits its partial state. Callbacks must be short,
    deterministic and free of I/O/side effects, and must not re-enter this room.
    They validate movement/collisions/speed; this helper does not implement game
    rules. Every exchange must first pass service login, CSRF and room access.

    Time advances only on exchange(), using a server monotonic clock. Missed
    work is capped, so an idle room cannot trigger unbounded catch-up. Inputs
    take effect in subsequent steps, never retroactively. Idle players expire
    and disappear from the next step's inputs; the game must remove their avatars.
    Held controls are continuous intent, not an exactly-once event queue.
    """

    def __init__(self, state, step, *, tick_rate=30, max_players=16,
                 idle_timeout=3, max_catchup_steps=5, max_input_bytes=2048,
                 max_state_bytes=65536, clock=time.monotonic):
        self._dt = 1 / _integer(tick_rate, 'tick_rate', 120)
        self._capacity = _integer(max_players, 'max_players', 256)
        self._catchup = _integer(max_catchup_steps, 'max_catchup_steps', 120)
        self._input_limit = _integer(max_input_bytes, 'max_input_bytes', 65536)
        self._state_limit = _integer(max_state_bytes, 'max_state_bytes', 1048576)
        if (isinstance(idle_timeout, bool) or not isinstance(idle_timeout, (float, int))
                or not math.isfinite(idle_timeout) or not self._dt <= idle_timeout <= 300):
            raise ValueError('idle_timeout must be finite and between one step and 300 seconds')
        if not callable(step) or not callable(clock):
            raise ValueError('step and clock must be callable')
        if not isinstance(state, dict):
            raise ValueError('state must be a JSON object')
        self._idle = idle_timeout
        self._state = _json_copy(state, self._state_limit)
        self._step = step
        self._clock = clock
        self._at = None
        self._origin = None
        self._scheduled = 0
        self._players = {}
        self._tick = 0
        self._epoch = secrets.token_hex(8)
        self._lock = Lock()

    def _advance(self, now):
        if self._at is None:
            self._at = now
            self._origin = now
        # A non-monotonic injected clock must not grant negative or extra time.
        now = max(now, self._at)
        # Anchor to integer step counts instead of accumulating floating-point
        # dt, which can otherwise leave exact boundaries a frame behind.
        due = max(0, math.floor((now - self._origin) / self._dt + 1e-9) - self._scheduled)
        steps = min(due, self._catchup)
        if due > steps:
            self._scheduled += due - steps
            self._at = self._origin + self._scheduled * self._dt
        for _ in range(steps):
            next_at = self._origin + (self._scheduled + 1) * self._dt
            active = {key: player for key, player in self._players.items()
                      if next_at - player.seen < self._idle}
            state = _json_copy(self._state, self._state_limit)
            controls = {key: _json_copy(player.controls, self._input_limit)
                        for key, player in active.items()}
            self._step(state, controls, self._dt)
            # Validate before committing state, expiry, acknowledgements or time.
            self._state = _json_copy(state, self._state_limit)
            self._players = active
            for player in active.values():
                player.processed = player.sequence
            self._at = next_at
            self._scheduled += 1
            self._tick += 1
        self._players = {key: player for key, player in self._players.items()
                         if now - player.seen < self._idle}
        return now

    def exchange(self, account_id, sequence, controls, *, since=None):
        """Accept latest held controls and return a detached authoritative snapshot.

        account_id comes from current_user.id, never request JSON. sequence is
        a strictly increasing nonnegative safe JS integer per account/room.
        Duplicate/older sequences cannot replace controls or renew presence.
        accepted_sequence acknowledges receipt; processed_sequence identifies
        the input used by the last simulation step (initially -1).

        since is the last returned version; unchanged state returns state=None.
        The client must retain its snapshot. The version includes a room epoch,
        so clients obtain a full snapshot after a server/room restart.
        """
        _integer(account_id, 'account_id', 2**63 - 1)
        if type(sequence) is not int or not 0 <= sequence <= 2**53 - 1:
            raise ValueError('sequence must be a nonnegative safe integer')
        if not isinstance(controls, dict) or any(not isinstance(key, str) for key in controls):
            raise ValueError('controls must be a JSON object with string keys')
        if since is not None and (not isinstance(since, str) or len(since) > 64):
            raise ValueError('since must be a bounded version string')
        controls = _json_copy(controls, self._input_limit)
        with self._lock:
            now = self._clock()
            if isinstance(now, bool) or not isinstance(now, (float, int)) or not math.isfinite(now):
                raise ValueError('clock must return a finite monotonic time')
            now = self._advance(now)
            player = self._players.get(account_id)
            if player is None:
                if len(self._players) >= self._capacity:
                    raise RoomFull('The room is full')
                player = _Player(controls, sequence, -1, now)
                self._players[account_id] = player
            elif sequence > player.sequence:
                player.controls, player.sequence, player.seen = controls, sequence, now
            version = f'{self._epoch}:{self._tick}'
            return {'version': version, 'tick': self._tick, 'step_seconds': self._dt,
                    'accepted_sequence': player.sequence, 'processed_sequence': player.processed,
                    'state': None if since == version else _json_copy(self._state, self._state_limit)}
