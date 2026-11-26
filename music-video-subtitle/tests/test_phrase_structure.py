from __future__ import annotations

import copy
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from phrase_structure import (  # noqa: E402
    PHRASE_FIELDS, crosscheck, draft_phrases, load_phrases, prepare_phrases,
    proposed_phrases, transfer_phrases,
)
from structure_timing import read_srt_against, write_srt, write_tsv  # noqa: E402


def sample():
    events = [dict(id=str(i), start=a, end=b, source_text=t, translation=f"中文{i}")
              for i, (a, b, t) in enumerate([
                  (11, 13, "同じ声を聞いて"), (16, 18, "もう一度ここで"),
                  (41.2, 43.6, "別の言葉を歌う"), (47.2, 49.6, "もう一度ここで"),
                  (50, 51, "追加の一行"), (71, 73, "同じ声を聞いて"), (76, 78, "もう一度ここで"),
              ], 1)]
    rows = [dict.fromkeys(PHRASE_FIELDS, "") | dict(
        group="chorus", occurrence=str(i), label=f"副歌{i}", cue_ids=ids,
        start=str(a), end=str(b), reference="yes" if i == 2 else "no",
        evidence="independent phrase listening", voice_mode="solo", performer=f"voice-{i}",
        voice_status="candidate",
    ) for i, (a, b, ids) in enumerate([(10, 20, "1|2|-"), (40, 52, "3|4|5"), (70, 80, "6|7|-")], 1)]
    return events, rows


