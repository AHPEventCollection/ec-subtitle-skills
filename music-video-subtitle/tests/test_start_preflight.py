from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from common import MediaInfo, ensure_workspace
from mv_pipeline import build_parser, start_mv
from youtube_acquire import (
    _parse_markers,
    acquire_source,
    default_mv_id_for_source,
    default_mv_id_for_url,
    parse_source_url,
    resolve_source_url,
)


def _media_info(*, audio_codec: str | None = "aac", hdr: bool = False) -> MediaInfo:
    return MediaInfo(
        duration=224.0,
        width=1920,
        height=1080,
        video_codec="h264",
        frame_rate="30/1",
        pixel_format="yuv420p",
        color_space="bt709",
        color_transfer="smpte2084" if hdr else "bt709",
        color_primaries="bt709",
        audio_codec=audio_codec,
        audio_channels=2 if audio_codec else None,
        audio_sample_rate=48000 if audio_codec else None,
    )


class StartPreflightTests(unittest.TestCase):
    def test_parse_youtube_and_bilibili_urls(self) -> None:
        yt = parse_source_url("https://www.youtube.com/watch?v=rnlrwoGSSEk&t=10s")
        self.assertEqual(("youtube", "rnlrwoGSSEk", None), (yt.platform, yt.source_id, yt.part))

        yt_short = parse_source_url("https://youtu.be/rnlrwoGSSEk")
        self.assertEqual(("youtube", "rnlrwoGSSEk"), (yt_short.platform, yt_short.source_id))

        bili = parse_source_url("https://www.bilibili.com/video/BV1rMSwzJECS/")
        self.assertEqual(("bilibili", "BV1rMSwzJECS", None), (bili.platform, bili.source_id, bili.part))

        bili_p2 = parse_source_url("https://www.bilibili.com/video/BV1rMSwzJECS/?p=2")
        self.assertEqual(("bilibili", "BV1rMSwzJECS-p2", 2), (bili_p2.platform, bili_p2.source_id, bili_p2.part))

        bili_p1 = parse_source_url("https://www.bilibili.com/video/BV1rMSwzJECS/?p=1")
        self.assertEqual(("bilibili", "BV1rMSwzJECS", 1), (bili_p1.platform, bili_p1.source_id, bili_p1.part))

        b23 = parse_source_url("https://b23.tv/AbCdEf")
        self.assertEqual(("bilibili", None), (b23.platform, b23.source_id))

        with self.assertRaisesRegex(ValueError, "空间链接"):
            parse_source_url("https://space.bilibili.com/3546953413561047")
        with self.assertRaisesRegex(ValueError, "频道主页链接"):
            parse_source_url("https://www.youtube.com/@withensemble")

    def test_resolve_b23_short_url_follows_redirect_and_falls_back(self) -> None:
        class _FakeResponse:
            def __init__(self, final_url: str) -> None:
                self._url = final_url

            def geturl(self) -> str:
                return self._url

            def __enter__(self) -> _FakeResponse:
                return self

            def __exit__(self, *_args: object) -> bool:
                return False

        with patch(
            "youtube_acquire.urlopen",
            return_value=_FakeResponse("https://www.bilibili.com/video/BV1rMSwzJECS/?p=3"),
        ):
            resolved = resolve_source_url("https://b23.tv/short123")
        self.assertEqual(("bilibili", "BV1rMSwzJECS-p3", 3), (resolved.platform, resolved.source_id, resolved.part))

        with patch("youtube_acquire.urlopen", side_effect=OSError("offline")):
            fallback = resolve_source_url("https://b23.tv/short123")
        self.assertEqual(("bilibili", "b23-short123"), (fallback.platform, fallback.source_id))
        self.assertEqual("My_Song", default_mv_id_for_source(Path('My:Song?.mkv')))
        with self.assertRaises(ValueError):
            default_mv_id_for_url("https://example.invalid/video")

    def test_bilibili_acquire_excludes_danmaku_and_cleans_na_channel(self) -> None:
        parsed = _parse_markers("__YTDLP_GLOBAL_CHANNEL__=NA\n__YTDLP_GLOBAL_TITLE__=测试B站")
        self.assertEqual("", parsed["artist"])
        self.assertEqual("测试B站", parsed["title"])

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            mv_dir = root / "workspace" / "mvs" / "BV1rMSwzJECS"
            captured: list[str] = []
            state = {
                "ready": True,
                "issues": [],
                "runtime_root": str(root / "runtime"),
                "profiles": {"base": {"python": str(root / "python.exe")}},
                "executables": {
                    "ffmpeg": str(root / "ffmpeg.exe"),
                    "ffprobe": str(root / "ffprobe.exe"),
                },
            }

            def fake_run(command: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
                captured.extend(command)
                home = Path(command[command.index("--output") + 1]).parent
                media = home / "source.mkv"
                media.write_bytes(b"media")
                stdout = "\n".join(
                    [
                        '__YTDLP_GLOBAL_TRACKS__=["danmaku"]',
                        "__YTDLP_GLOBAL_ID__=BV1rMSwzJECS",
                        "__YTDLP_GLOBAL_TITLE__=【八木海莉】『お茶でも飲んで With ensemble』",
                        "__YTDLP_GLOBAL_CHANNEL__=NA",
                        f"__YTDLP_GLOBAL_FILE__={media.resolve()}",
                        json.dumps(
                            {
                                "status": "verified",
                                "operation": "download",
                                "authentication": "anonymous",
                                "media": {"streams": [{"codec_type": "audio", "codec_name": "aac"}]},
                            }
                        ),
                    ]
                )
                return subprocess.CompletedProcess(command, 0, stdout, "")

            with (
                patch("youtube_acquire.doctor_state", return_value=state),
                patch("youtube_acquire._global_downloader_command", return_value=["pwsh", "-File", "ytdlp-global.ps1"]),
                patch("youtube_acquire._run_download", side_effect=fake_run),
            ):
                result = acquire_source(mv_dir, "https://www.bilibili.com/video/BV1rMSwzJECS/")

            self.assertEqual("all,-live_chat,-danmaku", captured[captured.index("--sub-langs") + 1])
            self.assertNotIn("--require-vod", captured)
            self.assertEqual("bilibili", result.facts["platform"])
            self.assertEqual("", result.facts["artist"])
            self.assertEqual("normal", result.facts["subtitle_status"])
            evidence = json.loads(result.evidence.read_text(encoding="utf-8"))
            self.assertEqual("bilibili", evidence["platform"])
            self.assertEqual("BV1rMSwzJECS", evidence["source_id"])

    def test_start_auto_derives_workspace_runs_preflight_and_reuses_on_rerun(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            project = Path(temporary) / "project"
            project.mkdir()
            calls = {"download": 0, "audit": 0, "waveform": 0}

            def fake_download(mv_dir: Path, url: str, runtime_root: str | None = None) -> Path:
                calls["download"] += 1
                media = mv_dir / "review" / "preview" / "source.mkv"
                media.parent.mkdir(parents=True, exist_ok=True)
                media.write_bytes(b"video-with-audio")
                return media

            def fake_audit(mv_dir: Path) -> Path:
                calls["audit"] += 1
                folder = mv_dir / "review" / "source-visual-audit" / "initial"
                folder.mkdir(parents=True, exist_ok=True)
                source = mv_dir / "review" / "preview" / "source.mkv"
                stat = source.stat()
                (folder / "source.txt").write_text(f"{stat.st_size}/{stat.st_mtime_ns}", encoding="utf-8")
                (folder / "contact-sheet.jpg").write_bytes(b"jpg")
                report = folder / "audit.md"
                report.write_text("# audit\n", encoding="utf-8")
                return report

            def fake_waveform(mv_dir: Path, *, refresh: bool = False) -> Path:
                calls["waveform"] += 1
                wave = mv_dir / "review" / "preview" / "source.waveform.json"
                wave.write_text('{"duration":224.0,"peaks":[0,1]}', encoding="utf-8")
                return wave

            with (
                patch.dict(os.environ, {"MV_SUBTITLE_PROJECT_ROOT": str(project)}),
                patch("mv_pipeline.download_source", side_effect=fake_download),
                patch("mv_pipeline.probe_media", return_value=_media_info()),
                patch("mv_pipeline.source_visual_audit", side_effect=fake_audit),
                patch("waveform.generate_preview_waveform", side_effect=fake_waveform),
            ):
                report = start_mv(url="https://www.youtube.com/watch?v=rnlrwoGSSEk")
                expected_dir = (project / "workspace" / "mvs" / "rnlrwoGSSEk").resolve()
                self.assertEqual(expected_dir / "review" / "preflight.md", report)
                text = report.read_text(encoding="utf-8")
                self.assertIn("来源平台　youtube", text)
                self.assertIn("片源动作　downloaded", text)
                self.assertIn("官方字幕　none", text)
                self.assertEqual((1, 1, 1), (calls["download"], calls["audit"], calls["waveform"]))

                # Second call on the same URL reuses media and visual audit without re-downloading.
                report_again = start_mv(url="https://www.youtube.com/watch?v=rnlrwoGSSEk")
                self.assertEqual(report, report_again)
                text_again = report_again.read_text(encoding="utf-8")
                self.assertIn("片源动作　reused", text_again)
                self.assertEqual((1, 1, 2), (calls["download"], calls["audit"], calls["waveform"]))

    def test_start_rejects_silent_video_without_generating_waveform_or_audit(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            mv_dir = ensure_workspace(Path(temporary) / "workspace" / "mvs" / "silent")
            media = mv_dir / "review" / "preview" / "source.mp4"
            media.parent.mkdir(parents=True, exist_ok=True)
            media.write_bytes(b"video-only")

            with (
                patch("mv_pipeline.probe_media", return_value=_media_info(audio_codec=None)),
                patch("mv_pipeline.source_visual_audit") as audit,
                patch("waveform.generate_preview_waveform") as waveform,
                self.assertRaisesRegex(ValueError, "片源缺少音轨"),
            ):
                start_mv(mv_dir)
            audit.assert_not_called()
            waveform.assert_not_called()

    def test_start_cli_parser_accepts_url_or_source_mutually_exclusively(self) -> None:
        parser = build_parser()
        parsed_url = parser.parse_args(["start", "--url", "https://www.bilibili.com/video/BV1rMSwzJECS/"])
        self.assertEqual("start", parsed_url.action)
        self.assertIsNone(parsed_url.mv_dir)
        self.assertEqual("https://www.bilibili.com/video/BV1rMSwzJECS/", parsed_url.url)

        parsed_src = parser.parse_args(["start", "--source", "clip.mp4", "--refresh-waveform"])
        self.assertEqual(Path("clip.mp4"), parsed_src.source)
        self.assertTrue(parsed_src.refresh_waveform)

        with self.assertRaises(SystemExit):
            parser.parse_args(["start", "--url", "https://youtu.be/rnlrwoGSSEk", "--source", "clip.mp4"])


if __name__ == "__main__":
    unittest.main()
