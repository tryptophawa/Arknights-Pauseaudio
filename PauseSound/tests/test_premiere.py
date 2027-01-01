"""Premiere interchange tests. Synthetic footage, independent WAV and XML checks."""
from fractions import Fraction
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from urllib.parse import unquote, urlparse
from xml.etree import ElementTree as ET

import numpy as np
import soundfile as sf

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from edit_timeline import SR, Clock, make_plan
import native_rules
from premiere import EventClips, aligned_original, bank_assets, export_project, video_clips
from premiere_xml import Project, frame_rate
from video import probe


def quiet(*_):
    pass


class Premiere(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "示例 & 测试"
        self.bank = self.root / "bank"
        self.bank.mkdir(parents=True)
        self.raw = np.random.default_rng(56).uniform(-.15, .15, (SR*4, 2)).astype("f")
        sf.write(self.root / "原声.wav", self.raw, SR, subtype="FLOAT")

    def test_project_events_assets_and_full_recording(self):
        plan = make_plan(240, 60, [[10, 20]])
        src = self.root / "录屏 & 片段.mov"
        src.touch()
        plan.update(source=str(src), library=str(self.bank), audio_offset=0,
                    input=dict(width=640, height=360, video_codec="h264", pixel_format="yuv420p"), min_dbfs=-72,
                    edits={"5": {"mute": True}, "6": {"deleted": True}, "7": {"at": .01}})
        events = []
        for i, onset in enumerate([2400, 9600, 14300, 18732, 45000, 52000, 90000, 134401], 1):
            name = f"{i}.wav"
            sf.write(self.root/name, self.raw[onset:onset+8000], SR, subtype="FLOAT")
            events.append(dict(id=i, sample=onset, file=name, status="已匹配", name=f"触发 & {i}"))
        (self.root/"events.json").write_text(json.dumps(dict(events=events)), encoding="utf8")
        for label in ("使用 & 特殊字符", "未用模板"):
            sf.write(self.bank/f"{label}.wav", self.raw[:1000, 0], SR)
        xml = export_project(self.root, self.root/"export", plan, native_rules, quiet)
        project = ET.parse(xml).getroot()
        seq = project.find("./project/children/sequence")
        self.assertEqual((project.tag, project.get("version")), ("xmeml", "4"))
        self.assertEqual([e.text for e in seq.findall("media/audio/outputs/group/channel/index")],
                         ["1", "2"])
        for item in seq.findall(".//clipitem"):
            for frames, ticks in (("in", "pproTicksIn"), ("out", "pproTicksOut")):
                self.assertEqual(int(item.findtext(ticks)), int(item.findtext(frames))*4233600000)
        self.assertEqual(seq.findtext("duration"), "230")
        video = seq.findall("media/video/track/clipitem")
        self.assertEqual([tuple(int(c.findtext(k)) for k in ("in","out","start","end"))
                          for c in video], [(0, 10, 0, 10), (20, 240, 10, 230)])
        self.assertEqual(video[0].find("file").attrib, video[1].find("file").attrib)
        self.assertEqual(unquote(urlparse(video[0].findtext("file/pathurl")).path).lstrip("/"),
                         src.resolve().as_posix().lstrip("/"))
        assets = project.findall(".//bin/children/clip")
        self.assertEqual({a.findtext("name") for a in assets}, {
            "使用 & 特殊字符.wav", "未用模板.wav", "原声 · 完整未拆分", "成片混音 · 试听参考"})
        self.assertTrue(any(unquote(f.text).endswith("/原声.wav") for f in project.findall(".//pathurl")))
        lanes = seq.findall("media/audio/track")
        self.assertEqual(len(lanes), 2*(4+1))
        ids = [item.get("id") for item in project.findall(".//clipitem")]
        self.assertEqual(len(ids),len(set(ids)))
        self.assertTrue(all(link.text in ids for link in project.findall(".//linkclipref")))
        for j, lane in enumerate(lanes):
            self.assertEqual(lane.get("currentExplodedTrackIndex"), str(j%2))
            last = 0
            for item in lane.findall("clipitem"):
                self.assertLessEqual(last, int(item.findtext("start")))
                self.assertEqual(item.findtext("sourcetrack/trackindex"), str(1+j%2))
                last = int(item.findtext("end"))
                self.assertLessEqual(last,230)
        self.assertEqual(lanes[-1].findtext("clipitem/enabled"), "FALSE")
        data = json.loads((xml.parent / "PR对齐.json").read_text(encoding="utf8"))
        by_id = {c["id"]:c for c in data if "id" in c}
        self.assertEqual(set(by_id), {1,2,3,4,7,8})
        for ident, sample in [(1,2400),(2,8000),(3,8000),(4,10732),(7,480),(8,126401)]:
            clip = by_id[ident]
            x, sr = sf.read(xml.parent / "独立音效" / clip["file"], dtype="float32")
            self.assertEqual(sr,SR)
            head = clip["lead_samples"]
            self.assertEqual(clip["start"]*800+head, sample)
            self.assertFalse(x[:head].any())
            self.assertFalse(x[head+8000:].any())
            orig = events[ident-1]["sample"]
            np.testing.assert_array_equal(x[head:head+8000], self.raw[orig:orig+8000])
        reference = sf.read(xml.parent/"原声_跟随画面.wav", dtype="float32")[0]
        np.testing.assert_array_equal(reference, np.r_[self.raw[:8000],self.raw[16000:]])
        np.testing.assert_array_equal(sf.read(self.root/"原声.wav", dtype="float32")[0], self.raw)

    def test_offset_and_fractional_long_sequence(self):
        plan = make_plan(120,60, [[30,60]])
        for delay in (731, -336):
            target = self.root/f"{delay}.wav"
            clock = Clock(plan, delay/SR)
            aligned_original(self.root/"原声.wav", target, clock)
            wav, sr = sf.read(target, dtype="float32")
            self.assertEqual(len(wav), 72000)
            if delay>0:
                self.assertFalse(wav[:delay].any())
            np.testing.assert_array_equal(wav[24000:], self.raw[48000-delay:96000-delay])
        rate = Fraction(60000,1001)
        plan = make_plan(600000, float(rate))
        self.assertEqual(frame_rate(plan),rate)
        clock = Clock(plan,0)
        clips = EventClips(self.root,rate,clock)
        for i, t in enumerate((0, 1, 800, 801, 1602, 400400001, clock.length-1), 1):
            clips(dict(id=i, name=str(i)),t, self.raw[:1803],1)
            clip=clips.clips[-1]
            self.assertEqual(round(clip["start"]*SR/rate)+clip["lead_samples"],t)
            self.assertLessEqual(clip["end"],clock.frames)
            self.assertEqual(clip["samples"],min(1803,clock.length-t))
        with self.assertRaises(ValueError):
            frame_rate(dict(plan,fps=59.94))

    def test_ntsc_source_ticks_use_original_in_point(self):
        for n in (24000, 30000, 60000):
            plan = make_plan(13000, n/1001, [[0, 12000]])
            plan.update(title="NTSC", input=dict(width=128,height=96))
            picture = [{"path": self.root/"source.mp4", "name": "clip", "duration": 13000,
                        "in": 12000, "start": 0, "end": 1000}]
            seq = Project(plan).sequence(picture, [])
            item = seq.find("media/video/track/clipitem")
            self.assertEqual(seq.findtext("rate/ntsc"), "TRUE")
            self.assertEqual(int(item.findtext("pproTicksIn")), 12000 * 254016000000 * 1001 // n)
            self.assertEqual(int(item.findtext("pproTicksOut")), 13000 * 254016000000 * 1001 // n)

    def test_pcm_links_and_compressed_wave_conversion(self):
        sf.write(self.bank/"pcm.wav", self.raw[:2000], SR, subtype="PCM_24")
        sf.write(self.bank/"adpcm.wav", self.raw[:2000,0], SR, subtype="IMA_ADPCM")
        sf.write(self.bank/"compressed.flac", self.raw[:2000], SR)
        assets = {a["name"]: a for a in bank_assets(self.bank, self.root, Fraction(60), quiet)}
        self.assertEqual(assets["pcm.wav"]["path"], self.bank/"pcm.wav")
        self.assertEqual(assets["pcm.wav"]["depth"], 24)
        for name in ("adpcm.wav", "compressed.flac"):
            target = assets[name]["path"]
            self.assertEqual(target.parent, self.root/"模板转码")
            self.assertEqual(sf.info(target).subtype, "FLOAT")
            self.assertEqual(sf.info(target).samplerate, SR)

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "needs ffmpeg")
    def test_pr23_matroska_rewrap_and_transcode(self):
        for codec in ("libx264", "ffv1"):
            with self.subTest(codec=codec):
                job = self.root/codec
                job.mkdir()
                source = job/"录屏.mkv"
                raw = b"".join(bytes([20+5*k])*(128*96)+b"\x80"*(128*96//2) for k in range(40))
                subprocess.run(["ffmpeg","-v","error","-f","rawvideo","-pix_fmt","yuv420p","-s","128x96",
                                "-r","30000/1001","-i","pipe:0","-c:v",codec,source],
                               input=raw,check=True)
                meta = probe(source)
                plan = make_plan(40,meta["fps"],[[4,10],[20,25]])
                plan.update(input=meta,source=str(source))
                clips = video_clips(plan,job,frame_rate(plan),quiet)
                converted = clips[0]["path"]
                self.assertEqual(converted.suffix, ".mp4")
                self.assertTrue(all(c["path"] == converted for c in clips))
                self.assertEqual([(c["in"], c["start"]) for c in clips], [(0,0),(10,4),(25,14)])
                info = probe(converted)
                self.assertFalse(info["vfr"] or info["has_audio"])
                self.assertEqual((info["frames"],info["video_codec"],info["pixel_format"]),
                                 (40,"h264","yuv420p"))
                self.assertAlmostEqual(info["fps"],30000/1001)
                def frames(path):
                    return subprocess.check_output(["ffmpeg","-v","error","-i",path,"-pix_fmt",
                                                    "yuv420p","-f","rawvideo","pipe:1"])
                out = frames(converted)
                if codec == "libx264":
                    self.assertEqual(out, frames(source))
                else:
                    self.assertEqual([round((k-20)/5) for k in out[::128*96*3//2]], list(range(40)))

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "needs ffmpeg")
    def test_retimed_frames_match_the_editor(self):
        source = self.root/"灰阶.mp4"
        raw = b"".join(bytes([20+5*k])*(128*96) + b"\x80"*(128*96//2) for k in range(40))
        subprocess.run(["ffmpeg","-v","error","-f","rawvideo","-pix_fmt","yuv420p","-s","128x96",
                        "-r","30000/1001","-i","pipe:0","-c:v","libx264","-crf","0",source],
                       input=raw, check=True)
        info=probe(source)
        spans=[dict(start=a,end=b,out_start=c,out_end=d,speed=(b-a)/(d-c))
               for a,b,c,d in [(1,9,0,8),(12,20,8,12),(27,39,12,31)]]
        plan=dict(source=str(source),input=info,spans=spans,frames=40,output_frames=31,fps=info["fps"])
        clips=video_clips(plan,self.root,frame_rate(plan),quiet)
        self.assertEqual([c["in"] for c in clips],[1,0,4])
        self.assertEqual([c["start"] for c in clips],[0,8,12])
        self.assertEqual(clips[0]["path"],source)
        yuv=subprocess.check_output(["ffmpeg","-v","error","-i",clips[1]["path"],"-pix_fmt",
                                     "yuv420p","-f","rawvideo","pipe:1"])
        self.assertEqual([round((k-20)/5) for k in yuv[::128*96*3//2]],
                         [12,14,16,18]+[27+i*12//19 for i in range(19)])


if __name__ == "__main__":
    unittest.main()
