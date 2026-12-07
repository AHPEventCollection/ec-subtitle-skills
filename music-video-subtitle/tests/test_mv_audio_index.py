"""The MV archive CLI remains runnable when this Skill is installed alone."""
from pathlib import Path
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest


class StandaloneIndexTests(unittest.TestCase):
    def test_standalone_help_and_empty_incremental_refresh(self):
        scripts = Path(__file__).resolve().parents[1] / "scripts"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in ("mv_audio_index.py", "audio_material.py"):
                shutil.copy2(scripts / name, root / name)
            archive = root / "archive"
            archive.mkdir()
            env = {**os.environ, "PYTHONUTF8": "1"}
            help_run = subprocess.run([sys.executable, str(root / "mv_audio_index.py"), "--help"],
                                      cwd=root, env=env, capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(help_run.returncode, 0, help_run.stderr)
            self.assertIn("update-mv-index", help_run.stdout)
            run = subprocess.run([sys.executable, str(root / "mv_audio_index.py"), "update-mv-index",
                                  "--archive-root", str(archive)], cwd=root, env=env,
                                 capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(run.returncode, 0, run.stderr)
            catalog = json.loads((archive / "_audio_index/catalog.json").read_text(encoding="utf-8"))
            self.assertEqual(catalog["schema"], "ec.mv-audio-index.v1")
            self.assertEqual(catalog["entries"], [])


if __name__ == "__main__":
    unittest.main()
