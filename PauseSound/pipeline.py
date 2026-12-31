"""PauseSound. The detector, matcher and editor exchange files, never game state."""
from pathlib import Path
from datetime import datetime
import argparse,hashlib,json,os,subprocess,sys,time,types,shutil,tempfile
import numpy as np
import soundfile as sf
from edit_timeline import make_plan
from sound_edit import render_audio,number
from video import probe,render
from overview import overview

ROOT=Path(sys.executable).resolve().parent if getattr(sys,'frozen',False) else Path(__file__).resolve().parent
os.environ['PATH']=str(ROOT)+os.pathsep+os.environ.get('PATH','')
RULES=ROOT/'sound_rules.py'
HUD_NAMES=['1倍.png','2倍.png','继续.png','暂停.png']
def read(p):return json.loads(Path(p).read_text(encoding='utf-8-sig'))
def save(p,d):Path(p).write_text(json.dumps(d,ensure_ascii=False,indent=2,allow_nan=False),encoding='utf8')
def load_policy():
    # Never import scripts from the selected bank, recording or saved result.
    text=RULES.read_text(encoding='utf-8-sig')
    policy=types.ModuleType('sound_rules');policy.__file__=str(RULES)
    exec(compile(text,str(RULES),'exec'),policy.__dict__)
    if not all(callable(getattr(policy,k,None)) for k in ('choose','background')):
        raise ValueError('sound_rules.py 需要定义 choose 和 background')
    return policy,text

def detector_bin():
    for f in (ROOT/'detector.exe',ROOT/'detector'/'target'/'release'/'detector.exe'):
        if f.is_file():return f
    raise ValueError("没有找到检测器，请先运行 build_detector.cmd 或改用手动剪辑")

def hud_folder(path):
    if path:
        for f in [Path(path),Path(path)/'assets']:
            if all((f/name).is_file() for name in HUD_NAMES):return f.resolve()
    raise ValueError("自动剪暂停需要选择 PauseMeow 的 assets 文件夹，其中有 1倍、2倍、继续、暂停 四张 PNG。只做变速可以关闭自动检测。")

def detect(video,hud,out,progress,cancel):
    hud=hud_folder(hud)
    dest=out/'暂停检测.json'
    started=time.monotonic()
    with (out/'暂停检测.log').open('wb') as log:
        p=subprocess.Popen([str(detector_bin()),str(video),str(hud),str(dest)],stdout=log,stderr=log,
            stdin=subprocess.DEVNULL,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        try:
            while p.poll() is None:
                if cancel and cancel.is_set():raise InterruptedError('已取消检测')
                elapsed=time.monotonic()-started
                progress(min(.9,elapsed/(elapsed+15)),f"PauseMeow 正在找暂停，已运行 {elapsed:.0f} 秒")
                time.sleep(.35)
        finally:
            if p.poll() is None:p.terminate();p.wait()
    if p.returncode or not dest.is_file():
        raise RuntimeError("暂停检测失败。"+(out/'暂停检测.log').read_text(encoding='utf8',errors='replace')[-750:])
    return read(dest)

def check_reuse(folder,src):
    import acoustics
    meta=read(folder/'events.json')['meta']
    if Path(meta['source']).resolve()!=src:raise ValueError('分轨记录与本次原片路径不一致，请选择同一原片的识别结果')
    y=acoustics.decode(src)
    if y.shape[1]==1:y=np.repeat(y,2,axis=1)
    with sf.SoundFile(folder/'原声.wav') as old:
        if len(y)!=len(old) or old.samplerate!=48000:raise ValueError("原片音轨长度已改变")
        for i in range(0,len(y),480000):
            buf=old.read(480000,always_2d=True,dtype='f')
            if not np.allclose(buf,y[i:i+len(buf)],rtol=1.e-5,atol=1.e-6):
                raise ValueError("原声已改变，请重新匹配")
    return meta

def run(source,output,**options):
    if not output:raise ValueError("请选择输出目录")
    if options.get('bank') and Path(output).resolve().is_relative_to(Path(options['bank']).resolve()):
        raise ValueError("请把结果保存到模板库以外的目录")
    Path(output).mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='PauseSound-',dir=output) as tmp:
        return _run(source,output,Path(tmp),**options)

