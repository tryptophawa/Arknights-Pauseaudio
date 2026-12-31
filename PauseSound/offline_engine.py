"""离线重放检测出的声音，允许在事件表副本中试验声音选择、变速和并发规则。

本模块不读取游戏进程。默认仅使用 events.json 中已匹配事件的实测参数。
试验规则和复现命令见《离线重放说明.md》。
"""
import argparse
from collections import defaultdict
from functools import lru_cache
import json
import math
from pathlib import Path, PureWindowsPath
import random

import numpy as np
import soundfile as sf

from acoustics import APP_ROOT, FORMATS, SR, decode, resample
from precision import play
from channel_mix import fold


def _number(value):
    value = float(value)
    if not math.isfinite(value):
        raise ValueError("参数必须是有限数值")
    return value


def _count(value):
    n = int(value)
    if n < 0 or n != value:
        raise ValueError(f"应为非负整数，收到 {value!r}")
    return n


def _template(bank, name):
    rel = PureWindowsPath(name)
    if (rel.anchor or ".." in rel.parts or ":" in str(rel)
            or rel.suffix.lower() not in FORMATS):
        raise ValueError(f"只支持模板库内的相对音频路径，收到 {name!r}")
    path = bank.joinpath(*rel.parts).resolve()
    if not path.is_relative_to(bank) or not path.is_file():
        raise ValueError(f"模板不存在或不在模板库中，收到 {name!r}")
    return path


def _choose(bank, rule, rng):
    if "variants" not in rule:
        return _template(bank, rule["template"])
    variants = rule["variants"]
    paths = [_template(bank, v["template"]) for v in variants]
    weights = [_number(v.get("weight", 1)) for v in variants]
    if not weights or min(weights) < 0 or sum(weights) <= 0:
        raise ValueError("候选音效权重应非负且总和大于零")
    return rng.choices(paths, weights=weights, k=1)[0]


def _factor(rule, name, rng):
    lo = _number(rule.get("min" + name, 1))
    hi = _number(rule.get("max" + name, 1))
    if not 0 <= lo <= hi or (name == "Pitch" and lo == 0):
        raise ValueError(f"{name} 的范围无效")
    return lo if lo == hi else rng.uniform(lo, hi)


def _mix(output, start, clip, spec):
    """最终截止位置确定后再施加淡出。截去模板开头不影响曲线的时间原点。"""
    if not len(clip):
        return
    gains = np.array([_number(spec.get("gain_l", 1)), _number(spec.get("gain_r", 1))],
                     dtype=np.float32)
    stem = clip * (gains * spec["_level"])
    if spec.get("envelope"):
        points = np.asarray(spec["envelope"], dtype="d")
        if (points.ndim != 2 or points.shape[1] != 2 or not np.isfinite(points).all()
                or np.any(np.diff(points[:, 0]) <= 0) or points[0, 0] < 0):
            raise ValueError("envelope 应为按采样位置严格递增排列的 [位置, 音量倍率] 列表")
        scale = np.interp(np.arange(len(stem)), points[:, 0], points[:, 1]).astype("f")
        stem *= scale[:, None]
    fade = min(len(stem), _count(spec.get("fade_samples", 0)))
    if fade:
        stem[-fade:] *= np.linspace(1, 0, fade, dtype="f")[:, None] if fade > 1 else 0
    output[start:start + len(stem)] += stem


