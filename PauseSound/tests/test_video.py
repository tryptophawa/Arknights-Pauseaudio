"""FFmpeg integration tests. No assets or third-party Python packages needed."""
import importlib.util
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import patch
import wave

spec = importlib.util.spec_from_file_location("video", Path(__file__).resolve().parents[1] / "video.py")
video = importlib.util.module_from_spec(spec)
spec.loader.exec_module(video)


def ff(*args, data=None):
    return subprocess.run(["ffmpeg", "-v", "error", "-y", *map(str,args)],
                          input=data, stdout=subprocess.PIPE, check=True,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout


def span(a,b,c,d):
    return dict(start=a,end=b,out_start=c,out_end=d,speed=(b-a)/(d-c))


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "needs FFmpeg and FFprobe")
class TestVideo(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.temp.cleanup)
        cls.root = Path(cls.temp.name)
        cls.src = cls.root / "原片 测试.mp4"
        cls.fps = 30000/1001
        cls.size = 128*96
        data = b"".join(bytes([20+5*k])*cls.size + b"\x80"*(cls.size//2) for k in range(40))
        ff("-f","rawvideo","-pix_fmt","yuv420p","-s","128x96","-r","30000/1001","-i","pipe:0",
           "-c:v","libx264","-crf","0",cls.src,data=data)

    def audio(self,frames):
        path = self.root / "双声道.wav"
        with wave.open(str(path),"wb") as w:
            w.setparams((2,2,48000,0,"NONE",""))
            w.writeframes(bytes(round(frames*48000/self.fps)*4))
        return path

    def frames(self,path):
        yuv = ff("-i",path,"-map","0:v","-fps_mode","passthrough",
                 "-pix_fmt","yuv420p","-f","rawvideo","pipe:1")
        return [round((k-20)/5) for k in yuv[::self.size*3//2]]

    def test_probe_and_frames(self):
        info = video.probe(self.src)
        self.assertEqual((info["frames"],info["width"],info["height"]), (40,128,96))
        self.assertFalse(info["has_audio"] or info["vfr"])
        self.assertAlmostEqual(info["fps"],self.fps)
        out = self.root / "结果.mp4"
        parts = [span(1,9,0,8),span(12,20,8,12),span(27,39,12,31)]
        progress = []
        video.render(self.src,self.audio(31),out,parts,self.fps,lambda f,m: progress.append(f))
        expected = list(range(1,9))+[12,14,16,18]+[27+k*12//19 for k in range(19)]
        self.assertEqual(self.frames(out),expected)
        info = video.probe(out)
        self.assertEqual(info["frames"],31)
        self.assertAlmostEqual(info["duration"],31/self.fps,places=5)
        self.assertTrue(info["has_audio"])
        self.assertAlmostEqual(info["audio_offset"],0,places=5)
        self.assertEqual(progress[-1],1)
        self.assertEqual(progress,sorted(progress))

    def test_freeze_after_sped_up_end(self):
        out = self.root / "片尾定格.mp4"
        video.render(self.src,self.audio(7),out,[span(12,20,0,4)],self.fps,tail_frames=3)
        self.assertEqual(self.frames(out),[12,14,16,18,18,18,18])
        self.assertEqual(video.probe(out)["frames"],7)

    def test_single_frame_and_cpu_fallback(self):
        out = self.root / "slow.mp4"
        original = video._run
        def no_gpu(tool,args,*extra):
            if "h264_nvenc" in args:
                raise video._ProcessError("test")
            return original(tool,args,*extra)
        with patch.object(video,"_run",no_gpu):
            video.render(self.src,self.audio(6),out,[span(39,40,0,6)],self.fps)
        self.assertEqual(self.frames(out),[39]*6)

    def test_vfr_and_offset(self):
        offset = self.root / "offset.mkv"
        ff("-i",self.src,"-itsoffset","0.25","-f","lavfi","-i","sine=d=1:r=48000",
           "-c:v","copy","-c:a","pcm_s16le",offset)
        info = video.probe(offset)
        self.assertAlmostEqual(info["audio_offset"],.25,places=3)
        self.assertFalse(info["vfr"])
        vfr = self.root / "vfr.mp4"
        ff("-i", self.src, "-vf", "select='not(eq(n,17))'", "-fps_mode","vfr",vfr)
        self.assertTrue(video.probe(vfr)["vfr"])
        with self.assertRaisesRegex(ValueError, "CFR"):
            video.render(vfr,self.audio(39),self.root/"vfr-out.mp4",[span(0,39,0,39)],self.fps)

    def test_cancel_and_invalid_spans(self):
        cancel=threading.Event()
        out = self.root / "unchanged.mp4"
        out.write_bytes(b"existing")
        def stop(f,msg):
            if f>0:
                cancel.set()
        with self.assertRaises(InterruptedError):
            video.render(self.src,self.audio(10),out,[span(0,10,0,10)],self.fps,stop,cancel)
        with self.assertRaises(ValueError):
            video.render(self.src,self.audio(10),out,[span(0,10,1,11)],self.fps)
        self.assertEqual(out.read_bytes(),b"existing")
        self.assertFalse(list(self.root.glob(".ps-*")))

    def test_many_cuts(self):
        count=1024
        src=self.root/"long.mp4"
        ff("-f","lavfi","-i","color=red:s=128x96:r=30000/1001","-frames:v",count*2,
           "-c:v","libx264","-preset","ultrafast",src)
        out=self.root/"long-out.mp4"
        parts=[span(i*2,i*2+1,i,i+1) for i in range(count)]
        video.render(src,self.audio(count),out,parts,self.fps)
        self.assertEqual(video.probe(out)["frames"],count)


if __name__ == "__main__":
    unittest.main()
