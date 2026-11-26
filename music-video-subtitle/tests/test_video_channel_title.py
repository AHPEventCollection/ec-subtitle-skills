import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from publish_preflight import Post, check_video_channel_title, check_title_preference


class VideoChannelTitleTests(unittest.TestCase):
    def test_project_policy_validates_title_without_rewriting_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            mv = root / "workspace/mvs/fixture"
            mv.mkdir(parents=True)
            (root / ".subtitle-publish.json").write_text(json.dumps({
                "video_channel_title": {"min_length": 6, "max_length": 16,
                                        "plain_text_only": True}}), encoding="utf-8")
            for title, valid in (("Adoシンカ中字MV", True), ("Ado シンカ 中字MV", True),
                                 ("Ado《シンカ》中字MV", False), ("Ado🎵中字MV", False),
                                 ("短标题", False), ("标题内容" * 5, False)):
                with self.subTest(title=title):
                    post = Post(title=title, body="正文")
                    self.assertEqual(not valid, bool(check_video_channel_title(mv, {"视频号": post})))
                    self.assertEqual(title, post.title)

    def test_other_projects_and_platforms_do_not_inherit_personal_limits(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual([], check_video_channel_title(Path(tmp), {"视频号": Post("短", "正文")}))

    def test_full_original_title_can_remain_in_video_channel_body(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "work").mkdir()
            (root / "work/publish-title.txt").write_text("歌名：原文", encoding="utf-8")
            posts = {"视频号": Post("艺人中字现场MV", "完整原文歌名：原文"),
                     "微博": Post("艺人中字现场MV", "完整原文歌名：原文")}
            issues = check_title_preference(root, posts)
            self.assertEqual(1, len(issues))
            self.assertIn("微博", issues[0])
