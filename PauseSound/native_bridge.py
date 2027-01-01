"""Replay events against the editor's final frame plan. No second HUD detector."""
import argparse
import hashlib
import math
from pathlib import Path
import shutil
import sys
from datetime import datetime
import time

from pipeline import check_reuse, load_policy, number, probe, read, render_audio, save
from audio_events import catalog, insert, prepare, playback_wave, cache_wave


def emit(progress, message):
    print(f"PROGRESS {max(0., min(1., progress)):.6f} {' '.join(str(message).splitlines())}", flush=True)


def complete_plan(plan, media):
    if not media["has_audio"]:
        raise ValueError("原片没有音轨，请选择带原声的视频")
    if media["vfr"]:
        raise ValueError("这段视频是可变帧率。请先转成恒定帧率，再在暂停喵中分析和导出。")
    fps = float(plan["fps"])
    frames = media["frames"]
    if not math.isfinite(fps) or fps <= 0 or abs(fps / media["fps"] - 1) * frames > 0.25:
        raise ValueError(f"时间轴帧率 {fps} 与原片 {media['fps']} 不一致，请重新分析原片")
    source = output = 0
    cuts = []
    for s in plan["spans"]:
        a, b, u, v = [s[k] for k in ("start", "end", "out_start", "out_end")]
        if not (all(type(k) is int for k in (a, b, u, v)) and source <= a < b <= frames
                and output == u < v and 0.25 <= s["speed"] <= 4):
            raise ValueError("导出区间有重叠、超出原片或输出帧不连续")
        if source < a:
            cuts.append([source, a])
        source, output = b, v
    if source < frames:
        cuts.append([source, frames])
    if not output or output != plan["output_frames"]:
        raise ValueError("导出总帧数与时间轴不一致")
    lo, hi = plan.get("source_range") or (0, frames)
    if not (type(lo) is int and type(hi) is int and
            0 <= lo <= plan["spans"][0]["start"] < source <= hi <= frames):
        raise ValueError("时间线超出了所选原片范围，请检查入点和出点")
    return dict(plan, cuts=cuts, frames=frames, input=media, fps=fps)


def reused(path, src):
    folder = Path(path).resolve(strict=True)
    if folder.is_file():
        folder = folder.parent
    if (folder / "时间线.json").is_file() and not (folder / "events.json").is_file():
        folder = Path(read(folder / "时间线.json")["recognition"]).resolve(strict=True)
    return folder, check_reuse(folder, src)


def saved_settings(folder, plan, rules=None):
    if rules is None:
        rules, _ = load_policy()
    if 'edits' not in plan:
        file = folder/'音频编辑.json'
        if file.is_file():
            changes = read(file)
            for key in ('edits','additions','min_dbfs','separate'):
                if key in changes:
                    plan.setdefault(key,changes[key])
    plan.setdefault('edits',{})
    plan.setdefault('min_dbfs',rules.floor)
    return plan


def analyze(a):
    """Only this command runs recognition in the native editor."""
    rules, _ = load_policy()
    src = Path(a.source).resolve(strict=True)
    emit(.001, "核对原片音轨")
    info = probe(src)
    if not info["has_audio"]:
        raise ValueError("原片没有音轨")
    if a.reuse:
        emit(.15, "核对识别结果和原片音轨")
        folder, _ = reused(a.reuse, src)
    else:
        from matcher import run_job
        parent = Path(a.result_root) if a.result_root else src.parent / (src.stem+"_声音") / "识别"
        folder = run_job(src, Path(a.bank).resolve(strict=True), parent,
                         progress=lambda f,m:emit(.01+.95*f,m))
    doc = read(folder/"events.json")
    offset=info["audio_offset"]+number(rules.AUDIO_SHIFT_MS,"AUDIO_SHIFT_MS",-60000,60000)/1000
    settings = saved_settings(folder, read(a.plan) if a.insert else {}, rules)
    settings['library']=a.library or a.bank
    new_id = None
    if a.insert:
        new_id = insert(folder, settings, a.library, a.insert, settings.pop('source_sec'),
                        offset,info['frames']/info['fps'])
    events = prepare(folder,settings,merge_similar=rules.merge_similar,receipt=True,progress=lambda f,m:emit(.96+.035*f,m))
    receipt = dict(folder=str(folder), events=events, review=doc["meta"]["review"],
                   version=doc["meta"].get("version",""), fps=info["fps"],
                   offset=offset,inserted=new_id,additions=settings.get('additions',[]))
    if a.receipt:
        save(a.receipt, receipt)
    emit(1, f"已载入 {len(events)} 个模板事件")
    print("RESULT", folder/"events.json", flush=True)


