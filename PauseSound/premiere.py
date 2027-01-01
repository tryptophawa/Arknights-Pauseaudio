"""Export the editor's frame plan for Premiere Pro 2023 (23.x) and later."""
from datetime import datetime
import heapq
import math
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
import soundfile as sf

from acoustics import FORMATS, decode
from edit_timeline import Clock, SR
from pipeline import save
from premiere_xml import Project
from sound_edit import conform, render_audio
import video


def audio_clip(path, name, start, end, *, disabled=False, channels=2, rate=SR, depth=32):
    return dict(path=path, name=name, start=start, end=end, duration=end-start,
                channels=channels, rate=rate, depth=depth, disabled=disabled)


def asset(path, name, fps, info=None):
    info = info or sf.info(path)
    if not info.frames or info.channels not in (1, 2):
        raise ValueError(f"模板为空或声道不受支持，{path}")
    duration = max(1, math.ceil(info.frames * fps / info.samplerate))
    depth = {"PCM_U8": 8, "PCM_16": 16, "PCM_24": 24}.get(info.subtype, 32)
    return audio_clip(path, name, 0, duration, channels=info.channels, rate=info.samplerate, depth=depth)


def bank_assets(root, job, rate, emit):
    files = sorted(p for p in root.rglob("*") if p.suffix.lower() in FORMATS
                   and p.is_file() and not p.is_symlink() and p.resolve().is_relative_to(root))
    for i, path in enumerate(files, 1):
        if i == 1 or i % 50 == 0:
            emit(.78 + .21*i/len(files), f"导入音效模板 {i} / {len(files)}")
        name = path.relative_to(root).as_posix()
        # WAV may contain compressed audio. Check the encoding, not just the suffix.
        info = None
        if path.suffix.lower() in {".wav", ".aif", ".aiff"}:
            try:
                info = sf.info(path)
            except sf.LibsndfileError:
                pass  # decode() can still read it via FFmpeg.
        if (not info or info.format not in {"WAV", "WAVEX", "AIFF"} or info.channels > 2
                or info.subtype not in {"PCM_16", "PCM_24", "PCM_32", "FLOAT"}):
            converted = job / "模板转码" / f"{i:06d}.wav"
            converted.parent.mkdir(exist_ok=True)
            sf.write(converted, decode(path), SR, subtype="FLOAT")
            path = converted
            info = None
        yield asset(path, name, rate, info)


class EventClips:
    """Retain sample timing inside each frame-aligned media item."""
    def __init__(self, job, rate, clock):
        self.dest = job / "独立音效"
        self.dest.mkdir()
        self.rate = rate
        self.clock = clock
        self.clips = []

    def boundary(self, frame):
        return round(frame * SR / self.rate)

    def __call__(self, event, onset, data, gain):
        start = int(onset * self.rate / SR)
        if self.boundary(start+1) == onset:
            start += 1
        stop = min(self.clock.length, onset + len(data))
        if stop <= onset:
            return
        end = min(self.clock.frames, math.ceil(stop * self.rate / SR))
        if end > start+1 and self.boundary(end-1) >= stop:
            end -= 1
        # Do not round the trigger to a video frame. Put any sub-frame
        # remainder in the file, including at fractional-rate cut points.
        head = onset - self.boundary(start)
        samples = max(self.boundary(end) - self.boundary(start),
                      math.ceil((end-start) * SR / self.rate))
        wave = np.zeros((samples, 2), dtype="f")
        wave[head:head+stop-onset] = data[:stop-onset] * gain
        path = self.dest / f"event_{event['id']:06d}.wav"
        sf.write(path, wave, SR, subtype="FLOAT")
        name = f"{event.get('label') or event['name']} · {event['id']}"
        clip = audio_clip(path, name, start, end)
        clip.update(id=event["id"], output_sample=onset, lead_samples=head, samples=stop-onset)
        self.clips.append(clip)

    def tracks(self):
        # Sort by final placement, not the source ID (manual moves can cross).
        tracks, free = [], []
        for clip in sorted(self.clips, key=lambda c: (c["start"], c["output_sample"], c["id"])):
            if free and free[0][0] <= clip["start"]:
                _, lane = heapq.heappop(free)
            else:
                lane = len(tracks)
                tracks.append([])
            tracks[lane].append(clip)
            heapq.heappush(free, (clip["end"], lane))
        return tracks