def _run(source,output,tmp,*,bank=None,hud=None,reuse=None,auto=True,speeds=(),cuts=(),keep=(),
         cuts_file=None,plan_only=False,progress=None,cancel=None):
    then=time.monotonic()
    def emit(f,m):
        if cancel and cancel.is_set():raise InterruptedError('已取消')
        if progress:progress(f,m)
    if not source or not Path(source).is_file():raise ValueError("请选择原视频")
    if not output:raise ValueError("请选择结果目录")
    src=Path(source).resolve();root=Path(output).resolve()
    if bank and root.is_relative_to(Path(bank).resolve()):raise ValueError("请将结果保存到模板库之外")
    if not reuse and not plan_only and (not bank or not Path(bank).is_dir()):raise ValueError("需要自备音效模板目录或旧分轨")
    if auto and not cuts_file:hud_folder(hud);detector_bin()
    for tool in ('ffmpeg','ffprobe'):
        if not shutil.which(tool):raise ValueError(f"请将 {tool} 放到程序目录或加入系统 PATH")
    rules,code=load_policy()
    emit(.002,'读取原片和音画时间差')
    original=probe(src);m=original;picture=src
    if original['vfr']:
        from normalize import normalize
        picture=tmp/'constant.mp4'
        normalize(src,picture,lambda f,msg:emit(.003+.04*f,msg),cancel)
        m=probe(picture)
        if m['vfr']:raise ValueError("整理时间戳后仍不是固定帧率")
    fps=m['fps']
    if not m['has_audio'] and not plan_only:raise ValueError("原片没有音轨，无法识别")
    speeds=list(rules.SPEEDS)+list(speeds);cuts=list(rules.CUTS)+list(cuts);keep=list(rules.KEEP)+list(keep)
    make_plan(m['frames'],fps,cuts=cuts,keep=keep,speeds=speeds)
    output=root/(src.stem[:40]+'_'+datetime.now().strftime('%Y%m%d_%H%M%S_%f'))
    output.mkdir(parents=True,exist_ok=False)
    (output/'规则快照.txt').write_text(code,encoding='utf8')
    mark=time.monotonic()
    if cuts_file:
        raw=read(cuts_file);save(output/'暂停检测.json',raw)
        if raw.get('source') and Path(raw['source']).resolve()!=src:raise ValueError('检测结果的原片路径与本次选择不符')
    elif auto:
        raw=detect(picture,hud,output,lambda f,m:emit(.045+f*.105,m),cancel)
        raw['source']=str(src)
        save(output/'暂停检测.json',raw)
    else:raw=dict(cuts=[],frames=m['frames'],fps=fps)
    if int(raw['frames'])!=m['frames'] or abs(float(raw['fps'])-fps)>.005:
        raise ValueError(f"暂停检测器的帧数或帧率与原片不一致。检测到 {raw['frames']} 帧，视频为 {m['frames']} 帧。")
    plan=make_plan(m['frames'],fps,raw['cuts'],cuts=cuts,keep=keep,speeds=speeds)
    plan.update(source=str(src),input=original,working_video=m,manual_cuts=cuts,manual_keep=keep,speeds=speeds,
        audio_offset=original['audio_offset']+number(rules.AUDIO_SHIFT_MS,'AUDIO_SHIFT_MS',-60000,60000)/1000,
        rule_sha256=hashlib.sha256(code.encode()).hexdigest(),detector_seconds=time.monotonic()-mark)
    save(output/'时间线.json',plan)
    emit(.15,f"保留 {plan['output_frames']} 帧，去掉 {len(plan['cuts'])} 段")
    if plan_only:
        overview(output,plan,raw)
        return output
    mark=time.monotonic()
    if reuse:
        folder=Path(reuse).resolve()
        if folder.is_file():folder=folder.parent
        if (folder/'时间线.json').is_file() and not (folder/'events.json').exists():
            folder=Path(read(folder/'时间线.json')['recognition'])
        emit(.17,'核对已有分轨和原片')
        meta=check_reuse(folder,src)
    else:
        from matcher import run_job
        folder=run_job(src,bank,output/'识别',progress=lambda f,m:emit(.15+.54*f,m),cancel=cancel)
        meta=read(folder/'events.json')['meta']
    plan.update(recognition=str(folder),matched=meta['matched'],review=meta['review'],reuse=bool(reuse),
                match_or_verify_seconds=time.monotonic()-mark)
    save(output/'时间线.json',plan)
    mark=time.monotonic()
    audit=render_audio(folder,output,plan,rules,lambda f,m:emit(.69+.09*f,m),cancel)
    plan.update(mix_seconds=time.monotonic()-mark,output_samples=audit['samples'],gain=audit['scale'],
                tail_frames=audit['tail_frames'],output_frames=plan['output_frames']+audit['tail_frames'])
    save(output/'时间线.json',plan)
    mark=time.monotonic()
    render(picture,output/'成片混音.wav',output/'成片.mp4',plan['spans'],fps,lambda f,m:emit(.78+.219*f,m),cancel,
           tail_frames=plan['tail_frames'])
    plan.update(video_seconds=time.monotonic()-mark,total_seconds=time.monotonic()-then)
    save(output/'时间线.json',plan)
    overview(output,plan,raw)
    emit(1.,f"完成 · {plan['output_frames']/fps:.2f} 秒成片 · 已匹配 {meta['matched']} 声")
    return output

def cli():
    p=argparse.ArgumentParser(description='PauseSound · 自动剪暂停与变速重放')
    p.add_argument('source',type=Path)
    p.add_argument('--bank',type=Path)
    p.add_argument('--output',type=Path,required=True)
    p.add_argument('--hud',type=Path)
    p.add_argument('--reuse',type=Path,help='已识别文件夹或其中的 events.json')
    p.add_argument('--no-auto',action='store_true',help='只执行手动剪辑与变速')
    p.add_argument('--cuts-file',type=Path,help='已导出的暂停检测.json')
    for option,count in [('speed',3),('cut',2),('keep',2)]:
        p.add_argument('--'+option,nargs=count,type=float,action='append',default=[])
    p.add_argument('--plan-only',action='store_true')
    a=p.parse_args()
    last=-1
    def status(f,m):
        nonlocal last
        if int(200*f)>last:last=int(200*f);print(f'{f:.1%} {m}',flush=True)
    result=run(a.source,a.output,bank=a.bank,hud=a.hud,reuse=a.reuse,auto=not a.no_auto,
        speeds=a.speed,cuts=a.cut,keep=a.keep,cuts_file=a.cuts_file,plan_only=a.plan_only,progress=status)
    print(result)

if __name__=='__main__':cli()