def solo(a):
    """Use the same speed selection as the mixer, independent of picture editing."""
    emit(.05, "生成所选速度的单声试听")
    folder = Path(a.reuse).resolve(strict=True)
    if folder.is_file():
        folder = folder.parent
    if Path(read(folder/'events.json')['meta']['source']).resolve()!=Path(a.source).resolve():
        raise ValueError("原片已切换，请重新载入")
    rules, _ = load_policy()
    settings = saved_settings(folder,read(a.plan),rules)
    events = prepare(folder,settings,merge_similar=rules.merge_similar,progress=lambda f,m:emit(.08+.80*f,m))
    event = next((e for e in events if e['id']==a.solo),None)
    if event is None:
        raise ValueError('找不到选中的音效，请重新载入')
    data=playback_wave(folder,event,a.library)
    save(a.receipt,str(folder/cache_wave(folder,data)))
    emit(1, "单声试听就绪")


def preview(a):
    """Mix the same stems, edits and frame plan used by export. No video encoding."""
    src = Path(a.source).resolve(strict=True)
    emit(.02, "核对试听时间线")
    plan = complete_plan(read(a.plan), probe(src))
    rules, _ = load_policy()
    plan["audio_offset"] = plan["input"]["audio_offset"]+number(rules.AUDIO_SHIFT_MS,"AUDIO_SHIFT_MS",-60000,60000)/1000
    folder, _ = reused(a.reuse, src)
    saved_settings(folder,plan,rules)
    plan['library']=a.library
    dest = Path(a.receipt).parent / "试听"
    dest.mkdir(exist_ok=False)
    audit = render_audio(folder, dest, plan, rules, lambda f,m:emit(.1+.89*f,m))
    save(a.receipt,dict(mix=str(dest/"成片混音.wav"), events=audit["events"]))
    emit(1, "试听混音就绪")


def replay(a):
    start = time.monotonic()
    src = Path(a.source).resolve(strict=True)
    target = Path(a.output_video).resolve()
    wav = Path(a.wav).resolve()
    if target == src or wav in (src, target) or wav.exists():
        raise ValueError("原片和导出文件不能同名，临时音轨也不能覆盖已有文件")
    if a.bank and target.is_relative_to(Path(a.bank).resolve()):
        raise ValueError("请将成片存放在模板文件夹以外")
    for tool in ("ffmpeg", "ffprobe"):
        if not shutil.which(tool):
            raise ValueError(f"缺少 {tool}。请将 ffmpeg.exe 和 ffprobe.exe 放在同一目录并在暂停喵中指定它。")
    emit(.003, "核对原片时钟和画面帧数")
    plan = complete_plan(read(a.plan), probe(src))
    rules, code = load_policy()
    # The editor owns the output length, including the last manually kept frame.
    shift = number(rules.AUDIO_SHIFT_MS, "AUDIO_SHIFT_MS", -60000, 60000) / 1000
    plan.update(source=str(src), output_video=str(target), audio_offset=plan["input"]["audio_offset"] + shift,
                preset_name=rules.name, rule_sha256=hashlib.sha256(code.encode()).hexdigest(), reuse=bool(a.reuse),
                editor="PauseMeow Audio v0.1.0", upstream="PauseMeow v0.4.0", tail_frames=0)
    job = target.parent / (target.stem + "_声音") / datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    job.mkdir(parents=True, exist_ok=False)
    (job / "剪辑预设.json").write_bytes(code.encode("utf8"))
    if a.reuse:
        emit(.04, "核对已有分轨与原声")
        folder, meta = reused(a.reuse, src)
    else:
        from matcher import run_job
        folder = run_job(src, Path(a.bank).resolve(strict=True), job / "识别",
                         progress=lambda f, m: emit(.02 + .76 * f, m))
        meta = read(folder / "events.json")["meta"]
    saved_settings(folder,plan,rules)
    plan['library']=a.library or a.bank
    plan.update(recognition=str(folder), matched=meta["matched"], review=meta["review"],
                recognition_seconds=time.monotonic() - start)
    save(job / "时间线.json", plan)
    audit = render_audio(folder, job, plan, rules, lambda f, m: emit(.79 + .19 * f, m))
    expected = round(plan["output_frames"] * 48000 / plan["fps"])
    if audit["samples"] != expected or audit["tail_frames"]:
        raise ValueError("重建音轨和导出画面长度不一致，已停止合并")
    with (job / "成片混音.wav").open("rb") as src_wav, wav.open("xb") as dest:
        shutil.copyfileobj(src_wav, dest)
    plan.update(samples=expected, audio_seconds=time.monotonic() - start)
    save(job / "时间线.json", plan)
    emit(1, f"已处理 {len(audit['events'])} 个事件，保留原声 {audit['original_samples']/48000:.2f} 秒")
    return job