def aligned_original(source, target, clock):
    """One unsplit reference in output time. Keep the unedited recording separately."""
    with sf.SoundFile(source) as src, sf.SoundFile(target, "x", SR, 2, subtype="FLOAT") as dst:
        if src.samplerate != SR or src.channels != 2:
            raise ValueError("原声需要 48 kHz 双声道")
        for s in clock.segments:
            a, b = s["lo"], s["hi"]
            n = s["stop"] - s["dst"]
            # Pad outside actual recorded audio. The source's first decoded
            # sample can occur before or after the first frame.
            if b-a == n and 0 <= a and b <= len(src):
                src.seek(a)
                for block in src.blocks(blocksize=SR*10, frames=n, dtype="float32"):
                    dst.write(block)
                continue
            x = np.zeros((b-a, 2), "f")
            lo, hi = max(0, a), min(len(src), b)
            if hi > lo:
                src.seek(lo)
                src.read(out=x[lo-a:hi-a])
            dst.write(conform(x, n, "rate"))
        if dst.tell() != clock.length:
            raise ValueError("对齐原声长度异常")


def _compatible_picture(plan, job, fps, emit):
    """Return full-length media for normal-speed cuts, including their handles."""
    src, meta = Path(plan["source"]), plan["input"]
    codec, pixels = meta.get("video_codec"), meta.get("pixel_format")
    avc = codec == "h264" and pixels in {"yuv420p", "yuvj420p"}
    if ((src.suffix.lower() in {".mp4", ".mov", ".m4v"} and avc) or
            (src.suffix.lower() == ".mov" and codec == "prores")):
        return src

    # 23.x cannot open Matroska. Try a lossless rewrap of compatible AVC
    # before transcoding. Never use a new audio clock from the converted file.
    total = plan["frames"]
    target = job / "PR23_兼容画面.mp4"
    with TemporaryDirectory(dir=job) as temp:
        work = Path(temp)
        for copy in ([True, False] if avc else [False]):
            path = work / ("copy.mp4" if copy else "encode.mp4")
            label = "无损换封装" if copy else "生成 H.264 兼容画面"
            emit(.44 if copy else .46, f"PR 23+ · {label}")
            options = ["-c:v", "copy"] if copy else [
                "-vf", f"settb={fps.denominator}/{fps.numerator},setpts=N,"
                       "pad=ceil(iw/2)*2:ceil(ih/2)*2,format=yuv420p",
                "-r", f"{fps.numerator}/{fps.denominator}", "-fps_mode", "cfr",
                "-c:v", "libx264", "-preset", "fast", "-crf", "14"]
            try:
                video._run("ffmpeg", [
                    "-n", "-nostdin", "-nostats", "-progress", "pipe:1", "-i", src,
                    "-map", "0:V:0", "-map_metadata", "-1", "-map_chapters", "-1", "-an",
                    *options, "-movie_timescale", 240000, "-video_track_timescale", fps.numerator,
                    path], work / "progress.txt", on_frame=lambda n: emit(
                        (.44 + .02*min(1, n/total)) if copy else (.46 + .15*min(1, n/total)),
                        f"{label} {n} / {total} 帧"))
                info = video.probe(path)
            except (video._ProcessError, ValueError):
                if copy:
                    continue
                raise
            if (not info["vfr"] and info["frames"] == total and
                    abs(info["fps"]-float(fps)) <= 1e-6 and info["video_codec"] == "h264"):
                path.rename(target)
                return target
    raise ValueError("PR 23 兼容画面与原片帧数或帧率不一致，已停止导出")


