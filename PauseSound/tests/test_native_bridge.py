"""The editor's final cuts, fractional rates and safe reuse. No game assets."""
from pathlib import Path
import sys
import unittest
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from native_bridge import complete_plan
from edit_timeline import Clock
from native_rules import choose


class PlanTests(unittest.TestCase):
    def setUp(self):
        self.media = dict(has_audio=True, fps=60, frames=300, vfr=False)
        self.plan = dict(fps=60, output_frames=150, spans=[
            dict(start=12, end=72, out_start=0, out_end=30, speed=2),
            dict(start=126, end=186, out_start=30, out_end=150, speed=.5),
        ])

    def test_kept_range_and_cut(self):
        p = complete_plan(self.plan, self.media)
        self.assertEqual(p['cuts'], [[0, 12], [72, 126], [186, 300]])
        c = Clock(p, .015)
        self.assertEqual(c.length, 120000)
        for i, t in [(12, 0), (42, .25), (72, .5), (113, .5), (126, .5), (156, 1.5)]:
            w = c.locate(i * 800 - 720)
            self.assertEqual(choose({}, w).get("at", w["at"]), t)

    def test_unsafe_clocks(self):
        for overrides in [dict(fps=59.94), dict(vfr=True), dict(has_audio=False), dict(frames=185)]:
            with self.assertRaises(ValueError):
                complete_plan(self.plan, dict(self.media, **overrides))

    def test_invalid_spans(self):
        for change in [dict(start=71), dict(out_start=31), dict(end=303), dict(speed=0), dict(out_end=151)]:
            spans = [self.plan['spans'][0], dict(self.plan['spans'][1], **change)]
            with self.assertRaises(ValueError):
                complete_plan(dict(self.plan, spans=spans), self.media)

    def test_rate_rounding(self):
        p = complete_plan(dict(self.plan, fps=60000/1001), dict(self.media, fps=60000/1001))
        self.assertEqual(Clock(p, 0).length, 120120)


if __name__ == "__main__":
    unittest.main()
