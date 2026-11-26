import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from render_policy import stage_final_assets


class FinalAssetsTests(unittest.TestCase):
    def test_subtitles_copy_and_cover_follow_video(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            prepared = root / "output/交付"
            prepared.mkdir(parents=True)
            caption = root / "caption.ass"
            caption.write_bytes(b"approved caption")
            for name in ("weibo.txt", "cover.jpg"):
                (prepared / name).write_bytes(b"final asset")
            video = root / "external/concert/final.mp4"
            stage_final_assets(root, video, caption)
            for name in ("caption.ass", "weibo.txt", "cover.jpg"):
                self.assertTrue((video.parent / name).is_file())
            (video.parent / "weibo.txt").write_bytes(b"human edit")
            with self.assertRaises(FileExistsError):
                stage_final_assets(root, video, caption)
            self.assertEqual(b"human edit", (video.parent / "weibo.txt").read_bytes())