def video_clips(plan, job, fps, emit):
    """Preserve original handles at 1x. Bake only retimed pictures, in one pass."""
    clips, changed = [], []
    count = 0
    rendered = job / "变速画面.mp4"
    source = Path(plan["source"])
    normal = None
    for i, s in enumerate(plan["spans"], 1):
        a, b, start, end = (s[k] for k in ("start", "end", "out_start", "out_end"))
        clip = dict(name=f"{i:04d} · {source.name}", start=start, end=end)
        if b-a == end-start:
            if normal is None:
                normal = _compatible_picture(plan, job, fps, emit)
            clip.update(path=normal, duration=plan["frames"])
            clip["in"] = a
        else:
            clip.update(path=rendered, name=f"{i:04d} · {s['speed']:g}× · {source.name}")
            clip["in"] = count
            changed.append(dict(s, out_start=count, out_end=count+end-start))
            count += end-start
        clips.append(clip)
    if changed:
        emit(.62, "按剪辑计划生成变速画面")
        graph, total = video._graph(changed, plan["frames"], fps)
        with TemporaryDirectory(dir=job) as temp:
            work = Path(temp)
            script = work / "retime.txt"
            script.write_text(graph, encoding="ascii")
            # Same frame mapping as the existing FFmpeg film export. No
            # embedded audio or speed-effect interpretation on XML import.
            video._run("ffmpeg", [
                "-n", "-nostdin", "-nostats", "-progress", "pipe:1", "-i", source,
                "-map", "0:V:0", "-an", video.filter_script_flag(), script,
                "-fps_mode", "passthrough", "-c:v", "libx264", "-preset", "fast", "-crf", "14",
                "-movie_timescale", 240000, "-video_track_timescale", fps.numerator, rendered
            ], work / "progress.txt", on_frame=lambda n: emit(
                .62 + .12*min(1, n/total), f"生成变速画面 {n} / {total} 帧"))
        info = video.probe(rendered)
        if info["vfr"] or info["frames"] != total or abs(info["fps"]-float(fps)) > 1e-6:
            raise ValueError("变速画面帧数或帧率不一致，已停止 PR 导出")
        for clip in clips:
            if clip["path"] == rendered:
                clip["duration"] = total
    return clips


def export_project(folder, parent, plan, rules, emit, *, include_bank=True):
    """Expect a checked native bridge plan. Publish XML last, never overwrite a job."""
    src = Path(plan["source"])
    root = Path(plan["library"]).resolve() if plan.get("library") else None
    if include_bank and not (root and root.is_dir()):
        raise ValueError("请重新选择音效模板库，或取消勾选「PR 导入完整模板库」")
    if root and parent.resolve().is_relative_to(root):
        raise ValueError("请将 PR 导出目录放在音效模板库外")
    plan = dict(plan, title=src.stem, premiere_target="Premiere Pro 2023 (23.x)+ / FCP 7 XML")
    project = Project(plan)
    clock = Clock(plan, plan["audio_offset"])
    job = parent.resolve() / datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    job.mkdir(parents=True, exist_ok=False)
    events = EventClips(job, project.rate, clock)
    emit(.07, "按剪点和音频编辑导出独立音效")
    audit = render_audio(folder, job, plan, rules, lambda f,m: emit(.07+.33*f, m),
                         event_writer=events)
    if audit["samples"] != clock.length or audit["tail_frames"]:
        raise ValueError("分轨和画面长度不一致，已停止 PR 导出")
    tracks = events.tracks()
    raw = folder / "原声.wav"
    aligned = job / "原声_跟随画面.wav"
    emit(.41, "对齐整条原声")
    aligned_original(raw, aligned, clock)
    # Keep the reference silent to avoid doubling the event clips. If the
    # session is empty, enable the recording so the edit is still audible.
    tracks.append([audio_clip(aligned, "原声 · 跟随画面", 0, clock.frames,
                              disabled=bool(tracks) or bool(audit["events"]))])
    picture = video_clips(plan, job, project.rate, emit)
    emit(.76, "写入 PR 23+ 序列和素材箱")
    references = [asset(raw, "原声 · 完整未拆分", project.rate),
                  asset(job / "成片混音.wav", "成片混音 · 试听参考", project.rate)]
    library = bank_assets(root, job, project.rate, emit) if include_bank else None
    save(job / "时间线.json", plan)
    save(job / "PR对齐.json", [
        dict(track=i, **{k: v for k,v in c.items() if k != "path"}, file=c["path"].name)
        for i, lane in enumerate(tracks, 1) for c in lane])
    tmp = job / "Premiere.xml.part"
    project.write(tmp, picture, tracks, references, library)
    xml = job / "Premiere.xml"
    tmp.rename(xml)
    return xml
