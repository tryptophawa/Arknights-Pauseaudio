"""Render an edit from immutable stems. Use one preset for the entire render."""
from pathlib import Path
from fractions import Fraction
import math,subprocess,json,csv
import numpy as np
from scipy.signal import resample_poly
import soundfile as sf
from edit_timeline import Clock,SR
from audio_events import DEFAULT_FLOOR, level, prepare, sum_parts, playback_wave
from speed_choice import MODES, rate

def event_rule(e, when, rules, edit):
    """A UI override is data. It cannot execute code or change the source file."""
    if not when['in_source'] or not when['in_range']:
        return dict(mode='drop')
    if not isinstance(edit,dict) or set(edit)-{'mode','gain_pct','offset_ms','at','limit_ms','mute','deleted','level_dbfs','template_speed','play_full','follow_envelope'}:
        raise ValueError('音频编辑字段不正确')
    if edit.get('mute') or edit.get('deleted'):
        return dict(mode='drop')
    mode=edit.get('mode','auto')
    if mode not in {'auto','natural','tempo','rate'}:
        raise ValueError('未知的事件播放模式')
    if mode=='auto':
        rule=rules.choose(dict(e),dict(when))
        if not isinstance(rule,dict):
            raise ValueError('规则应返回字典')
        rule=dict(rule)
    else:
        rule=dict(mode=mode)
        if not when['kept']:
            rule['at']=when['seam']
    # A manual position/length is incompatible with following the entire timeline.
    if rule.get('mode')=='timeline' and (edit.get('at') is not None or edit.get('offset_ms') or edit.get('limit_ms')):
        rule['mode']='natural'
        if not when['kept']:
            rule['at']=when['seam']
    if edit.get('at') is not None:
        rule['at']=number(edit['at'],'成片秒数',0,86400*7)
    if edit.get('offset_ms'):
        rule['offset_ms']=rule.get('offset_ms',0)+number(edit['offset_ms'],'移动量',-86400000,86400000)
    if edit.get('play_full'):
        rule.pop('max_seconds',None)
        if rule.get('mode')=='timeline':
            rule['mode']='natural'
            if not when['kept']:rule.setdefault('at',when['seam'])
    elif edit.get('limit_ms'):
        rule['max_seconds']=number(edit['limit_ms'],'播放长度',1,86400000)/1000
    if edit.get('gain_pct',100)!=100:
        rule['gain']=rule.get('gain',1)*number(edit['gain_pct'],'相对音量',0,400)/100
    return rule

def number(value,name,lo,hi):
    n=float(value)
    if not (lo<=n<=hi):raise ValueError(f"{name} 需要在 {lo} 到 {hi} 之间")
    return n

def paste(dst,start,x,gain=1.):
    lo=max(0,start);hi=min(len(dst),start+len(x))
    if hi>lo:dst[lo:hi]+=x[lo-start:hi-start]*gain
    return max(0,hi-lo)

