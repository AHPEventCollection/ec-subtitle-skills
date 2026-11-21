"""Producers, draft channel, gap ledger, medley sections and the status picture."""
import csv
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import draft_mc  # noqa: E402
import draft_song  # noqa: E402
import song_sofa  # noqa: E402
import suggest_sections  # noqa: E402
from build_review_clips import build_draft_clips, build_review_clips, build_source_preview  # noqa: E402
from build_work_packages import build_packages  # noqa: E402
from audit_concert_coverage import audit_coverage  # noqa: E402
from common import english_punctuation_issue, file_sha256, load_events, read_json, write_json  # noqa: E402
from concert_status import collect_status, render_status  # noqa: E402
from index_concert import boundary_warnings, create_manifest, gap_ledger  # noqa: E402
from review_section import record_review  # noqa: E402
from sofa_phonemes import apply_readings, load_readings, phones, unresolved_words  # noqa: E402
from test_skill import write_mc_assessment, write_valid_song  # noqa: E402
from transcribe import section_transcript_path, slice_sections, slice_segments  # noqa: E402
from validate_section import validate_section  # noqa: E402


def make_concert(root: Path, sections: list[dict], extra: dict | None = None, duration: float = 600.0):
    """A real Manifest and work packages built by the tools, with stub media."""
    (root / "source.mp4").write_bytes(b"video")
    (root / "concert.flac").write_bytes(b"audio")
    write_json(root / "sections.json", {"sections": sections, **(extra or {})})
    manifest = create_manifest(root, root / "source.mp4", root / "concert.flac",
                               root / "sections.json", duration=duration)
    build_packages(root, no_audio=True)
    return manifest


def song(section_id: str, start: float, end: float, root: Path, lines=("一行目", "二行目")) -> dict:
    lyrics = root / f"{section_id}.txt"
    lyrics.write_text("\n".join(lines) + "\n", encoding="utf-8")
    translation = root / f"{section_id}.zh.txt"
    translation.write_text("\n".join(f"译{n}" for n in range(1, len(lines) + 1)) + "\n", encoding="utf-8")
    return {"id": section_id, "type": "song", "title": f"歌{section_id[-1]}", "start": start, "end": end,
            "boundary_confidence": 0.9, "lyrics_path": str(lyrics), "translation_path": str(translation)}


