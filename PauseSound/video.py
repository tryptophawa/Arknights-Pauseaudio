"""Frame-based CFR assembly, using only the standard library and FFmpeg.

Frame ranges are half open. Integer output boundaries are authoritative even
when rounding a speed change makes a short clip's effective ratio different.
"""
from __future__ import annotations

import json
import math
import os
from fractions import Fraction
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import threading


def _exe(name):
    binary = name + (".exe" if os.name == "nt" else "")
    for root in (Path(getattr(sys, "_MEIPASS", Path(__file__).parent)), Path(__file__).parent,
                 Path(sys.executable).parent):
        if (root / binary).is_file():
            return str(root / binary)
    return binary


def _cancel(event):
    if event is not None and event.is_set():
        raise InterruptedError("已取消导出")


class _ProcessError(RuntimeError):
    pass


def _run(tool, args, output, cancel=None, on_frame=None):
    """Use independent file handles so neither pipe backpressure nor a stalled
    encoder can prevent cancellation. Only the tail of stderr is needed."""
    _cancel(cancel)
    err = output.with_suffix(".log")
    with output.open("wb") as stdout, err.open("wb") as stderr:
        try:
            child = subprocess.Popen(
                [_exe(tool), "-v", "error", *map(str, args)],
                stdin=subprocess.DEVNULL, stdout=stdout, stderr=stderr,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except FileNotFoundError as exc:
            raise RuntimeError(f"找不到 {tool}，请放在程序目录或加入 PATH") from exc
        try:
            with output.open("rb") as log:
                while child.poll() is None:
                    _cancel(cancel)
                    if on_frame:
                        for row in log:
                            if row.startswith(b"frame=") and row[6:].strip().isdigit():
                                on_frame(int(row[6:]))
                    try:
                        child.wait(timeout=.13)
                    except subprocess.TimeoutExpired:
                        pass
            _cancel(cancel)
        finally:
            if child.poll() is None:
                child.kill()
            child.wait()
    if child.returncode:
        with err.open("rb") as f:
            f.seek(max(0, err.stat().st_size - 1800))
            detail = f.read().decode("utf8", "replace").strip()
        raise _ProcessError(f"{tool} 失败 ({child.returncode})，{detail}")


def _streams(path, work, cancel):
    report = work / "streams.json"
    _run("ffprobe", ["-show_streams", "-of", "json", path], report, cancel)
    return json.loads(report.read_bytes())["streams"]


def _fraction(value):
    try:
        return Fraction(str(value))
    except (ValueError, ZeroDivisionError):
        return Fraction(0)


def _metadata(path, cancel):
    with TemporaryDirectory(prefix="ps-probe-") as tmp:
        work = Path(tmp)
        streams = _streams(path, work, cancel)
        v = next((s for s in streams if s["codec_type"] == "video"
                  and not s.get("disposition", {}).get("attached_pic")), None)
        if v is None:
            raise ValueError("原片没有可用的视频轨道")
        a = next((s for s in streams if s["codec_type"] == "audio"), None)
        base = _fraction(v.get("time_base"))
        nominal = _fraction(v.get("r_frame_rate"))
        average = _fraction(v.get("avg_frame_rate"))
        if base <= 0 or max(nominal, average) <= 0:
            raise ValueError("无法读取画面帧率，请先转换为固定帧率视频")
        # Packet order can differ from presentation order with B-frames.
        # Scan timestamps without decoding pixels. Keep only recent indices.
        report = work / "clock.csv"
        _run("ffprobe", ["-select_streams", v["index"], "-show_entries", "packet=pts,flags",
                         "-of", "csv=p=0", path], report, cancel)
        candidates = list(dict.fromkeys(r for r in (nominal, average) if r > 0))
        clocks = {r: float(1/(r*base)) for r in candidates}
        recent = {r: {} for r in clocks}
        first = last = None
        count = 0
        with report.open("rb") as f:
            for row in f:
                fields = row.strip().split(b",")
                if len(fields)<2 or b"D" in fields[1]:
                    continue
                try:
                    pts = int(fields[0])
                except ValueError:
                    continue
                if count % 16384 == 0:
                    _cancel(cancel)
                if first is None:
                    first = last = pts
                last = max(last, pts)
                count += 1
                for r, step in list(clocks.items()):
                    idx = round((pts-first)/step)
                    seen = recent[r]
                    # Millisecond time bases alternate e.g. 16/17 ms at 60 fps.
                    if abs(pts-first-idx*step) > 1.00001 or idx in seen:
                        del clocks[r]
                        continue
                    seen[idx] = None
                    if len(seen)>64:
                        del seen[next(iter(seen))]
        valid = [r for r, step in clocks.items() if count and round((last-first)/step)==count-1]
        fps = valid[0] if valid else average or nominal
        frames = count or int(_fraction(v.get("nb_frames")))
        duration = float(_fraction(v.get("duration_ts")) * base or _fraction(v.get("duration")))
        if not frames and duration:
            frames = round(duration * fps)
        if not frames:
            raise ValueError("无法读取视频帧数")
        if not duration:
            duration = float((last-first)*base + 1/fps if count else frames/fps)
        v0 = float(first*base if count else _fraction(v.get("start_time")))
        a0 = float(_fraction(a.get("start_time"))) if a else v0
        width, height = int(v["width"]), int(v["height"])
        rotation = next((s["rotation"] for s in v.get("side_data_list", []) if "rotation" in s),
                        v.get("tags", {}).get("rotate", 0))
        if round(float(rotation)) % 180 == 90:
            width, height = height, width
        return dict(fps=float(fps), frames=frames, width=width, height=height,
                    video_codec=v.get("codec_name"), pixel_format=v.get("pix_fmt"),
                    duration=duration, audio_offset=a0-v0, vfr=not bool(valid), has_audio=a is not None)


_CACHE = {}
_LOCK = threading.Lock()


def _probe(video, cancel):
    _cancel(cancel)
    path = Path(video).resolve(strict=True)
    st = path.stat()
    key = (path, st.st_size, st.st_mtime_ns)
    with _LOCK:
        if key in _CACHE:
            return dict(_CACHE[key])
    info = _metadata(path, cancel)
    with _LOCK:
        if len(_CACHE) >= 12:
            _CACHE.pop(next(iter(_CACHE)))
        _CACHE[key] = info
    return dict(info)


def probe(video: Path) -> dict:
    """Read the first video and first audio timeline. Positive offset = late audio."""
    return _probe(video, None)


def _tree(rows, name):
    if len(rows)==1:
        return rows[0][1]
    mid = len(rows)//2
    left, right = _tree(rows[:mid], name), _tree(rows[mid:], name)
    return f"if(lt({name},{rows[mid][0]}),{left},{right})"


def _graph(spans, frames, rate):
    selected, pts = [], []
    prev = total = kept = 0
    for s in spans:
        a,b,c,d = (s[k] for k in ("start","end","out_start","out_end"))
        if not (all(isinstance(n,int) for n in (a,b,c,d)) and prev<=a<b<=frames and
                c==total<d and math.isfinite(s["speed"]) and s["speed"]>0):
            raise ValueError("时间线无效。原片区间须有序且不重叠，输出帧须从零连续排列")
        selected.append((a, f"between(n,{a},{b-1})"))
        # ceil maps output frame j to floor(j * source_count/output_count).
        # fps retains the final source frame when several share a timestamp.
        pts.append((kept, f"{c}+ceil((N-{kept})*{d-c}/{b-a})"))
        kept += b-a
        prev, total = b,d
    if not total:
        raise ValueError("没有需要导出的画面")
    # No split/concat queues. Only a single decoder and fps filter hold frames.
    return (f"trim=end_frame={prev},select='{_tree(selected,'n')}',"
            f"settb={rate.denominator}/{rate.numerator},setpts='{_tree(pts,'N')}',"
            f"fps={rate.numerator}/{rate.denominator}:start_time=0,"
            f"tpad=stop_mode=clone:stop=-1,trim=end_frame={total},"
            "pad=ceil(iw/2)*2:ceil(ih/2)*2,format=yuv420p"), total


def filter_script_flag():
    version=subprocess.check_output([_exe('ffmpeg'),'-version'],
        creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0)).split()
    major=version[2].lstrip(b'n').split(b'.')[0] if len(version)>2 else b''
    return '-filter_script:v' if major.isdigit() and int(major)<7 else '-/filter:v'