def smooth(x,n,left=True,right=True):
    n=min(n,len(x)//2)
    if n>0:
        fade=np.linspace(0.,1.,n,dtype='f')[:,None]
        if left:x[:n]*=fade
        if right:x[-n:]*=fade[::-1]

def conform(x,n,mode):
    """Never let tempo-filter padding change subsequent cut times."""
    if mode not in ('tempo','rate'):raise ValueError(f"未知变速方式 {mode}")
    if n==len(x):return x
    if min(n,len(x))<=0:return np.zeros((n,2),'f')
    ratio=len(x)/n
    if abs(n-len(x))<=1:
        return x[:n] if len(x)>n else np.pad(x,((0,n-len(x)),(0,0)))
    if mode=='tempo':
        factors=[]
        while ratio>2:ratio/=2;factors.append(2)
        while ratio<.5:ratio*=2;factors.append(.5)
        cmd=['ffmpeg','-nostdin','-loglevel','error','-f','f32le','-ar','48000','-ac','2','-i','pipe:0',
             '-af',','.join(f'atempo={v:.12g}' for v in factors+[ratio]),'-f','f32le','pipe:1']
        # A short silent tail flushes the look-ahead in atempo for small intervals.
        p=subprocess.run(cmd,input=np.pad(x,((0,8192),(0,0))).astype('<f4').tobytes(),
            capture_output=True,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        if p.returncode:raise RuntimeError(p.stderr.decode('utf8','replace')[-900:])
        y=np.frombuffer(p.stdout,dtype='<f4').reshape(-1,2)
        if len(y)>=n and (not np.any(x) or np.any(y[:n])):return y[:n].copy()
        if len(y)>=n-8 and len(y)>0:return np.pad(y,((0,n-len(y)),(0,0)))
        raise ValueError("保持音高变速返回的声音不足，请扩大极短的变速段或改用 rate")
    f=Fraction(n,len(x)).limit_denominator(4096)
    y=resample_poly(x,f.numerator,f.denominator,axis=0)
    if len(y)<n:y=np.pad(y,((0,n-len(y)),(0,0)))
    return y[:n].copy()


def _unit_spans(clock):
    # The editor can split a 1x stretch into several adjacent, equally timed rows.
    result=[]
    for s in clock.segments:
        if s['speed']!=1.:
            continue
        if result and result[-1]['hi']==s['lo'] and result[-1]['stop']==s['dst']:
            result[-1].update(hi=s['hi'],stop=s['stop'])
        else:
            result.append(dict(s))
    return result


def _route(stems,clock,spans,original,edits,rules):
    """Decide on the original sample axis, before moving even the first trigger."""
    groups={}
    for e in stems:
        t=e['sample']
        g=groups.setdefault(e['group'],dict(start=t,end=t,count=0,changed=False,has_original=False))
        when=clock.locate(t,g['start'])
        edit=edits.get(str(e['id']),{})
        rule=event_rule({k:v for k,v in e.items() if k!='_parts'},when,rules,edit)
        if not isinstance(rule,dict) or set(rule)-{'mode','at','offset_ms','gain','max_seconds'}:
            raise ValueError(f"未识别的音频规则 {rule}")
        g['end']=max(g['end'],round(e['end']*SR))
        g['count']+=1
        if not e['manual']:
            g['has_original']=True
            if e['speed_changed'] or e['play_full'] or rule.get('mode')!='natural' or set(rule)-{'mode','gain'} or rule.get('gain',1)!=1 or edit.get('level_dbfs') is not None:
                g['changed']=True
        e.update(_when=when,_rule=rule,_edit=edit)
    for g in groups.values():
        a,b=g['start'],g['end']
        span=next((s for s in spans if s['lo']<=a and b<=s['hi']),None)
        g['rebuild']=not original or span is None or g['changed']
        g['reason']=('无原声' if not original else '剪切或变速' if span is None else
                     '手动或规则修改' if g['changed'] else '原速保留')
        if not g['rebuild']:
            g['shift']=span['dst']-span['lo']
    return groups


def _original(folder,mix,clock,spans,groups,fade):
    """Copy only the complement of affected components, never the residual file."""
    runs=[]
    path=folder/'原声.wav'
    if not path.is_file():
        return runs
    if not path.resolve().is_relative_to(folder.resolve()):
        raise ValueError('原声路径无效')
    intervals=[(g['start'],g['end'],g['rebuild']) for g in groups.values() if g['has_original']]
    with sf.SoundFile(path) as src:
        if src.samplerate!=SR or src.channels!=2:
            raise ValueError('需要 48 kHz 双声道原声')
        for s in spans:
            a=max(s['lo'],0)
            b=min(s['hi'],len(src),s['lo']+s['stop']-s['dst'])
            if b<=a:continue
            def copy(lo,hi,first,last):
                if hi<=lo:return
                u=s['dst']+lo-s['lo']
                v=u+hi-lo
                src.seek(lo)
                src.read(out=mix[u:v])
                # Fade only unrecognized margins, never the onset or tail of a
                # protected event. A pure uncut pass is sample-identical.
                left=min(fade,first-lo) if u>0 and lo>0 else 0
                right=min(fade,hi-last) if v<clock.length and hi<len(src) else 0
                if left:mix[u:u+left]*=np.linspace(0,1,left,dtype='f')[:,None]
                if right:mix[v-right:v]*=np.linspace(0,1,right,dtype='f')[::-1,None]
                runs.append(dict(source=lo,dst=u,samples=hi-lo,fade_in=left,fade_out=right))
            start,first,last=a,b,a
            for x,y,rebuild in intervals:
                if x>=b:break
                if y<=a:continue
                if not rebuild:
                    first=min(first,max(x,a))
                    last=max(last,min(y,b))
                    continue
                copy(start,min(b,x),min(x,first),last)
                start=max(start,y)
                first,last=b,start
            copy(start,b,first,last)
            # Fractional frame rates can create a one-sample rounding difference.
            if b==s['hi'] and s['stop']-s['dst']==s['hi']-s['lo']+1 and start<b:
                mix[s['stop']-1]=mix[s['stop']-2]
    return runs


def _timeline(x,start,clock,rules,bg,fade):
    """Project a single explicitly cut-following stem and measure it after retiming."""
    parts=[]
    for i,s in enumerate(clock.segments):
        a,b,u,v=(s[k] for k in ('lo','hi','dst','stop'))
        left=max(a,start)
        right=min(b,start+len(x))
        if left>=right:continue
        if i not in bg:
            rule=rules.background(dict(s))
            if not isinstance(rule,dict) or set(rule)-{'mode','gain'}:
                raise ValueError('background 仅支持 mode 和 gain')
            bg[i]=rule
        rule=bg[i]
        if rule['mode']=='mute':continue
        gain=number(rule.get('gain',1),'gain',0,16)
        dst=u+round((left-a)/s['ratio'])
        stop=u+round((right-a)/s['ratio'])
        if stop<=dst or not gain:continue
        y=conform(x[left-start:right-start],stop-dst,rule['mode']).copy()
        smooth(y,fade,left==a and i>0,right==b and i+1<len(clock.segments))
        parts.append((dst,y*gain))
    if not parts:return None,x[:0]
    return parts[0][0],_join(parts)


def _join(parts):
    y=np.zeros((parts[-1][0]+len(parts[-1][1])-parts[0][0],2),'f')
    for pos,x in parts:paste(y,pos-parts[0][0],x)
    return y


def _protect(mix):
    """Linked stereo limiting at overloads only. Leave other scenes at unity."""
    peak=0.
    clips=[]
    for start in range(0,len(mix),SR*10):
        x=mix[start:start+SR*10]
        if not np.isfinite(x).all():raise ValueError("混音出现无效数值，请检查规则")
        high=float(np.max(np.abs(x)))
        peak=max(peak,high)
        if high>1:
            idx=np.flatnonzero(np.max(abs(x),axis=1)>1.)
            splits=np.flatnonzero(np.diff(idx)>2400)+1
            for group in np.split(idx,splits):
                a,b=max(0,start+int(group[0])-1200),min(len(mix),start+int(group[-1])+1201)
                if clips and clips[-1][1]>=a:clips[-1][1]=b
                else:clips.append([a,b])
    if clips:
        from scipy.ndimage import minimum_filter1d, uniform_filter1d
        for a,b in clips:
            x=mix[a:b]
            safe=.98/np.maximum(.98,np.max(np.abs(x),axis=1))
            curve=uniform_filter1d(minimum_filter1d(safe,961),size=481)
            x*=np.minimum(curve,safe)[:,None]
    return peak,clips

def render_audio(folder,out,plan,rules,progress,cancel=None,*,event_writer=None):
    folder=Path(folder)
    clock=Clock(plan,plan['audio_offset'])
    fade=round(number(rules.FADE_MS,'FADE_MS',0,100)*SR/1000)
    floor=number(plan.get('min_dbfs',getattr(rules,'floor',DEFAULT_FLOOR)),'最低响度',-72,-24)
    def update(f,m):
        if cancel and cancel.is_set():raise InterruptedError("已取消音频重建")
        progress(f,m)
    stems=prepare(folder,plan,merge_similar=getattr(rules,'merge_similar',True),progress=lambda f,m:update(.22*f,m))
    original=getattr(rules,'preserve',True) and (folder/'原声.wav').is_file()
    if not stems and not original:raise ValueError('没有可用的原声或已匹配分轨')
    spans=_unit_spans(clock)
    groups=_route(stems,clock,spans,original,plan.get('edits',{}),rules)
    mix=np.zeros((clock.length,2),'f')
    update(.23,'保留未剪原声，按原片重叠组划分重建区间')
    runs=_original(folder,mix,clock,spans,groups,fade) if original else []
    keep_tails=getattr(rules,'KEEP_TAILS',False)
    rows=[];bg={}
    for i,e in enumerate(stems):
        if i%15==0:update(.28+.65*i/len(stems),f"混合第 {i+1} / {len(stems)} 声")
        t=e['sample'];when=e['_when'];rule=e['_rule'];edit=e['_edit']
        g=groups[e['group']]
        direct=not e['manual'] and not g['rebuild']
        route='原声' if direct else '手动添加' if e['manual'] else '整组重建'
        try:
            mode=rule['mode'];gain=number(rule.get('gain',1),'gain',0,16)
            onset=None;length=0;boost=0.;measured=effective=None
            if mode=='drop' or not gain:
                gain=0.
            else:
                # No template is replayed on a direct pass. Its stem only measures
                # the part in the recording for the existing minimum-level rule.
                x=sum_parts(folder,e) if direct else playback_wave(folder,e,plan.get('library'))
                if mode=='timeline':
                    if set(rule)-{'mode','gain'}:raise ValueError("timeline 只接受 gain")
                    onset,data=_timeline(x,t,clock,rules,bg,fade)
                elif mode in ('natural','tempo','rate'):
                    dest=rule.get('at',when['at'])
                    if dest is None:raise ValueError("切掉区间内要保留的声音需指定成片 at 秒数")
                    delta=number(rule.get('offset_ms',0),'offset_ms',-86400000,86400000)*.001
                    onset=t+g['shift'] if direct else round((number(dest,'at',-86400,86400*7)+delta)*SR)
                    if mode!='natural':
                        x=conform(x,max(1,round(len(x)/(when['ratio'] or 1))),mode)
                    limit=round(number(rule.get('max_seconds',len(x)/SR),'max_seconds',0,86400)*SR)
                    end=onset+min(len(x),limit)
                    if not direct and keep_tails and onset<=clock.length and end>len(mix):
                        mix.resize((end,2))
                    lo=max(0,-onset);hi=min(len(x),limit,len(mix)-onset)
                    data=x[lo:max(lo,hi)]
                    if not direct and (lo>0 or hi<len(x)):
                        data=data.copy()
                        smooth(data,fade,lo>0,hi<len(x))
                else:raise ValueError(f"未知模式 {mode}")
                measured=level(data)
                if measured is not None:
                    requested=measured+20*math.log10(gain)
                    if edit.get('level_dbfs') is not None:
                        requested=number(edit['level_dbfs'],'单声响度',-96,0)
                    effective=max(floor,requested)
                    boost=effective-requested
                    if boost or edit.get('level_dbfs') is not None:
                        gain=10**((effective-measured)/20.)
                    length=len(data)
                    if event_writer is not None:
                        # Export the whole event, including those normally heard in
                        # the untouched recording. Keep sub-frame sample placement.
                        event_writer(e, max(0, onset), data, gain)
                    if direct:
                        # Keep the actual recording in place. Add only the difference
                        # from the component already present at this source position.
                        if any(item['manual'] for item in e['_parts']):
                            original_part=sum_parts(folder,e,True)
                            paste(mix,onset,data*gain-original_part[:len(data)])
                            route='原声加新声'
                        elif gain!=1.:
                            paste(mix,onset,data,gain-1.)
                        if boost:route='原声补强'
                    else:
                        paste(mix,max(0,onset),data,gain)
            if not length:route='已删除' if edit.get('deleted') else '未播放'
            rows.append(dict(id=e['id'],members=e['members'],name=e['name'],label=e.get('label',''),aliases=e['aliases'],source=round(when['source'],8),
                play_full=e['play_full'],follow_envelope=e['follow_envelope'],
                gain_mode='原声' if direct else '跟随识别' if e['follow_envelope'] and e['has_envelope'] else '固定增益',
                template_speed=e['template_speed'],speed_choice=MODES[e['template_speed']],
                initial_speed=e.get('initial_speed'),fitted_speed=e.get('speed',1.),
                playback_speed=rate(e,e['template_speed']) if not e['manual'] else 1.,
                speed_slope=e.get('speed_slope',0.) if e['template_speed']=='auto' else 0.,
                mode=mode,gain=gain,output_sample=onset,output_sec=None if onset is None else round(onset/SR,8),
                samples=length,trigger_kept=when['kept'],rule=rule,route=route,level_dbfs=measured,
                effective_dbfs=effective,boost_db=boost,group=e['group'],group_size=e['group_size'],
                cut_frame=when['cut_frame'],cut_source=when['cut_source'],cut_side=when['cut_side'],in_range=when['in_range']))
        except Exception as exc:
            raise ValueError(f"处理第 {e['id']} 声 {e['name']} 出错，{exc}") from exc
    tail_frames=clock.tail_frames(len(mix))
    if tail_frames:
        mix.resize((round((clock.frames+tail_frames)*SR/clock.fps),2))
    update(.96,"核对峰值，保存 48 kHz 混音")
    # Apply one gain to both the untouched recording and the reconstructed groups.
    scale=1.
    boost_db=getattr(rules,'max_boost_db',0)
    if boost_db:
        high=max((float(np.max(np.abs(mix[i:i+SR*10]))) for i in range(0,len(mix),SR*10)),default=0.)
        if 0 < high < .98:
            scale=min(10**(boost_db/20.),.98/high)
            mix*=scale
    peak,limited=_protect(mix)
    sf.write(out/'成片混音.wav',mix,SR,subtype='FLOAT')
    fields=['id','label','name','source','mode','gain','output_sample','output_sec','samples','trigger_kept','group',
            'group_size','cut_frame','cut_source','cut_side','route','level_dbfs','effective_dbfs','boost_db','members',
            'speed_choice','initial_speed','fitted_speed','playback_speed','speed_slope','play_full','gain_mode']
    with (out/'声音去向.csv').open('w',encoding='utf-8-sig',newline='') as f:
        w=csv.writer(f)
        w.writerow(['原编号','中文名','模板','原画面秒','处理','增益','输出起点采样','输出秒','写入采样数','起点是否在保留段',
                    '重叠组','组内事件数','最近原片剪点帧','最近原片剪点秒','剪点位置','来源','原电平 dBFS','单声电平 dBFS','补强 dB','合并的原编号',
                    '模板速度选择','匹配初速','精修后倍率','采用的模板倍率','采用的速度漂移','完整播完','增益模式'])
        for row in rows:
            w.writerow(["'"+str(row[k]) if k in ('label','name') and str(row[k]).lstrip().startswith(('=','+','-','@')) else row[k] for k in fields])
    audit=dict(samples=len(mix),tail_frames=tail_frames,peak_before=peak,scale=scale,limited_ranges=limited,
               min_dbfs=floor,window_ms=50,events=rows,groups=groups,original_runs=runs,
               original_samples=sum(r['samples'] for r in runs),residual_in_mix=False,
               background=[dict(index=i,rule=rule) for i,rule in sorted(bg.items())])
    (out/'声音去向.json').write_text(json.dumps(audit,ensure_ascii=False,indent=2,allow_nan=False),encoding='utf8')
    update(1,"混音完成")
    return audit
