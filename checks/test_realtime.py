"""Deterministic room regressions; no servers, personal data or external calls."""
from concurrent.futures import ThreadPoolExecutor
import math
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from checks.workspace_fixture import copy_workspace
from dodo.realtime import RoomFull, SimulationRoom


class Clock:
    now = 0

    def __call__(self):
        return self.now


def movement(state, inputs, dt):
    state['players'] = {str(account): state['players'].get(str(account), 0)
                        + controls['x'] * dt for account, controls in inputs.items()}


class RoomTests(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.room = SimulationRoom({'players': {}}, movement, tick_rate=10, clock=self.clock)

    def send(self, sequence=0, x=1, account=1, **options):
        return self.room.exchange(account, sequence, {'x': x}, **options)

    def test_elapsed_time_not_request_count_controls_speed_and_acknowledgements(self):
        first = self.send()
        self.assertEqual((first['tick'], first['accepted_sequence'], first['processed_sequence']), (0, 0, -1))
        for seq in range(1, 101):
            self.assertEqual(self.send(seq)['tick'], 0)
        self.clock.now = .25
        result = self.send(101, x=-1)
        self.assertAlmostEqual(result['state']['players']['1'], .2)
        self.assertEqual((result['tick'], result['processed_sequence']), (2, 100))
        self.clock.now = .35
        result = self.send(102, x=0)
        self.assertAlmostEqual(result['state']['players']['1'], .1)
        self.assertEqual(result['processed_sequence'], 101)

    def test_exact_step_boundaries_do_not_accumulate_rounding_lag(self):
        for index in range(1001):
            self.clock.now = index / 10
            self.assertEqual(self.send(index)['tick'], index)

    def test_stale_and_duplicate_controls_cannot_overwrite_or_refresh_presence(self):
        self.send(10)
        self.send(9, -1)
        self.send(10, -1)
        self.clock.now = 1
        result = self.send(8, -1)
        self.assertGreater(result['state']['players']['1'], 0)
        self.assertEqual(result['accepted_sequence'], 10)
        self.clock.now = 3.1
        result = self.send(account=2)
        self.assertNotIn('1', result['state']['players'])

    def test_two_accounts_share_world_but_never_replace_each_others_inputs(self):
        self.send(x=1)
        self.send(account=2, x=-1)
        self.clock.now = .25
        result = self.send(1, x=0)
        self.assertAlmostEqual(result['state']['players']['1'], .2)
        self.assertAlmostEqual(result['state']['players']['2'], -.2)

    def test_capacity_expiry_and_bounded_catchup(self):
        calls = []
        def step(state, inputs, dt):
            calls.append(inputs)
        room = SimulationRoom({}, step, max_players=1, clock=self.clock)
        room.exchange(1, 0, {})
        with self.assertRaises(RoomFull):
            room.exchange(2, 0, {})
        self.clock.now = 100000
        result = room.exchange(2, 0, {})
        self.assertEqual(result['tick'], 5)
        self.assertEqual(calls, [{}] * 5)
        self.assertEqual(room.exchange(2, 1, {})['tick'], 5)

    def test_snapshot_omission_restart_and_detached_inputs_state(self):
        initial = {'players': {}}
        room = SimulationRoom(initial, movement, clock=self.clock)
        initial['players']['bad'] = 1
        controls = {'x': 1}
        first = room.exchange(1, 0, controls)
        controls['x'] = 100
        first['state']['players']['bad'] = 1
        self.assertIsNone(room.exchange(1, 1, {'x': 1}, since=first['version'])['state'])
        self.clock.now = .1
        result = room.exchange(1, 2, {'x': 1}, since=first['version'])
        self.assertNotIn('bad', result['state']['players'])
        self.assertAlmostEqual(result['state']['players']['1'], .1)
        other = SimulationRoom({'players': {}}, movement, clock=self.clock)
        self.assertIsNotNone(other.exchange(1, 0, {'x': 0}, since=first['version'])['state'])

    def test_bad_input_and_configuration(self):
        for sequence in (-1, True, 1.5, '1', 2**53):
            with self.subTest(sequence=sequence), self.assertRaises(ValueError):
                self.send(sequence)
        for account in (None, True, -1, '1'):
            with self.subTest(account=account), self.assertRaises(ValueError):
                self.send(account=account)
        for controls in ([], {'x': math.inf}, {'x': math.nan}, {1: 'bad'}, {'x': 'a' * 3000}):
            with self.subTest(controls=str(controls)[:30]), self.assertRaises(ValueError):
                self.room.exchange(1, 0, controls)
        for options in ({'tick_rate': 0}, {'max_players': True}, {'idle_timeout': math.nan},
                        {'max_state_bytes': 0}, {'max_catchup_steps': 121}):
            with self.subTest(options=options), self.assertRaises(ValueError):
                SimulationRoom({}, movement, **options)
        with self.assertRaises(ValueError):
            SimulationRoom(None, movement)

    def test_failed_step_does_not_commit_state_time_or_processed_input(self):
        failing = True
        def step(state, inputs, dt):
            state['value'] += 1
            inputs[1]['x'] = 100
            if failing:
                raise RuntimeError('fixture failure')
        room = SimulationRoom({'value': 0}, step, tick_rate=10, clock=self.clock)
        room.exchange(1, 0, {'x': 1})
        self.clock.now = .1
        with self.assertRaises(RuntimeError):
            room.exchange(1, 1, {'x': -1})
        failing = False
        result = room.exchange(1, 1, {'x': -1})
        self.assertEqual((result['state']['value'], result['tick'], result['processed_sequence']), (1, 1, 0))

    def test_invalid_step_output_does_not_corrupt_state(self):
        invalid = True
        def step(state, inputs, dt):
            state['value'] = math.inf if invalid else 2
        room = SimulationRoom({'value': 1}, step, tick_rate=10, clock=self.clock)
        room.exchange(1, 0, {})
        self.clock.now = .1
        with self.assertRaises(ValueError):
            room.exchange(1, 1, {})
        invalid = False
        self.assertEqual(room.exchange(1, 1, {})['state'], {'value': 2})

    def test_concurrent_requests_cannot_overwrite_newer_sequence(self):
        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(lambda seq: self.send(seq, x=seq), range(100)))
        self.clock.now = .15
        result = self.send(0)
        self.assertEqual(result['accepted_sequence'], 99)
        self.assertAlmostEqual(result['state']['players']['1'], 9.9)


class HTTPTests(unittest.TestCase):
    def test_room_through_isolated_workspace_and_service_routes(self):
        repo = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory(prefix='dodo-realtime-http-') as directory:
            root = Path(directory)
            copy_workspace(repo, root, activate=False)
            shutil.copytree(repo / 'DodoStack-service-template', root / 'services/example',
                            ignore=shutil.ignore_patterns('.git', '.env', '.env.*', 'instance',
                                                         '__pycache__', '*.pyc'))
            env = {key: value for key, value in os.environ.items()
                   if not key.startswith(('DODO_', '_DODO_'))
                   and key not in {'SOURCE', 'PYTHONPATH', 'DATABASE_URL', 'UPLOAD_FOLDER'}}
            env['DODO_SECRET_KEY'] = 'isolated-realtime-fixture'
            result = subprocess.run([sys.executable, '-c', (repo / 'checks/realtime_http_fixture.py').read_text()],
                                    cwd=root, env=env, capture_output=True, text=True, timeout=30)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == '__main__':
    unittest.main()
