"""Small offline FFmpeg tests. No game clips or external test libraries needed."""
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
try:
    from normalize import normalize
    from video import probe
finally:
    del sys.path[0]


def ff(*args):
    return subprocess.check_output(["ffmpeg", "-nostdin", "-v", "error", "-y", *map(str,args)],
                                   creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))


def audio(path, raw=False):
    return ff("-i", path, "-map", "0:a:0", "-c:a", "pcm_s16le" if raw else "copy",
              "-f", "s16le" if raw else "data", "pipe:1")


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "needs FFmpeg")
class TestNormalize(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.target = self.root / "临时 固定帧率.mp4"

    def sample(self, codec, video_delay=0, audio_delay=0):
        path = self.root / ("样片.mkv" if codec=="pcm_s16le" else "样片.mp4")
        args = ["-f","lavfi","-i","testsrc2=r=60:d=1.75:s=192x128"]
        if codec:
            args += ["-itsoffset", audio_delay, "-f","lavfi","-i","sine=d=2:r=48000",
                     "-c:a",codec]
        args += ["-c:v","libx264","-vf",
                 f"settb=1/60000,setpts=PTS-STARTPTS+{round(video_delay*60000)},select='not(eq(n,18))'",
                 "-enc_time_base:v","1/60000","-fps_mode:v","passthrough"]
        if path.suffix==".mp4":
            args += ["-movie_timescale","240000"]
        ff(*args, path)
        return path

    def check_timing(self,path):
        before = probe(path)
        self.assertTrue(before["vfr"])
        progress = []
        normalize(path,self.target,lambda f,msg: progress.append(f))
        after = probe(self.target)
        self.assertFalse(after["vfr"])
        self.assertEqual(after["fps"],60)
        self.assertEqual(after["frames"],105)
        self.assertAlmostEqual(after["audio_offset"],before["audio_offset"],delta=.000031)
        self.assertEqual(progress,sorted(progress))
        self.assertEqual(progress[-1],1)
        return after

    def test_early_aac(self):
        path = self.sample("aac",video_delay=.143)
        after = self.check_timing(path)
        self.assertAlmostEqual(after["audio_offset"],-.143,places=5)
        self.assertEqual(audio(path),audio(self.target))
        self.assertEqual(audio(path,True),audio(self.target,True))

    def test_late_alac(self):
        path = self.sample("alac",audio_delay=.225)
        after = self.check_timing(path)
        self.assertAlmostEqual(after["audio_offset"],.225,places=5)
        self.assertEqual(audio(path),audio(self.target))

    def test_pcm_to_alac(self):
        path = self.sample("pcm_s16le")
        self.check_timing(path)
        self.assertEqual(audio(path,True),audio(self.target,True))

    def test_silent_and_cancel(self):
        path = self.sample(None)
        self.assertFalse(self.check_timing(path)["has_audio"])
        old = self.target.read_bytes()
        cancel = threading.Event()
        def stop(f, msg):
            if f>0:
                cancel.set()
        with self.assertRaises(InterruptedError):
            normalize(path,self.target,stop,cancel)
        self.assertEqual(old,self.target.read_bytes())
        self.assertFalse(list(self.root.glob(".ps-cfr-*")))


if __name__ == "__main__":
    unittest.main()