def render(doc, bank, seed=None):
    """返回 48 kHz 双声道 float32 数组，不做归一化或限幅。"""
    bank = Path(bank).resolve()
    meta = doc["meta"]
    if meta.get("rate", SR) != SR:
        raise ValueError(f"事件表必须使用 {SR} Hz 采样坐标")
    frames = round(_number(meta["duration"]) * SR)
    if frames <= 0 or not bank.is_dir():
        raise ValueError("请检查事件表时长和模板库目录")
    if frames>2**32//8-32:
        raise ValueError("重放超出单个标准双声道浮点 WAV 的大小限制，请分段处理。")
    output = np.zeros((frames, 2), dtype=np.float32)
    rng = random.Random(doc.get("seed", 0) if seed is None else seed)
    groups = doc.get("groups", {})
    active = defaultdict(list)
    cached = lru_cache(maxsize=32)(decode)

    def start_of(event):
        if "sample" in event:
            return _count(event["sample"])
        return _count(round(_number(event["start"]) * SR))

    events = (e for e in doc["events"] if e.get("status") == "已匹配")
    for event in sorted(events, key=start_of):
        start = start_of(event)
        group = event.get("group")
        rules = groups.get(group, {})
        spec = {**rules, **event}
        end = min(frames, round(_number(spec.get("end", meta["duration"])) * SR),
                  _count(spec.get("stop_sample", frames)))
        if end <= start:
            continue
        limit = _count(rules.get("maxConcurrent", 0))
        if limit:
            voices = active[group]
            for i in reversed(range(len(voices))):
                pos, data, old = voices[i]
                if pos + len(data) <= start:
                    _mix(output, *voices.pop(i))
            if len(voices) >= limit and not rules.get("popOldest", False):
                continue
        path = _choose(bank, spec, rng)
        speed = _number(spec.get("speed", 1)) * _factor(spec, "Pitch", rng)
        if not math.isfinite(speed) or not .1<=speed<=8:
            raise ValueError("离线重放速度应在 0.1 到 8 倍之间。")
        spec["_level"] = _factor(spec, "Gain", rng)
        offset = _count(spec.get("template_offset", 0))
        if spec.get("precise"):
            playback = play(cached(path),speed,_number(spec.get("delay_samples",0)),
                            _number(spec.get("speed_slope",0)))
        else:
            playback = resample(cached(path),SR,SR,speed)
        clip = playback[offset:offset + end - start]
        if spec.get("fold_left") is not None:
            clip = fold(clip,_number(spec["fold_left"]))
        if not len(clip) or spec["_level"] == 0:
            continue
        if not limit:
            _mix(output, start, clip, spec)
            continue
        if len(voices) >= limit:
            pos, data, old = voices.pop(0)
            _mix(output, pos, data[:start - pos], old)
        voices.append((start, clip, spec))
    for waiting in active.values():
        for voice in waiting:
            _mix(output, *voice)
    if not np.isfinite(output).all():
        raise ValueError("混音含无效数值，请检查模板和增益")
    return output


def replay(events_path, bank, output=None, seed=None):
    """只用指定模板和事件数据重放。事件表中的 source、file 字段不用于文件操作。"""
    events_path = Path(events_path).resolve()
    out = Path(output).resolve() if output else events_path.with_name("离线重放.wav")
    if out.suffix.lower() != ".wav" or out.is_relative_to(Path(bank).resolve()):
        raise ValueError("输出应为模板库以外的新 WAV 文件")
    doc = json.loads(events_path.read_text(encoding="utf-8-sig"))
    audio = render(doc, bank, seed)
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("xb") as stream:
        sf.write(stream, audio, SR, format="WAV", subtype="FLOAT")
    return out


def remove_sounds(events_path, ids, output):
    """Audition a reversible edit both with and without unmodelled sound."""
    root = Path(events_path).resolve().parent
    doc = json.loads(Path(events_path).read_text(encoding='utf-8-sig'))
    selected = set(ids)
    available = {e['id'] for e in doc['events'] if e['status']=='已匹配'}
    if not selected or not selected.issubset(available):
        raise ValueError('只能去掉已匹配的编号，请检查 '+str(sorted(selected-available)))
    def read(path):
        x,sr = sf.read(_template(root,path),always_2d=True,dtype='float32')
        if sr!=SR or x.shape[1]!=2 or not np.isfinite(x).all():
            raise ValueError(f'分轨格式错误 {path}')
        return x
    original = read('原声.wav')
    other = np.zeros_like(original)
    for e in doc['events']:
        if e['status']!='已匹配':
            continue
        start = _count(e['sample'])
        x = read(e['file'])
        if start+len(x)>len(original):
            raise ValueError('事件越过音轨末尾，请使用完整的原始结果目录。')
        if e['id'] in selected:
            original[start:start+len(x)] -= x
        else:
            other[start:start+len(x)] += x
    folder=Path(output)
    folder.mkdir(exist_ok=False)
    sf.write(folder/'保留剩余声音.wav',original,SR,subtype='FLOAT')
    sf.write(folder/'只重放其他匹配项.wav',other,SR,subtype='FLOAT')
    (folder/'选择记录.json').write_text(json.dumps(dict(removed=sorted(selected),kept=sorted(available-selected)),
                                               ensure_ascii=False,indent=2),encoding='utf8')
    return folder


def main():
    parser = argparse.ArgumentParser(description="用已有模板重放已匹配事件")
    parser.add_argument("events", type=Path, help="匹配结果中的 events.json")
    parser.add_argument("--bank", type=Path, default=APP_ROOT / "模板库")
    parser.add_argument("--output", type=Path, help="新 WAV 文件，默认在事件表旁输出 离线重放.wav")
    parser.add_argument("--seed", type=int, help="覆盖实验用随机种子")
    args = parser.parse_args()
    try:
        print(replay(args.events, args.bank, args.output, args.seed))
    except (ValueError, KeyError, OSError, RuntimeError, TypeError, OverflowError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
