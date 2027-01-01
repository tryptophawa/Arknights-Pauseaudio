"""External presets and the bridge's startup snapshot, using generated audio only."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
import soundfile as sf

SOUND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SOUND))
from edit_preset import default_preset, load_policy, parse, Policy
from edit_timeline import make_plan, SR
from native_bridge import saved_settings
from sound_edit import render_audio


class PresetTests(unittest.TestCase):
    def setUp(self):
        self.data = default_preset()
        self.audio = self.data["audio"]
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.plan = make_plan(120, 60)
        self.plan.update(audio_offset=0, edits={})

    def render(self, names, start=10000):
        events = []
        for i, name in enumerate(names):
            filename = f"{i}.wav"
            sf.write(self.root/filename, np.full((4800, 2), .1, "f"), SR, subtype="FLOAT")
            events.append(dict(name=name, sample=start, id=i, file=filename, status="已匹配"))
        (self.root/"events.json").write_text(json.dumps(dict(events=events)), encoding="utf8")
        sf.write(self.root/"原声.wav", np.full((2*SR, 2), .01, "f"), SR, subtype="FLOAT")
        policy = Policy(parse(json.dumps(self.data)))
        result = render_audio(self.root, self.root, self.plan, policy, lambda *_: None)
        return result, sf.read(self.root/"成片混音.wav", dtype="float32")[0]

    def test_external_json_snapshot_and_bom(self):
        p = self.root/"自己做的预设.json"
        p.write_text(json.dumps(self.data, ensure_ascii=False), encoding="utf-8-sig")
        self.assertEqual(load_policy(p)[0].name, "默认剪辑")
        self.data["name"] = "测试预设"
        self.audio["during_cut"] = "drop"
        text = json.dumps(self.data, ensure_ascii=False)
        with patch.dict(os.environ, PAUSEMEOW_PRESET_JSON=text):
            policy, snapshot = load_policy()
            self.assertEqual(snapshot, text)
            self.assertEqual(policy.name, "测试预设")
            self.assertEqual(policy.audio["during_cut"], "drop")
            self.assertEqual(load_policy(p)[0].name, "默认剪辑")

    def test_standalone_without_a_presets_directory(self):
        with patch("edit_preset.__file__", str(self.root / "PauseSound/edit_preset.py")), patch.dict(os.environ, {}, clear=True):
            policy, snapshot = load_policy()
        self.assertEqual(policy.name, self.data["name"])
        self.assertEqual(parse(snapshot), self.data)

    def test_invalid_json_does_not_fall_back_or_execute(self):
        marker = self.root/"should-not-exist"
        for text in ["{}", '{"version":1,"version":2}',
                     f"open({str(marker)!r},'w').close()"]:
            with patch.dict(os.environ, PAUSEMEOW_PRESET_JSON=text), self.assertRaises(ValueError):
                load_policy()
        self.assertFalse(marker.exists())
        for section, key, val in [
            ("pause", "jump", "bad"), ("pause", "enabled", 1), ("pause", "buffer_frames", -1),
            ("audio", "gain", 12), ("audio", "min_dbfs", -96), ("audio", "shift_ms", float("nan")),
            ("audio", "max_boost_db", 25),
            ("pause", "operation", dict(min_speed_ms=200, max_idle_ms=100, intro_lead_ms=50)),
            ("audio", "rules", [dict(prefix="x", when="always", mode="timeline", offset_ms=42)]),
        ]:
            with self.subTest(key=key), patch.dict(self.data[section], {key: val}), self.assertRaises(ValueError):
                parse(json.dumps(self.data))

    def test_preserve_or_rebuild_and_merge(self):
        audit, audio = self.render(["one", "two"])
        self.assertEqual(len(audit["events"]), 1)
        self.assertEqual(audit["original_samples"], len(audio))
        self.audio.update(source="events_only", merge_similar=False)
        audit, audio = self.render(["one", "two"])
        self.assertEqual(len(audit["events"]), 2)
        self.assertEqual(audit["original_samples"], 0)
        self.assertFalse(audio[:10000].any())
        self.assertAlmostEqual(float(audio[10100, 0]), .2, places=6)
        self.audio["merge_similar"] = True
        self.plan["edits"] = {"1": dict(mute=True)}
        audit, audio = self.render(["one", "two"])
        self.assertAlmostEqual(float(audio[10100, 0]), .1, places=6)

    def test_drop_and_rule_priority_and_project_override(self):
        self.plan = make_plan(120, 60, [[10,20]])
        self.plan.update(audio_offset=0, edits={})
        self.audio["during_cut"] = "drop"
        audit, _ = self.render(["voice"])
        self.assertEqual(audit["events"][0]["route"], "未播放")
        self.audio["rules"] = [
            dict(prefix="vo", when="cut", mode="natural", offset_ms=10, gain_db=-6, limit_ms=50),
            dict(prefix="voice", when="always", mode="drop")]
        audit, _ = self.render(["voice"])
        row = audit["events"][0]
        self.assertEqual((row["output_sample"], row["samples"]), (8480, 2400))
        self.assertAlmostEqual(row["gain"], 10**(-6/20))
        self.plan["edits"] = {"0": dict(mode="natural", at=.5)}
        row = self.render(["voice"])[0]["events"][0]
        self.assertEqual((row["output_sample"], row["samples"]), (24000, 4800))

    def test_operation_carry_uses_the_incoming_group_clock(self):
        self.audio["during_cut"] = "carry"
        self.audio["max_boost_db"] = 15.5
        policy = Policy(parse(json.dumps(self.data)))
        plan = make_plan(240, 60, [[0, 12], [60, 150]])
        plan.update(audio_offset=0, edits={})
        events = []
        for i, (start, duration) in enumerate([(500, 800), (46000, 6000), (50000, 53000),
                                               (52000, 500), (97000, 600), (110000, 900)]):
            name = f"{i}.wav"
            sf.write(self.root/name, np.full((duration, 2), .1, "f"), SR, subtype="FLOAT")
            events.append(dict(name=str(i), sample=start, id=i, file=name, status="已匹配"))
        (self.root/"events.json").write_text(json.dumps(dict(events=events)), encoding="utf8")
        audit = render_audio(self.root, self.root, plan, policy, lambda *_: None)
        self.assertEqual([e["output_sample"] for e in audit["events"]],
                         [None, 36400, 40400, 42400, None, None])
        self.assertEqual(audit["events"][1]["samples"], 6000)
        self.assertAlmostEqual(audit["peak_before"], .98, places=5)
        self.assertEqual(audit["limited_ranges"], [])

    def test_whole_mix_gain_is_capped_and_opt_in(self):
        audit, x = self.render(["voice"])
        self.assertEqual(audit["scale"], 1.)
        self.audio["max_boost_db"] = 15.5
        audit, y = self.render(["voice"])
        self.assertAlmostEqual(audit["scale"], 10**(15.5/20))
        np.testing.assert_allclose(y, x * audit["scale"], atol=1e-7)

    def test_saved_floor_and_speed(self):
        self.audio.update(min_dbfs=-31, speed_changed="rate")
        policy = Policy(self.data)
        self.assertEqual(saved_settings(self.root, {}, policy)["min_dbfs"], -31)
        (self.root/"音频编辑.json").write_text('{"min_dbfs": -38}', encoding="utf8")
        self.assertEqual(saved_settings(self.root, {}, policy)["min_dbfs"], -38)
        self.plan = make_plan(120, 60, speeds=[(0, 2, 2)])
        self.plan.update(audio_offset=0, edits={})
        row = self.render(["voice"])[0]["events"][0]
        self.assertEqual((row["mode"], row["samples"]), ("rate", 2400))
