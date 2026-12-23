import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import common
from alignment_workflow import prepare_alignment
from frame_sampling import detect, frame_time, sample, verified_times
from phrase_discovery import discover
from phrase_structure import prepare_phrases, load_phrases
from picture_lyrics import _validated_picture_cues
from structure_timing import read_tsv, write_tsv
from vocal_refine import apply_refinement, inputs, peer_predictions, FIELDS
from phrase_structure import fingerprint
import json


def events(words):
    return [dict(id=str(i+1),start=i*3.,end=i*3.+2.,source_text=w,translation="译文")
            for i,w in enumerate(words.split())]


class PrecisionTests(unittest.TestCase):
    def test_addition_in_only_one_of_three_reprises(self):
        cues = events("いつか夢から 消えない光 明日が来る 間奏短 いつか夢から もう一度だけ 消えない光 明日が来る 新しい歌 いつか夢から 消えない光 明日が来る")
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            plan=root/"phrases.tsv"
            prepare_phrases(cues,plan,45,root/"structure")
            rows=load_phrases(plan,cues,45)
            self.assertEqual([r["cue_ids"] for r in rows],["1|-|2|3","5|6|7|8","10|-|11|12"])
            self.assertEqual([r["variant"] for r in rows],["same","variant","same"])
            self.assertTrue(all(r["group_complete"]=="no" and r["reference"]=="no" for r in rows))
            before=plan.read_bytes()
            prepare_phrases(cues,plan,45,root/"structure")
            self.assertEqual(plan.read_bytes(),before)

    def test_shouts_are_blocks_and_single_words_do_not_prove_recurrence(self):
        rows=discover(events("はじまれ はじまれ はじまれ ここで待つ 新しい声 はじまれ はじまれ はじまれ ここで待つ"),40)
        self.assertEqual(["1|2|3|4","6|7|8|9"],[r["cue_ids"] for r in rows])
        self.assertEqual([],discover(events("あ あ あ あ"),20))

    def test_inconsistent_peers_and_variants_do_not_vote(self):
        by_id={e["id"]:e for e in events("同じ歌 同じ歌 同じ歌")}
        rows=[dict(group="a",occurrence=i,ids=[i]) for i in by_id]
        pairs=[dict(group="a",source=str(i+1),target="3",quality="reliable",quality_method="dual-spectrum-v1",
                    source_points=f"{i*3}|{i*3+2}",target_points="6|8") for i in range(2)]
        self.assertEqual(peer_predictions(rows,pairs,by_id)[("3","start")],6)
        pairs[1]["target_points"]="7|9"
        self.assertFalse(peer_predictions(rows,pairs,by_id))
        pairs[1]["target_points"]="6|8"
        by_id["2"]["source_text"]="別の歌"
        self.assertFalse(peer_predictions(rows,pairs,by_id))
        by_id["2"]["source_text"]="同じ歌"
        pairs[0]["quality"]="candidate"
        self.assertFalse(peer_predictions(rows,pairs,by_id))

    def test_readings_collect_all_failures_and_reuse_unique_song_override(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(common,"project_root",return_value=Path(folder)):
            mv=common.ensure_workspace(Path(folder)/"workspace/mvs/fixture")
            (mv/"lyrics/original.lrc").write_text("XQZ9\nXQZ9\nZXY8\n",encoding="utf-8")
            (mv/"lyrics/chinese.lrc").write_text("甲\n乙\n丙\n",encoding="utf-8")
            review=mv/"review/alignment"
            with patch("alignment_workflow._reading",side_effect=lambda v:v):
                prepare_alignment(mv)
                self.assertEqual(len(read_tsv(review/"pronunciation-review.tsv")),3)
                self.assertEqual(read_tsv(review/"pronunciation-groups.tsv")[0]["lines"],"1|2")
                self.assertFalse((review/"song.lab").exists())
                (mv/"lyrics/pronunciation-overrides.tsv").write_text(
                    "line\tjapanese\treading\treason\n1\tXQZ9\tあ\t确认\n3\tZXY8\tい\t确认\n",encoding="utf-8")
                prepare_alignment(mv)
                self.assertEqual((review/"song.lab").read_text(encoding="utf-8").strip(),"a SP a SP i")
                self.assertFalse(read_tsv(review/"pronunciation-review.tsv"))

    def test_refinement_rejects_changed_inputs_and_keeps_manual_values(self):
        with tempfile.TemporaryDirectory() as folder:
            mv=Path(folder)
            output=mv/"review/structure"
            for path in (output/"source-events.tsv",output/"audio-pairs.tsv",mv/"review/phrases.tsv",
                         mv/"review/alignment/sofa-line-phones.json",mv/"work/vocals.wav"):
                path.parent.mkdir(parents=True,exist_ok=True)
                path.write_bytes(b"test")
            target=output/"edge-review.tsv"
            write_tsv(target,[dict(line="1",edge="start",proposed=.5,status="candidate")],FIELDS)
            (output/"edge-input.json").write_text(json.dumps(inputs(output)|{"review":fingerprint(target)}))
            base=events("壊れない")
            result=[dict(base[0])]
            usage=[dict(status="local_review")]
            apply_refinement(output,base,result,usage,10)
            self.assertEqual(result[0]["start"],.5)
            result[0]["start"]=.25
            apply_refinement(output,base,result,usage,10)
            self.assertEqual(result[0]["start"],.25)
            (mv/"work/vocals.wav").write_bytes(b"changed")
            with self.assertRaisesRegex(ValueError,"依据已变"):
                apply_refinement(output,base,result,usage,10)

    def test_early_version_check_retains_sung_text_and_flags_tail(self):
        import wave
        from sofa_phone_evidence import version_check
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            path=root/"vocals.wav"
            with wave.open(str(path),"wb") as wav:
                wav.setnchannels(1)
                wav.setframerate(8000)
                wav.setsampwidth(2)
                wav.writeframes(b"\x01\x10"*32000 + b"\0\0"*40000 + b"\x01\x10"*8000)
            text = root/"text-only.tsv"
            text.write_text("role\tphones\nsong\tk a\n",encoding="utf-8")
            original=text.read_bytes()
            report=version_check(path,root)
            self.assertIn("00:09.000",report.read_text(encoding="utf-8"))
            self.assertEqual(original,text.read_bytes())

    def test_media_dispatch_only_reuses_same_project_profile_and_python(self):
        from mv_pipeline import dispatch_mv_profile
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            args=("media","base",root,root/"cli.py",[],None)
            def dispatch(*_):
                with patch.dict(os.environ, SUBTITLE_RUNTIME_ROOT=str(root), SUBTITLE_RUNTIME_PROFILE="base"), \
                     patch("runtime_manager.choose_runtime_root",return_value=(root,[])), \
                     patch("runtime_manager.load_json",return_value={"profiles":{"base":{"python":sys.executable}}}), \
                     patch("mv_pipeline.dispatch_script_in_profile",side_effect=AssertionError("duplicate probe")):
                    self.assertIsNone(dispatch_mv_profile(*args))
                return 0
            with patch("mv_pipeline.dispatch_script_in_profile",side_effect=dispatch):
                self.assertEqual(dispatch_mv_profile(*args),0)
            self.assertNotIn("MV_SUBTITLE_DISPATCH",os.environ)

    def test_quantization_and_unverified_timing(self):
        self.assertEqual(frame_time(.994,1.027),1.02)
        with self.assertRaises(ValueError):
            frame_time(1.021,1.027)
        with tempfile.TemporaryDirectory() as folder:
            for note in ("","pending-frame-timing","coarse-candidate-unverified"):
                with self.assertRaisesRegex(ValueError,"未核定"):
                    _validated_picture_cues(Path(folder),[dict(line="1",start="00:01.000",end="00:01.500",
                                            original="曲",chinese="歌",source_note=note)],"chinese-only")

    @unittest.skipUnless(os.environ.get("MV_SUBTITLE_FFMPEG"),"requires bound FFmpeg")
    def test_one_decode_native_pts_replacement_and_brightness(self):
        ff=os.environ["MV_SUBTITLE_FFMPEG"]
        with tempfile.TemporaryDirectory() as folder:
            mv=Path(folder)
            v=mv/"clip.mkv"
            subprocess.run([ff,"-nostdin","-v","error","-f","lavfi","-i","color=black:s=384x128:r=30000/1001:d=3",
                "-vf","drawbox=x=10:y=76:w=180:h=12:color=white:t=fill:enable='between(n,13,35)',"
                      "drawbox=x=200:y=76:w=100:h=9:color=white:t=fill:enable='between(n,36,68)'",
                "-c:v","ffv1",str(v)],check=True)
            points=[.44,.48,1.12,.97,1.22,1.98,2.34,1.98]
            with patch("frame_sampling.subprocess.run",wraps=subprocess.run) as calls:
                pts=sample(v,ff,points,files=[mv/f"{i}.jpg" for i in range(len(points))])
                calls.assert_called_once()
            self.assertEqual(pts[5],pts[-1])
            self.assertTrue(all(0 <= a-b < .035 for a,b in zip(pts,points)))
            values=sample(v,ff,points)
            self.assertGreater(values[0],values[6])
            path=detect(mv,v,common.probe_media(v),ff,"0,64,384,64",0,3)
            rows=read_tsv(path)
            self.assertEqual(len(rows),2)
            self.assertEqual(rows[0]["end_pts_exclusive"],rows[1]["start_pts"])
            self.assertEqual(verified_times(mv,v,"fixed-frame:"+path.name+":1",.434,1.201),(.43,1.2))


if __name__=="__main__":
    unittest.main()
