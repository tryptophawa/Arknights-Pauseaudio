"""Data-only editing presets. Recognition and project files never supply code."""
import json
import os
from pathlib import Path
import sys


def default_preset():
    """Built-in settings also used by the desktop editor."""
    return dict(
        version=1,
        name="默认剪辑",
        pause=dict(
            enabled=True, freeze_diff=.05, signature_diff=.12, segment_diff=.3,
            hud_threshold=.85, use_hud=True, per_frame=True, min_frames=3,
            buffer_frames=4, delete_invalid=True, detect_jump=True,
            jump="trim", action="trim", other="trim",
        ),
        audio=dict(
            source="preserve", normal="natural", during_cut="snap",
            speed_changed="natural", timeline="tempo", merge_similar=True,
            min_dbfs=-42, max_boost_db=0, fade_ms=4, shift_ms=0, rules=[],
        ),
    )


def _unique(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError(f"重复字段 {key}")
        obj[key] = value
    return obj


def _check(condition, path):
    if not condition:
        raise ValueError(f"字段 {path} 无效，请对照默认预设")


def _fields(obj, path, required, optional=()):
    _check(isinstance(obj, dict), path)
    for key in required:
        if key not in obj:
            raise ValueError(f"缺少 {path}.{key}")
    for key in obj:
        if key not in required and key not in optional:
            raise ValueError(f"未知字段 {path}.{key}")


def _number(value, lo, hi, integer=False):
    return (type(value) is int or (not integer and type(value) is float)) and lo <= value <= hi


def parse(text):
    _check(len(text.encode("utf8")) <= 24 * 1024, "文件大小（最多 24 KiB）")
    data = json.loads(text, object_pairs_hook=_unique)
    _fields(data, "预设", ("version", "name", "pause", "audio"))
    _check(type(data["version"]) is int and data["version"] == 1, "version")
    name = data["name"]
    _check(isinstance(name, str) and name.strip() and len(name) <= 64
           and not any(ord(c) < 32 or 127 <= ord(c) <= 159 for c in name), "name")
    p = data["pause"]
    flags = ("enabled", "use_hud", "per_frame", "delete_invalid", "detect_jump")
    kinds = ("jump", "action", "other")
    bounds = dict(freeze_diff=(.005, .5), signature_diff=(0, 255), segment_diff=(0, 255),
                  hud_threshold=(.5, .99), min_frames=(1, 60, True), buffer_frames=(0, 60, True))
    _fields(p, "pause", (*flags, *kinds, *bounds), ("operation",))
    op = p.get("operation")
    if op is not None:
        _fields(op, "pause.operation", ("min_speed_ms", "max_idle_ms", "intro_lead_ms"))
        _check(_number(op["min_speed_ms"], 1, 2000, True), "pause.operation.min_speed_ms")
        _check(_number(op["max_idle_ms"], op["min_speed_ms"], 10000, True), "pause.operation.max_idle_ms")
        _check(_number(op["intro_lead_ms"], 0, 5000, True), "pause.operation.intro_lead_ms")
    for k in flags:
        _check(type(p[k]) is bool, f"pause.{k}")
    for k in kinds:
        _check(p[k] in ("trim", "delete", "keep"), f"pause.{k}")
    for k, limits in bounds.items():
        _check(_number(p[k], *limits), f"pause.{k}")

    a = data["audio"]
    modes = ("natural", "timeline", "tempo", "rate", "drop")
    choices = dict(source=("preserve", "events_only"), normal=modes, speed_changed=modes,
                   during_cut=("snap", "drop", "timeline", "carry"), timeline=("tempo", "rate", "mute"))
    _fields(a, "audio", (*choices, "merge_similar", "min_dbfs", "fade_ms", "shift_ms", "rules"),
            ("max_boost_db",))
    _check(_number(a.get("max_boost_db", 0), 0, 24), "audio.max_boost_db")
    for k, allowed in choices.items():
        _check(a[k] in allowed, f"audio.{k}")
    _check(type(a["merge_similar"]) is bool, "audio.merge_similar")
    _check(_number(a["min_dbfs"], -72, -24), "audio.min_dbfs")
    _check(_number(a["fade_ms"], 0, 100), "audio.fade_ms")
    _check(_number(a["shift_ms"], -60000, 60000), "audio.shift_ms")
    _check(isinstance(a["rules"], list), "audio.rules")
    for i, r in enumerate(a["rules"]):
        key = f"audio.rules[{i}]"
        _fields(r, key, ("prefix", "when", "mode"), ("gain_db", "offset_ms", "limit_ms"))
        _check(isinstance(r["prefix"], str) and r["prefix"].strip(), key+".prefix")
        _check(r["when"] in ("always", "cut", "kept", "speed_changed"), key+".when")
        _check(r["mode"] in modes, key+".mode")
        _check(_number(r.get("gain_db", 0), -96, 24), key+".gain_db")
        _check(_number(r.get("offset_ms", 0), -60000, 60000), key+".offset_ms")
        _check(_number(r.get("limit_ms", 0), 0, 86400000, True), key+".limit_ms")
        if r["mode"] in ("drop", "timeline"):
            _check(not r.get("offset_ms") and not r.get("limit_ms"), key)
    return data


class Policy:
    KEEP_TAILS = False

    def __init__(self, data):
        self.name = data["name"]
        self.pause = data["pause"]
        self.audio = a = data["audio"]
        self.FADE_MS = a["fade_ms"]
        self.AUDIO_SHIFT_MS = a["shift_ms"]
        self.floor = a["min_dbfs"]
        self.max_boost_db = a.get("max_boost_db", 0)
        self.preserve = a["source"] == "preserve"
        self.merge_similar = a["merge_similar"]

    def choose(self, event, when):
        if not when.get("in_source", True) or not when.get("in_range", True):
            return dict(mode="drop")
        kept = when["kept"]
        changed = kept and when.get("speed", 1) != 1
        mode = self.audio["during_cut" if not kept else "speed_changed" if changed else "normal"]
        result = {}
        for r in self.audio["rules"]:
            if not event.get("name", "").startswith(r["prefix"]):
                continue
            if r["when"] not in ("always", "kept" if kept else "cut") and not (
                changed and r["when"] == "speed_changed"
            ):
                continue
            mode = r["mode"]
            if r.get("gain_db"):
                result["gain"] = 10 ** (r["gain_db"] / 20)
            if r.get("offset_ms"):
                result["offset_ms"] = r["offset_ms"]
            if r.get("limit_ms"):
                result["max_seconds"] = r["limit_ms"] / 1000
            break
        if mode == "carry":
            # Let the group already playing at the cut continue in source time.
            # A separate, later trigger (or a cropped intro) has no incoming tail.
            delay = when.get("carry_delay")
            if delay is None or delay >= 1:
                return dict(mode="drop")
            return dict(mode="natural", at=when["seam"] + delay)
        if not kept and mode not in ("drop", "timeline"):
            result["at"] = when["seam"]
        result["mode"] = "natural" if mode == "snap" else mode
        return result

    def background(self, span):
        return dict(mode=self.audio["timeline"], gain=1.0)


def load_policy(path=None):
    """Use the editor snapshot if present, or the app's own presets for standalone use."""
    text = os.environ.get("PAUSEMEOW_PRESET_JSON") if path is None else None
    if text is None:
        if path is None:
            here = Path(sys.executable if getattr(sys, "frozen", False) else __file__).resolve()
            folder = here.parent.parent / "presets"
            for candidate in (folder / "active.json", folder / "default.json"):
                try:
                    text = candidate.read_text(encoding="utf-8-sig")
                except FileNotFoundError:
                    continue
                path = candidate
                break
            else:
                text = json.dumps(default_preset(), ensure_ascii=False, indent=2)
        else:
            text = Path(path).read_text(encoding="utf-8-sig")
    try:
        return Policy(parse(text)), text
    except (ValueError, RecursionError) as exc:
        raise ValueError(f"剪辑预设无效，{path or '启动快照'}，{exc}") from exc
