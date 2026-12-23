from __future__ import annotations

# ruff: noqa: E402

import csv
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch


SKILL_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = SKILL_ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))

import common
from lyrics_source import (
    apply_lyrics_translation,
    has_complete_timing,
    lyric_text,
    parse_lrc,
    prepare_lyrics_translation,
    read_lyrics_translation,
)
from mv_pipeline import (
    acquire_lyrics,
    build_parser,
    build_subtitle,
    initialize,
    preview,
    style_subtitle,
)
from picture_lyrics import (
    build_picture_lyrics_candidate,
    prepare_picture_lyrics,
    read_picture_timeline,
    sample_picture_lyrics_frames,
)
from subtitle_io import Cue, load_cues, render_ass, render_srt


COLON_LRC = "\n".join(
    [
        "[00:00.00] 作词 : OSTER project",
        "[00:01.00] 作曲 : OSTER project",
        "[00:14:93]ああもう困っちゃうな",
        "[00:16:84]6人7色　入り組んだストーリーライン",
    ]
)


class LyricsTranslationAndPictureTests(unittest.TestCase):
    def test_lrc_parser_supports_colon_centiseconds_and_strips_tags(self) -> None:
        timed = parse_lrc(COLON_LRC)
        self.assertEqual(4, len(timed))
        self.assertEqual(14930, timed[2].timestamp)
        self.assertEqual("ああもう困っちゃうな", timed[2].text)
        self.assertEqual(
            ["ああもう困っちゃうな", "6人7色　入り組んだストーリーライン"],
            lyric_text(COLON_LRC),
        )
        self.assertTrue(has_complete_timing(COLON_LRC))

    def test_acquire_lyrics_without_chinese_generates_local_translation_tsv(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            mv_dir = root / "workspace" / "mvs" / "fixture"
            with patch.object(common, "project_root", return_value=root):
                initialize(mv_dir)
                (mv_dir / "lyrics" / "original.lrc").write_text(
                    COLON_LRC + "\n", encoding="utf-8"
                )
                with patch(
                    "mv_pipeline.fetch_for_workspace",
                    return_value=SimpleNamespace(coverage=0.0, translation=None),
                ):
                    result = acquire_lyrics(mv_dir)

            self.assertEqual(mv_dir / "lyrics" / "translation.tsv", result)
            rows = read_lyrics_translation(result)
            self.assertEqual(
                [
                    {"line": "1", "original": "ああもう困っちゃうな", "chinese": ""},
                    {
                        "line": "2",
                        "original": "6人7色　入り組んだストーリーライン",
                        "chinese": "",
                    },
                ],
                rows,
            )
            self.assertFalse((mv_dir / "subtitle" / "chinese-source.txt").exists())

    def test_lyrics_prepare_and_apply_reject_lrc_timing_and_record_source(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            mv_dir = root / "workspace" / "mvs" / "fixture"
            with patch.object(common, "project_root", return_value=root):
                initialize(mv_dir)
                (mv_dir / "lyrics" / "original.lrc").write_text(
                    COLON_LRC + "\n", encoding="utf-8"
                )
                table = prepare_lyrics_translation(mv_dir)
                # Fill one line with an accidental LRC timestamp and confirm rejection.
                with table.open("w", encoding="utf-8-sig", newline="") as handle:
                    writer = csv.DictWriter(
                        handle, fieldnames=("line", "original", "chinese"), delimiter="\t"
                    )
                    writer.writeheader()
                    writer.writerow(
                        {
                            "line": "1",
                            "original": "ああもう困っちゃうな",
                            "chinese": "[00:14:93]哎呀真是伤脑筋啊",
                        }
                    )
                    writer.writerow(
                        {
                            "line": "2",
                            "original": "6人7色　入り組んだストーリーライン",
                            "chinese": "六人七色 错综复杂的故事线",
                        }
                    )
                with self.assertRaisesRegex(ValueError, "LRC时间标签"):
                    apply_lyrics_translation(mv_dir, translation_model="GPT-6-Astra")

                # Fix chinese column without timestamps; prepare again must keep existing edits.
                with table.open("w", encoding="utf-8-sig", newline="") as handle:
                    writer = csv.DictWriter(
                        handle, fieldnames=("line", "original", "chinese"), delimiter="\t"
                    )
                    writer.writeheader()
                    writer.writerow(
                        {
                            "line": "1",
                            "original": "ああもう困っちゃうな",
                            "chinese": "哎呀真是伤脑筋啊",
                        }
                    )
                    writer.writerow(
                        {
                            "line": "2",
                            "original": "6人7色　入り組んだストーリーライン",
                            "chinese": "六人七色 错综复杂的故事线",
                        }
                    )
                self.assertEqual(table, prepare_lyrics_translation(mv_dir))
                self.assertEqual(
                    "哎呀真是伤脑筋啊", read_lyrics_translation(table)[0]["chinese"]
                )

                chinese_file = apply_lyrics_translation(
                    mv_dir, translation_model="GPT-6-Astra"
                )
                self.assertEqual(
                    "哎呀真是伤脑筋啊\n六人七色 错综复杂的故事线\n",
                    chinese_file.read_text(encoding="utf-8"),
                )
                self.assertEqual(
                    "中文歌词来源：翻译模型（GPT-6-Astra）",
                    (mv_dir / "subtitle" / "chinese-source.txt")
                    .read_text(encoding="utf-8-sig")
                    .strip(),
                )
                self.assertEqual(
                    "GPT-6-Astra",
                    (mv_dir / "subtitle" / "production-model.txt")
                    .read_text(encoding="utf-8-sig")
                    .strip(),
                )

    def test_lyrics_apply_detects_hybrid_when_partial_netease_exists(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            mv_dir = root / "workspace" / "mvs" / "fixture"
            with patch.object(common, "project_root", return_value=root):
                initialize(mv_dir)
                (mv_dir / "lyrics" / "original.lrc").write_text(
                    COLON_LRC + "\n", encoding="utf-8"
                )
                (mv_dir / "lyrics" / "chinese.lrc").write_text(
                    "[00:14:93]哎呀真让人头疼\n", encoding="utf-8"
                )
                table = prepare_lyrics_translation(mv_dir)
                rows = read_lyrics_translation(table)
                self.assertEqual("哎呀真让人头疼", rows[0]["chinese"])
                self.assertEqual("", rows[1]["chinese"])
                rows[1]["chinese"] = "六人七色 错综复杂的故事线"
                with table.open("w", encoding="utf-8-sig", newline="") as handle:
                    writer = csv.DictWriter(
                        handle, fieldnames=("line", "original", "chinese"), delimiter="\t"
                    )
                    writer.writeheader()
                    writer.writerows(rows)

                apply_lyrics_translation(mv_dir, translation_model="GPT-6-Astra")
                self.assertEqual(
                    "中文歌词来源：网易云音乐、翻译模型（GPT-6-Astra）",
                    (mv_dir / "subtitle" / "chinese-source.txt")
                    .read_text(encoding="utf-8-sig")
                    .strip(),
                )
                self.assertTrue((mv_dir / "lyrics" / "netease-chinese.orig.lrc").is_file())

    def test_picture_lyrics_chinese_only_end_to_end_and_frame_sampling(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            mv_dir = root / "workspace" / "mvs" / "fixture"
            with patch.object(common, "project_root", return_value=root):
                initialize(mv_dir)
                source = mv_dir / "review" / "preview" / "source.mp4"
                source.parent.mkdir(parents=True, exist_ok=True)
                source.write_bytes(b"video")
                (mv_dir / "lyrics" / "original.lrc").write_text(
                    COLON_LRC + "\n", encoding="utf-8"
                )
                table = prepare_lyrics_translation(mv_dir)
                with table.open("w", encoding="utf-8-sig", newline="") as handle:
                    writer = csv.DictWriter(
                        handle, fieldnames=("line", "original", "chinese"), delimiter="\t"
                    )
                    writer.writeheader()
                    writer.writerow(
                        {
                            "line": "1",
                            "original": "ああもう困っちゃうな",
                            "chinese": "哎呀真是伤脑筋啊",
                        }
                    )
                    writer.writerow(
                        {
                            "line": "2",
                            "original": "6人7色　入り組んだストーリーライン",
                            "chinese": "六人七色 错综复杂的故事线",
                        }
                    )
                apply_lyrics_translation(mv_dir, translation_model="GPT-6-Astra")

                timeline = prepare_picture_lyrics(mv_dir, display_mode="chinese-only")
                rows = read_picture_timeline(timeline)
                # Studio LRC timestamps must never be copied into timeline.tsv.
                self.assertEqual("", rows[0]["start"])
                self.assertEqual("", rows[0]["end"])

                # Fill verified frame timings (with cue 2 > 8s to verify review warning).
                rows[0].update(start="00:14.900", end="00:16.800", source_note="frame-verified")
                rows[1].update(start="00:17.000", end="00:26.500", source_note="frame-verified")
                with timeline.open("w", encoding="utf-8-sig", newline="") as handle:
                    writer = csv.DictWriter(
                        handle,
                        fieldnames=("line", "start", "end", "original", "chinese", "source_note"),
                        delimiter="\t",
                    )
                    writer.writeheader()
                    writer.writerows(rows)

                # Test targeted dense frame sampling (both range and boundary modes).
                sampled_times: list[float] = []

                def fake_batch(source, ffmpeg, points, *, files):
                    sampled_times.extend(points)
                    for item in files:
                        item.write_bytes(b"jpg")
                    return points

                media_info = common.MediaInfo(
                    duration=120.0,
                    width=1920,
                    height=1080,
                    video_codec="h264",
                    frame_rate="30/1",
                    pixel_format="yuv420p",
                    color_space="bt709",
                    color_transfer="bt709",
                    color_primaries="bt709",
                    audio_codec="aac",
                    audio_channels=2,
                    audio_sample_rate=48000,
                )
                with (
                    patch("picture_lyrics.resolve_binary", return_value=Path("ffmpeg")),
                    patch("picture_lyrics.probe_media", return_value=media_info),
                    patch("frame_sampling.sample", side_effect=fake_batch) as batch,
                    patch("picture_lyrics.contact_sheet") as sheet,
                ):
                    range_report = sample_picture_lyrics_frames(
                        mv_dir, start="00:14.500", end="00:16.000", step=0.5
                    )
                    self.assertTrue(range_report.is_file())
                    self.assertEqual(4, len(sampled_times))
                    self.assertIn("00:14.500", range_report.read_text(encoding="utf-8"))

                    sampled_times.clear()
                    boundary_report = sample_picture_lyrics_frames(
                        mv_dir, lines="1", window=0.25
                    )
                    self.assertTrue(boundary_report.is_file())
                    self.assertEqual(6, len(sampled_times))
                    self.assertEqual(2, batch.call_count)
                    self.assertEqual(2, sheet.call_count)

                # Build Chinese-only picture-lyrics candidate and promote through build-subtitle -> style -> preview.
                with patch("picture_lyrics.probe_media", return_value=media_info):
                    candidate = build_picture_lyrics_candidate(mv_dir, margin_v=160)

                self.assertEqual("picture-lyrics.srt", candidate.name)
                check_text = (
                    mv_dir / "review" / "alignment" / "candidate-check-picture-lyrics.md"
                ).read_text(encoding="utf-8")
                self.assertIn("仅中文", check_text)
                self.assertIn("超过8秒复核提示", check_text)
                self.assertTrue((mv_dir / "review" / "picture-lyrics" / "transcript.tsv").is_file())

                # Bilingual default load_cues still rejects 1-line SRT; allow_chinese_only reads it cleanly.
                with self.assertRaisesRegex(ValueError, "每条字幕必须恰好包含中文和原文两行"):
                    load_cues(candidate)
                cues = load_cues(candidate, allow_chinese_only=True)
                self.assertEqual(("哎呀真是伤脑筋啊", ""), (cues[0].chinese, cues[0].japanese))

                # Even if structure/start.md exists, picture-lyrics promotion is not blocked.
                (mv_dir / "review" / "structure").mkdir(parents=True, exist_ok=True)
                (mv_dir / "review" / "structure" / "start.md").write_text("x", encoding="utf-8")

                with patch("picture_lyrics.probe_media", return_value=media_info):
                    master = build_subtitle(mv_dir, candidate)
                master_text = master.read_text(encoding="utf-8")
                self.assertIn("; DisplayMode: chinese-only", master_text)
                self.assertIn("Style: ChineseOnly,", master_text)
                self.assertIn(",160,1\n", master_text)
                self.assertNotIn(r"\N", master_text)
                # load_cues auto-detects DisplayMode comment in ASS.
                self.assertEqual(cues, load_cues(master))

                with (
                    patch("mv_pipeline.probe_media", return_value=media_info),
                    patch("mv_pipeline.resolve_binary", return_value=Path("ffmpeg")),
                    patch("mv_pipeline._sample_luma", return_value=100.0),
                ):
                    styled = style_subtitle(mv_dir)
                    self.assertTrue(styled.is_file())
                    preview_report = preview(mv_dir)
                    self.assertTrue(preview_report.is_file())

    def test_picture_lyrics_rejects_english_smart_quotes_and_broken_contractions(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            mv_dir = root / "workspace" / "mvs" / "fixture"
            with patch.object(common, "project_root", return_value=root):
                initialize(mv_dir)
                timeline = mv_dir / "review" / "picture-lyrics" / "timeline.tsv"
                timeline.parent.mkdir(parents=True, exist_ok=True)
                with timeline.open("w", encoding="utf-8-sig", newline="") as handle:
                    writer = csv.DictWriter(
                        handle,
                        fieldnames=("line", "start", "end", "original", "chinese", "source_note"),
                        delimiter="\t",
                    )
                    writer.writeheader()
                    writer.writerow(
                        {
                            "line": "1",
                            "start": "00:01.000",
                            "end": "00:03.000",
                            "original": "it’s fine",
                            "chinese": "没关系",
                            "source_note": "frame-verified",
                        }
                    )
                with self.assertRaisesRegex(ValueError, "全角引号/撇号"):
                    build_picture_lyrics_candidate(mv_dir)

                with timeline.open("w", encoding="utf-8-sig", newline="") as handle:
                    writer = csv.DictWriter(
                        handle,
                        fieldnames=("line", "start", "end", "original", "chinese", "source_note"),
                        delimiter="\t",
                    )
                    writer.writeheader()
                    writer.writerow(
                        {
                            "line": "1",
                            "start": "00:01.000",
                            "end": "00:03.000",
                            "original": "it' s fine",
                            "chinese": "没关系",
                            "source_note": "frame-verified",
                        }
                    )
                with self.assertRaisesRegex(ValueError, "缩写异常空格"):
                    build_picture_lyrics_candidate(mv_dir)

    def test_cli_exposes_lyrics_and_picture_lyrics_subcommands(self) -> None:
        parser = build_parser()
        self.assertEqual(
            "lyrics-prepare",
            parser.parse_args(["lyrics-prepare", "--mv-dir", "fixture"]).action,
        )
        self.assertEqual(
            "lyrics-apply",
            parser.parse_args(
                ["lyrics-apply", "--mv-dir", "fixture", "--translation-model", "GPT-6-Astra"]
            ).action,
        )
        self.assertEqual(
            "picture-lyrics-prepare",
            parser.parse_args(["picture-lyrics-prepare", "--mv-dir", "fixture"]).action,
        )
        self.assertEqual(
            "picture-lyrics-frames",
            parser.parse_args(
                ["picture-lyrics-frames", "--mv-dir", "fixture", "--start", "00:10.000", "--end", "00:12.000"]
            ).action,
        )
        self.assertEqual(
            "picture-lyrics-build",
            parser.parse_args(
                ["picture-lyrics-build", "--mv-dir", "fixture", "--display-mode", "chinese-only", "--margin-v", "150"]
            ).action,
        )

    def test_render_srt_and_ass_preserve_bilingual_and_support_chinese_only(self) -> None:
        bilingual = [Cue(1.0, 3.0, "你好", "こんにちは")]
        self.assertIn("你好\nこんにちは", render_srt(bilingual))
        bilingual_ass = render_ass(bilingual, "test")
        self.assertIn("Style: Bilingual,", bilingual_ass)
        self.assertNotIn("DisplayMode: chinese-only", bilingual_ass)

        zh_only = [Cue(1.0, 3.0, "你好", "")]
        self.assertEqual("1\n00:00:01,000 --> 00:00:03,000\n你好\n", render_srt(zh_only))
        zh_ass = render_ass(zh_only, "test", margin_v=140)
        self.assertIn("; DisplayMode: chinese-only", zh_ass)
        self.assertIn("Style: ChineseOnly,", zh_ass)
        self.assertIn(",140,1\n", zh_ass)


if __name__ == "__main__":
    unittest.main()
