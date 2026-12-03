from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import build_review_clips  # noqa: E402
import preview_encoding  # noqa: E402


class PreviewEncodingTests(unittest.TestCase):
    def test_default_preview_encoding_args_is_cpu_libx264(self) -> None:
        args = preview_encoding.preview_encoding_args()
        self.assertEqual(args[:4], ["-c:v", "libx264", "-preset", "veryfast"])
        self.assertIn("-b:v", args)
        self.assertIn("550k", args)

    def test_hardware_preview_encoding_args_supported(self) -> None:
        for encoder in ("h264_nvenc", "h264_qsv", "h264_amf"):
            args = preview_encoding.preview_encoding_args(encoder)
            self.assertEqual(args[:2], ["-c:v", encoder])
            self.assertIn("yuv420p", args)
            self.assertIn("aac", args)
        with self.assertRaises(ValueError):
            preview_encoding.preview_encoding_args("unknown_enc")

    def test_select_preview_encoder_cpu_skips_probes(self) -> None:
        with mock.patch.object(preview_encoding.subprocess, "run") as run_mock:
            encoder, probes = preview_encoding.select_preview_encoder(
                Path("ffmpeg"), requested="cpu",
            )
        self.assertEqual(encoder, "libx264")
        self.assertEqual(probes, [])
        run_mock.assert_not_called()

    def test_select_preview_encoder_prefers_first_working_hardware(self) -> None:
        results = [
            subprocess.CompletedProcess(["ffmpeg"], 1),
            subprocess.CompletedProcess(["ffmpeg"], 0),
        ]
        with mock.patch.object(preview_encoding.subprocess, "run", side_effect=results):
            encoder, probes = preview_encoding.select_preview_encoder(
                Path("ffmpeg"), requested="auto",
            )
        self.assertEqual(encoder, "h264_qsv")
        self.assertEqual(
            probes,
            [
                {"encoder": "h264_nvenc", "returncode": 1},
                {"encoder": "h264_qsv", "returncode": 0},
            ],
        )

    def test_select_preview_encoder_falls_back_to_cpu_when_all_probes_fail(self) -> None:
        with mock.patch.object(
            preview_encoding.subprocess,
            "run",
            return_value=subprocess.CompletedProcess(["ffmpeg"], 1),
        ):
            encoder, probes = preview_encoding.select_preview_encoder(
                Path("ffmpeg"), requested="auto",
            )
        self.assertEqual(encoder, "libx264")
        self.assertEqual(len(probes), 3)

    def test_select_preview_encoder_uses_gpu_queue_when_configured(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            concert_dir = Path(tmp) / "concert"
            queue_dir = Path(tmp) / "queue"
            with (
                mock.patch.object(preview_encoding, "_optional_queue_dir", return_value=queue_dir),
                mock.patch.object(preview_encoding, "run_queued", return_value=0) as queued_mock,
            ):
                encoder, probes = preview_encoding.select_preview_encoder(
                    Path("ffmpeg"), concert_dir=concert_dir, requested="auto",
                )
        self.assertEqual(encoder, "h264_nvenc")
        self.assertEqual(probes, [{"encoder": "h264_nvenc", "returncode": 0}])
        queued_mock.assert_called_once()

    def test_select_preview_encoder_raises_when_explicit_hw_unavailable(self) -> None:
        with mock.patch.object(
            preview_encoding.subprocess,
            "run",
            return_value=subprocess.CompletedProcess(["ffmpeg"], 1),
        ):
            with self.assertRaises(RuntimeError):
                preview_encoding.select_preview_encoder(
                    Path("ffmpeg"), requested="h264_nvenc",
                )

    def test_build_review_clips_parser_accepts_encoder_flag(self) -> None:
        parser = build_review_clips.build_parser()
        args = parser.parse_args(["--concert-dir", "c", "--mode", "preview", "--encoder", "h264_nvenc"])
        self.assertEqual(args.encoder, "h264_nvenc")
        default_args = parser.parse_args(["--concert-dir", "c"])
        self.assertEqual(default_args.encoder, "auto")


if __name__ == "__main__":
    unittest.main()
