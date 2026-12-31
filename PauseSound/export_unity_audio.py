"""可选工具。用普通 UnityPy 将已获准导出的本地 AudioClip 保存为 WAV。"""

import argparse
from collections import Counter
import hashlib
import io
from pathlib import Path
import re
import wave


SUFFIXES = {".ab", ".assets", ".bundle", ".unity3d"}
LANGS = {"voice": "voice_jp", "voice_jp": "voice_jp", "voice_cn": "voice_cn",
         "voice_en": "voice_en", "voice_custom": "voice_custom"}
SFX = ("p_atk", "p_imp", "p_skill", "p_aoe", "e_atk", "e_imp", "e_skill",
       "e_aoe", "e_char", "g_ui")


def decompress_lzak(data, expected):
    """Translate LZAK's length fields and match offsets to standard LZ4 block format."""
    from UnityPy.helpers.CompressionHelper import decompress_lz4

    if expected < 0 or expected > 256 * 1024 * 1024:
        raise ValueError("不支持的压缩块大小")
    block = bytearray(data)
    cursor = 0
    produced = 0

    def length(base):
        nonlocal cursor
        if base == 15:
            while cursor < len(block):
                extra = block[cursor]
                cursor += 1
                base += extra
                if extra < 255:
                    return base
            raise ValueError("压缩块长度字段不完整")
        return base

    while cursor < len(block):
        match, literal = divmod(block[cursor], 16)
        block[cursor] = literal * 16 + match
        cursor += 1
        run = length(literal)
        cursor += run
        produced += run
        if cursor == len(block):
            break
        if cursor + 2 > len(block):
            raise ValueError("压缩块引用不完整")
        distance = int.from_bytes(block[cursor:cursor+2], "big")
        if not 0 < distance <= produced:
            raise ValueError("压缩块引用越界")
        block[cursor:cursor+2] = distance.to_bytes(2, "little")
        cursor += 2
        produced += 4 + length(match)
        if produced > expected:
            raise ValueError("压缩块长度越界")
    if produced != expected:
        raise ValueError("压缩块长度与声明不符")
    return decompress_lz4(bytes(block), expected) if expected else b""


def classify(source, name):
    """Return safe folder hints. Names do not establish exact game event semantics."""
    lower = name.lower()
    if lower.startswith("b_"):
        return "b_common", name
    if lower.startswith("a_bat_"):
        return "ambience", name
    for kind in SFX:
        if lower.startswith(kind + "_"):
            return kind, name
    if re.search(r"(?:^|_)cn_0(?:19|2[0-8])$", lower):
        group = next((LANGS[p.lower()] for p in reversed(source.parent.parts)
                      if p.lower() in LANGS), "voice_other")
        asset = re.sub(r"\.[0-9a-f]{6,32}$", "", source.stem, flags=re.I)
        return group, name if lower.startswith("char_") else asset + "_" + name
    return "other", name


def export_wav(folder, name, data):
    """Verify the returned bytes are PCM WAV before creating any file."""
    with wave.open(io.BytesIO(data)) as f:
        frames = f.getnframes()
        if not frames or f.getnchannels() not in (1, 2) or not f.getframerate():
            raise ValueError("没有可用的单声道或双声道采样")
        if len(f.readframes(frames)) != frames * f.getnchannels() * f.getsampwidth():
            raise ValueError("WAV 不完整")
    stem = re.sub(r"[^\w.-]+", "_", name).strip(" .")[:110] or "clip"
    if re.fullmatch(r"(?:con|aux|prn|nul|com[1-9]|lpt[1-9])(?:\..*)?", stem, re.I):
        stem = "_" + stem
    folder.mkdir(exist_ok=True, parents=True)
    if folder.resolve().parent != folder.parent.resolve():
        raise ValueError("目标分类目录指向输出目录之外")
    for suffix in ("", "_" + hashlib.sha256(data).hexdigest()[:16]):
        output = folder / (stem + suffix + ".wav")
        try:
            with output.open("xb") as file:
                file.write(data)
            return "新增"
        except FileExistsError:
            if not output.is_symlink() and output.is_file() and output.read_bytes() == data:
                return "已有"
    raise FileExistsError("同名文件内容不同，已保留原文件")


