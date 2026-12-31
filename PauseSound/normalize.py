"""Convert irregular presentation times before either detection or editing."""
from fractions import Fraction
from pathlib import Path
from tempfile import TemporaryDirectory
import math
import os

if __package__:
    from . import video as _video
else:
    import video as _video


_RATES = tuple(map(Fraction, (
    "12", "15", "20", "24000/1001", "24", "25", "30000/1001", "30",
    "48", "50", "60000/1001", "60", "75", "90", "100", "120000/1001",
    "120", "144", "165", "240",
)))


def _rate(stream, info):
    nominal = _video._fraction(stream.get("r_frame_rate"))
    if not info["vfr"]:
        return Fraction(str(info["fps"])).limit_denominator(100000)
    if nominal in _RATES:
        return nominal
    # Some phones advertise the time base (e.g. 90000 Hz) as the frame rate.
    return min(_RATES, key=lambda r: abs(float(r)-info["fps"]))


def normalize(video: Path, target: Path, progress=None, cancel=None) -> None:
    """Produce a verified temporary CFR MP4. Invoke only for VFR input.

    Keep the first audio stream complete, including any leading or trailing
    audio which has no picture. Do not time-stretch or align the soundtrack.
    """
    source, target = Path(video).resolve(), Path(target).resolve()
    if source == target:
        raise ValueError("固定帧率临时文件不能覆盖原片")
    emit = progress or (lambda *_: None)
    _video._cancel(cancel)
    emit(0, "检查原片帧率和第一音轨")
    info = _video._probe(source, cancel)
    target.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".ps-cfr-", dir=target.parent) as tmp:
        work = Path(tmp)
        src = _video._streams(source, work, cancel)
        v = next(s for s in src if s["codec_type"] == "video"
                 and not s.get("disposition", {}).get("attached_pic"))
        a = next((s for s in src if s["codec_type"] == "audio"), None)
        rate = _rate(v, info)
        fps = f"{rate.numerator}/{rate.denominator}"
        n = max(1, round(rate*info["duration"]))
        # Start at the earlier stream. A late first picture needn't start at
        # an integral frame index. Restore its exact delay AFTER fps conversion.
        offset = info["audio_offset"]
        first_audio = float(_video._fraction(a.get("start_time"))) if a else 0.
        shift = max(0., offset) - first_audio
        scale = math.lcm(48000, rate.numerator)
        delay = round(max(0., -offset)*scale)
        graph = (f"setpts=PTS-STARTPTS,fps={fps}:start_time=0:round=near,"
                 f"tpad=stop_mode=clone:stop=-1,trim=end_frame={n},"
                 f"settb=1/{scale},setpts=PTS+{delay},"
                 "pad=ceil(iw/2)*2:ceil(ih/2)*2,format=yuv420p")
        output = work / "constant.mp4"
        base = ["-nostdin", "-y", "-nostats", "-progress", "pipe:1",
                "-copyts", "-itsoffset", f"{shift:.9f}", "-threads:v", "4", "-i", source,
                "-map", "0:V:0", "-map", "0:a:0?", "-filter_threads", "2", "-vf", graph,
                "-fps_mode:v", "passthrough", "-enc_time_base:v", f"1/{scale}",
                "-movie_timescale", scale, "-video_track_timescale", scale,
                "-avoid_negative_ts", "disabled", "-map_chapters", "-1"]
        copy = a and a["codec_name"] in ("aac", "alac")
        if a:
            base += ["-c:a", "copy" if copy else "alac"]
        encoders = (
            ("NVENC", ["-c:v", "h264_nvenc", "-preset", "p5", "-rc", "vbr",
                       "-cq", "13", "-b:v", "0"]),
            ("CPU", ["-c:v", "libx264", "-crf", "13", "-preset", "fast",
                     "-threads:v", "6"]),
        )
        last = .01
        for label, opts in encoders:
            message = f"{label} 正在转为固定帧率 {float(rate):.3f} fps"
            emit(last, message)

            def on_frame(i):
                nonlocal last
                last = max(last, min(.96, i/n*.96))
                emit(last, f"{message}，已输出 {i} / {n} 帧")

            try:
                _video._run("ffmpeg", [*base, *opts, output], work/"progress.txt",
                            cancel, on_frame)
                break
            except _video._ProcessError:
                if label == "CPU":
                    raise
        emit(.97, "核对固定帧率、画面长度及音轨偏移")
        result = _video._probe(output, cancel)
        if (result["vfr"] or result["frames"] != n or
                abs(result["fps"]-float(rate)) > 1e-5 or
                abs(result["duration"]-n/float(rate)) > .0001):
            raise RuntimeError("固定帧率副本的画面时间轴校验失败，已停止处理")
        if result["has_audio"] != info["has_audio"]:
            raise RuntimeError("固定帧率副本未能保留原片音轨")
        if a:
            audio = next(s for s in _video._streams(output, work, cancel)
                         if s["codec_type"] == "audio")
            if (audio["sample_rate"] != a["sample_rate"] or audio["channels"] != a["channels"]
                    or audio["codec_name"] != (a["codec_name"] if copy else "alac")):
                raise RuntimeError("固定帧率副本的音频格式校验失败")
            if abs(result["audio_offset"]-offset) > 1/int(a["sample_rate"])+.00001:
                raise RuntimeError("固定帧率副本改变了首帧音画偏移，已停止处理")
        _video._cancel(cancel)
        os.replace(output, target)
    emit(1., "固定帧率副本已完成")
