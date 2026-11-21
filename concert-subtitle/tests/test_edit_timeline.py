from __future__ import annotations

import copy
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from build_review_clips import render_review_video  # noqa: E402
from common import read_json  # noqa: E402
from edit_timeline import (  # noqa: E402
    concat_filter, edit_map, map_captions, map_chapters, map_timeline, output_duration,
)
from gpu_queue import run_queued  # noqa: E402
from merge_concert_subtitles import output_subtitles, render_ass  # noqa: E402
from render_policy import verify_encoded_media  # noqa: E402
from song_progress import _subtitle_filter  # noqa: E402


class EditTimelineTests(unittest.TestCase):
    def setUp(self):
        self.manifest = {"duration_seconds": 8, "sections": [{"id": "song_01"}],
                         "presentation": {"keep_ranges": [{"start": 1, "end": 3}, {"start": 5, "end": 7}]}}
        self.mapping = edit_map(self.manifest)

    def test_optional_and_cumulative_origin(self):
        self.assertIsNone(edit_map({"duration_seconds": 8}))
        self.assertEqual(4, output_duration(self.manifest))
        self.assertEqual([0, 2], [row["output_start"] for row in self.mapping])
        self.assertEqual([2, 4], [row["output_end"] for row in self.mapping])

    def test_invalid_ranges_rejected(self):
        for ranges in ([], [{"start": -1, "end": 3}], [{"start": 0, "end": 9}],
                       [{"start": 3, "end": 3}], [{"start": 0, "end": float("nan")}],
                       [{"start": 2, "end": 4}, {"start": 3, "end": 5}]):
            with self.subTest(ranges=ranges), self.assertRaises(ValueError):
                edit_map({"duration_seconds": 8, "presentation": {"keep_ranges": ranges}})

    def test_adjacent_ranges_do_not_split_caption(self):
        mapping = edit_map({"duration_seconds": 8, "presentation": {
            "keep_ranges": [{"start": 1, "end": 3}, {"start": 3, "end": 5}]}})
        self.assertEqual(1, len(mapping))
        self.assertEqual(1, map_captions([{"start": 2, "end": 4}], mapping)[0]["start"])

    def test_deleted_captions_removed_and_retained_text_unchanged(self):
        events = [{"id": "a", "start": 1, "end": 3, "source_text": "原文"},
                  {"id": "b", "start": 3, "end": 5},
                  {"id": "c", "start": 5.5, "end": 7}]
        original = copy.deepcopy(events)
        mapped = map_captions(events, self.mapping)
        self.assertEqual(["a", "c"], [event["id"] for event in mapped])
        self.assertEqual([(0, 2), (2.5, 4)], [(e["start"], e["end"]) for e in mapped])
        self.assertEqual(events, original)

    def test_cut_through_caption_is_not_silently_truncated(self):
        for start, end in ((0, 2), (2, 4), (2, 6), (0, 8)):
            with self.subTest(start=start), self.assertRaisesRegex(ValueError, "穿过字幕"):
                map_captions([{"start": start, "end": end}], self.mapping)

    def test_progress_and_chapters_share_caption_time(self):
        sections = [{"type": "song", "start": 0, "end": 4, "title": "A"},
                    {"type": "mc", "start": 4, "end": 5},
                    {"type": "song", "start": 5, "end": 8, "title": "B"}]
        mapped = map_timeline(sections, self.mapping)
        self.assertEqual([(0, 2), (2, 4)], [(s["start"], s["end"]) for s in mapped])
        self.assertEqual(["曲1", "曲2"], [s["label"] for s in mapped])
        chapters = map_chapters([{"start": 1}, {"start": 3}, {"start": 5}], self.mapping)
        self.assertEqual([0, 2], [c["start"] for c in chapters])

    def test_same_song_across_removed_instrumental_is_single_progress_block(self):
        mapped = map_timeline([{"type": "song", "start": 0, "end": 8}], self.mapping)
        self.assertEqual(1, len(mapped))
        self.assertEqual(4, mapped[0]["end"])

    def test_deleted_position_override_dropped_without_changing_source(self):
        self.manifest["presentation"]["subtitle_positions"] = [
            {"section_id": "song_01", "event_id": "gone", "margin_v": 160}]
        events = [{"section_id": "song_01", "id": "gone", "start": 3, "end": 4},
                  {"section_id": "song_01", "id": "keep", "start": 5, "end": 6}]
        mapped, positions = output_subtitles(self.manifest, events)
        self.assertEqual([], positions)
        self.assertEqual(2, mapped[0]["start"])
        self.assertEqual(5, events[1]["start"])

    @unittest.skipUnless(os.environ.get("CONCERT_TEST_FFMPEG"), "set CONCERT_TEST_FFMPEG for real media regression")
    def test_real_preview_and_captioned_media_keep_audio_video_content(self):
        ffmpeg = Path(os.environ["CONCERT_TEST_FFMPEG"])
        ffprobe = ffmpeg.with_name("ffprobe.exe" if os.name == "nt" else "ffprobe")
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source, preview, final = [root / name for name in ("source.mp4", "preview.mp4", "final.mp4")]
            # Red then blue, with a continuous tone; cuts retain two seconds of each
            subprocess.run([str(ffmpeg), "-v", "error", "-f", "lavfi", "-i", "color=red:s=320x180:r=25:d=4",
                            "-f", "lavfi", "-i", "color=blue:s=320x180:r=25:d=4",
                            "-f", "lavfi", "-i", "sine=frequency=440:duration=8",
                            "-filter_complex", "[0:v][1:v]concat=n=2:v=1:a=0[v]", "-map", "[v]", "-map", "2:a",
                            "-c:v", "libx264", "-c:a", "aac", str(source)], check=True, capture_output=True)
            timing = render_review_video(source=source, output_path=preview, start=0, end=4,
                                         ffmpeg=ffmpeg, mapping=self.mapping)
            self.assertGreater(timing["encoding_seconds"], 0)
            ass = root / "captions.ass"
            ass.write_text(render_ass([{"start": 0, "end": 2, "source_text": "A", "translation": "B"}], "fixture"), encoding="utf-8")
            command = [str(ffmpeg), "-v", "error", "-i", str(source), "-filter_complex",
                       concat_filter(self.mapping) + ";[editv]" + _subtitle_filter(ass, ass) + "[out]",
                       "-map", "[out]", "-map", "[edita]", "-c:v", "libx264", "-c:a", "aac", str(final)]
            subprocess.run(command, check=True, capture_output=True)
            verified = verify_encoded_media(ffmpeg, final, source=source, expected_duration=4)
            self.assertEqual("passed", verified["verification"]["full_decode"])
            with self.assertRaisesRegex(ValueError, "成片时长"):
                verify_encoded_media(ffmpeg, final, source=source)
            import json
            for video in (preview, final):
                probe = json.loads(subprocess.check_output([str(ffprobe), "-v", "error", "-show_format",
                                                            "-show_streams", "-of", "json", str(video)]))
                self.assertAlmostEqual(4, float(probe["format"]["duration"]), delta=0.12)
                self.assertEqual({"audio", "video"}, {s["codec_type"] for s in probe["streams"]})
                subprocess.run([str(ffmpeg), "-v", "error", "-i", str(video), "-f", "null", "-"], check=True, capture_output=True)
                for at, channel in ((0.5, 0), (2.5, 2)):
                    pixel = subprocess.check_output([str(ffmpeg), "-v", "error", "-ss", str(at), "-i", str(video),
                                                     "-vf", "crop=16:16:0:0,scale=1:1", "-frames:v", "1",
                                                     "-f", "rawvideo", "-pix_fmt", "rgb24", "-"])
                    self.assertGreater(pixel[channel], 180)
                audio = subprocess.check_output([str(ffmpeg), "-v", "error", "-i", str(video), "-vn", "-ac", "1",
                                                 "-ar", "8000", "-f", "s16le", "-"])
                self.assertGreater(len(audio), 62000)
                self.assertGreater(len(set(audio)), 10)


class ExecutionTimingTests(unittest.TestCase):
    def test_queue_execution_records_history_not_just_latest(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            for _ in range(2):
                self.assertEqual(0, run_queued(root, "same-task", [sys.executable, "-c", "pass"],
                                              queue_dir_override=root / "queue"))
            history = list((root / "gpu-runs" / "history").glob("*.json"))
            self.assertEqual(2, len(history))
            for path in history:
                record = read_json(path)
                self.assertGreater(record["execution_seconds"], 0)
                self.assertLessEqual(record["started_at"], record["finished_at"])

    def test_failed_launch_keeps_timing_and_releases_lock(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            with patch("gpu_queue.subprocess.run", side_effect=OSError("launch failed")), self.assertRaises(OSError):
                run_queued(root, "failed", ["not-a-command"], queue_dir_override=root / "queue")
            record = read_json(root / "gpu-runs" / "failed.last.json")
            self.assertEqual("failed", record["status"])
            self.assertIn("finished_at", record)
            self.assertFalse((root / "queue" / "gpu.lock").exists())


if __name__ == "__main__":
    unittest.main()
