import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from PIL import Image
from common import delivery_output, ensure_workspace
from chinese_source import record_chinese_source
from delivery_copy import _workspace_files
from mv_pipeline import stage_delivery, delivery_status
from publish_preflight import resolve_copy


class DeliveryDirectoryTests(unittest.TestCase):
    def test_external_final_assets_and_publication_share_one_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            mv = ensure_workspace(root / "workspace/mvs/fixture")
            (root / ".subtitle-render.json").write_text(json.dumps({
                "output_root": str(root / "final")}), encoding="utf-8")
            output = delivery_output(mv)
            output.mkdir(parents=True)
            for suffix in ("hardsub.v01.mp4", "subtitle.v01.ass"):
                (output / f"fixture.{suffix}").write_bytes(b"fixture")
            record_chinese_source(mv, "netease")
            (mv / "work/publish-copy.md").write_text("\n\n".join(
                f"## {name}\n本曲正式发布介绍和歌词来源说明，已经完成内容核对\n中文歌词来源：网易云音乐"
                for name in ("微博", "小红书", "B站", "视频号")), encoding="utf-8")
            Image.new("RGB", (800, 800)).save(mv / "work/cover-source.jpg")
            self.assertEqual(output, stage_delivery(mv).parent)
            self.assertEqual(output, delivery_status(mv).parent)
            self.assertEqual(output, resolve_copy(mv).parent)
            self.assertTrue((output / "fixture.cover.v01.jpg").is_file())
            self.assertEqual([], list((mv / "output").iterdir()))
            mapped = _workspace_files(mv, root / "archive")
            self.assertEqual(Path("fixture.hardsub.v01.mp4"), mapped[output / "fixture.hardsub.v01.mp4"])
            formal = resolve_copy(mv)
            formal.write_text("human changed copy", encoding="utf-8")
            with self.assertRaises(FileExistsError):
                stage_delivery(mv)
            self.assertEqual("human changed copy", formal.read_text(encoding="utf-8"))

    def test_existing_output_is_not_silently_abandoned_by_new_configuration(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            mv = ensure_workspace(root / "workspace/mvs/fixture")
            self.assertEqual(mv / "output", delivery_output(mv))
            (mv / "output/human.ass").write_text("keep", encoding="utf-8")
            (root / ".subtitle-render.json").write_text(json.dumps({
                "output_root": str(root / "final")}), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "分散"):
                delivery_output(mv)
