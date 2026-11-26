from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from urllib.parse import unquote

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from editor_handoff import MARK, export_editor, import_editor, serialize_editor  # noqa: E402
from phrase_structure import PHRASE_FIELDS, prepare_phrases  # noqa: E402
from structure_timing import read_srt_against, write_tsv  # noqa: E402
from test_phrase_structure import sample  # noqa: E402


def read_state(path):
    raw = path.read_text(encoding="utf-8")
    return json.loads(unquote(raw.split("\n"+MARK)[-1].strip()))["state"]


class EditorHandoffTests(unittest.TestCase):
    def fixture(self, root):
        mv = root / "workspace/mvs/fixture"
        output = mv / "review/structure"
        video = mv / "review/preview/source.mp4"
        video.parent.mkdir(parents=True)
        video.write_bytes(b"fake media, never played")
        video.with_suffix(".waveform.json").write_text('{"duration":100,"peaks":[0,0.1]}', encoding="utf-8")
        events, rows = sample()
        write_tsv(mv / "review/phrases.tsv", rows, PHRASE_FIELDS)
        prepare_phrases(events, mv / "review/phrases.tsv", 100, output)
        return mv, output, video, events

    def test_native_ass_roundtrip_only_updates_time_preserves_notes_and_source(self):
        with tempfile.TemporaryDirectory() as temporary:
            mv, output, video, events = self.fixture(Path(temporary))
            exported = export_editor(mv, video, 100)
            self.assertTrue(os.path.samefile(video, exported.with_suffix(".mp4")))
            state = read_state(exported)
            self.assertEqual(3, len(state["groups"][0]["regions"]))
            cue = state["cues"][0]
            cue["start"] += .13
            for line in cue["lines"]:
                line["start"] = cue["start"]
            cue["note"] = "人工保留备注"
            cue["flags"] = ["start"]
            reviewed = exported.with_name("source.reviewed.ass")
            reviewed.write_text(serialize_editor(state), encoding="utf-8")
            import_editor(mv, reviewed)
            imported = read_srt_against(output / "reference.srt", events)
            self.assertAlmostEqual(11.13, imported[0]["start"])
            self.assertEqual(events[0]["source_text"], imported[0]["source_text"])
            self.assertIn("人工保留备注", (output / "editor-notes.v01.tsv").read_text(encoding="utf-8"))
            self.assertEqual(reviewed.read_bytes(), (output / "editor-return.v01.ass").read_bytes())
            self.assertEqual(b"fake media, never played", video.read_bytes())
            self.assertFalse((mv / "subtitle/master.ass").exists())
            with self.assertRaisesRegex(ValueError, "已经变化"):
                import_editor(mv, reviewed)

    def test_external_edit_and_wrong_ids_are_not_overwritten(self):
        with tempfile.TemporaryDirectory() as temporary:
            mv, output, video, _ = self.fixture(Path(temporary))
            exported = export_editor(mv, video, 100)
            before = (output / "reference.srt").read_bytes()
            state = read_state(exported)
            state["cues"][0]["id"] = "wrong-id"
            reviewed = exported.with_name("wrong.ass")
            reviewed.write_text(serialize_editor(state), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "ID"):
                import_editor(mv, reviewed)
            reviewed.write_text(exported.read_text(encoding="utf-8").replace("中文1", "外部改字", 1), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "正文"):
                import_editor(mv, reviewed)
            self.assertEqual(before, (output / "reference.srt").read_bytes())

    def test_existing_human_export_is_not_overwritten(self):
        with tempfile.TemporaryDirectory() as temporary:
            mv, output, video, _ = self.fixture(Path(temporary))
            exported = export_editor(mv, video, 100)
            exported.write_text(exported.read_text(encoding="utf-8")+"; human comment\n", encoding="utf-8")
            before = exported.read_bytes()
            with self.assertRaises(FileExistsError):
                export_editor(mv, video, 100)
            self.assertEqual(before, exported.read_bytes())

    def test_actual_editor_parser_save_reload_and_material_matching(self):
        node = os.environ.get("SUBTITLE_TEST_NODE") or shutil.which("node")
        editor = Path(__file__).resolve().parents[2] / "web/mv-review/static"
        if not node or not editor.is_dir():
            self.skipTest("repository editor and existing Node required for integration")
        with tempfile.TemporaryDirectory() as temporary:
            mv, output, video, events = self.fixture(Path(temporary))
            exported = export_editor(mv, video, 100)
            reviewed = exported.with_name("source.reviewed.ass")
            js = """
import fs from 'node:fs';
import assert from 'node:assert/strict';
const [assUrl,batchUrl,input,output] = process.argv.slice(1);
const {parseLocalAss,serializeLocalAss,changeAssLines,syncAssCue}=await import(assUrl);
const {matchSegments}=await import(batchUrl);
const raw=fs.readFileSync(input,'utf8');
const s=parseLocalAss(raw,'f'.repeat(64));
assert.equal(s.cues.length,7);assert.equal(s.groups[0].regions.length,3);
assert.equal(s.groups[0].regions[0].cue_ids[2],null);
const before=s.groups[0].regions[0].cue_ids[0];
changeAssLines(s.cues[0],[0,1],{start:11.25});syncAssCue(s.cues[0]);
const saved=serializeLocalAss(s);fs.writeFileSync(output,saved);
const reread=parseLocalAss(saved,'e'.repeat(64));assert.equal(reread.cues[0].id,before);
assert.equal(reread.cues[0].start,11.25);
const files=['source.ass','source.mp4','source.waveform.json'].map(name=>({name,relativePath:'trial/'+name}));
const matched=matchSegments(files).segments;assert.equal(matched.length,1);
assert.equal(matched[0].video.name,'source.mp4');assert.equal(matched[0].wave.name,'source.waveform.json');
console.log('native parser, save/reload, stable ids and material matching passed');
"""
            subprocess.run([node, "--input-type=module", "-e", js,
                (editor / "ass-core.js").as_uri(), (editor / "local-batch.js").as_uri(), str(exported), str(reviewed)], check=True)
            import_editor(mv, reviewed)
            self.assertEqual(11.25, read_srt_against(output / "reference.srt", events)[0]["start"])


if __name__ == "__main__":
    unittest.main()