class IndexLedgerTests(unittest.TestCase):
    def test_gaps_are_named_or_listed_as_undeclared(self):
        sections = [{"start": 100.0, "end": 200.0}, {"start": 200.0, "end": 300.0}]
        ledger = gap_ledger(400.0, sections, [
            {"start": 0, "end": 100, "disposition": "music_only", "note": "开场影像"},
            {"start": 300, "end": 400, "disposition": "undeclared"}])
        self.assertEqual(["music_only", "undeclared"], [gap["disposition"] for gap in ledger])
        self.assertEqual("开场影像", ledger[0]["note"])
        with self.assertRaises(ValueError):
            gap_ledger(400.0, sections, [{"start": 0, "end": 100, "disposition": "intro"}])

    def test_placeholder_boundaries_raise_warnings(self):
        rounded = [{"start": float(n * 100), "end": float(n * 100 + 100), "boundary_confidence": 0.65}
                   for n in range(5)]
        self.assertEqual({"uniform_boundary_confidence", "whole_second_boundaries"},
                         {warning["code"] for warning in boundary_warnings(rounded)})
        real = [{"start": n * 100 + 0.4, "end": n * 100 + 99.7, "boundary_confidence": 0.5 + n / 20}
                for n in range(5)]
        self.assertEqual([], boundary_warnings(real))

    def test_manifest_keeps_progress_out_and_audit_reads_the_ledger(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            manifest = make_concert(root, [song("song_01", 100, 300, root)], {
                "gaps": [{"start": 0, "end": 100, "disposition": "no_speech"}]})
            self.assertNotIn("status", manifest["sections"][0])
            self.assertEqual(["no_speech", "undeclared"],
                             [gap["disposition"] for gap in manifest["timeline_gaps"]])
            write_json(root / "run/sections/song_01/speech_candidates.json", {"candidates": []})
            report = audit_coverage(root)
            self.assertEqual([{"start": 300.0, "end": 600.0, "duration": 300.0}],
                             report["unresolved_timeline_gaps"])


class MedleyTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        for name, lines in (("a", "夜を越えて\n光のほうへ\n"), ("b", "Sacred world\n君と行く\n")):
            (self.root / f"{name}.txt").write_text(lines, encoding="utf-8")
        make_concert(self.root, [{
            "id": "medley_01", "type": "medley", "title": "DJ串烧", "start": 100, "end": 300,
            "medley_sources": [{"title": "A", "lyrics_path": str(self.root / "a.txt")},
                               {"title": "B", "lyrics_path": str(self.root / "b.txt")}]}])
        self.section = self.root / "run/sections/medley_01"

    def events(self, rows):
        write_json(self.section / "events.json", {"events": rows})
        return [f["code"] for f in validate_section(self.section, persist=False)["hard_failures"]]

    def test_excerpts_may_be_partial_and_out_of_order_but_must_be_known_lyrics(self):
        package = read_json(self.section / "input.json")
        self.assertEqual(["medley/01.lyrics.txt", "medley/02.lyrics.txt"],
                         [source["lyrics_file"] for source in package["medley_sources"]])
        good = [{"start": 1, "end": 3, "source_text": "君と行く", "translation": "与你同行",
                 "medley_source": 2, "lyric_line_span": [2, 2]},
                {"start": 5, "end": 8, "source_text": "夜を越えて", "translation": "越过长夜",
                 "medley_source": 1, "lyric_line_span": [1, 1]}]
        # Text and sources check out; only the SOFA timing every sung line needs is still missing
        self.assertEqual(["song_sofa_unverified"], self.events(good))
        self.assertIn("lyrics_text_or_order_changed",
                      self.events([dict(good[0], source_text="听写出来的句子")]))
        self.assertIn("medley_source_missing", self.events([dict(good[0], medley_source=None)]))
        self.assertIn("invalid_lyric_line_span", self.events([dict(good[0], lyric_line_span=[9, 9])]))

    def test_sung_medley_needs_sofa_before_approval_and_shows_on_the_timeline(self):
        from song_progress import timeline_sections
        write_json(self.section / "events.json", {"events": [
            {"id": "medley_01_0001", "start": 1, "end": 3, "source_text": "夜を越えて",
             "translation": "越过长夜", "medley_source": 1, "lyric_line_span": [1, 1]}]})
        gate = validate_section(self.section)
        self.assertEqual("failed", gate["automatic_result"])
        self.assertIn("song_sofa_unverified", [f["code"] for f in gate["hard_failures"]])
        self.assertIn("medley_excerpt_review_required", [f["code"] for f in gate["review_flags"]])
        with self.assertRaises(ValueError):
            record_review(self.section, "approve", {"full_section"}, "", "main")
        labels = [row["label"] for row in timeline_sections(read_json(
            self.root / "run/concert_manifest.json"))]
        self.assertIn("串烧", labels)

    def test_medley_sofa_receipt_binds_every_source_lyric_file(self):
        package = read_json(self.section / "input.json")
        self.assertEqual({"lyrics_01": "medley/01.lyrics.txt", "lyrics_02": "medley/02.lyrics.txt"},
                         song_sofa.lyric_inputs(package))
        self.assertFalse(song_sofa.needs_sofa(package, [{"role": "speech", "source_text": "DJ"}]))
        self.assertTrue(song_sofa.needs_sofa(package, [{"source_text": "夜を越えて"}]))


class GateDetailTests(unittest.TestCase):
    def test_missing_lines_are_named_and_long_lines_flagged(self):
        with tempfile.TemporaryDirectory() as temporary:
            section = Path(temporary) / "song_01"
            write_valid_song(section)
            payload = read_json(section / "events.json")
            payload["events"][0]["lyric_line_span"] = [1, 1]
            payload["events"][0]["end"] = 10.5
            payload["events"][0]["start"] = 1.0
            payload["events"] = payload["events"][:1]
            write_json(section / "events.json", payload)
            gate = validate_section(section, persist=False)
            mismatch = next(f for f in gate["hard_failures"] if f["code"] == "lyrics_event_count_mismatch")
            self.assertEqual([{"line": 2, "text": "二行目"}], mismatch["uncovered_lines"])
            self.assertIn("long_lyric_event_review_required", [f["code"] for f in gate["review_flags"]])

    def test_untimed_events_fail_cleanly_instead_of_crashing(self):
        with tempfile.TemporaryDirectory() as temporary:
            section = Path(temporary) / "song_01"
            write_valid_song(section)
            payload = read_json(section / "events.json")
            for event in payload["events"]:
                event["start"] = event["end"] = None
            write_json(section / "events.json", payload)
            codes = [f["code"] for f in validate_section(section, persist=False)["hard_failures"]]
            self.assertIn("invalid_time", codes)

    def test_english_punctuation_detector(self):
        for text in ("What’s it to you", "it’ s", "don ’ t", "“Clear the way”", "I ' m"):
            self.assertTrue(english_punctuation_issue(text), text)
        for text in ("What's it to you", "「日本語」", "Ever…　勝利", "rock 'n' roll"):
            self.assertFalse(english_punctuation_issue(text), text)


class DraftChannelTests(unittest.TestCase):
    def setUp(self):
        # These unit fixtures deliberately contain placeholder media bytes.
        self.enterContext(patch("build_review_clips.waveform", return_value={}))

        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        make_concert(self.root, [song("song_01", 100, 300, self.root),
                                 song("song_02", 300, 500, self.root)])
        self.section = self.root / "run/sections/song_01"
        write_json(self.section / "events.json", {"events": [
            {"id": "song_01_0001", "start": 1, "end": 3, "source_text": "一行目", "translation": "译1",
             "lyric_line_span": [1, 1]},
            {"id": "song_01_0002", "start": None, "end": None, "source_text": "二行目",
             "translation": "译2", "lyric_line_span": [2, 2]},
            {"id": "song_01_call", "role": "speech", "start": 5, "end": 6, "source_text": "いくぞ",
             "translation": "上了"}]})

    def render(self, **kwargs):
        kwargs["output_path"].write_bytes(b"encoded")

    def test_formal_export_refuses_while_draft_names_every_open_failure(self):
        before = {p: file_sha256(p) for p in (self.root / "run/sections").rglob("*") if p.is_file()}
        with patch("build_review_clips.resolve_binary", return_value=Path("ffmpeg")), patch(
                "build_review_clips.render_review_video", side_effect=self.render):
            with self.assertRaises(ValueError):
                build_review_clips(self.root)
            self.assertFalse((self.root / "待检查").exists())
            summaries = build_draft_clips(self.root)
        draft = self.root / "待检查/草稿"
        self.assertEqual(["song_01", "song_02"], [row["section_id"] for row in summaries])
        ass = (draft / "song_01_歌1.ass").read_text(encoding="utf-8-sig")
        self.assertIn("草稿-未过门禁", ass)
        # A sung line with a time that SOFA did not produce is still never shown
        self.assertNotIn("一行目", ass)
        self.assertNotIn("二行目", ass)
        self.assertIn("いくぞ", ass)
        listing = (draft / "门禁未过清单.txt").read_text(encoding="utf-8-sig")
        self.assertIn("song_sofa_unverified", listing)
        self.assertIn("SOFA未核验，2句唱词不显示", listing)
        self.assertIn("无有效时间  二行目", listing)
        self.assertIn("missing_work_package_or_events", listing)
        self.assertTrue((draft / "song_02_歌2.mp4").is_file())
        self.assertFalse((draft / "song_02_歌2.ass").exists())
        # A draft never becomes gate, status or review evidence
        self.assertEqual(before, {p: file_sha256(p) for p in (self.root / "run/sections").rglob("*")
                                  if p.is_file()})
        self.assertFalse((self.root / "run/evidence/review-song_01.json").exists())

    def test_formal_export_runs_the_full_gate_for_an_mc_too(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            make_concert(root, [{"id": "mc_01", "type": "mc", "title": "MC", "start": 0, "end": 60,
                                 "boundary_confidence": 0.7}], duration=60.0)
            write_json(root / "run/sections/mc_01/events.json", {"events": [
                {"id": "mc_01_0001", "role": "speech", "start": 1, "end": 3,
                 "source_text": "ありがとう", "translation": "谢谢"}]})
            with patch("build_review_clips.resolve_binary", return_value=Path("ffmpeg")), patch(
                    "build_review_clips.render_review_video", side_effect=self.render):
                with self.assertRaisesRegex(ValueError, "missing_mc_complexity_assessment"):
                    build_review_clips(root)
                with self.assertRaisesRegex(ValueError, "missing_mc_complexity_assessment"):
                    build_source_preview(root)
            self.assertFalse((root / "待检查").exists())

    def test_reviewer_edits_to_a_draft_survive_and_are_reported(self):
        with patch("build_review_clips.resolve_binary", return_value=Path("ffmpeg")), patch(
                "build_review_clips.render_review_video", side_effect=self.render) as render:
            build_draft_clips(self.root, {"song_01"})
            subtitle = self.root / "待检查/草稿/song_01_歌1.ass"
            subtitle.write_text("人工修改", encoding="utf-8")
            build_draft_clips(self.root, {"song_01"})
            self.assertEqual(1, render.call_count)
        self.assertEqual("人工修改", subtitle.read_text(encoding="utf-8"))
        state = collect_status(self.root, read_json(self.root / "run/concert_manifest.json"))
        self.assertTrue(any("草稿字幕在导出后被修改" in note for note in state["sections"][0]["notes"]))

    def test_whole_show_draft_lists_failures_and_formal_mode_still_refuses(self):
        with self.assertRaises(ValueError):
            build_source_preview(self.root)
        subtitle = build_source_preview(self.root, draft=True)
        self.assertEqual(self.root / "待检查/草稿/整场候选", subtitle.parent)
        text = subtitle.read_text(encoding="utf-8-sig")
        self.assertIn("整场草稿-未过门禁", text)
        self.assertNotIn("一行目", text)
        note = (subtitle.parent / "打开方式.txt").read_text(encoding="utf-8-sig")
        self.assertIn("门禁未过 song_01", note)
        self.assertIn("SOFA未核验 song_01：2句唱词不显示", note)
        self.assertTrue(read_json(self.root / "run/evidence/source-preview-draft.json")["draft"])


class StatusTests(unittest.TestCase):
    def test_status_follows_the_facts_not_the_stored_label(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            make_concert(root, [song("song_01", 100, 300, root), {
                "id": "mc_01", "type": "mc", "title": "MC", "start": 300, "end": 400,
                "boundary_confidence": 0.7}, {
                "id": "song_02", "type": "song", "title": "无词", "start": 400, "end": 500}])
            manifest = read_json(root / "run/concert_manifest.json")
            rows = {row["id"]: row for row in collect_status(root, manifest)["sections"]}
            self.assertIn("draft_song.py", rows["song_01"]["next"])
            self.assertIn("draft_mc.py", rows["mc_01"]["next"])
            self.assertIn("补齐原词", rows["song_02"]["next"])
            section = root / "run/sections/song_01"
            draft_song.write_table(section)
            draft_song.apply_table(section)
            rows = {row["id"]: row for row in collect_status(root, manifest)["sections"]}
            self.assertEqual("sofa_missing", rows["song_01"]["timing"])
            (section / "evidence/sofa/run1").mkdir(parents=True)
            write_json(section / "evidence/sofa/run1/receipt.json", {})
            state = collect_status(root, manifest)
            self.assertEqual("sofa_unadopted", state["sections"][0]["timing"])
            self.assertEqual(2, len(state["undeclared_gaps"]))
            text = render_status(state)
            self.assertIn("未采用", text)
            self.assertIn("undeclared_gaps=2", text)
            # Reading the picture must not write anything
            before = {p: file_sha256(p) for p in root.rglob("*") if p.is_file()}
            collect_status(root, manifest)
            self.assertEqual(before, {p: file_sha256(p) for p in root.rglob("*") if p.is_file()})


class SongDraftTests(unittest.TestCase):
    def test_every_known_line_becomes_an_untimed_event(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            make_concert(root, [song("song_01", 100, 300, root, ("What’s up", "二行目", "三行目"))])
            section = root / "run/sections/song_01"
            table = draft_song.write_table(section)
            with table.open(encoding="utf-8-sig", newline="") as handle:
                rows = list(csv.DictReader(handle, delimiter="\t"))
            self.assertEqual(["译1", "译2", "译3"], [row["chinese"] for row in rows])
            self.assertIn("英文标点待修", rows[0]["note"])
            self.assertEqual(3, draft_song.apply_table(section))
            events = load_events(section / "events.json")
            self.assertEqual([[1, 1], [2, 2], [3, 3]], [event["lyric_line_span"] for event in events])
            self.assertTrue(all(event["start"] is None for event in events))
            with self.assertRaises(FileExistsError):
                draft_song.apply_table(section)

    def test_lrc_pairs_by_timestamp_and_incomplete_tables_are_refused(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            entry = song("song_01", 100, 300, root)
            Path(entry["lyrics_path"]).write_text("[00:01.00]一行目\n[00:05.00]二行目\n", encoding="utf-8")
            lrc = root / "zh.lrc"
            lrc.write_text("[00:00.00]作词 : 某人\n[00:05.00]第二句\n[00:01.00]第一句\n", encoding="utf-8")
            entry["translation_path"] = str(lrc)
            make_concert(root, [entry])
            section = root / "run/sections/song_01"
            self.assertEqual(["第一句", "第二句"],
                             [row["chinese"] for row in draft_song.build_table(section)])
            table = draft_song.write_table(section)
            table.write_text(table.read_text(encoding="utf-8-sig").replace("第二句", ""), encoding="utf-8-sig")
            with self.assertRaisesRegex(ValueError, "第2行缺译文"):
                draft_song.apply_table(section)
            table.write_text("line\tjapanese\tchinese\tnote\n1\t一行目\t第一句\t\n", encoding="utf-8-sig")
            with self.assertRaisesRegex(ValueError, "不能增删歌词行"):
                draft_song.apply_table(section)


class TranscriptAndMcDraftTests(unittest.TestCase):
    def test_slice_rebases_and_clips_to_the_section(self):
        segments = [
            {"start": 95, "end": 104, "text": "前", "words": [
                {"start": 96, "end": 97, "text": "外"}, {"start": 101, "end": 102, "text": "内"}]},
            {"start": 250, "end": 260, "text": "后", "words": []}]
        rows = slice_segments(segments, 100, 200)
        self.assertEqual([(0.0, 4.0)], [(row["start"], row["end"]) for row in rows])
        self.assertEqual([{"start": 1.0, "end": 2.0, "text": "内"}], rows[0]["words"])

    def test_mc_table_splits_on_pauses_and_apply_needs_a_finished_table(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            make_concert(root, [{"id": "mc_01", "type": "mc", "title": "MC", "start": 100, "end": 200,
                                 "boundary_confidence": 0.7}])
            words = [("こんばんは、", 101.0, 102.0), ("元気ですか？", 102.1, 103.0),
                     ("今日は", 104.5, 105.0), ("ありがとう。", 105.0, 106.0)]
            write_json(root / "run/evidence/transcripts/concert.transcript.json", {"segments": [
                {"start": 101.0, "end": 106.0, "text": "".join(word for word, _, _ in words),
                 "words": [{"start": a, "end": b, "text": text} for text, a, b in words]},
                {"start": 150.0, "end": 151.0, "text": "ご視聴ありがとうございました",
                 "no_speech_prob": 0.95, "words": []}]})
            slice_sections(root)
            self.assertTrue(section_transcript_path(root, "mc_01").is_file())
            table = draft_mc.write_table(root, "mc_01")
            with table.open(encoding="utf-8-sig", newline="") as handle:
                rows = list(csv.DictReader(handle, delimiter="\t"))
            self.assertEqual(["こんばんは 元気ですか？", "今日はありがとう", "ご視聴ありがとうございました"],
                             [row["japanese"] for row in rows])
            self.assertIn("疑似幻觉", rows[2]["note"])
            with self.assertRaisesRegex(ValueError, "缺日文或中文"):
                draft_mc.apply_table(root, "mc_01")
            rows[0]["chinese"], rows[1]["chinese"] = "晚上好，大家好吗？", "今天谢谢大家。"
            rows[2]["action"], rows[2]["note"] = "drop", "音乐上的幻觉"
            with table.open("w", encoding="utf-8-sig", newline="") as handle:
                writer = csv.DictWriter(handle, draft_mc.COLUMNS, delimiter="\t")
                writer.writeheader()
                writer.writerows(rows)
            self.assertEqual({"events": 2, "dropped": 1}, draft_mc.apply_table(root, "mc_01"))
            section = root / "run/sections/mc_01"
            events = load_events(section / "events.json")
            self.assertEqual("晚上好 大家好吗？", events[0]["translation"])
            self.assertEqual("音乐上的幻觉", read_json(section / "report.json")[
                "omitted_uncertain_asr"][0]["reason"])
            write_mc_assessment(section, evidence_basis={"asr_word_timing"})
            self.assertEqual("passed", validate_section(section)["automatic_result"])


class SofaPlanTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.section = Path(self.temp.name) / "song_01"
        write_valid_song(self.section)
        payload = read_json(self.section / "events.json")
        payload["events"][0]["source_text"] = "Dive to ゆめ"
        payload["events"][1]["source_text"] = "ラーメン"
        write_json(self.section / "events.json", payload)

    def test_particles_ha_and_he_are_sung_wa_and_e(self):
        from sofa_phonemes import particle_reading, to_hiragana
        self.assertEqual("わ", particle_reading("は", "は"))
        self.assertEqual("ぼくわ", particle_reading("僕は", "ぼくは"))
        self.assertEqual("ははは", particle_reading("ははは", "ははは"))
        self.assertEqual("いろは", particle_reading("いろは", "いろは"))
        self.assertEqual("えと", particle_reading("へと", "へと", previous_is_word=True))
        self.assertEqual("へとへと", particle_reading("へとへと", "へとへと"))
        try:
            import pykakasi  # noqa: F401
        except ImportError:
            self.skipTest("pykakasi只在whisper Profile中")
        self.assertEqual("きみわみらいえはしる", to_hiragana(apply_readings("君は未来へ走る", {})))
        self.assertEqual("へんなゆめ", to_hiragana("へんな夢"))
        self.assertEqual(["k", "o", "N", "n", "i", "ch", "i", "w", "a"], phones(to_hiragana("こんにちは")))

    def test_phoneme_tables_and_reading_rules(self):
        self.assertEqual(["r", "a", "a", "m", "e", "N"], phones("ラーメン"))
        self.assertEqual(["ky", "o", "u"], phones("きょう"))
        with self.assertRaises(ValueError):
            phones("ー")
        self.assertEqual("ダイブ きみは", apply_readings("DIVE 君は", {"dive": "ダイブ"}))
        self.assertEqual(["on"], unresolved_words(apply_readings("Ride on", {"Ride": "ライド"})))

    def test_plan_collects_all_open_readings_then_builds_timing_free_rows(self):
        with patch("sofa_phonemes.to_hiragana", side_effect=lambda text: text):
            with self.assertRaisesRegex(ValueError, "1句读音未确定"):
                song_sofa.build_plan(self.section)
            problems = read_json(self.section / "evidence/sofa-plan/unresolved.json")["problems"]
            self.assertEqual(["Dive", "to"], problems[0]["unresolved"])
            readings = self.section / "readings.tsv"
            readings.write_text("Dive\tダイブ\nto\tトゥー\n", encoding="utf-8")
            self.assertEqual({"Dive": "ダイブ", "to": "トゥー"}, load_readings(readings))
            plan = read_json(song_sofa.build_plan(self.section, readings))
        self.assertEqual(["song_01_0001", "song_01_0002"], [row["id"] for row in plan["lines"]])
        self.assertTrue(all(set(row) == {"id", "source_text", "phones"} for row in plan["lines"]))
        self.assertEqual("Dive to ゆめ", plan["lines"][0]["source_text"])
        self.assertFalse((self.section / "evidence/sofa-plan/unresolved.json").exists())

    def test_anomalies_and_separation_reuse_contract(self):
        rows = [{"id": "a", "source_text": "长", "start": 0.0, "end": 30.0},
                {"id": "b", "source_text": "短", "start": 30.0, "end": 30.1},
                {"id": "c", "source_text": "常", "start": 31.0, "end": 34.0}]
        self.assertEqual(["long", "short"], [row["kind"] for row in song_sofa.timing_anomalies(rows)])
        run = self.section / "evidence/sofa/earlier"
        run.mkdir(parents=True)
        for name in ("mix.wav", "vocals.wav"):
            (run / name).write_bytes(name.encode())
        write_json(run / "sep.json", {"status": "completed", "returncode": 0, "command": ["separate"]})
        contract = {"audio": song_sofa.artifact(self.section / "audio.flac", self.section),
                    "offset": 10.0, "duration": 20.0, "model": "model.ckpt"}
        write_json(run / "separation.json", {
            **contract, "command": ["separate"],
            "mix": song_sofa.artifact(run / "mix.wav", self.section),
            "vocals": song_sofa.artifact(run / "vocals.wav", self.section),
            "separation_run": song_sofa.artifact(run / "sep.json", self.section)})
        self.assertEqual(run / "vocals.wav", song_sofa.reusable_separation(self.section, contract)["vocals"])
        self.assertIsNone(song_sofa.reusable_separation(self.section, {**contract, "duration": 21.0}))
        (run / "vocals.wav").write_bytes(b"changed")
        self.assertIsNone(song_sofa.reusable_separation(self.section, contract))


class SofaRunLadderTests(unittest.TestCase):
    """The executor itself, with the GPU tools replaced by scripted stand-ins."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.section = self.root / "run/sections/song_01"
        write_valid_song(self.section)
        report = read_json(self.section / "report.json")
        report.pop("sofa_alignment")
        write_json(self.section / "report.json", report)
        package = read_json(self.section / "input.json")
        self.plan = self.section / "plan.json"
        write_json(self.plan, {"input_hash": package["input_hash"], "lines": [
            {"id": "song_01_0001", "source_text": "一行目", "phones": ["a"]},
            {"id": "song_01_0002", "source_text": "二行目", "phones": ["i"]}]})
        self.calls = []

    def run_with(self, bad_detectors=()):
        runtime = {"profiles": {
            "separator": {"python": "py", "artifacts": {"separator_model": "models/sep.ckpt"}},
            "sofa": {"python": "py", "artifacts": {"sofa_model": "models/sofa.onnx", "sofa_tool": "tool"}}}}
        (self.root / "models").mkdir(exist_ok=True)
        (self.root / "models/sep.yaml").write_text("config")

        def queued(run_dir, task, command, **kwargs):
            if kwargs.get("on_acquired"):
                kwargs["on_acquired"]()
                return 0
            self.calls.append(task.split("-")[0])
            write_json(run_dir / "gpu-runs" / f"{task}.last.json",
                       {"status": "completed", "returncode": 0, "command": list(command)})
            if task.startswith("separator"):
                (run_dir / "vocals.wav").write_bytes(b"vocals")
            else:
                folder = Path(command[command.index("--folder") + 1])
                detector = command[command.index("--ap_detector") + 1]
                (folder / "htk/words").mkdir(parents=True)
                body = "0 0 a\n" if detector in bad_detectors else (
                    "10000000 30000000 a\n30000000 40000000 SP\n40000000 70000000 i\n")
                (folder / "htk/words/vocals.lab").write_text(body)
            return 0

        def fake_run(command, **kwargs):
            if "-show_entries" in command:
                return type("Probe", (), {"stdout": '{"format": {"duration": "20.0"}}'})()
            Path(command[-1]).write_bytes(b"mix")
            return None

        state = {"ready": True, "runtime_root": str(self.root),
                 "executables": {"ffmpeg": "ffmpeg", "ffprobe": "ffprobe"}}
        with patch("gpu_queue.run_queued", side_effect=queued), patch(
                "runtime_manager.choose_runtime_root", return_value=(self.root, [])), patch(
                "runtime_manager.doctor_state", return_value=state), patch(
                "runtime_manager.load_json", return_value=runtime), patch(
                "runtime_manager.profile_environment", return_value={}), patch(
                "song_sofa.subprocess.run", side_effect=fake_run):
            return song_sofa.run_alignment(self.section, self.plan)

    def test_ladder_records_the_rejected_attempt_and_separation_is_reused(self):
        receipt = read_json(self.run_with(bad_detectors={song_sofa.DEFAULT_AP_DETECTOR}))
        self.assertEqual(["separator", "sofa", "sofa"], self.calls)
        self.assertIn("rejected", receipt["attempts"][0])
        self.assertEqual({"ap_detector": "None", "accepted": True},
                         {key: receipt["attempts"][1][key] for key in ("ap_detector", "accepted")})
        self.assertIn("inference-2", receipt["files"]["htk"]["path"])
        self.assertIsNone(receipt["reused_separation"])
        self.calls.clear()
        second_path = self.run_with()
        second = read_json(second_path)
        self.assertEqual(["sofa"], self.calls)
        self.assertEqual(receipt["files"]["vocals"], second["files"]["vocals"])
        self.assertTrue(second["reused_separation"]["path"].endswith("separation.json"))
        # The reused separation still satisfies the unchanged verifier, and adoption works
        song_sofa.adopt(self.section, second_path)
        song_sofa.require_song_sofa(self.section)
        self.assertEqual([(1.0, 3.0), (4.0, 7.0)],
                         [(e["start"], e["end"]) for e in load_events(self.section / "events.json")])

    def test_every_rung_failing_leaves_no_receipt(self):
        with self.assertRaisesRegex(ValueError, "未通过核验"):
            self.run_with(bad_detectors={song_sofa.DEFAULT_AP_DETECTOR, "None"})
        runs = list((self.section / "evidence/sofa").glob("*/attempts.json"))
        self.assertEqual(1, len(runs))
        self.assertEqual(2, len(read_json(runs[0])))
        self.assertFalse((runs[0].parent / "receipt.json").exists())


class SuggestSectionsTests(unittest.TestCase):
    def test_timed_lyrics_locate_songs_by_one_offset_and_speech_becomes_mc(self):
        lines = ["夜明けの空に手を伸ばして", "走り出した君の背中を", "忘れないよあの日の約束", "響け僕らの歌よ遠くへ"]
        other = ["turn it up we are the outsiders", "break the wall and ride the storm tonight",
                 "nobody can stop this rodeo now", "scream it louder till the morning comes"]
        songs = [
            {"title": "甲", "artist": "", "lyrics_path": "a.lrc", "translation_path": None,
             "rows": [(10.0 + 20 * n, text) for n, text in enumerate(lines)]},
            {"title": "乙", "artist": "", "lyrics_path": None, "translation_path": None, "rows": []},
            {"title": "丙", "artist": "", "lyrics_path": "c.lrc", "translation_path": None,
             "rows": [(8.0 + 15 * n, text) for n, text in enumerate(other)]}]
        segments = [{"start": 100.0 + 10 + 20 * n, "end": 100.0 + 18 + 20 * n, "text": text}
                    for n, text in enumerate(lines)]
        segments += [{"start": 250.0 + 6 * n, "end": 255.0 + 6 * n,
                      "text": f"みなさん今日は来てくれてありがとうございます{n}番目のお話です"} for n in range(8)]
        segments += [{"start": 600.0 + 8 + 15 * n, "end": 600.0 + 14 + 15 * n, "text": text}
                     for n, text in enumerate(other)]
        # A chance resemblance elsewhere must not move the song: it disagrees on the offset
        segments.append({"start": 480.0, "end": 486.0, "text": lines[2]})
        segments.sort(key=lambda row: row["start"])
        envelope = [-20.0] * 1600
        for index in range(480, 620):
            envelope[index] = -32.0
        result = suggest_sections.suggest(segments, envelope, 800.0, songs)
        by_id = {section["id"]: section for section in result["sections"]}
        self.assertEqual(100.0, by_id["song_01"]["start"])
        self.assertEqual(600.0, by_id["song_03"]["start"])
        self.assertEqual(4, by_id["song_01"]["evidence"]["anchor_lines"])
        self.assertEqual("mc", by_id["mc_01"]["type"])
        self.assertAlmostEqual(249.5, by_id["mc_01"]["start"])
        self.assertEqual([{"number": 2, "title": "乙", "reason": "没有已知歌词"}],
                         [{key: row[key] for key in ("number", "title", "reason")}
                          for row in result["unlocated"]])
        window = result["unlocated"][0]["search_window"]
        self.assertTrue(by_id["song_01"]["end"] <= window[0] < window[1] <= 600.0)
        self.assertTrue(all(gap["disposition"] == "undeclared" for gap in result["gaps"]))
        confidences = {section["boundary_confidence"] for section in result["sections"]}
        self.assertGreater(len(confidences), 1)

    def test_cli_run_writes_candidates_that_must_be_checked_before_indexing(self):
        lines = ["夜明けの空に手を伸ばして", "走り出した君の背中を", "忘れないよあの日の約束", "響け僕らの歌よ遠くへ"]
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "source.mp4").write_bytes(b"video")
            (root / "concert.flac").write_bytes(b"audio")
            write_json(root / "run/evidence/preflight.json",
                       {"audio_path": str(root / "concert.flac"), "duration_seconds": 400.0})
            segments = [{"start": 110.0 + 20 * n, "end": 118.0 + 20 * n, "text": text}
                        for n, text in enumerate(lines)]
            segments += [{"start": 250.0 + 6 * n, "end": 255.0 + 6 * n,
                          "text": f"みなさん今日は来てくれてありがとうございます{n}番目のお話です"}
                         for n in range(8)]
            write_json(suggest_sections.concert_transcript_path(root), {"segments": segments})
            lyrics_dir = root / "input/known-lyrics"
            lyrics_dir.mkdir(parents=True)
            lrc = lyrics_dir / "kou.lrc"
            lrc.write_text("".join(f"[00:{10 + 20 * n:02d}.00]{text}\n" for n, text in enumerate(lines)),
                           encoding="utf-8")
            write_json(lyrics_dir / f"{suggest_sections.slugify('甲')}.lookup.json",
                       {"status": "found", "file": str(lrc), "source": "netease"})
            setlist = root / "setlist.txt"
            setlist.write_text("1. 甲\n2. 乙\n", encoding="utf-8")

            # Talk sits below the band level; that is what makes the speech an MC candidate
            envelope = [-32.0 if 490 <= index < 600 else -20.0 for index in range(800)]
            with patch.object(suggest_sections, "loudness_envelope", return_value=envelope), \
                    patch.object(suggest_sections, "resolve_binary", return_value=Path("ffmpeg")):
                output = suggest_sections.run(root, setlist, "", offline=True)
                with self.assertRaises(FileExistsError):
                    suggest_sections.run(root, setlist, "", offline=True)
            candidates = read_json(output)
            self.assertTrue(candidates["candidate_only"])
            self.assertTrue(output.with_suffix(".txt").is_file())
            by_id = {section["id"]: section for section in candidates["sections"]}
            self.assertEqual(100.0, by_id["song_01"]["start"])
            self.assertEqual("netease", by_id["song_01"]["lyrics_source"])
            self.assertIn("mc_01", by_id)
            self.assertEqual("乙", candidates["unlocated"][0]["title"])

            # Unchecked candidates cannot become the Manifest
            with self.assertRaisesRegex(ValueError, "候选"):
                create_manifest(root, root / "source.mp4", root / "concert.flac", output, duration=400.0)
            confirmed = {key: value for key, value in candidates.items() if key != "candidate_only"}
            write_json(root / "sections.json", confirmed)
            manifest = create_manifest(root, root / "source.mp4", root / "concert.flac",
                                       root / "sections.json", duration=400.0)
            warning = next(row for row in manifest["index_warnings"]
                           if row["code"] == "unverified_candidate_boundaries")
            self.assertEqual(sorted(by_id), sorted(warning["sections"]))
            self.assertEqual("netease", manifest["sections"][0]["lyrics_source"])
            for section in confirmed["sections"]:
                section["boundary_source"] = "音画逐段核对"
            write_json(root / "sections.json", confirmed)
            manifest = create_manifest(root, root / "source.mp4", root / "concert.flac",
                                       root / "sections.json", duration=400.0, overwrite=True)
            self.assertNotIn("unverified_candidate_boundaries",
                             {row["code"] for row in manifest["index_warnings"]})

    def test_hallucinations_and_loops_are_not_evidence(self):
        self.assertFalse(suggest_sections.usable({"text": "ご視聴ありがとうございました"}))
        self.assertFalse(suggest_sections.usable({"text": "愛されなくても" * 6}))
        self.assertTrue(suggest_sections.usable({"text": "今日は来てくれてありがとうございます"}))
        self.assertEqual(83.5, suggest_sections.stamp_seconds("[01:23.50]"))
        self.assertIsNone(suggest_sections.stamp_seconds(None))


if __name__ == "__main__":
    unittest.main()
