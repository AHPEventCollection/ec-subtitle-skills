import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS if SCRIPTS.exists() else Path(__file__).parent))
import retime_adapter as a  # noqa: E402

SRT = b"1\r\n00:00:01,000 --> 00:00:02,000\r\nInvented translation A\r\nInvented source A\r\n\r\n2\r\n00:00:03,000 --> 00:00:04,000\r\nInvented translation B\r\nInvented source B\r\n"
ASS = b"\xef\xbb\xbf[Script Info]\r\nTitle: Synthetic\r\n[V4+ Styles]\r\nStyle: Custom,Arial,45,&H00FFFFFF\r\n[Events]\r\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\r\nComment: 0,0:00:00.00,0:00:01.00,Custom,,0,0,0,,Keep\r\nDialogue: 3,0:00:01.00,0:00:02.00,Custom,Actor,12,13,14,fx,{\\pos(99,200)\\fad(10,20)}Invented, source\\NTranslation\r\n"


class TimingTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.out = self.root / "review.json"

    def tearDown(self):
        self.temp.cleanup()

    def put(self, name, value):
        path = self.root / name
        a.atomic(path, value if isinstance(value, bytes) else a.encoded(value))

    def prepare(self, kind="srt"):
        target = {
            "srt": "candidate.srt",
            "ass": "subtitle/master.ass",
            "official": "review/alignment/candidates/official-subtitle.srt",
            "concert": "events.json",
        }[kind]
        if kind == "concert":
            self.put(
                "input.json",
                {
                    "section_start": 120,
                    "section_end": 130,
                    "audio_context_origin": 118,
                    "input_hash": "existing-contract",
                },
            )
            self.put(
                target,
                {
                    "section_id": "test",
                    "extra": "keep",
                    "events": [
                        {
                            "id": "event1",
                            "start": 1,
                            "end": 2,
                            "source_text": "Invented source",
                            "translation": "Invented translation",
                            "role": "lyric_adlib",
                            "evidence": ["manual"],
                            "custom": {"x": 1},
                        }
                    ],
                },
            )
            self.put(
                "review_decision.json",
                {"decision": "approved", "result_hash": "old", "notes": "keep"},
            )
            self.put("status.json", {"status": "approved", "history": []})
            self.put("report.json", {"keep": True})
        else:
            self.put(target, ASS if kind == "ass" else SRT)
        if kind == "official":
            tsv = b"line\tstart_ms\tend_ms\tjapanese\tchinese\n1\t1000\t2000\tInvented source A\tInvented translation A\n2\t3000\t4000\tInvented source B\tInvented translation B\n"
            self.put("review/official-subtitle/source-cues.tsv", tsv)
            self.put("review/official-subtitle/translation.tsv", tsv)
        self.config = {
            "kind": kind,
            "target": target,
            "duration_ms": 10000,
            "title": "Synthetic test",
        }
        self.bundle = a.export_bundle(self.root, self.config, self.out)
        self.patch = {
            k: self.bundle[k]
            for k in ["schema", "bundle_id", "source_hash", "base_revision"]
        }
        self.patch["cues"] = [
            {k: c[k] for k in ["id", "start_ms", "end_ms"]} for c in self.bundle["cues"]
        ]
        self.patch["cues"][0]["start_ms"] = 1100
        return target

    def run_patch(self, **kw):
        self.put("patch.json", self.patch)
        return a.apply_patch(
            self.root,
            self.out.with_suffix(".source.json"),
            self.root / "patch.json",
            **kw,
        )

    def test_official_sync_frozen_and_backup(self):
        target = self.prepare("official")
        frozen = (self.root / "review/official-subtitle/source-cues.tsv").read_bytes()
        result = self.run_patch()
        self.assertTrue(result["applied"])
        self.assertIn(b"00:00:01,100", (self.root / target).read_bytes())
        self.assertIn(
            b"\t1100\t2000\t",
            (self.root / "review/official-subtitle/translation.tsv").read_bytes(),
        )
        self.assertEqual(
            frozen,
            (self.root / "review/official-subtitle/source-cues.tsv").read_bytes(),
        )
        self.assertEqual(SRT, (self.root / result["backup"] / target).read_bytes())
        with self.assertRaisesRegex(ValueError, "源版本"):
            self.run_patch()

    def test_ass_only_time_bytes(self):
        target = self.prepare("ass")
        with self.assertRaisesRegex(ValueError, "受保护"):
            self.run_patch()
        self.run_patch(allow_ass=True)
        self.assertEqual(
            ASS.replace(b"Dialogue: 3,0:00:01.00", b"Dialogue: 3,0:00:01.10"),
            (self.root / target).read_bytes(),
        )

    def test_ass_centisecond_quantization_rejected(self):
        self.prepare("ass")
        self.patch["cues"][0]["start_ms"] = 1101
        with self.assertRaisesRegex(ValueError, "精度"):
            self.run_patch(allow_ass=True)

    def test_concert_preserves_fields_invalidates_approval(self):
        self.prepare("concert")
        before = a.read_json(self.root / "events.json")
        self.assertEqual(120000, self.bundle["section_start_ms"])
        self.assertEqual(2000, self.bundle["context_audio_offset_ms"])
        self.run_patch()
        after = a.read_json(self.root / "events.json")
        before["events"][0]["start"] = 1.1
        self.assertEqual(before, after)
        self.assertEqual(
            "needs_review", a.read_json(self.root / "status.json")["status"]
        )
        self.assertEqual(
            "stale", a.read_json(self.root / "review_decision.json")["decision"]
        )
        self.assertEqual({"keep": True}, a.read_json(self.root / "report.json"))

    def test_changed_input_or_review_conflicts(self):
        self.prepare("concert")
        self.put("review_decision.json", {"decision": "approved", "result_hash": "new"})
        with self.assertRaisesRegex(ValueError, "源版本"):
            self.run_patch()

    def test_bad_times_leave_source_untouched(self):
        target = self.prepare()
        for start, end in [
            (2000, 2000),
            (-1, 2000),
            (1, 10001),
            (True, 2000),
            (float("inf"), 2000),
            (1000, 3100),
        ]:
            with self.subTest(start=start, end=end):
                self.patch["cues"][0].update(start_ms=start, end_ms=end)
                with self.assertRaises((ValueError, OverflowError)):
                    self.run_patch()
                self.assertEqual(SRT, (self.root / target).read_bytes())

    def test_text_and_id_injection_rejected(self):
        self.prepare()
        self.patch["cues"][0]["translation"] = "Changed"
        with self.assertRaisesRegex(ValueError, "正文"):
            self.run_patch()
        del self.patch["cues"][0]["translation"]
        self.patch["cues"][0]["id"] = "other"
        with self.assertRaisesRegex(ValueError, "正文"):
            self.run_patch()

    def test_dry_run_no_mutation(self):
        target = self.prepare()
        result = self.run_patch(dry_run=True)
        self.assertFalse(result["applied"])
        self.assertEqual(SRT, (self.root / target).read_bytes())
        self.assertFalse((self.root / ".retime/import.lock").exists())

    def test_atomic_failure_rolls_back(self):
        target = self.prepare("official")
        original = a.atomic

        def fail_once(path, data):
            if (
                path == self.root / "review/official-subtitle/translation.tsv"
                and b"\t1100\t" in data
            ):
                raise OSError("injected failure")
            original(path, data)

        with patch.object(a, "atomic", side_effect=fail_once):
            with self.assertRaises(OSError):
                self.run_patch()
        self.assertEqual(SRT, (self.root / target).read_bytes())
        self.assertFalse((self.root / ".retime/import.lock").exists())

    def test_path_escape_and_lock(self):
        with self.assertRaisesRegex(ValueError, "工程内"):
            a.safe(self.root, "../escape")
        self.prepare()
        self.put(".retime/import.lock", b"interrupted")
        with self.assertRaisesRegex(ValueError, "中断"):
            self.run_patch()

    def test_export_cannot_overwrite_source(self):
        self.prepare("concert")
        original = (self.root / "events.json").read_bytes()
        with self.assertRaisesRegex(ValueError, "覆盖"):
            a.export_bundle(self.root, self.config, self.root / "events.json")
        self.assertEqual(original, (self.root / "events.json").read_bytes())

    def test_source_mapping_stores_portable_relative_path(self):
        self.prepare()
        config = {**self.config, "target": str(self.root / "candidate.srt")}
        a.export_bundle(self.root, config, self.out)
        self.assertEqual(
            "candidate.srt",
            a.read_json(self.out.with_suffix(".source.json"))["config"]["target"],
        )

    def test_official_frozen_text_mismatch(self):
        self.prepare("official")
        self.put(
            "review/official-subtitle/source-cues.tsv",
            b"line\tstart_ms\tend_ms\tjapanese\tchinese\n",
        )
        with self.assertRaises(ValueError):
            a.export_bundle(self.root, self.config, self.out)

    def test_same_ass_time_groups_preserve_multiple_dialogues(self):
        self.prepare("ass")
        data = (
            ASS + b"Dialogue: 0,0:00:01.00,0:00:02.00,Second,,0,0,0,,Other overlay\r\n"
        )
        self.put(self.config["target"], data)
        self.bundle = a.export_bundle(self.root, self.config, self.out)
        self.patch.update(
            {
                k: self.bundle[k]
                for k in ["schema", "bundle_id", "source_hash", "base_revision"]
            }
        )
        self.run_patch(allow_ass=True)
        expected = data.replace(
            b"Dialogue: 3,0:00:01.00,", b"Dialogue: 3,0:00:01.10,"
        ).replace(b"Dialogue: 0,0:00:01.00,", b"Dialogue: 0,0:00:01.10,")
        self.assertEqual(expected, (self.root / self.config["target"]).read_bytes())


if __name__ == "__main__":
    unittest.main()
