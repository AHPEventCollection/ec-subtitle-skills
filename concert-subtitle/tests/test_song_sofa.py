import copy
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from build_review_clips import build_review_clips, build_source_preview, readback_ass  # noqa: E402
from common import file_sha256, load_events, package_input_hash, read_json, write_json  # noqa: E402
from song_sofa import accept_retime, adopt, read_alignment, require_song_sofa, rows_from_plan  # noqa: E402
from merge_concert_subtitles import render_ass  # noqa: E402
from test_skill import write_valid_song  # noqa: E402
from validate_section import validate_section  # noqa: E402
from review_section import record_review  # noqa: E402


class SofaContractTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.section = self.root / "run/sections/song_01"
        write_valid_song(self.section)

    def test_verified_actual_output_is_required_not_method_label(self):
        require_song_sofa(self.section)
        write_json(self.section / "report.json", {"alignment_method": "sofa", "sofa_completed": True})
        result = validate_section(self.section, persist=False)
        self.assertIn("song_sofa_unverified", [f["code"] for f in result["hard_failures"]])
        self.assertFalse((self.section / "gate_report.json").exists())

    def test_modified_raw_inputs_outputs_and_receipts_are_rejected(self):
        report = read_json(self.section / "report.json")
        receipt = read_json(self.section / report["sofa_alignment"]["path"])
        for name in ("audio", "lyrics", "plan", "lab", "htk", "aligned", "sofa_run", "separation_run"):
            with self.subTest(name=name):
                target = self.section / receipt["files"][name]["path"]
                before = target.read_bytes()
                target.write_bytes(before + b"changed")
                with self.assertRaises(ValueError):
                    require_song_sofa(self.section)
                target.write_bytes(before)

    def test_changed_package_even_with_recomputed_hash_is_stale(self):
        package = read_json(self.section / "input.json")
        package["section_start"] += 1
        package["input_hash"] = package_input_hash(package)
        write_json(self.section / "input.json", package)
        with self.assertRaisesRegex(ValueError, "工作包"):
            require_song_sofa(self.section)

    def test_success_label_and_fresh_hash_do_not_replace_actual_output(self):
        report = read_json(self.section / "report.json")
        receipt_path = self.section / report["sofa_alignment"]["path"]
        original = read_json(receipt_path)
        for name, content in (("htk", ""), ("sofa_run", '{"status":"failed","returncode":1}')):
            with self.subTest(name=name):
                receipt = copy.deepcopy(original)
                target = self.section / receipt["files"][name]["path"]
                before = target.read_bytes()
                target.write_text(content, encoding="utf-8")
                receipt["files"][name]["sha256"] = file_sha256(target)
                write_json(receipt_path, receipt)
                report["sofa_alignment"]["sha256"] = file_sha256(receipt_path)
                write_json(self.section / "report.json", report)
                with self.assertRaises(ValueError):
                    require_song_sofa(self.section)
                target.write_bytes(before)

    def test_post_sofa_whisper_axis_missing_lines_and_adlib_fail(self):
        original = load_events(self.section / "events.json")
        cases = []
        for key, value in (("start", .7), ("end", 3.9), ("source_text", "wrong"), ("id", "other")):
            events = copy.deepcopy(original)
            events[0][key] = value
            cases.append(events)
        cases += [original[:1], original[::-1], original + [dict(original[0], role="lyric_adlib")]]
        for events in cases:
            with self.subTest(events=events):
                with self.assertRaises(ValueError):
                    require_song_sofa(self.section, events=events)

    def test_translation_and_singing_color_do_not_invalidate_timing(self):
        events = load_events(self.section / "events.json")
        events[0].update(translation="新翻译", singing_parts=[])
        require_song_sofa(self.section, events=events)

    def test_bad_htk_and_timed_plan_rejected(self):
        target = self.root / "raw.lab"
        rows = [{"id": "a", "source_text": "あ", "phones": ["a"]}]
        for raw in ("0 0 a", "-1 100 a", "0 100 b", "0 300000000 a", "10 100 a\n90 120 SP", ""):
            target.write_text(raw)
            with self.assertRaises(ValueError):
                read_alignment(target, rows, 20)
        with self.assertRaises(ValueError):
            rows_from_plan({"lines": [dict(rows[0], start=1)]})

    def test_old_pass_and_approval_cannot_hide_missing_sofa(self):
        validate_section(self.section)
        record_review(self.section, "approve", {"full_section"}, "fixture", "test")
        report = read_json(self.section / "report.json")
        receipt = self.section / report["sofa_alignment"]["path"]
        receipt.unlink()
        with self.assertRaises((ValueError, FileNotFoundError)):
            record_review(self.section, "approve", {"full_section"}, "", "test")

    def test_all_delivery_modes_fail_before_creating_output(self):
        source = self.root / "source.mp4"
        source.write_bytes(b"fixture")
        manifest = {"source_media": str(source), "sections": [
            {"id": "song_01", "type": "song", "title": "歌", "start": 10, "end": 30}]}
        report = read_json(self.section / "report.json")
        report.pop("sofa_alignment")
        write_json(self.section / "report.json", report)
        before = {p: file_sha256(p) for p in self.section.rglob("*") if p.is_file()}
        with patch("build_review_clips.load_manifest", return_value=manifest), patch(
            "build_review_clips.render_review_video") as render:
            for mode in ("sections", "source", "preview"):
                with self.subTest(mode=mode), self.assertRaises(ValueError):
                    if mode == "sections":
                        build_review_clips(self.root)
                    else:
                        build_source_preview(self.root, lightweight_video=mode == "preview")
            render.assert_not_called()
        self.assertFalse((self.root / "待检查").exists())
        self.assertEqual(before, {p: file_sha256(p) for p in self.section.rglob("*") if p.is_file()})

    def test_mc_is_not_sent_to_sofa(self):
        require_song_sofa(self.section, package={"section_type": "mc"}, events=[], report={})

    def test_auxiliary_review_exports_cannot_bypass_sofa(self):
        import repetition_review
        import structure_review
        import retime_adapter
        write_json(self.section / "report.json", {})
        context = {"section_dir": self.section, "directory": self.section,
                   "package": read_json(self.section / "input.json"),
                   "events": load_events(self.section / "events.json")}
        with patch("repetition_review._section_context", return_value=context), patch(
            "structure_review.context", return_value=context):
            for module in (repetition_review, structure_review):
                for action in (module.prepare_section, module.propose_section):
                    with self.subTest(action=action), self.assertRaisesRegex(ValueError, "SOFA"):
                        action(self.root, "song_01")
        with self.assertRaisesRegex(ValueError, "SOFA"):
            retime_adapter.export_bundle(self.section, {"kind": "concert"}, self.root / "review.json")
        self.assertFalse((self.root / "run/review").exists())
        self.assertFalse((self.root / "review.json").exists())

    def test_sofa_success_does_not_bypass_other_delivery_gates(self):
        events = load_events(self.section / "events.json")
        events[0]["translation"] = ""
        write_json(self.section / "events.json", {"events": events})
        require_song_sofa(self.section)
        source = self.root / "source.mp4"
        source.write_bytes(b"fixture")
        package = read_json(self.section / "input.json")
        manifest = {"source_media": str(source), "sections": [{"id": "song_01", "type": "song",
            "start": package["section_start"], "end": package["section_end"]}]}
        with patch("build_review_clips.load_manifest", return_value=manifest):
            with self.assertRaisesRegex(ValueError, "missing_translation"):
                build_source_preview(self.root)
        self.assertFalse((self.root / "待检查").exists())

    def test_actual_ass_readback_detects_output_changes(self):
        path = self.root / "candidate.ass"
        path.write_text("different", encoding="utf-8")
        with self.assertRaises(ValueError):
            readback_ass(path, "expected")

    def test_explicit_human_retime_preserved_and_still_requires_sofa(self):
        events = load_events(self.section / "events.json")
        events[0].update(start=1.2, end=3.1)
        path = self.root / "human.ass"
        path.write_text(render_ass(events, "human fixture"), encoding="utf-8")
        before = path.read_bytes()
        accept_retime(self.section, path)
        require_song_sofa(self.section)
        self.assertEqual(1.2, load_events(self.section / "events.json")[0]["start"])
        self.assertEqual("stale", read_json(self.section / "status.json")["status"])
        self.assertEqual(before, path.read_bytes())
        revised = load_events(self.section / "events.json")
        revised[0]["translation"] = "后续修订翻译"
        write_json(self.section / "events.json", {"events": revised})
        require_song_sofa(self.section)
        report = read_json(self.section / "report.json")
        with self.assertRaisesRegex(ValueError, "人工"):
            adopt(self.section, self.section / report["sofa_alignment"]["path"])
        saved = self.section / report["sofa_human_retime"]["subtitle"]["path"]
        saved.write_bytes(before + b"tampered")
        with self.assertRaises(ValueError):
            require_song_sofa(self.section)

    def test_human_label_does_not_exempt_missing_sofa(self):
        events = load_events(self.section / "events.json")
        path = self.root / "human.ass"
        path.write_text(render_ass(events, "human fixture"), encoding="utf-8")
        write_json(self.section / "report.json", {"human_approved": True})
        with self.assertRaises(ValueError):
            accept_retime(self.section, path)


if __name__ == "__main__":
    unittest.main()