class PhraseStructureTests(unittest.TestCase):
    def setup_pack(self, root):
        events, rows = sample()
        plan = root / "phrases.tsv"
        output = root / "structure"
        write_tsv(plan, rows, PHRASE_FIELDS)
        source = root / "source.mp4"
        source.write_bytes(b"independent media fixture")
        prepare_phrases(events, plan, 100, output)
        return events, plan, output, source

    def test_phrase_reference_can_be_second_occurrence_and_keep_extra_lyrics(self):
        with tempfile.TemporaryDirectory() as temporary:
            events, plan, output, source = self.setup_pack(Path(temporary))
            edited = copy.deepcopy(events)
            edited[2].update(start=42.4, end=44.8)
            write_srt(output / "reference.srt", edited)
            result, usage = proposed_phrases(events, plan, 100, output, source)
            self.assertEqual((12, 14), (result[0]["start"], result[0]["end"]))
            self.assertEqual((72, 74), (result[5]["start"], result[5]["end"]))
            self.assertEqual(events[0]["source_text"], result[0]["source_text"])
            self.assertEqual(events[4], result[4])
            self.assertEqual("reference", usage[4]["status"])
            self.assertEqual(7, len(result))

    def test_different_phrases_select_different_reference_occurrences(self):
        events, rows = sample()
        selected = []
        for row in rows:
            for slot in (0, 1):
                new = dict(row)
                new["group"] = f"phrase-{slot}"
                new["cue_ids"] = row["cue_ids"].split("|")[slot]
                new["reference"] = "yes" if row["occurrence"] == str(slot+1) else "no"
                selected.append(new)
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "phrases.tsv"
            write_tsv(path, selected, PHRASE_FIELDS)
            loaded = load_phrases(path, events, 100)
            result, usage = transfer_phrases(events, events, loaded, {})
            self.assertEqual("reference", usage[0]["status"])
            self.assertEqual("reference", usage[3]["status"])
            self.assertEqual("mapped", usage[2]["status"])
            self.assertEqual(events[4], result[4])

    def test_missing_reference_slot_only_keeps_extra_target_locally(self):
        events, rows = sample()
        rows[0]["reference"], rows[1]["reference"] = "yes", "no"
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "phrases.tsv"
            write_tsv(path, rows, PHRASE_FIELDS)
            result, usage = transfer_phrases(events, events, load_phrases(path, events, 100), {})
            self.assertEqual("mapped", usage[2]["status"])
            self.assertEqual("extra_phrase_has_no_reference", usage[4]["reason"])
            self.assertEqual(events[4], result[4])

    def test_crosscheck_is_independent_of_selected_reference_and_copied_results(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            events, plan, output, source = self.setup_pack(root)
            events[0]["start"] += .6
            loaded = load_phrases(plan, events, 100)
            comparisons = crosscheck(events, loaded, {})
            first = next(r for r in comparisons if r["line"] == "1")
            self.assertEqual(2, first["peer_count"])
            self.assertAlmostEqual(.6, first["start_difference"])
            # Independent original evidence is not changed by reference editing.
            proposed_phrases(read_srt_against(output / "reference.srt", events), plan, 100, output, source)
            before = (output / "crosscheck.tsv").read_bytes()
            edited = read_srt_against(output / "reference.srt", events)
            edited[2]["start"] += .5
            write_srt(output / "reference.srt", edited)
            original, _ = sample()
            proposed_phrases(original, plan, 100, output, source)
            self.assertEqual(before, (output / "crosscheck.tsv").read_bytes())

    def test_manual_target_survives_repeated_propagation(self):
        with tempfile.TemporaryDirectory() as temporary:
            events, plan, output, source = self.setup_pack(Path(temporary))
            result, _ = proposed_phrases(events, plan, 100, output, source)
            result[5]["start"] += .35
            write_srt(output / "structure-candidate.srt", result)
            proposed_phrases(events, plan, 100, output, source)
            result2, usage = proposed_phrases(events, plan, 100, output, source)
            self.assertEqual(result[5]["start"], result2[5]["start"])
            self.assertEqual("manual", usage[5]["status"])

    def test_no_repetition_remains_an_editable_full_song(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            events, _ = sample()
            events = events[:1]
            source = root / "source.mp4"
            source.write_bytes(b"media")
            prepare_phrases(events, root / "phrases.tsv", 100, root / "structure")
            result, usage = proposed_phrases(events, root / "phrases.tsv", 100, root / "structure", source)
            self.assertEqual(events, result)
            self.assertEqual("local_review", usage[0]["status"])

    def test_overlapping_reference_is_not_propagated(self):
        with tempfile.TemporaryDirectory() as temporary:
            events, plan, output, source = self.setup_pack(Path(temporary))
            edited = copy.deepcopy(events)
            edited[2]["end"] = 48
            write_srt(output / "reference.srt", edited)
            with self.assertRaisesRegex(ValueError, "参考乐句.*重叠"):
                proposed_phrases(events, plan, 100, output, source)
            self.assertFalse((output / "structure-candidate.srt").exists())

    def test_drafted_words_never_confirm_music_or_singer(self):
        events, _ = sample()
        drafts = draft_phrases(events)
        self.assertGreater(len(drafts), 2)
        self.assertTrue(all(not row["evidence"] and row["reference"] == "no" and row["voice_status"] == "candidate" for row in drafts))

    def test_changed_input_and_unsubstantiated_singer_are_rejected(self):
        with tempfile.TemporaryDirectory() as temporary:
            events, plan, output, source = self.setup_pack(Path(temporary))
            changed = copy.deepcopy(events)
            changed[0]["start"] += .1
            with self.assertRaisesRegex(ValueError, "初稿"):
                proposed_phrases(changed, plan, 100, output, source)
            _, rows = sample()
            rows[0]["voice_status"] = "confirmed"
            write_tsv(plan, rows, PHRASE_FIELDS)
            with self.assertRaisesRegex(ValueError, "归属"):
                load_phrases(plan, events, 100)

    def test_audio_mapping_piecewise_not_single_duration_scale(self):
        events, rows = sample()
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "phrases.tsv"
            write_tsv(path, rows, PHRASE_FIELDS)
            loaded = load_phrases(path, events, 100)
            mapping = {("chorus", "2", "1"): ([40, 46, 52], [10, 14, 20])}
            result, usage = transfer_phrases(events, events, loaded, mapping)
            self.assertAlmostEqual(10.8, result[0]["start"])
            self.assertEqual("audio_dtw", usage[0]["reason"])


if __name__ == "__main__":
    unittest.main()