def export(source, dest, loader, *, all_audio=False):
    source, dest = source.resolve(), dest.resolve()
    if not (source.is_file() or source.is_dir()):
        raise ValueError("找不到输入文件或文件夹")
    if dest.exists() and not dest.is_dir():
        raise ValueError("输出位置必须为文件夹")
    if dest == source or source in dest.parents or dest in source.parents:
        raise ValueError("请将导出目录与输入目录分开放置")
    candidates = [source] if source.is_file() else sorted(
        p for p in source.rglob("*") if p.suffix.lower() in SUFFIXES and p.is_file()
        and not p.is_symlink() and p.resolve().is_relative_to(source))
    counts = Counter()

    def problem(path, err):
        counts["失败"] += 1
        if counts["失败"] <= 8:
            print(f"已跳过 {path.name}（{type(err).__name__}）。")

    def process(path):
        # UnityPy handles the container and the public AudioClip samples interface.
        env = loader(str(path))
        clips = [obj for obj in env.objects if obj.type.name == "AudioClip"]
        if not clips:
            counts["未发现音频的文件"] += 1
        for obj in clips:
            try:
                clip = obj.read()
                group, stem = classify(path, clip.m_Name or f"clip_{obj.path_id}")
                if group == "other" and not all_audio:
                    counts["其他音频"] += 1
                    continue
                samples = clip.samples
                if not samples:
                    raise ValueError("没有可读采样")
                for i, data in enumerate(samples.values(), 1):
                    key = stem if len(samples) == 1 else f"{stem}_{i}"
                    counts[export_wav(dest / group, key, data)] += 1
            except Exception as err:
                problem(path, err)

    for path in candidates:
        if path.suffix.lower() not in SUFFIXES:
            continue
        counts["输入文件"] += 1
        try:
            process(path)
        except Exception as err:
            problem(path, err)
    return counts


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="普通 Unity 资源文件或所在目录")
    parser.add_argument("dest", type=Path, help="独立的 WAV 导出目录")
    parser.add_argument("--all-audio", action="store_true", help="同时导出不符合战斗音效命名的音频")
    parser.add_argument("--lzak", action="store_true", help="为普通明日方舟音效包启用 LZAK 块解压")
    args = parser.parse_args()
    try:
        import UnityPy
        from UnityPy.helpers import CompressionHelper
    except ImportError:
        parser.error("这个可选工具需要已安装 UnityPy 的 Python 环境。已有 WAV 可以直接使用。")
    registry = getattr(CompressionHelper, "DECOMPRESSION_MAP", {})
    if args.lzak and 4 not in registry:
        parser.error("当前 UnityPy 缺少压缩格式注册接口，请使用支持该接口的版本。")
    if args.lzak:
        original = registry[4]
        registry[4] = decompress_lzak
    try:
        counts = export(args.source, args.dest, UnityPy.load, all_audio=args.all_audio)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    finally:
        if args.lzak:
            registry[4] = original
    print(f"检查 {counts['输入文件']} 个文件，新增 {counts['新增']} 条，已有 {counts['已有']} 条，"
          f"未发现音频的文件 {counts['未发现音频的文件']} 个，略过其他音频 {counts['其他音频']} 条，"
          f"读取或保存失败 {counts['失败']} 次。")
    if not counts["新增"] + counts["已有"]:
        print("未导出可用 WAV。请确认输入类型和素材名称，或直接选择已导出的单条音频。")
        if not args.lzak and counts["失败"]:
            print("若确认是未加密的明日方舟 LZAK 音效包，可在命令末尾加 --lzak。")
        return 1
    return 2 if counts["失败"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
