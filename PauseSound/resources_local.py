"""Read-only checks for a folder of user-provided sound effect templates."""

from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import os
import re
import shutil
import subprocess
import sys

import numpy as np
import soundfile as sf


AUDIO_FORMATS = {".wav", ".flac", ".ogg", ".aif", ".aiff", ".mp3", ".m4a", ".opus", ".aac"}
PACK_FORMATS = {".ab", ".assets", ".bundle", ".unity3d", ".resource", ".ress", ".fsb",
                ".bin", ".zip", ".rar", ".7z", ".apk"}
LOSSY = {".mp3", ".m4a", ".ogg", ".opus", ".aac"}
RAW_HINT = "这里有资源包或压缩包。请先导出可单独播放的音效，再选保存 WAV 的文件夹。"


def _group(path):
    name = path.stem.lower()
    if path.parent.name.lower().startswith("voice_") or re.search(r"(?:^|_)cn_0(?:19|2[0-8])$", name):
        return "语音"
    if name.startswith(("b_ui_", "g_ui_")):
        return "界面"
    if name.startswith(("p_skill_", "e_skill_")):
        return "技能"
    if name.startswith(("b_", "p_", "e_")):
        return "战斗"
    if name.startswith("a_bat_"):
        return "环境"
    return "其他"


def _ffmpeg():
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
    exe = base / ("ffmpeg.exe" if os.name == "nt" else "ffmpeg")
    return str(exe) if exe.is_file() else shutil.which("ffmpeg")


def _fallback(path, ffmpeg):
    """Use only a local audio stream, with decoding to bounded-size PCM blocks."""
    if not ffmpeg:
        return "需要 FFmpeg 或转换为 WAV"
    args = [ffmpeg, "-nostdin", "-v", "error", "-threads", "1",
            "-protocol_whitelist", "file,pipe", "-i", str(path), "-map", "0:a:0",
            "-ac", "1", "-ar", "12000", "-f", "f32le", "pipe:1"]
    total = 0
    low = high = None
    with subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) as process:
        for block in iter(lambda: process.stdout.read(65536), b""):
            x = np.frombuffer(block, dtype="<f4")
            if not np.isfinite(x).all():
                process.kill()
                return "采样数值异常"
            total += len(x)
            lo, hi = float(x.min()), float(x.max())
            low = lo if low is None else min(low, lo)
            high = hi if high is None else max(high, hi)
        if process.wait() or not total:
            return "无法解码"
    if total < 240:
        return "短于 20 毫秒"
    return "" if high-low >= 2e-5 else "静音或左右声道相互抵消"


def _problem(path, ffmpeg):
    try:
        try:
            f = sf.SoundFile(path)
        except sf.LibsndfileError:
            if not path.stat().st_size:
                return "空文件"
            return _fallback(path, ffmpeg)
        with f:
            if f.channels not in (1, 2):
                return "声道数超过两个，请先转为单声道或双声道"
            if f.samplerate <= 0 or not f.frames:
                return "没有有效音频"
            if f.frames * 50 < f.samplerate:
                return "短于 20 毫秒"
            low = high = None
            frames = 0
            while frames < f.frames:
                block = f.read(min(65536, f.frames - frames), dtype="float32", always_2d=True)
                if not len(block):
                    break
                if not np.isfinite(block).all():
                    return "采样数值异常"
                frames += len(block)
                if low is None or high-low < 2e-5:
                    x = block[:, 0] if f.channels == 1 else (block[:, 0] + block[:, 1]) * .5
                    lo, hi = float(x.min()), float(x.max())
                    low = lo if low is None else min(low, lo)
                    high = hi if high is None else max(high, hi)
            if frames != f.frames:
                return "音频长度异常"
            return "" if high-low >= 2e-5 else "静音或左右声道相互抵消"
    except (OSError, ValueError, RuntimeError, OverflowError):
        return "无法读取或解码"


def inspect_folder(path: Path) -> dict:
    """Scan nested loose files. Never convert, index, rename, or modify their source."""
    warnings = []
    groups, formats, reasons = Counter(), Counter(), Counter()
    examples = {}
    raw = files = inaccessible = 0

    def finish(status, summary):
        return dict(summary=summary, status=status, valid_count=sum(groups.values()),
                    audio_count=sum(formats.values()), invalid_count=sum(reasons.values()),
                    raw_count=raw, warnings=warnings, groups=dict(groups),
                    formats=dict(formats), invalid_reasons=dict(reasons))

    if path is None or (isinstance(path, str) and not path.strip()):
        return finish("missing", "请选择保存单条音效的文件夹。")
    try:
        root = Path(path).expanduser().resolve()
        if not root.is_dir():
            if root.is_file():
                if root.suffix.lower() in PACK_FORMATS:
                    raw = 1
                    return finish("raw", RAW_HINT)
                return finish("file", "请选择包含单条音效的文件夹，不能只选一个文件。")
            return finish("missing", "找不到模板文件夹，请检查路径或重新选择。")
    except (OSError, ValueError, RuntimeError):
        return finish("inaccessible", "无法打开这个目录，请检查路径和读取权限。")

    def failed(_):
        nonlocal inaccessible
        inaccessible += 1

    audio = []
    for folder, _, names in os.walk(root, onerror=failed):
        for name in sorted(names):
            files += 1
            suffix = Path(name).suffix.lower()
            if suffix in PACK_FORMATS:
                raw += 1
            if suffix not in AUDIO_FORMATS:
                continue
            formats[suffix] += 1
            audio.append(Path(folder) / name)
    ffmpeg = _ffmpeg()
    with ThreadPoolExecutor(max_workers=3) as pool:
        for item, issue in zip(audio, pool.map(lambda p: _problem(p, ffmpeg), audio)):
            if issue:
                reasons[issue] += 1
                examples.setdefault(issue, item.name)
            else:
                groups[_group(item)] += 1

    if inaccessible:
        warnings.append(f"有 {inaccessible} 个目录无法访问，请检查读取权限。")
    for issue, count in reasons.most_common():
        warnings.append(f"{issue}（{count} 个，例如 {examples[issue]}）。")
    valid = sum(groups.values())
    if not valid:
        if raw:
            return finish("raw", RAW_HINT)
        if inaccessible and not files:
            return finish("inaccessible", "无法读取文件夹，请检查读取权限。")
        if not files:
            return finish("empty", "文件夹是空的。请先放入单条音效，或选择已有模板目录。")
        if not formats:
            return finish("unsupported", "没有找到支持的音频文件。请选含 WAV 或 FLAC 音效的目录。")
        return finish("invalid", "没有通过检查的音效，请查看文件格式、长度和音量。")
    if raw:
        warnings.append(f"另有 {raw} 个资源包或压缩包，检查时已跳过。")
    if any(k in LOSSY for k in formats):
        warnings.append("部分音效可能经过有损压缩。有原始 WAV 或 FLAC 时建议优先用原版。")
    if groups["语音"] == valid:
        warnings.append("文件名看起来全是语音。若要处理暂停和技能声，请一并加入战斗音效。")
    skipped = sum(reasons.values())
    summary = f"找到 {valid:,} 个通过检查的模板"
    if skipped:
        summary += f"，另有 {skipped:,} 个未通过"
    return finish("ok", summary + "。")


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="检查本地音效文件夹，不修改文件。")
    parser.add_argument("folder", type=Path, help="保存单条音效的文件夹")
    result = inspect_folder(parser.parse_args().folder)
    print(result["summary"])
    for warning in result["warnings"]:
        print("·", warning)
    raise SystemExit(0 if result["valid_count"] else 1)
