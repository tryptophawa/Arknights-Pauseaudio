"""Post-match speed choices. Detection and grouping stay on the original clock."""
from pathlib import Path
import json
import math
import numpy as np
import soundfile as sf
from acoustics import FORMATS, SR, decode, resample
from channel_mix import fold
from precision import play, play_length

MODES = {'auto':'自动精修', 'initial':'不精修（匹配初速）', 'original':'模板原速 1×'}


def attach_history(folder, events):
    """Old reports link candidate snapshots to their final ID, not to row order."""
    need={e['id']:e for e in events if not e['manual'] and
          (e.get('initial_speed') is None or 'stop' not in e)}
    file=folder/'修订记录.json'
    if need and file.is_file() and file.resolve().is_relative_to(folder.resolve()):
        try:
            records=json.loads(file.read_text(encoding='utf-8-sig'))
        except (OSError,ValueError):
            records=[]
        for row in records if isinstance(records,list) else ():
            if not isinstance(row,dict):continue
            item=need.get(row.get('final_id'))
            if item is None or row.get('template')!=item.get('template'):continue
            if item.get('initial_speed') is None and not row.get('precise'):
                item['initial_speed']=row.get('speed')
            if 'stop' in row:item['stop']=row['stop']
    for item in need.values():
        if item.get('initial_speed') is None and not item.get('precise'):
            item['initial_speed']=item.get('speed',1.)


def _source(root, item):
    if not root or not item.get('template'):
        raise ValueError('请在音频页左栏选择对应的原始模板库')
    root=Path(root).resolve()
    p=(root/item['template']).resolve()
    if not p.is_relative_to(root) or p.suffix.lower() not in FORMATS or not p.is_file():
        raise ValueError(f"模板库中找不到 {item['template']}，请重新选择模板库或恢复自动精修")
    return p


def rate(item, mode):
    if mode=='original':return 1.
    v=item.get('initial_speed') if mode=='initial' else item.get('speed',1.)
    if v is None:raise ValueError('缺少匹配初速，请保留修订记录.json 或选择模板原速 1×')
    if not .1<=float(v)<=8:raise ValueError('模板速度超出可用范围')
    return float(v)


def changed(item,mode):
    return (not item['manual'] and mode!='auto' and
            (rate(item,mode)!=item.get('speed',1.) or bool(item.get('speed_slope')) or bool(item.get('delay_samples'))))


def _size(n,v):
    if abs(v*100-round(v*100))>1.e-7:return max(0,math.ceil((n-1)/v))
    return math.ceil(n*100/round(v*100))


def _window(item,n,mode):
    """Return the template start, uncapped duration and recording-time cap."""
    old=round(item['end']*SR)-item['sample']
    offset=item.get('template_offset',0)
    v=item.get('speed',1.)
    delay=item.get('delay_samples',0.)
    bend=item.get('speed_slope',0.)
    fitted=play_length(n,v,delay,bend) if item.get('precise') else _size(n,v)
    # Metadata predating explicit stops still has an exact stored waveform length.
    cap=old if fitted-offset>old+1 else None
    if item.get('stop') is not None:
        cap=min(old,max(0,int(item['stop'])-item['sample']))
    if not changed(item,mode):
        return offset,max(0,fitted-offset),cap
    target=rate(item,mode)
    start=max(0,round(((offset-delay)*v+bend*offset*offset/SR)/target)) if offset else 0
    return start,max(0,_size(n,target)-start),cap


def _template_size(item,root,sizes):
    if item.get('template_samples'):
        return item['template_samples']
    key=item.get('template')
    if key not in sizes:
        try:
            path=_source(root,item)
            try:
                info=sf.info(path)
                sizes[key]=math.ceil(info.frames*SR/info.samplerate)
            except sf.LibsndfileError:
                sizes[key]=len(decode(path))
        except (OSError,ValueError,sf.LibsndfileError):
            sizes[key]=None
    return sizes[key]


def annotate(event, root, sizes):
    """Compute the displayed output duration without generating every possible stem."""
    parts=event['_parts']
    real=[p for p in parts if not p['manual']]
    event['can_initial']=bool(real) and all(p.get('initial_speed') is not None for p in real)
    event['can_extend']=False
    for mode in ('auto','initial','original'):
        if mode=='initial' and not event['can_initial']:continue
        end=complete=0
        different=False
        for item in parts:
            length=round(item['end']*SR)-item['sample']
            full=length
            if not item['manual']:
                adjust=changed(item,mode)
                different|=adjust
                n=_template_size(item,root,sizes)
                if n:
                    _,full,cap=_window(item,n,mode)
                    if adjust:length=full if cap is None else min(full,cap)
                    if mode=='auto' and cap is not None and full>cap:
                        event['can_extend']=True
                elif item.get('stop') is not None:
                    event['can_extend']=True
                    full=None
                elif adjust:
                    full=length=round(length*item.get('speed',1.)/rate(item,mode))
            shift=item['sample']-event['sample']
            end=max(end,shift+length)
            complete=None if full is None or complete is None else max(complete,shift+full)
        event[mode+'_samples']=end
        event[mode+'_full_samples']=complete
        event[mode+'_changes']=different


def reconstruct(folder,event,mode,root,read_wave):
    """Keep the detected head and stereo gains. Never stretch a clipped stem."""
    blocks=[]
    for item in event['_parts']:
        adjust=changed(item,mode)
        follow=event.get('follow_envelope',False)
        full=event.get('play_full',False)
        flatten=bool(item.get('envelope')) and not follow
        if item['manual'] or not (adjust or full or flatten):
            x=read_wave(folder/item['file'],folder)
        else:
            v=rate(item,mode)
            base=decode(_source(root,item))
            if not len(base) or not np.isfinite(base).all():
                raise ValueError('模板为空或包含无效声音')
            start,_,cap=_window(item,len(base),mode)
            if full:cap=None
            if not adjust and item.get('precise'):
                data=play(base,v,item.get('delay_samples',0.),item.get('speed_slope',0.))
            else:
                data=base if v==1. else resample(base,SR,SR,v)
            data=data[start:None if cap is None else start+cap]
            if not len(data):raise ValueError('声效截断后没有可播放的样本')
            x=fold(data,item.get('fold_left'))*np.asarray([item['gain_l'],item['gain_r']],dtype='f')
            if follow and item.get('envelope'):
                positions,gains=zip(*item['envelope'])
                x*=np.interp(np.arange(len(x)),positions,gains).astype('f')[:,None]
        blocks.append((item['sample']-event['sample'],x))
    out=np.zeros((max(t+len(x) for t,x in blocks),2),'f')
    for t,x in blocks:out[t:t+len(x)]+=x
    return out
