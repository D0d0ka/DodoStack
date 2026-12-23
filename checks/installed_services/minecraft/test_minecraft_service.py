import unittest

import app


class MinecraftHelpersTests(unittest.TestCase):
    def test_cycle_start_rounds_to_24h_window(self):
        start = app._cycle_start(200000)
        self.assertEqual(start % app.WORLD_RESET_SECONDS, 0)
        self.assertLessEqual(start, 200000)
        self.assertGreater(start + app.WORLD_RESET_SECONDS, 200000)

    def test_tile_generation_is_deterministic(self):
        self.assertEqual(app._tile_kind(5, 7, 12345), app._tile_kind(5, 7, 12345))
        self.assertIn(app._tile_kind(5, 7, 12345), {
            "water", "forest", "sand", "dirt", "rock", "ore", "grass"
        })

    def test_spawn_positions_are_in_bounds(self):
        points = list(app._spawn_positions())
        self.assertTrue(points)
        for x, y in points:
            self.assertGreaterEqual(x, 0)
            self.assertLess(x, app.WORLD_WIDTH)
            self.assertGreaterEqual(y, 0)
            self.assertLess(y, app.WORLD_HEIGHT)

    def test_turn_direction_cycles_compass(self):
        self.assertEqual(app._turn_direction("up", "left"), "left")
        self.assertEqual(app._turn_direction("up", "right"), "right")
        self.assertEqual(app._turn_direction("left", "left"), "down")
        self.assertEqual(app._turn_direction("right", "right"), "down")


if __name__ == "__main__":
    unittest.main()
