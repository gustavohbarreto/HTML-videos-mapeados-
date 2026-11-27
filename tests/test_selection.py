"""Regression for prolonged hold and late high-change bursts."""
from decimal import Decimal
import unittest

from studio import evidence, selection


class TemporalSelection(unittest.TestCase):
    def test_stable_intermediate_and_full_coverage(self):
        frames = []
        for index in range(168):
            if 121 <= index <= 137:
                luma, departure, motion = 120, 20, .20
            elif 111 <= index < 121 or 137 < index < 149:
                luma, departure, motion = 112, 12, 4
            elif 156 <= index <= 161:
                luma, departure, motion = 101, 15, 27
            else:
                luma, departure, motion = 100, 0, .10
            frames.append({"index": index, "time": str(Decimal(index) / 30),
                           "luma": luma, "motion": motion, "departure": departure,
                           "edges": 12, "cut": False, "regional_luma": [luma] * 9})
        chosen, candidates = selection.plan(frames)
        grid = chosen["grid"]
        self.assertEqual((chosen["initial"], chosen["final"]), (0, 167))
        self.assertTrue(121 <= chosen["peak"] <= 137, chosen)
        self.assertEqual(candidates[0]["index"], chosen["peak"])
        self.assertEqual(len(grid), 12)
        self.assertIn(chosen["peak"], grid)
        self.assertLessEqual(sum(index >= 156 for index in grid), 2)
        self.assertLessEqual(max(b - a for a, b in zip(grid, grid[1:])), 28)
        for start, end in [(0, 42), (42, 84), (84, 126), (126, 168)]:
            self.assertTrue(any(start <= index < end for index in grid), grid)

    def test_interval_sampling_uses_pts_of_variable_rate_frames(self):
        frames = [{"index": index, "time": timestamp}
                  for index, timestamp in enumerate(["0", ".08", ".251", ".29", ".53", ".88", ".97"])]
        result = evidence.sample(frames, ".07", ".92", 4)
        self.assertEqual([item["time"] for item in result], [".08", ".29", ".53", ".88"])


if __name__ == "__main__":
    unittest.main()
