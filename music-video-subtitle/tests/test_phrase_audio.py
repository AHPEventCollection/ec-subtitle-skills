from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from phrase_audio import assess_pair, path_points  # noqa: E402


class AudioLandmarkTests(unittest.TestCase):
    def test_independent_paths_must_agree_and_local_speed_remain_plausible(self):
        a = [float(i) for i in range(12)]
        b = [i+30 for i in a]
        self.assertEqual("reliable", assess_pair(a, b, a, b, .05)[0])
        self.assertEqual("candidate", assess_pair(a, b, a, [v+.4 for v in b], .05)[0])
        distorted = list(b)
        distorted[5] = distorted[4]+.01
        self.assertEqual("candidate", assess_pair(a, distorted, a, distorted, .05)[0])

    def test_plateaus_collapse_to_invertible_points_with_exact_ends(self):
        # DTW returns the path backwards; both horizontal and vertical plateaus
        # occur in real repeated phrases and must not break the reverse mapping.
        path = list(reversed([(0, 0), (1, 0), (2, 1), (2, 2), (3, 2), (4, 4), (5, 5)]))
        a, b = path_points(path, 10, 40, 1.25, 1.35, .25)
        self.assertEqual((10, 11.25), (a[0], a[-1]))
        self.assertEqual((40, 41.35), (b[0], b[-1]))
        self.assertTrue(all(y > x for p in (a, b) for x, y in zip(p, p[1:])))
        self.assertEqual(len(a), len(b))


if __name__ == "__main__":
    unittest.main()
