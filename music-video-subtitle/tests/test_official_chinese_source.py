from __future__ import annotations

# ruff: noqa: E402
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from chinese_source import OFFICIAL_CREDIT, read_chinese_source, record_chinese_source, public_chinese_source, matches_public_source
from mv_pipeline import build_parser


class OfficialChineseSourceTests(unittest.TestCase):
    def test_public_credit_separates_translation_evidence_from_channel(self):
        model = "中文歌词来源：翻译模型（测试模型）"
        hybrid = "中文歌词来源：网易云音乐、翻译模型（测试模型）"
        self.assertEqual(public_chinese_source(model), "")
        self.assertTrue(matches_public_source(model, "歌曲介绍\n使用模型：测试模型"))
        self.assertFalse(matches_public_source(model, model))
        self.assertFalse(matches_public_source(model, "中文歌词来源于云音乐"))
        self.assertEqual(public_chinese_source(hybrid), "中文歌词来源于云音乐")
        self.assertFalse(matches_public_source(hybrid, hybrid))
        self.assertTrue(matches_public_source(OFFICIAL_CREDIT, "官方自带中字"))

    def test_other_verified_channel_roundtrip(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory) / "workspace" / "mvs" / "fixture"
            record_chinese_source(workspace, "channel", channel="译者提供")
            self.assertEqual(read_chinese_source(workspace), "中文歌词来源于译者提供")
            self.assertTrue(matches_public_source(read_chinese_source(workspace), "中文歌词来源于译者提供"))

    def test_model_only_credit_is_omitted_in_delivery_and_preflight(self):
        from mv_pipeline import _copy_ready
        from publish_preflight import parse_copy, check_lyrics_source
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory) / "workspace" / "mvs" / "fixture"
            record_chinese_source(workspace, "translation-model", "测试模型")
            credit = read_chinese_source(workspace)
            text = "\n\n".join(f"## {p}\n标题：标题\n正文：歌曲介绍与正式发布正文\n使用模型：测试模型\n使用技能：music-video-subtitle v2.22" for p in ("微博", "小红书", "B站", "视频号"))
            path = workspace / "work" / "publish-copy.md"
            path.write_text(text, encoding="utf-8")
            self.assertTrue(_copy_ready(path, credit))
            self.assertEqual(check_lyrics_source(workspace, parse_copy(text), ["微博"]), [])
            bad = text.replace("歌曲介绍与正式发布正文", credit, 1)
            self.assertTrue(check_lyrics_source(workspace, parse_copy(bad), ["微博"]))

    def test_official_credit_roundtrip_without_model_attribution(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory) / "workspace" / "mvs" / "fixture"
            record_chinese_source(workspace, "official")
            self.assertEqual(read_chinese_source(workspace), OFFICIAL_CREDIT)
            with self.assertRaises(ValueError):
                record_chinese_source(workspace, "official", "unused-model")
            self.assertEqual(read_chinese_source(workspace), OFFICIAL_CREDIT)

    def test_cli_accepts_official_source(self):
        args = build_parser().parse_args(
            ["chinese-source", "--mv-dir", "example-mv", "--kind", "official"]
        )
        self.assertEqual(args.kind, "official")


if __name__ == "__main__":
    unittest.main()
