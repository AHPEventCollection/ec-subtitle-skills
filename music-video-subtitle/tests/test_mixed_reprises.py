import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"scripts"))
from subtitle_io import Cue, parse_ass, render_ass
from phrase_structure import map_edge
from vocal_refine import pause_outliers
from phrase_discovery import discover
from unittest.mock import patch


class MixedReprises(unittest.TestCase):
    def test_mixed_roundtrip(self):
        cues=[Cue(1,2,"中文",""),Cue(2,3,"中文","かな")]
        with TemporaryDirectory() as tmp:
            path=Path(tmp)/"mixed.ass"
            path.write_text(render_ass(cues,"test",fixed_bars={1:(900,920,40)}),encoding="utf8")
            self.assertEqual(parse_ass(path),cues)
            self.assertIn("pos(900,913)",path.read_text(encoding="utf8"))
            with self.assertRaises(ValueError):
                render_ass(cues,"test",fixed_bars={2:(900,920,40)})

    def test_gap_is_not_blended(self):
        a,b=[0,1.995,2.005,4],[10,11.995,15.005,17]
        self.assertAlmostEqual(map_edge(2,a,b,"start"),15)
        self.assertAlmostEqual(map_edge(2,a,b,"end"),12)

    def test_melody_only_requires_audio(self):
        events=[dict(id=str(i),start=i*2.,end=i*2.+1.9,source_text=chr(65+i)) for i in range(8)]
        self.assertFalse(discover(events,17))
        with patch("phrase_discovery.melody_matcher",return_value=lambda *args:.75):
            rows=discover(events,17,Path(__file__))
            self.assertEqual([r["cue_ids"] for r in rows],["0|1|2|3","4|5|6|7"])
            self.assertEqual(rows[1]["variant"],"variant")

    def test_pause_rejects_wrong_boundary(self):
        try:
            import numpy as np
        except ImportError:
            self.skipTest("needs audio profile")
        rows=[dict(group="g",occurrence=i,ids=[i]) for i in "ab"]
        pairs=[dict(group="g",source="a",target="b",source_points="0|4",target_points="5|9",
                    quality="reliable",quality_method="dual-spectrum-v1")]
        events={"a":dict(source_text="same",start=2,end=3),"b":dict(source_text="same",start=6,end=8)}
        db=np.zeros(1000)
        db[170:200]=db[670:700]=-40
        self.assertEqual(pause_outliers(rows,pairs,events,db)[0]["estimated"],7)
        self.assertFalse(pause_outliers(rows,pairs,events,np.zeros(1000)))
