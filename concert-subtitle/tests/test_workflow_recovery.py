"""Regression cases from cross-host concert production failures."""
import argparse
import copy
import json
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from evaluate_subtitle_timing import build_report, render_text  # noqa: E402
from merge_concert_subtitles import render_ass, subtitle_positions  # noqa: E402
from production_stats import antigravity_records, calculate, execution_record, token_usage  # noqa: E402
from review_wave import write_waveform  # noqa: E402
from transcribe import _whisper_batch_stride, _worker, transcription_windows  # noqa: E402


def at(second):
    return f"2026-01-01T00:00:{second:02d}+00:00"


class WorkflowRecoveryTests(unittest.TestCase):
    def test_horizontal_avoidance_is_local_and_survives_render(self):
        events = [{"id": str(i), "section_id": "s", "start": i, "end": i + 0.9,
                   "source_text": "原文", "translation": "中文"} for i in range(2)]
        before = copy.deepcopy(events)
        manifest = {"sections": [{"id": "s"}], "presentation": {"subtitle_positions": [
            {"section_id": "s", "event_id": "0", "x": 750, "alignment": 2}]}}
        result = render_ass(events, "fixture", positions=subtitle_positions(manifest))
        lines = [line for line in result.splitlines() if line.startswith("Dialogue:")]
        self.assertIn(r"\an2\pos(750,1022)", lines[0])
        self.assertNotIn(r"\pos", lines[1])
        self.assertIn(r"\fs80", lines[0])
        self.assertIn(r"\fs57", lines[0])
        self.assertEqual(before, events)
        for changes in ({"x": True}, {"x": -10}, {"alignment": 9}, {"unknown": 1}):
            manifest["presentation"]["subtitle_positions"][0].update(changes)
            with self.assertRaises(ValueError):
                subtitle_positions(manifest)
            manifest["presentation"]["subtitle_positions"][0] = {"section_id": "s", "event_id": "0", "x": 750}

    def test_waveform_needs_no_hardlink_and_never_overwrites_existing(self):
        with tempfile.TemporaryDirectory() as tmp, patch("os.link", side_effect=PermissionError):
            path = Path(tmp) / "preview.waveform.json"
            data = {"duration": 1.0, "peaks": [0.1, 1.0]}
            write_waveform(path, data)
            before = path.stat().st_mtime_ns
            write_waveform(path, data)
            self.assertEqual(before, path.stat().st_mtime_ns)
            with self.assertRaises(FileExistsError):
                write_waveform(path, {"duration": 2.0})
            self.assertEqual(data, json.loads(path.read_text()))

    def test_audio_windows_cover_decoded_tail_without_overshoot(self):
        for overlap in (0.0, 3.0):
            for actual, requested in ((60, 60.25), (60.01, 60), (59.97, 60), (0.01, 0.03)):
                with self.subTest(overlap=overlap, actual=actual):
                    clips, evidence = transcription_windows(round(actual * 16000), 16000, requested, overlap)
                    self.assertEqual(0, clips[0]["start"])
                    self.assertEqual(actual, clips[-1]["end"])
                    self.assertEqual(actual, evidence["decoded_duration"])
                    self.assertEqual(overlap, evidence["overlap_seconds"])
                    self.assertTrue(all(0 <= row["start"] < row["end"] <= actual for row in clips))
                    for a, b in zip(clips, clips[1:]):
                        self.assertAlmostEqual(overlap, a["end"] - b["start"])
            for samples, requested in ((0, 60), (16000, 1.251), (16000, .749), (16000, float("nan"))):
                with self.assertRaises(ValueError):
                    transcription_windows(samples, 16000, requested, overlap)

    def test_worker_passes_same_decoded_samples_to_whisper(self):
        decoded = [0.0] * 16001
        observed = {}
        class Pipeline:
            def __init__(self, **kwargs):
                pass
            def transcribe(self, audio, **kwargs):
                observed.update(audio=audio, **kwargs)
                return iter([]), types.SimpleNamespace(duration=len(audio) / 16000)
        fake = types.ModuleType("faster_whisper")
        fake.WhisperModel = lambda *a, **k: object()
        fake.BatchedInferencePipeline = Pipeline
        audio_module = types.ModuleType("faster_whisper.audio")
        audio_module.decode_audio = lambda *a, **k: decoded
        with tempfile.TemporaryDirectory() as tmp, patch.dict(sys.modules, {
            "faster_whisper": fake, "faster_whisper.audio": audio_module
        }), patch.dict("os.environ", {"SUBTITLE_RUNTIME_WHISPER_MODEL": "fixture-model"}):
            audio = Path(tmp) / "audio.flac"
            audio.write_bytes(b"fixture")
            args = argparse.Namespace(audio=str(audio), output=str(Path(tmp) / "result.json"),
                                      duration=1.02, device="cpu", language="ja", section_id=None)
            self.assertEqual(0, _worker(args))
            self.assertIs(decoded, observed["audio"])
            self.assertEqual(16001 / 16000, observed["clip_timestamps"][-1]["end"])

    def test_japanese_sentence_crossing_thirty_seconds_is_merged_without_losing_words(self):
        def segment(seek, entries):
            words = [types.SimpleNamespace(word=text, start=start, end=end, probability=0.91)
                     for text, start, end in entries]
            return types.SimpleNamespace(seek=seek, start=words[0].start, end=words[-1].end,
                                         text="".join(word.word for word in words), words=words,
                                         avg_logprob=-0.2, no_speech_prob=0.1)

        first = [("今日 は", 26.0, 26.8), (" 初めて", 27.5, 28.2), (" ここで", 28.5, 29.5)]
        for overlap, clipped in ((3.0, False), (3.0, True), (0.0, False)):
            rest = [(" 会えて", 29.8 if clipped else 30.0, 31.7), (" 本当に嬉しいです。", 31.8, 34.0)]
            next_window = [(" 初めてここで", 27.45, 29.55), *rest] if overlap else rest
            previous_window = [*first, (" 会え", 29.8, 29.99)] if clipped else first
            segments = [segment(0, previous_window), segment(2700 if overlap else 3000, next_window)]
            calls = []

            def transcribe(audio, *, vad_filter, clip_timestamps, **kwargs):
                self.assertFalse(vad_filter)
                self.assertEqual(35 * 16000, len(audio))
                self.assert_disjoint_clips(clip_timestamps, 35)
                seeks = [round(clip["start"] * 100) for clip in clip_timestamps]
                calls.append(seeks)
                return (item for item in segments if item.seek in seeks), types.SimpleNamespace(duration=35)

            pipeline = types.SimpleNamespace(transcribe=transcribe)
            fake = types.ModuleType("faster_whisper")
            fake.WhisperModel = lambda *a, **k: types.SimpleNamespace(frames_per_second=100)
            fake.BatchedInferencePipeline = lambda **kwargs: pipeline
            audio_module = types.ModuleType("faster_whisper.audio")
            audio_module.decode_audio = lambda *a, **k: range(35 * 16000)
            with self.subTest(overlap=overlap, clipped=clipped), tempfile.TemporaryDirectory() as tmp, patch.dict(sys.modules, {
                "faster_whisper": fake, "faster_whisper.audio": audio_module,
            }), patch.dict("os.environ", {"SUBTITLE_RUNTIME_WHISPER_MODEL": "fixture-model"}):
                audio, output = Path(tmp) / "audio.flac", Path(tmp) / "transcript.json"
                audio.write_bytes(b"fixture")
                args = argparse.Namespace(audio=audio, output=output, duration=35, device="cpu",
                                          language="ja", section_id=None, overlap_seconds=overlap)
                self.assertEqual(0, _worker(args))
                data = json.loads(output.read_text(encoding="utf-8"))
                rows = data["segments"]
                words = [word for row in rows for word in row["words"]]
                self.assertEqual("今日は初めてここで会えて本当に嬉しいです。", "".join(row["text"] for row in rows))
                self.assertEqual([(a, b, 0.91) for _, a, b in first + rest],
                                 [(w["start"], w["end"], w["probability"]) for w in words])
                self.assertTrue(all(a["end"] <= b["start"] for a, b in zip(rows, rows[1:])))
                self.assertEqual([[0], [2700]] if overlap else [[0, 3000]], calls)
                self.assertEqual(len(calls), data["audio_timing"]["whisper_batch_count"])
                self.assertEqual(int(bool(overlap)), data["audio_timing"]["seam_merge"]["seams_deduplicated"])
                self.assertEqual(int(clipped), data["audio_timing"]["seam_merge"]["clipped_words_replaced"])

    def assert_disjoint_clips(self, clips, duration):
        for first, second in zip(clips, clips[1:]):
            self.assertLessEqual(first["end"], second["start"])
        self.assertLessEqual(sum(clip["end"] - clip["start"] for clip in clips), duration)

    def test_even_and_odd_batches_are_merged_in_original_order(self):
        decoded = range(100 * 16000)
        calls, partial_text = [], []

        def transcribe(audio, *, clip_timestamps, **kwargs):
            self.assertIs(audio, decoded)
            self.assertFalse(kwargs["vad_filter"])
            self.assert_disjoint_clips(clip_timestamps, 100)
            starts = [clip["start"] for clip in clip_timestamps]
            calls.append(starts)
            segments = [types.SimpleNamespace(
                seek=round(start * 100), start=start + 1, end=start + 2, text=str(int(start)),
                avg_logprob=-0.1, no_speech_prob=0.1, words=[],
            ) for start in starts]
            return iter(segments), types.SimpleNamespace(duration=100)

        fake = types.ModuleType("faster_whisper")
        fake.WhisperModel = lambda *args, **kwargs: types.SimpleNamespace(frames_per_second=100)
        fake.BatchedInferencePipeline = lambda **kwargs: types.SimpleNamespace(transcribe=transcribe)
        audio_module = types.ModuleType("faster_whisper.audio")
        audio_module.decode_audio = lambda *args, **kwargs: decoded

        def check_partial(path, data):
            with path.with_suffix(".partial.jsonl").open(encoding="utf-8") as handle:
                partial_text.extend(json.loads(line)["text"] for line in handle)
            self.assertEqual(partial_text, [row["text"] for row in data["segments"]])
            self.assertEqual(2, data["audio_timing"]["whisper_batch_count"])
            self.assertEqual(4, data["audio_timing"]["window_count"])

        with tempfile.TemporaryDirectory() as tmp, patch.dict(sys.modules, {
            "faster_whisper": fake, "faster_whisper.audio": audio_module,
        }), patch.dict("os.environ", {"SUBTITLE_RUNTIME_WHISPER_MODEL": "fixture-model"}), patch(
            "transcribe.write_json", side_effect=check_partial,
        ):
            audio, output = Path(tmp) / "audio.flac", Path(tmp) / "result.json"
            audio.write_bytes(b"fixture")
            args = argparse.Namespace(audio=audio, output=output, duration=100, device="cpu",
                                      language="ja", section_id=None, overlap_seconds=3.0)
            self.assertEqual(0, _worker(args))
        self.assertEqual([[0, 54], [27, 81]], calls)
        self.assertEqual(["0", "27", "54", "81"], partial_text)

    def test_more_than_half_overlap_uses_enough_disjoint_batches(self):
        clips, timing = transcription_windows(100 * 16000, 16000, 100, 18.0)
        stride = _whisper_batch_stride(clips, 16000)
        self.assertEqual(3, stride)
        for k in range(stride):
            self.assert_disjoint_clips(clips[k::stride], timing["decoded_duration"])

    def test_antigravity_scope_cache_dedupe_and_missing_timing(self):
        rows = [{"type": "PLANNER_RESPONSE", "created_at": at(5), "step_index": 1,
                 "input_tokens": 20, "cache_read_tokens": 100, "output_tokens": 4},
                {"type": "PLANNER_RESPONSE", "created_at": at(20), "step_index": 2,
                 "input_tokens": 999, "cache_read_tokens": 0, "output_tokens": 8}]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "transcript.jsonl"
            path.write_text("\n".join(json.dumps(row) for row in rows), encoding="utf-8")
            result = antigravity_records(path, "session-a", at(0), at(10), "uncached")
            self.assertEqual(124, token_usage(result["usage"] * 2)["total_tokens"])
            self.assertEqual([], result["agent_intervals"])
            self.assertIn("agent", result["incomplete"])
            with self.assertRaises(ValueError):
                antigravity_records(path, "session-a", at(0), at(10), "total")
            rows[0].update(input_tokens=120, started_at=at(3), finished_at=at(8))
            path.write_text(json.dumps(rows[0]), encoding="utf-8")
            result = antigravity_records(path, "session-a", at(4), at(7), "total")
            self.assertEqual(124, token_usage(result["usage"])["total_tokens"])
            self.assertEqual(1, len(result["agent_intervals"]))
            self.assertEqual([], result["incomplete"])
            rows[0].pop("output_tokens")
            path.write_text(json.dumps(rows[0]), encoding="utf-8")
            result = antigravity_records(path, "session-a", at(0), at(10), "total")
            self.assertFalse(result["usage"])
            self.assertIn("tokens", result["incomplete"])

    def test_empty_complete_needs_evidence_and_render_receipt_is_separate(self):
        data = {"scope": "fixture", "coverage": {"render": "complete"}}
        result = calculate(data)
        self.assertEqual("partial", result["coverage"]["render"])
        self.assertIsNone(result["seconds"]["render"])
        data["zero_work_evidence"] = {"render": "Only subtitle text requested in this task"}
        self.assertEqual(0, calculate(data)["seconds"]["render"])
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "receipt.json"
            path.write_text(json.dumps({"encoding": {"started_at": at(3), "finished_at": at(8),
                                                       "encoding_seconds": 5}}))
            result = execution_record(path, "render", at(0), at(10))
            self.assertEqual(1, len(result["render_intervals"]))
            with self.assertRaises(ValueError):
                execution_record(path, "agent", at(0), at(10))

    def test_mc_diagnostics_distinguish_fixed_and_changing_offset(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ref = [{"start": i * 10, "end": i * 10 + 3, "text": f"第{i}句独立文本"} for i in range(9)]
            (root / "reference.json").write_text(json.dumps(ref))
            for drift, pattern in ((False, "consistent_offset"), (True, "changing_offset")):
                hyp = [{**row, "start": row["start"] - 0.3 + (i * 0.05 if drift else 0),
                        "end": row["end"] - 0.3 + (i * 0.05 if drift else 0)} for i, row in enumerate(ref)]
                (root / "machine.json").write_text(json.dumps(hyp))
                report = build_report(hypothesis_path=root / "machine.json", reference_path=root / "reference.json",
                                      hypothesis_line="last", reference_line="last", sub_frame_rate=None)
                self.assertEqual(pattern, report["offset_diagnostics"]["pattern"])
                self.assertFalse(report["offset_diagnostics"]["automatic_shift"])
                self.assertIn("负值表示机器字幕提前", render_text(report))
            self.assertEqual(ref, json.loads((root / "reference.json").read_text()))


if __name__ == "__main__":
    unittest.main()
