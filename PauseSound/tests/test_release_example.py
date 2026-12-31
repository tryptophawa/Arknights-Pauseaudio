"""Generate a redistributable test case and verify the editor's audio bridge."""
import argparse
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
import soundfile as sf

SOUND = Path(__file__).resolve().parents[1]
RATE = 48000
STARTS = (2400, 9600, 14300, 18732)
LENGTHS = (72000, 48000, 31500, 19800)


def generate(directory):
    """Create a new directory only. No game, downloads or existing media needed."""
    directory.mkdir(parents=True, exist_ok=False)
    bank = directory / "templates"
    bank.mkdir()
    rng = np.random.default_rng(152)
    mix = np.zeros((4 * RATE, 2), dtype=np.float32)
    truth = []
    for i, (start, length) in enumerate(zip(STARTS, LENGTHS)):
        wave = rng.normal(0, .115, size=(length, 2)).astype(np.float32)
        name = f"sound_{i}"
        gain = .32 ** i
        sf.write(bank / f"{name}.wav", wave, RATE, subtype="FLOAT")
        mix[start:start + length] += wave * gain
        truth.append(dict(name=name, sample=start, length=length, gain=gain))

    # At 60 fps each frame covers 800 audio samples. Remove frames [10, 20).
    plan = dict(fps=60, output_frames=230, spans=[
        dict(start=0, end=10, out_start=0, out_end=10, speed=1),
        dict(start=20, end=240, out_start=10, out_end=230, speed=1),
    ])
    for filename, data in (("truth.json", dict(rate=RATE, events=truth)), ("plan.json", plan)):
        (directory / filename).write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    sf.write(directory / "mix.wav", mix, RATE, subtype="FLOAT")
    subprocess.run([
        "ffmpeg", "-v", "error", "-nostdin", "-n",
        "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=60:duration=4",
        "-i", "mix.wav", "-threads", "2", "-c:v", "libx264", "-preset", "ultrafast",
        "-pix_fmt", "yuv420p", "-c:a", "pcm_f32le", "example.mov",
    ], cwd=directory, check=True, timeout=60)


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg and FFprobe required")
class ReleaseExample(unittest.TestCase):
    def test_recognize_retime_preview_and_export_audio(self):
        self.enterContext(patch.object(sys, "path", [str(SOUND), *sys.path]))
        import native_bridge as bridge
        import pipeline

        # The desktop build installs native_rules.py under the name sound_rules.py.
        with tempfile.TemporaryDirectory() as tmp, patch.object(
            pipeline, "RULES", SOUND / "native_rules.py"
        ), patch.object(bridge, "emit"):
            folder = Path(tmp) / "重叠音效"
            generate(folder)
            args = argparse.Namespace(
                source=folder / "example.mov", bank=str(folder / "templates"),
                result_root=folder / "recognition", receipt=folder / "matched.json",
                plan=folder / "plan.json", reuse=None, library=None, insert=None,
                output_video=folder / "export.mp4", wav=folder / "export.wav",
            )
            bridge.analyze(args)
            args.reuse = Path(bridge.read(args.receipt)["folder"]) / "events.json"
            matched = [e for e in bridge.read(args.reuse)["events"] if e["status"] == "已匹配"]
            self.assertEqual([(e["name"], e["sample"]) for e in matched],
                             [(f"sound_{i}", p) for i, p in enumerate(STARTS)])

            args.library, args.bank = args.bank, None
            args.receipt = folder / "preview.json"
            bridge.preview(args)
            preview = bridge.read(args.receipt)
            rows = {e["name"]: e for e in preview["events"]}
            self.assertEqual([rows[f"sound_{i}"]["output_sample"] for i in range(4)],
                             [2400, 8000, 8000, 10732])
            self.assertEqual(rows["sound_1"]["cut_frame"], 10)
            self.assertEqual(rows["sound_2"]["cut_frame"], 20)
            self.assertEqual(rows["sound_0"]["samples"], LENGTHS[0])
            self.assertTrue(all(row["group_size"] == 4 for row in rows.values()))

            # Compare the actual samples before any video muxing or AAC encoding.
            bridge.replay(args)
            mix, sr = sf.read(preview["mix"], dtype="float32")
            exported, export_sr = sf.read(args.wav, dtype="float32")
            self.assertEqual((sr, export_sr, mix.shape), (RATE, RATE, (230 * 800, 2)))
            self.assertGreater(float(np.max(np.abs(mix))), 0)
            np.testing.assert_array_equal(mix, exported)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="生成一段 4 秒的重叠音效样例")
    parser.add_argument("output", type=Path, help="指定一个还不存在的文件夹")
    options = parser.parse_args()
    if options.output.exists():
        parser.error("输出文件夹已存在，请使用新目录")
    if not shutil.which("ffmpeg"):
        parser.error("请先将 ffmpeg 加入 PATH")
    generate(options.output)
    print(options.output.resolve())
