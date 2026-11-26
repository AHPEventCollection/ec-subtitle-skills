import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from mv_pipeline import build_parser, source_visual_audit


class SourceVisualAuditTests(unittest.TestCase):
    def test_samples_whole_source_without_starting_alignment(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "workspace/mvs/fixture"
            root.mkdir(parents=True)
            source = root / "source.mp4"
            source.write_bytes(b"fixture")
            times = []

            def capture(command, **kwargs):
                times.append(float(command[command.index("-ss") + 1]))
                Path(command[-1]).write_bytes(b"frame")

            with patch("mv_pipeline.preview_source", return_value=source), patch(
                "mv_pipeline.resolve_binary", side_effect=lambda name: name
            ), patch("mv_pipeline.probe_media", autospec=True, return_value=SimpleNamespace(duration=600)) as probe, patch(
                "mv_pipeline.subprocess.run", side_effect=capture
            ), patch("mv_pipeline.contact_sheet") as sheet, patch(
                "mv_pipeline.build_song_candidate"
            ) as align:
                report = source_visual_audit(root)
                probe.assert_called_once_with(source)
                self.assertTrue(report.is_file())
                self.assertEqual(12, len(times))
                self.assertLess(times[0], 60)
                self.assertGreater(times[-1], 540)
                self.assertEqual(sorted(times), times)
                self.assertEqual(12, len(sheet.call_args.args[0]))
                align.assert_not_called()
            self.assertEqual("source-visual-audit", build_parser().parse_args(
                ["source-visual-audit", "--mv-dir", str(root)]).action)


if __name__ == "__main__":
    unittest.main()
