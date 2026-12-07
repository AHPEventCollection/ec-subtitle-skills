import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from build_review_clips import build_review_clips, render_review_video
from check_public_copy import check, credits
from common import write_json
from render_policy import check_origin, size_budget
from review_wave import waveform
from sofa_fixture import seed_sofa


class DeliveryUpdates(unittest.TestCase):
    def test_lyrics_source_channel_official_and_self_translation(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "copy.txt"
            for source, expected_source in (("网易云音乐", "中文歌词来源于云音乐"), ("官方自带中字", "官方自带中字"), ("", None)):
                expected = credits("测试模型", "0.26.0", source, "测试片源", {})
                if expected_source:
                    self.assertIn(expected_source, expected)
                else:
                    self.assertEqual(len(expected), 2)
                path.write_text("\n".join(expected), encoding="utf-8")
                self.assertTrue(check(path, expected))
            with self.assertRaises(ValueError):
                credits("测试模型", "0.26.0", "翻译模型（测试模型）", "测试片源", {})

    def test_isolated_song_announcement_is_not_a_standalone_mc(self):
        from suggest_sections import speech_runs
        words = "本日のコンサートにお越しくださった皆様へ心より感謝を申し上げつつ次にお届けする新しい作品のタイトルをこの場で紹介させていただきます"
        speech = {"start": 3, "end": 30, "text": words}
        self.assertFalse(speech_runs([speech], 0, 65, [], None))
        self.assertTrue(speech_runs([speech, {"start": 31, "end": 40, "text": "次の話題に移ります"}],
                                    0, 65, [], None))

    def test_credit_readback_and_compression_budget(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            expected = credits("GPT-6-astra", "0.22.2", "网易云音乐", "测试片源",
                               {"coverage": {"tokens": "complete"}, "tokens": {"total_tokens": 125000000},
                                "complete": True, "estimated": True, "observed_union_seconds": 12600})
            self.assertIn("Token用量1.25亿，制作耗时约3小时30分钟", expected[0])
            body = root / "copy.txt"
            body.write_text("\n".join(expected), encoding="utf-8")
            self.assertTrue(check(body, expected))
            body.write_text(body.read_text(encoding="utf-8").replace("，制作耗时约3小时30分钟", ""),
                            encoding="utf-8")
            self.assertFalse(check(body, expected))
            write_json(root / ".subtitle-render.json", {"max_output_bytes": 15000000000})
            limit, args = size_budget(root / "show", 9000, "libx264", 18, "medium")
            rate = int(args[args.index("-maxrate")+1][:-1])
            self.assertLess((rate + 192) * 1000 * 9000 / 8, limit)

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "needs FFmpeg")
    def test_real_review_entry_waveform_and_shared_origin(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "source.mp4"
            ff = Path(shutil.which("ffmpeg"))
            subprocess.run([str(ff), "-v", "error", "-itsoffset", "0.36", "-f", "lavfi", "-i",
                            "color=s=128x96:d=2", "-f", "lavfi", "-i", "sine=frequency=440:duration=2.36",
                            "-fps_mode", "vfr", "-c:v", "libx264", "-c:a", "aac", str(source)], check=True)
            preview = root / "preview.mp4"
            render_review_video(source=source, output_path=preview, start=0, end=2.36, ffmpeg=ff, whole=True)
            def streams(path):
                return json.loads(subprocess.check_output([str(shutil.which("ffprobe")), "-v", "error",
                                    "-show_streams", "-of", "json", str(path)]))["streams"]
            before = streams(source)
            self.assertGreater(float(before[0]["start_time"]), 0.25)
            check_origin(before, streams(preview))
            with self.assertRaises(ValueError):
                check_origin(before, [dict(x, start_time="0") for x in before])
            section = root / "run/sections/song_01"
            write_json(section / "events.json", {"events": [
                {"start": 1, "end": 1.8, "source_text": "歌", "translation": "歌"}]})
            seed_sofa(section, 0, 2)
            manifest = {"source_media": str(source), "sections": [
                {"id": "song_01", "type": "song", "title": "歌", "start": 0, "end": 2},
                {"id": "mc_01", "type": "mc", "start": 2, "end": 2.36}]}
            from unittest.mock import patch
            with patch("build_review_clips.load_manifest", return_value=manifest):
                row = build_review_clips(root, {"song_01"}, str(ff))[0]
                wave = Path(row["waveform"])
                peaks = json.loads(wave.read_text())["peaks"]
                self.assertGreater(max(peaks), 0)
                self.assertEqual(wave.name, "song_01_歌.waveform.json")
                editor = Path(__file__).resolve().parents[2] / "web/mv-review/static"
                if (editor / "local-batch.js").is_file() and shutil.which("node"):
                    js = ("import fs from 'node:fs';"
                          "import {matchSegments} from " + repr((editor / "local-batch.js").as_uri()) + ";"
                          "import {validateWaveform} from " + repr((editor / "local-core.js").as_uri()) + ";"
                          "const dir=process.argv[1];const files=fs.readdirSync(dir).map(name=>"
                          "({name,webkitRelativePath:name,size:fs.statSync(dir+'/'+name).size}));"
                          "const s=matchSegments(files).segments[0];"
                          "if(!s.video||!s.subtitle||!s.wave)throw Error('unpaired');"
                          "validateWaveform(JSON.parse(fs.readFileSync(dir+'/'+s.wave.name,'utf8')));")
                    subprocess.run([shutil.which("node"), "--input-type=module", "-e", js, str(wave.parent)],
                                   check=True)
                with self.assertRaisesRegex(ValueError, "集中"):
                    build_review_clips(root, {"song_01"}, str(ff), root / "对齐修订")
                wave.write_text("{}", encoding="utf-8")
                with self.assertRaises(FileExistsError):
                    waveform(Path(row["video"]), wave, ff, row)
