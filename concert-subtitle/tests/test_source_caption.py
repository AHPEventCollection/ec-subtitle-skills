import copy
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from common import (SCHEMA_VERSION, canonical_hash, file_fingerprint, load_events,
                    manifest_section_contract, package_input_hash, read_json, write_json)
from source_caption import adopt
from song_sofa import batch, require_song_sofa
from test_skill import write_valid_song
from validate_section import validate_section


class SourceCaptionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.section = self.root / "run/sections/song_01"
        write_valid_song(self.section)
        self.media = self.root / "source.mp4"
        self.media.write_bytes(b"synthetic source fixture")
        manifest = {
            "schema_version": SCHEMA_VERSION, "source_media": str(self.media),
            "concert_id": "fixture", "audio_path": str(self.section / "audio.flac"),
            "duration_seconds": 40,
            "sections": [{"id": "song_01", "type": "song", "start": 10, "end": 30,
                          "order": 1, "context_start": 0, "context_end": 40,
                          "boundary_confidence": .9}],
        }
        write_json(self.root / "run/concert_manifest.json", manifest)
        package = read_json(self.section / "input.json")
        package.update(concert_id="fixture", order=1, title="", artist="", boundary_source="")
        package["manifest_section_hash"] = canonical_hash(manifest_section_contract(manifest, 0))
        package["input_hash"] = package_input_hash(package)
        write_json(self.section / "input.json", package)
        report = read_json(self.section / "report.json")
        report.pop("sofa_alignment", None)
        report["input_hash"] = package["input_hash"]
        write_json(self.section / "report.json", report)
        self.record = self.root / "picture-record.json"
        frame = self.root / "frame.png"
        frame.write_bytes(b"synthetic image fixture")
        self.data = {"media": file_fingerprint(self.media), "lines": [
            {**{k: e[k] for k in ("id", "source_text", "start", "end")},
             "frames": [{"path": "frame.png", "source_time": e[k] + 10}
                        for k in ("start", "end")]}
            for e in load_events(self.section / "events.json")
        ]}
        write_json(self.record, self.data)

    def test_source_timing_passes_existing_gate_without_sofa(self):
        adopt(self.section, self.record)
        require_song_sofa(self.section)
        failures = validate_section(self.section, persist=False)["hard_failures"]
        self.assertEqual([], failures)
        self.assertEqual("stale", read_json(self.section / "status.json")["status"])
        self.assertNotIn("sofa_alignment", read_json(self.section / "report.json"))

    def test_missing_coverage_or_wrong_boundary_rejected_without_writing_events(self):
        before = (self.section / "events.json").read_bytes()
        for change in ("missing", "text", "frame", "negative", "nan", "order"):
            with self.subTest(change=change):
                data = copy.deepcopy(self.data)
                if change == "missing":
                    data["lines"].pop()
                elif change == "text":
                    data["lines"][0]["source_text"] = "wrong"
                elif change == "frame":
                    data["lines"][0]["frames"][1]["source_time"] = 29
                elif change == "negative":
                    data["lines"][0]["start"] = -1
                elif change == "nan":
                    data["lines"][0]["end"] = float("nan")
                else:
                    data["lines"].reverse()
                write_json(self.record, data)
                with self.assertRaises(ValueError):
                    adopt(self.section, self.record)
                self.assertEqual(before, (self.section / "events.json").read_bytes())

    def test_changed_source_frames_inputs_and_times_rejected(self):
        adopt(self.section, self.record)
        report = read_json(self.section / "report.json")
        receipt = read_json(self.section / report["source_caption_timing"]["path"])
        targets = [self.media, self.section / receipt["lines"][0]["frames"][0]["path"],
                   self.section / "lyrics.txt", self.section / "audio.flac"]
        for target in targets:
            with self.subTest(target=target):
                contents, stat = target.read_bytes(), target.stat()
                target.write_bytes(contents + b"changed")
                with self.assertRaises(ValueError):
                    require_song_sofa(self.section)
                target.write_bytes(contents)
                os.utime(target, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        events = load_events(self.section / "events.json")
        events[0]["start"] += .1
        with self.assertRaises(ValueError):
            require_song_sofa(self.section, events=events)

    def test_sofa_batch_skips_verified_source_and_rejects_stale_source(self):
        adopt(self.section, self.record)
        with patch("song_sofa.ensure_plan") as plan, patch("song_sofa.run_alignment") as run:
            rows = batch(self.root)
            self.assertEqual("verified_source_captions", rows[0]["skipped"])
            self.media.write_bytes(b"changed")
            self.assertIn("error", batch(self.root)[0])
            plan.assert_not_called()
            run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