def main():
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser()
    parser.add_argument("--source",required=True)
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--recognize", action="store_true")
    action.add_argument("--preview", action="store_true")
    action.add_argument("--premiere", action="store_true", help="为 Premiere Pro 2023 (23.x) 及以上导出 XML 和独立音效")
    parser.add_argument("--events-only", action="store_true", help="跳过未使用的模板库素材")
    action.add_argument("--solo",type=int)
    action.add_argument("--catalog", action="store_true")
    action.add_argument("--insert")
    parser.add_argument("--library")
    for flag in ("plan", "wav", "output-video", "receipt", "result-root"):
        parser.add_argument("--" + flag)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--reuse")
    group.add_argument("--bank")
    args = parser.parse_args()
    try:
        if args.solo is not None:
            if not (args.reuse and args.plan and args.receipt):
                raise ValueError('试播放需要分轨、速度选择和临时文件')
            solo(args)
        elif args.catalog:
            emit(.1, "正在读取模板库")
            save(args.receipt, catalog(args.bank))
            emit(1, "模板库就绪")
        elif args.insert:
            if not (args.reuse and args.library and args.plan and args.receipt):
                raise ValueError('添加音效需要原片分轨、时间位置和模板库')
            analyze(args)
        elif args.recognize:
            analyze(args)
        elif args.premiere:
            if not (args.reuse and args.plan):
                raise ValueError("PR 导出需要已载入的分轨和剪辑计划")
            from premiere import export_project
            src = Path(args.source).resolve(strict=True)
            emit(.01, "核对 Premiere Pro 2023 (23.x) 及以上版本的时间线和原片")
            plan = complete_plan(read(args.plan), probe(src))
            if plan.get("source") and Path(plan["source"]).resolve() != src:
                raise ValueError("剪辑计划与当前原片不一致")
            folder, meta = reused(args.reuse, src)
            rules, _ = load_policy()
            rules.KEEP_TAILS = False
            saved_settings(folder, plan)
            plan.update(source=str(src), recognition=str(folder),
                        library=args.library or plan.get("library") or meta.get("bank"),
                        audio_offset=plan["input"]["audio_offset"] +
                        number(rules.AUDIO_SHIFT_MS, "AUDIO_SHIFT_MS", -60000, 60000)/1000)
            parent = Path(args.result_root) if args.result_root else src.parent / (src.stem + "_PR")
            xml = export_project(folder, parent, plan, rules, emit, include_bank=not args.events_only)
            if args.receipt:
                save(args.receipt, str(xml))
            emit(1, f"PR 时间线已保存到 {xml}")
            print("RESULT", xml, flush=True)
        elif args.preview:
            if not (args.reuse and args.plan and args.receipt):
                raise ValueError("试听需要已有分轨、时间线和临时文件")
            preview(args)
        else:
            if not (args.plan and args.wav and args.output_video):
                raise ValueError("导出需要时间线、音轨和输出文件")
            replay(args)
    except Exception as exc:
        print(f"音频重建失败，{exc}", file=sys.stderr, flush=True)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
