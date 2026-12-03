import csv
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from common import load_events, read_json, write_json  # noqa: E402
from draft_mc import COLUMNS, apply_table, build_table  # noqa: E402
from reflow_mc_events import _split_text, reflow_events  # noqa: E402
from subtitle_core.text_match import normalize_text  # noqa: E402
from test_skill import convert_to_valid_mc, write_mc_assessment, write_valid_song  # noqa: E402
from transcribe import section_transcript_path  # noqa: E402
from validate_section import validate_section  # noqa: E402


class McTimingTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.section = self.root / "run/sections/mc_01"
        write_valid_song(self.section)
        convert_to_valid_mc(self.section)
        write_mc_assessment(self.section)

    def test_overwide_punctuation_removed_and_homophone_edited_keep_real_gap(self):
        first = "皆さんとこの場所で今日の公演を一緒に楽しめて"
        second = "最後まで心の底から本当に嬉しかったです"
        words = [{"text": first + "、", "start": 1.001, "end": 2.423},
                 {"text": second + "。", "start": 3.192, "end": 5.002}]
        transcript = [{"text": first + "、" + second + "。", "start": 1.0, "end": 5.01,
                       "words": words}]
        event = {"id": "mc_01_0001", "start": 1.0, "end": 5.01,
                 "source_text": first.replace("公演", "講演") + second,
                 "translation": "今天能和大家一起享受演出！我真的由衷地感到高兴"}
        output, stats = reflow_events([event], transcript)
        self.assertEqual(1, stats["split_event_count"])
        self.assertEqual(0, stats["estimated_event_count"])
        self.assertEqual(["aligned", "aligned"], [row["timing_quality"] for row in output])
        self.assertEqual([(1.001, 2.423), (3.192, 5.002)], [(row["start"], row["end"]) for row in output])
        self.assertEqual(event["source_text"], "".join(row["source_text"] for row in output))

    def test_unmatched_split_is_estimated_and_gate_reports_every_event(self):
        event = {"id": "mc_01_0001", "start": 1.0, "end": 5.0,
                 "source_text": "さようなら！またね", "translation": "再见！下次见"}
        transcript = [{"text": "星空見物", "start": 1.0, "end": 5.0,
                       "words": [{"text": "星空", "start": 1.0, "end": 1.411},
                                 {"text": "見物", "start": 4.11, "end": 5.0}]}]
        output, stats = reflow_events([event], transcript)
        self.assertEqual(2, stats["estimated_event_count"])
        self.assertEqual(output[0]["end"], output[1]["start"])
        path = self.section / "events.json"
        write_json(path, {"events": output})
        gate = validate_section(self.section, update=False, persist=False)
        flag = next(f for f in gate["review_flags"] if f["code"] == "estimated_mc_timing_review_required")
        self.assertEqual("passed", gate["automatic_result"])
        self.assertEqual(2, flag["count"])
        self.assertEqual([row["id"] for row in output], [row["event_id"] for row in flag["events"]])
        for row in output:
            row.pop("timing_quality")
        write_json(path, {"events": output})
        legacy = validate_section(self.section, update=False, persist=False)
        self.assertEqual("passed", legacy["automatic_result"])
        self.assertNotIn(flag["code"], [f["code"] for f in legacy["review_flags"]])

    def test_draft_revision_recovers_word_times_and_writes_estimate_notes(self):
        segments = [{"text": "今日の公演、楽しかった。", "start": 1.0, "end": 4.0, "words": [
            {"text": "今日の", "start": 1.0, "end": 1.6},
            {"text": "公演、", "start": 1.6, "end": 2.2},
            {"text": "楽しかった。", "start": 2.4, "end": 4.0},
        ]}, {"text": "皆さんと会場で一緒に今日も最後まで楽しめて嬉しいです。"
                      "次にまたここでみんなに会うのを楽しみにしています。",
             "start": 6.0, "end": 12.0, "words": []}]
        write_json(section_transcript_path(self.root, "mc_01"), {"segments": segments})
        rows = build_table(self.root, "mc_01")
        self.assertEqual(["asr_word", "estimated", "estimated"], [row["timing_quality"] for row in rows])
        self.assertTrue(all("必须复核" in row["note"] for row in rows[1:]))
        rows[0].update(japanese="今日の講演楽しかった", start="0.980", end="4.030")
        for row, translation in zip(rows, ["今天的演出很开心", "今天和大家一起看演出很开心", "期待下次见面"]):
            row["chinese"] = translation
        table = self.root / "edited.tsv"
        with table.open("w", encoding="utf-8", newline="") as handle:
            writer = csv.DictWriter(handle, COLUMNS, delimiter="\t")
            writer.writeheader()
            writer.writerows(rows)
        before = table.read_bytes()
        apply_table(self.root, "mc_01", table, force=True)
        self.assertEqual(before, table.read_bytes())
        events = load_events(self.section / "events.json")
        self.assertEqual((1.0, 4.0, "aligned"), (events[0]["start"], events[0]["end"], events[0]["timing_quality"]))
        review = read_json(self.section / "report.json")["mc_draft_timing_review"]
        self.assertEqual([row["id"] for row in events[1:]], [item["event_id"] for item in review])

    def test_word_cuts_never_split_okurigana_inside_real_mc_verbs(self):
        cases = [
            ("みんなで一緒に目いっぱい", "楽しんで", "幸せな一日にするぞ"),
            ("サイサイくんと記念写真", "撮れるので", " 帰りもね間に合うので"),
        ]
        for prefix, verb, continuation in cases:
            with self.subTest(verb=verb):
                text = prefix + verb + continuation
                base = len(normalize_text(prefix))
                safe = len(normalize_text(prefix + verb))
                parts, _ = _split_text(text, 2, 56, word_cuts={base + 1, base + 2, safe})
                self.assertEqual([prefix + verb, continuation.strip()], parts)

    def test_draft_preserves_explicit_asr_word_and_accepts_legacy_header(self):
        transcript = [{"text": "晴れた海", "start": 1.0, "end": 3.0,
                       "words": [{"text": "晴れた", "start": 1.0, "end": 2.1},
                                 {"text": "海", "start": 2.3, "end": 3.0}]}]
        write_json(section_transcript_path(self.root, "mc_01"), {"segments": transcript})
        row, = build_table(self.root, "mc_01")
        self.assertEqual("asr_word", row["timing_quality"])
        row.update(japanese="星空を見た", chinese="看见了星空")
        for fields in (COLUMNS, COLUMNS[:-1]):
            with self.subTest(fields=fields):
                table = self.root / "edited.tsv"
                with table.open("w", encoding="utf-8", newline="") as handle:
                    writer = csv.DictWriter(handle, fields, delimiter="\t", extrasaction="ignore")
                    writer.writeheader()
                    writer.writerow(row)
                apply_table(self.root, "mc_01", table, force=True)
                event, = load_events(self.section / "events.json")
                self.assertEqual((1.0, 3.0), (event["start"], event["end"]))
                if fields == COLUMNS:
                    self.assertEqual("asr_word", event["timing_quality"])
                else:
                    self.assertNotIn("timing_quality", event)

    def test_exact_word_match_inherits_both_transcript_edges(self):
        transcript = [{"text": "楽しんで。", "start": 1.0, "end": 3.0,
                       "words": [{"text": "楽しんで。", "start": 1.0, "end": 3.0}]}]
        write_json(section_transcript_path(self.root, "mc_01"), {"segments": transcript})
        table = self.root / "edited.tsv"
        table.write_text("start\tend\tjapanese\tchinese\taction\tnote\n"
                         "0.980\t3.020\t楽しんで\t玩得开心\tkeep\t\n", encoding="utf-8")
        apply_table(self.root, "mc_01", table, force=True)
        event, = load_events(self.section / "events.json")
        self.assertEqual((1.0, 3.0, "asr_word"), (event["start"], event["end"], event["timing_quality"]))
