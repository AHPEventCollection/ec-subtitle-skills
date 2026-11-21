from __future__ import annotations

import copy
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from merge_concert_subtitles import render_ass, subtitle_positions  # noqa: E402


class SubtitlePositionTests(unittest.TestCase):
    def setUp(self):
        self.events = [
            {"id": "first", "section_id": "song_01", "start": 1, "end": 3,
             "source_text": "原文", "translation": "译文"},
            {"id": "second", "section_id": "song_01", "start": 4, "end": 6,
             "source_text": "第二句", "translation": "第二句"},
        ]
        self.manifest = {"sections": [{"id": "song_01"}, {"id": "song_02"}],
                         "presentation": {"subtitle_positions": [
                             {"section_id": "song_01", "event_id": "first", "margin_v": 160}]}}

    def test_only_affected_line_moves_and_content_timing_sizes_unchanged(self):
        original = copy.deepcopy(self.events)
        baseline = render_ass(self.events, "sample")
        adjusted = render_ass(self.events, "sample", positions=subtitle_positions(self.manifest))
        self.assertEqual(baseline.replace("song_01,0,0,0,,", "song_01,0,0,160,,", 1), adjusted)
        self.assertEqual(original, self.events)
        self.assertIn(r"\fs80", adjusted)
        self.assertIn(r"\fs57", adjusted)

    def test_default_position_restored_by_removing_override(self):
        self.manifest["presentation"]["subtitle_positions"] = []
        self.assertEqual(render_ass(self.events, "sample"),
                         render_ass(self.events, "sample", positions=subtitle_positions(self.manifest)))

    def test_section_review_only_receives_its_own_positions(self):
        self.assertEqual([], subtitle_positions(self.manifest, {"song_02"}))

    def test_bad_or_stale_positions_rejected(self):
        for value in (0, -1, 901, True, 5.5):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.manifest["presentation"]["subtitle_positions"][0]["margin_v"] = value
                subtitle_positions(self.manifest)
        self.manifest["presentation"]["subtitle_positions"][0]["margin_v"] = 160
        self.manifest["presentation"]["subtitle_positions"][0]["event_id"] = "missing"
        with self.assertRaisesRegex(ValueError, "不存在"):
            render_ass(self.events, "sample", positions=subtitle_positions(self.manifest))


if __name__ == "__main__":
    unittest.main()
