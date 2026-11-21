from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from production_stats import (  # noqa: E402
    calculate, duration_text, human_intervals, report_text, rollout_records,
    seconds, timestamp, token_usage, union_intervals,
)


def at(minutes):
    from datetime import datetime, timedelta, timezone
    return (datetime(2026, 1, 1, tzinfo=timezone.utc) + timedelta(minutes=minutes)).isoformat()


def save(minutes, content="a", document="song_01", **extra):
    return {"at": at(minutes), "document_id": document, "sha256": content * 64,
            "origin": "human_edit", "source": "fixture", **extra}


def interval(start, end):
    return {"start": at(start), "end": at(end), "source": "fixture"}


class ProductionStatsTests(unittest.TestCase):
    def test_15_plus_6_plus_8_plus_15_equals_44_minutes(self):
        spans, count = human_intervals([save(15), save(21, "b"), save(29, "c"), save(149, "d")])
        self.assertEqual(44 * 60, seconds(spans))
        self.assertEqual(4, count)

    def test_first_save_clamped_to_material_availability(self):
        spans, _ = human_intervals([save(5, available_at=at(0))])
        self.assertEqual(300, seconds(spans))

    def test_known_first_start_is_actual_not_capped(self):
        spans, _ = human_intervals([save(40, started_at=at(0))])
        self.assertEqual(2400, seconds(spans))

    def test_duplicate_hash_machine_copy_and_export_do_not_count(self):
        spans, count = human_intervals([save(15), save(120), save(125, "b", origin="copy"),
                                       save(130, "c", origin="machine"), save(135, "d", origin="export"),
                                       save(140, "e", previous_sha256="e" * 64, document="song_02")])
        self.assertEqual(900, seconds(spans))
        self.assertEqual(1, count)

    def test_new_content_export_versions_share_document_id(self):
        spans, count = human_intervals([save(15), save(16), save(17, "b"), save(18, "b")])
        self.assertEqual(17 * 60, seconds(spans))
        self.assertEqual(2, count)

    def test_different_files_share_one_human_timeline(self):
        spans, _ = human_intervals([save(15), save(16, document="song_02"), save(17, document="song_03")])
        self.assertEqual(17 * 60, seconds(spans))

    def test_overlapping_agent_render_and_human_not_added_twice(self):
        report = calculate({"scope": "fixture", "agent_intervals": [interval(0, 30)],
                            "render_intervals": [interval(20, 40)], "human_saves": [save(50)],
                            "coverage": {"agent": "complete", "render": "complete", "human": "complete"}})
        self.assertEqual(600, report["agent_render_overlap_seconds"])
        self.assertEqual(300, report["human_machine_overlap_seconds"])
        self.assertEqual(3000, report["observed_union_seconds"])
        self.assertTrue(report["estimated"])
        self.assertIn("制作耗时 约50分钟", report_text(report))

    def test_sleep_gaps_are_not_counted(self):
        report = calculate({"scope": "fixture", "agent_intervals": [interval(0, 30), interval(500, 510)]})
        self.assertEqual(2400, report["observed_union_seconds"])
        self.assertFalse(report["complete"])

    def test_missing_human_is_not_zero_or_full_total(self):
        report = calculate({"scope": "fixture", "agent_intervals": [interval(0, 30)],
                            "coverage": {"human": "unavailable", "render": "unavailable"}})
        self.assertIsNone(report["seconds"]["human"])
        self.assertIsNone(report["agent_render_overlap_seconds"])
        self.assertIn("已记录部分合计", report_text(report))
        self.assertIn("人工活跃时间估算 缺少记录", report_text(report))

    def test_empty_unspecified_coverage_is_unknown_not_zero(self):
        report = calculate({"scope": "fixture"})
        self.assertIsNone(report["seconds"]["human"])
        self.assertIsNone(report["observed_union_seconds"])
        self.assertNotIn("0分钟", report_text(report))

    def test_timezone_required_and_bad_bounds_rejected(self):
        with self.assertRaises(ValueError):
            timestamp("2026-01-01T00:00:00")
        for spans in ([(2, 1)], [(0, float("nan"))]):
            with self.assertRaises(ValueError):
                union_intervals(spans)
        with self.assertRaises(ValueError):
            human_intervals([save(10, available_at=at(20))])

    def test_duplicate_usage_cached_and_reasoning_not_added_twice(self):
        row = {"response_id": "r1", "source": "fixture", "usage": {
            "input_tokens": 100, "output_tokens": 20, "cached_input_tokens": 80, "reasoning_output_tokens": 10}}
        report = token_usage([row, row])
        self.assertEqual(120, report["total_tokens"])
        self.assertEqual(1, report["calls"])
        self.assertIsNone(token_usage([])["total_tokens"])
        with self.assertRaises(ValueError):
            token_usage([{"response_id": "missing", "source": "fixture", "input_tokens": 5}])
        with self.assertRaises(ValueError):
            token_usage([row, {**row, "usage": {"input_tokens": 101, "output_tokens": 20}}])

    def test_rollout_clips_scope_and_keeps_missing_end_as_gap(self):
        rows = [
            {"timestamp": at(0), "type": "event_msg", "payload": {"type": "task_started", "turn_id": "a"}},
            {"timestamp": at(20), "type": "event_msg", "payload": {"type": "task_complete", "turn_id": "a"}},
            {"timestamp": at(30), "type": "event_msg", "payload": {"type": "task_started", "turn_id": "b"}},
        ]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "fixture.jsonl"
            path.write_text("\n".join(json.dumps(row) for row in rows), encoding="utf-8")
            result = rollout_records(path, at(5), at(35))
        self.assertEqual(900, timestamp(result["agent_intervals"][0]["end"])
                         - timestamp(result["agent_intervals"][0]["start"]))
        self.assertEqual(1, len(result["gaps"]))

    def test_public_rounding(self):
        self.assertEqual("不足1分钟", duration_text(45))
        self.assertEqual("2分钟", duration_text(90))
        self.assertEqual("1小时1分钟", duration_text(3630))


if __name__ == "__main__":
    unittest.main()