def render(video: Path, wav: Path, out: Path, spans: list[dict], fps: float,
           progress=None, cancel=None, *, tail_frames: int = 0) -> None:
    """Write an H.264/AAC MP4 atomically. WAV is already in output time."""
    video,wav,out = (Path(p).resolve() for p in (video,wav,out))
    if out in (video,wav):
        raise ValueError("导出文件不可覆盖原片或音频")
    emit = progress or (lambda *_: None)
    _cancel(cancel)
    emit(0, "检查画面帧率和时间线")
    meta = _probe(video, cancel)
    if meta["vfr"]:
        raise ValueError("检测到可变帧率或画面时间戳不连续，请先转为固定帧率（CFR）再处理")
    if not math.isfinite(fps) or abs(fps-meta["fps"]) > .0001:
        raise ValueError("导出帧率与原片不一致，请使用原片帧率")
    rate = Fraction(str(meta["fps"])).limit_denominator(1_000_000)
    graph,total = _graph(spans,meta["frames"],rate)
    if type(tail_frames) is not int or tail_frames < 0:
        raise ValueError("片尾定格帧数必须是非负整数")
    if tail_frames:
        # Clone only after trimming, so even a sped-up ending holds the last visible frame.
        graph += f",tpad=stop_mode=clone:stop={tail_frames}"
        total += tail_frames
    out.parent.mkdir(exist_ok=True,parents=True)
    with TemporaryDirectory(prefix=".ps-",dir=out.parent) as tmp:
        work = Path(tmp)
        audio = next((s for s in _streams(wav,work,cancel) if s["codec_type"]=="audio"),None)
        if not audio or audio.get("sample_rate")!="48000" or audio.get("channels")!=2:
            raise ValueError("需要 48 kHz 双声道的 WAV 音频")
        samples = round(total*48000/rate)
        if abs(float(audio.get("duration",0))*48000-samples)>max(2,48000/float(rate)):
            raise ValueError("WAV 长度与输出画面相差超过一帧，请重新生成音频时间线")
        script = work / "timeline.txt"
        script.write_text(graph,encoding="ascii")
        temp = work / "result.mp4"
        graph_flag=filter_script_flag()
        base = ["-nostdin","-y","-nostats","-progress","pipe:1","-i",video,"-i",wav,
                "-map","0:V:0","-map","1:a:0",graph_flag,script,
                "-af",f"apad=whole_len={samples},atrim=end_sample={samples}",
                "-fps_mode","passthrough","-c:a","aac","-b:a","320k",
                # Millisecond MP4 edit lists can truncate the final frame or audio samples.
                "-movflags","+faststart","-movie_timescale",240000,"-video_track_timescale",rate.numerator]
        last = .01
        for label,opts in (("NVENC",["-c:v","h264_nvenc","-preset","p5","-rc","vbr",
                                    "-cq","17","-b:v","0"]),
                           ("CPU",["-c:v","libx264","-preset","fast","-crf","17","-threads:v","6"])):
            def frame(n):
                nonlocal last
                last=max(last,min(.98,n/total*.98))
                emit(last,f"{label} 编码画面 {n} / {total} 帧")
            emit(last,"尝试 NVENC 硬件编码" if label=="NVENC" else "硬件编码失败，改用 CPU 编码")
            try:
                _run("ffmpeg",[*base,*opts,temp],work/"progress.txt",cancel,frame)
                break
            except _ProcessError:
                if label=="CPU":
                    raise
        emit(.99, "核对导出帧数和音轨")
        result = _streams(temp,work,cancel)
        v = next((s for s in result if s["codec_type"]=="video"),{})
        a = next((s for s in result if s["codec_type"]=="audio"),{})
        if (int(v.get("nb_frames",0))!=total or abs(float(v.get("duration",0))-total/float(rate))>.0001
                or abs(float(a.get("duration",0))-samples/48000)>.023):
            raise RuntimeError("导出视频的帧数或音画时长不符合时间线，已停止保存")
        _cancel(cancel)
        os.replace(temp,out)
    emit(1., "视频导出完成")
