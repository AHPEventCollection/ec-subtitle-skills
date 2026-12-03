import copy
import sys
import tempfile
import unittest
import wave
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from build_review_clips import build_review_clips, build_source_preview, readback_ass  # noqa: E402
from common import file_sha256, load_events, package_input_hash, read_json, write_json  # noqa: E402
from song_sofa import accept_retime, adopt, read_alignment, require_song_sofa, rows_from_plan  # noqa: E402
from song_sofa import SCHEMA, artifact, read_alignment_evidence  # noqa: E402
from sofa_phone_evidence import diagnose_silence, split_phone_line  # noqa: E402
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

    def test_line_phones_match_htk_and_split_at_real_boundary(self):
        raw = self.root / "phones.lab"
        raw.write_text("1000123 3000123 a\n3000123 3100123 AP\n3100123 6000123 i\n", encoding="utf-8")
        rows = [{"id": "lyric_1", "source_text": "あい", "phones": ["a", "i"]}]
        aligned, sidecar = read_alignment_evidence(raw, rows, 2)
        line = sidecar["lines"][0]
        self.assertEqual(2, sidecar["phone_count"])
        self.assertEqual(["a", "i"], [p["phone"] for p in line["phones"]])
        self.assertEqual((1000123, 6000123), (line["phones"][0]["htk_start"], line["phones"][-1]["htk_end"]))
        self.assertEqual((aligned[0]["start"], aligned[0]["end"]), (line["start"], line["end"]))
        original = copy.deepcopy(line)
        parts = split_phone_line(line, [1], [1])
        self.assertEqual([("あ", 0.1, 0.3), ("い", 0.31, 0.6)],
                         [(p["source_text"], p["start"], p["end"]) for p in parts])
        self.assertEqual(line, original)
        with self.assertRaises(ValueError):
            split_phone_line(line, [1], [2])

    def test_new_receipt_requires_sidecar_and_verifies_it_against_raw(self):
        report_path = self.section / "report.json"
        report = read_json(report_path)
        receipt_path = self.section / report["sofa_alignment"]["path"]
        receipt = read_json(receipt_path)
        plan = read_json(self.section / receipt["files"]["plan"]["path"])
        raw = self.section / receipt["files"]["htk"]["path"]
        _, sidecar = read_alignment_evidence(raw, plan["lines"], 20)
        target = receipt_path.with_name("line_phones.json")
        receipt["schema"] = SCHEMA

        def bind_receipt():
            write_json(receipt_path, receipt)
            report["sofa_alignment"] = artifact(receipt_path, self.section)
            write_json(report_path, report)

        bind_receipt()
        with self.assertRaisesRegex(ValueError, "材料不完整"):
            require_song_sofa(self.section)
        write_json(target, sidecar)
        receipt["files"]["line_phones"] = artifact(target, self.section)
        bind_receipt()
        require_song_sofa(self.section)
        sidecar["lines"][0]["phones"][0]["phone"] = "i"
        write_json(target, sidecar)
        receipt["files"]["line_phones"] = artifact(target, self.section)
        bind_receipt()
        with self.assertRaisesRegex(ValueError, "句内音素侧车.*不一致"):
            require_song_sofa(self.section)

    def test_vocal_silence_detects_leading_trailing_and_internal_overlaps(self):
        vocals = self.root / "vocals.wav"
        voiced, quiet = b"\x00\x20" * 1000, b"\x00\x00" * 1000
        with wave.open(str(vocals), "wb") as wav:
            wav.setparams((1, 2, 1000, 0, "NONE", "not compressed"))
            wav.writeframes(quiet * 2 + voiced * 2 + quiet * 2 + voiced * 2 + quiet * 2)
        scan, flags = diagnose_silence(vocals, [
            {"id": "tight", "start": 1.95, "end": 4.05}, {"id": "lead", "start": 1.0, "end": 3.0},
            {"id": "tail", "start": 7.0, "end": 9.0}, {"id": "middle", "start": 3.0, "end": 7.0},
        ])
        self.assertEqual({"status": "checked", "long_silence_count": 3}, scan)
        self.assertEqual({"lead": ["start_in_silence"], "tail": ["end_in_silence"],
                          "middle": ["internal_silence"]}, {flag["id"]: flag["kinds"] for flag in flags})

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
