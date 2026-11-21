import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from build_review_clips import build_review_clips, build_source_preview, review_basename
from common import write_json
from sofa_fixture import seed_sofa


class ReviewDeliveryTests(unittest.TestCase):
    def setUp(self):
        # These unit fixtures deliberately contain placeholder media bytes.
        self.enterContext(patch("build_review_clips.waveform", return_value={}))

    def test_source_candidate_accepts_float_roundoff_at_boundary(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "source.mp4"
            source.write_bytes(b"fixture")
            section = root / "run/sections/song_01"
            write_json(section / "events.json", {"events": [
                {"start": 16, "end": 17.071, "source_text": "歌", "translation": "歌"}]})
            end = 5800.349 - 5783.278
            seed_sofa(section, 0, end)
            manifest = {"source_media": str(source), "sections": [
                {"id": "song_01", "type": "song", "title": "歌", "start": 0, "end": end}]}
            with patch("build_review_clips.load_manifest", return_value=manifest):
                self.assertTrue(build_source_preview(root).is_file())

    def test_song_title_is_safe_and_mc_name_unchanged(self):
        self.assertEqual("song_02_HEART TO HEART", review_basename(
            {"id": "song_02", "type": "song", "title": "HEART TO HEART"}))
        self.assertEqual("song_03_A_B_C_D_E_F_G_H_I_J_K_", review_basename(
            {"id": "song_03", "type": "song", "title": 'A/B\\C:D*E?F"G<H>I|J\x00K\n. '}))
        self.assertEqual("mc_01", review_basename({"id": "mc_01", "type": "mc", "title": "MC1"}))
        self.assertEqual("song_01", review_basename({"id": "song_01", "type": "song", "title": " . "}))
        self.assertNotEqual(review_basename({"id": "song_01", "type": "song", "title": "同名"}),
                            review_basename({"id": "song_02", "type": "song", "title": "同名"}))

    def test_single_video_delivery_and_source_candidate(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "source.mp4"
            source.write_bytes(b"original")
            events_path = root / "run/sections/song_01/events.json"
            write_json(events_path, {"events": [
                {"start": 1, "end": 2, "source_text": "歌", "translation": "歌"}
            ]})
            manifest = {"source_media": str(source), "sections": [
                {"id": "song_01", "type": "song", "title": "鋼の魂", "start": 10, "end": 20},
                {"id": "mc_01", "start": 20, "end": 30},
            ]}
            seed_sofa(events_path.parent, 10, 20)
            before = events_path.read_bytes()
            with patch("build_review_clips.load_manifest", return_value=manifest):
                candidate = build_source_preview(root)
                self.assertIn("0:00:11.00,0:00:12.00", candidate.read_text(encoding="utf-8-sig"))
                self.assertIn("mc_01", (candidate.parent / "打开方式.txt").read_text(encoding="utf-8-sig"))
                self.assertEqual(before, events_path.read_bytes())
                self.assertFalse((root / "output").exists())
                with self.assertRaises(FileExistsError):
                    build_source_preview(root)
                def render(**kwargs):
                    kwargs["output_path"].write_bytes(b"encoded")
                with patch("build_review_clips.resolve_binary", return_value=Path("ffmpeg")), patch(
                    "build_review_clips.render_review_video", side_effect=render
                ):
                    result = build_review_clips(root, {"song_01"})
                    self.assertEqual(root / "待检查/song_01_鋼の魂.mp4", Path(result[0]["video"]))
                    self.assertEqual(Path(result[0]["video"]).with_suffix(".ass"), Path(result[0]["subtitle"]))
                    self.assertFalse((root / "run/review").exists())
                    self.assertEqual(1, len(list((root / "待检查").rglob("*.mp4"))))
                    with patch("build_review_clips.render_review_video") as repeat_render:
                        build_review_clips(root, {"song_01"})
                        repeat_render.assert_not_called()
                    Path(result[0]["subtitle"]).write_text("manual", encoding="utf-8")
                    with self.assertRaises(FileExistsError):
                        build_review_clips(root, {"song_01"})
                    self.assertEqual("manual", Path(result[0]["subtitle"]).read_text())

    def test_legacy_pair_and_receipt_preserved(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "source.mp4"
            source.write_bytes(b"original")
            write_json(root / "run/sections/song_01/events.json", {"events": [
                {"start": 1, "end": 2, "source_text": "歌", "translation": "歌"}]})
            review = root / "待检查"
            seed_sofa(root / "run/sections/song_01", 10, 20)
            review.mkdir()
            old = review / "song_01.ass"
            old.write_text("manual", encoding="utf-8")
            receipt = root / "run/evidence/review-song_01.json"
            write_json(receipt, {"subtitle": str(old)})
            before = receipt.read_bytes()
            manifest = {"source_media": str(source), "sections": [
                {"id": "song_01", "type": "song", "title": "鋼の魂", "start": 10, "end": 20}]}
            with patch("build_review_clips.load_manifest", return_value=manifest), patch(
                "build_review_clips.resolve_binary", return_value=Path("ffmpeg")
            ), patch("build_review_clips.render_review_video") as render:
                with self.assertRaisesRegex(FileExistsError, "旧命名"):
                    build_review_clips(root)
                render.assert_not_called()
            self.assertEqual("manual", old.read_text(encoding="utf-8"))
            self.assertEqual(before, receipt.read_bytes())
            self.assertFalse((review / "song_01_鋼の魂.ass").exists())


if __name__ == "__main__":
    unittest.main()
