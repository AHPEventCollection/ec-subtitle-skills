from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from editor_handoff import export_editor, import_editor, serialize_editor  # noqa: E402
from phrase_structure import COMPARISON_FIELDS, PHRASE_FIELDS, fingerprint  # noqa: E402
from repeat_evidence import export_existing_packet, record_raw_sofa  # noqa: E402
from structure_timing import read_tsv, write_srt, write_tsv  # noqa: E402
import test_editor_handoff as handoff_fixture  # noqa: E402
from test_editor_handoff import read_state  # noqa: E402


class RepeatEvidenceTests(unittest.TestCase):
    def fixture(self, root):
        mv, output, video, events = handoff_fixture.EditorHandoffTests().fixture(root)
        alignment = mv / "review/alignment"
        alignment.mkdir()
        htk, words = alignment / "test.htk", alignment / "text-only.tsv"
        htk.write_text("synthetic independent phonemes", encoding="utf-8")
        words.write_text("synthetic untimed lyrics", encoding="utf-8")
        raw = alignment / "sofa-only.srt"
        write_srt(raw, events)
        record_raw_sofa(mv, raw, htk, words)
        plan = mv / "review/phrases.tsv"
        rows = read_tsv(plan)
        for row in rows:
            row.update(variant="same", variant_note="合成夹具", group_complete="yes")
        rows[-1]["variant"] = "variant"
        write_tsv(plan, rows, PHRASE_FIELDS+COMPARISON_FIELDS)
        pairs = [dict(group="hook", source="1", target=str(i), source_points="10|20", target_points=f"{start}|{start+10}",
                      mean_cost="0", resolution_seconds="0.05") for i, start in [(2, 40), (3, 70)]]
        # Read actual fixture IDs instead of relying on their labels.
        for p, row in zip(pairs, rows[1:]):
            p.update(group=rows[0]["group"], source=rows[0]["occurrence"], target=row["occurrence"])
            p["target_points"] = row["start"]+"|"+row["end"]
        write_tsv(output / "audio-pairs.tsv", pairs, tuple(pairs[0]))
        write_tsv(output / "audio-input.tsv", [dict(key=k, value=v) for k, v in {
            "plan": fingerprint(plan), "source": str(video.resolve()), "size": str(video.stat().st_size),
            "mtime_ns": str(video.stat().st_mtime_ns)}.items()], ("key", "value"))
        review = [dict(group=p["group"], source=p["source"], target=p["target"], quality="reliable",
                       evidence="仅合成夹具，已知平移关系", audio_sha256=fingerprint(output / "audio-pairs.tsv")) for p in pairs]
        write_tsv(output / "audio-anchor-review.tsv", review, tuple(review[0]))
        return mv, output, video, events, raw

    def test_raw_input_is_separate_from_current_and_origin_changes_fail(self):
        with tempfile.TemporaryDirectory() as temporary:
            mv, output, video, events, raw = self.fixture(Path(temporary))
            changed = [dict(e) for e in events]
            changed[0]["start"] += .4
            write_srt(output / "reference.srt", changed)
            state = read_state(export_editor(mv, video, 100))
            region = state["groups"][0]["regions"][0]
            self.assertEqual(11, region["comparison"]["machine"][state["cues"][0]["id"]]["start"])
            self.assertEqual(11.4, state["cues"][0]["start"])
            raw.write_text("edited SRT is not evidence", encoding="utf-8")
            export_editor(mv, video, 100)
            (mv / "review/alignment/test.htk").write_text("changed", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "音素输出已变化"):
                export_editor(mv, video, 100)

    def test_adoption_participation_roundtrip_and_immutable_machine(self):
        with tempfile.TemporaryDirectory() as temporary:
            mv, output, video, events, _ = self.fixture(Path(temporary))
            exported = export_editor(mv, video, 100)
            state = read_state(exported)
            state["groups"][0]["comparison"]["applications"] = [{"fixture": True}]
            state["groups"][0]["regions"][0]["comparison"]["participate"] = False
            state["cues"][0]["note"] = "保留人工备注"
            reviewed = exported.with_name("source.reviewed.ass")
            reviewed.write_text(serialize_editor(state), encoding="utf-8")
            import_editor(mv, reviewed)
            new = read_state(export_editor(mv, video, 100))
            self.assertEqual(state["groups"], new["groups"])
            self.assertEqual(state["cues"][0]["id"], new["cues"][0]["id"])
            self.assertEqual("保留人工备注", new["cues"][0]["note"])
            new["groups"][0]["regions"][0]["comparison"]["machine"][new["cues"][0]["id"]]["start"] += .2
            reviewed.write_text(serialize_editor(new), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "分组"):
                import_editor(mv, reviewed)

    def test_stale_anchor_review_rejected_and_suspect_tail_preserved(self):
        with tempfile.TemporaryDirectory() as temporary:
            mv, output, video, events, raw = self.fixture(Path(temporary))
            audit = output / "audio-anchor-review.tsv"
            review = read_tsv(audit)
            review[0]["audio_sha256"] = "stale"
            write_tsv(audit, review, tuple(review[0]))
            with self.assertRaisesRegex(ValueError, "复核记录已过期"):
                export_editor(mv, video, 100)
            # Use a separate synthetic run, keeping the old immutable one.
            review[0]["audio_sha256"] = fingerprint(output / "audio-pairs.tsv")
            write_tsv(audit, review, tuple(review[0]))
            events[-1]["end"] = 99
            write_srt(raw, events)
            htk = mv / "review/alignment/test.htk"
            htk.write_text("synthetic second independent run", encoding="utf-8")
            record_raw_sofa(mv, raw, htk, mv / "review/alignment/text-only.tsv")
            state = read_state(export_editor(mv, video, 100))
            tail = state["groups"][0]["regions"][-1]["comparison"]["machine"][state["cues"][-1]["id"]]
            self.assertEqual(99, tail["end"])
            self.assertEqual("suspect", tail["status"])

    def test_existing_editor_uses_explicit_ids_preserves_choices_and_rejects_partial_group(self):
        with tempfile.TemporaryDirectory() as temporary:
            mv, output, video, events, _ = self.fixture(Path(temporary))
            state = read_state(export_editor(mv, video, 100))
            state["groups"][0]["comparison"]["applications"] = [{"fixture": True}]
            state["groups"][0]["regions"][0]["comparison"]["participate"] = False
            state_file, mapping, packet = output / "readback.json", output / "cue-map.tsv", output / "packet.json"
            state_file.write_text(json.dumps(state), encoding="utf-8")
            write_tsv(mapping, [dict(line=e["id"], cue_id=c["id"]) for e, c in zip(events, state["cues"])], ("line", "cue_id"))
            from types import SimpleNamespace
            with patch("common.probe_media", return_value=SimpleNamespace(duration=100)):
                export_existing_packet(mv, state_file, mapping, packet)
                got = json.loads(packet.read_text(encoding="utf-8"))
                self.assertEqual(state["groups"], got["groups"])
                state["groups"][0]["regions"].pop()
                state_file.write_text(json.dumps(state), encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "对应位置不一致"):
                    export_existing_packet(mv, state_file, mapping, output / "wrong.json")
                self.assertFalse((output / "wrong.json").exists())

    def test_common_duration_uses_same_precision_as_landmarks(self):
        with tempfile.TemporaryDirectory() as temporary:
            mv, output, video, _, _ = self.fixture(Path(temporary))
            plan = mv / "review/phrases.tsv"
            rows = read_tsv(plan)
            rows[0]["start"], rows[0]["end"] = "10.435", "20.149"
            write_tsv(plan, rows, PHRASE_FIELDS+COMPARISON_FIELDS)
            pairs = read_tsv(output / "audio-pairs.tsv")
            for row in pairs:
                row["source_points"] = "10.435|20.149"
            write_tsv(output / "audio-pairs.tsv", pairs, tuple(pairs[0]))
            meta = read_tsv(output / "audio-input.tsv")
            for row in meta:
                if row["key"] == "plan":
                    row["value"] = fingerprint(plan)
            write_tsv(output / "audio-input.tsv", meta, ("key", "value"))
            review = read_tsv(output / "audio-anchor-review.tsv")
            for row in review:
                row["audio_sha256"] = fingerprint(output / "audio-pairs.tsv")
            write_tsv(output / "audio-anchor-review.tsv", review, tuple(review[0]))
            state = read_state(export_editor(mv, video, 100))
            group = state["groups"][0]
            for region in group["regions"]:
                self.assertLessEqual(region["comparison"]["mapping"]["points"][-1]["common"], group["comparison"]["common_duration"])

    def test_real_editor_mean_missing_variant_save_reload(self):
        node = os.environ.get("SUBTITLE_TEST_NODE") or shutil.which("node")
        editor = Path(__file__).resolve().parents[2] / "web/mv-review/static"
        if not node or not editor.exists():
            self.skipTest("existing editor and Node required")
        with tempfile.TemporaryDirectory() as temporary:
            mv, output, video, _, _ = self.fixture(Path(temporary))
            exported = export_editor(mv, video, 100)
            js = """
import fs from 'node:fs';import assert from 'node:assert/strict';
const [base,input,packet]=process.argv.slice(1);
const {parseLocalAss,serializeLocalAss}=await import(base+'ass-core.js');
const {analyzeGroup,mergeEvidence,planAverage}=await import(base+'repeat-core.js');
const s=parseLocalAss(fs.readFileSync(input,'utf8'),'f'.repeat(64));
s.groups=mergeEvidence(s,JSON.parse(fs.readFileSync(packet,'utf8')));
const g=s.groups[0],rows=analyzeGroup(g,s.cues);
assert.equal(g.regions.length,3);assert.equal(g.regions[2].comparison.variant,'variant');
assert(rows.some(r=>r.entries.some(e=>e.reason==='缺少对应句')));
assert(rows.some(r=>r.mean));const r=rows.find(r=>r.mean);
assert.equal(r.used.length,2);assert.equal(r.mean.start,(r.used[0].start+r.used[1].start)/2);
const before=JSON.stringify(rows.map(r=>r.mean));s.cues[0].start+=.7;
assert.equal(JSON.stringify(analyzeGroup(g,s.cues).map(r=>r.mean)),before);
s.cues[0].start-=.7;
const plan=planAverage(g,s.cues,r.targets.filter(Boolean).map(t=>t.id),100);
assert(plan.changes.length>=2);
g.comparison.applications=[{fixture:true}];g.regions[0].comparison.participate=false;
const saved=parseLocalAss(serializeLocalAss(s),'e'.repeat(64));
assert.deepEqual(saved.groups,s.groups);console.log('native repeated mean, missing slots, variant, immutable input, save/reload passed');
"""
            subprocess.run([node, "--input-type=module", "-e", js, editor.as_uri()+"/", str(exported),
                            str(exported.parent / "groups.json")], check=True)


if __name__ == "__main__":
    unittest.main()
