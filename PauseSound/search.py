import numpy as np
from bisect import bisect_right
from overlap import components
import soundfile as sf
from channel_mix import capture_mode
from acoustics import RATE, SR, DEC, WIDTH, white, extract_candidates, load_bank, mono, resample
from fitting import fit as fit_candidates, adjust, joint_prune, fit_envelopes, norm, precision_pass, remix, check_drift, revisit_routes
from pitch_search import phases, pitch_candidates, unrestricted, load_pitch, targeted_recall
from fitting import validate_contribution, tail_check, check_fragments, audit_subtraction
from simplify import simplify


def partial_anchors(z,paths,offsets,progress,warnings):
    """For a long buildup, verify landmarks between the onset and late peak."""
    ids,mids,bank=[],[],[]
    for i in np.flatnonzero(offsets>3*RATE):
        path=paths[i]
        if path.parent.name.startswith('voice_'):
            continue
        try:
            with sf.SoundFile(path) as f:
                rate=f.samplerate
                length=min(6*rate,round(int(offsets[i])*rate/RATE))
                v=f.read(int(length),dtype='float32',always_2d=True)
        except (OSError,RuntimeError):
            continue
        u=white(resample(mono(v),rate,RATE))
        n=len(u)//WIDTH
        if n<3:
            continue
        blocks=u[:n*WIDTH].reshape(n,WIDTH)
        levels=np.linalg.norm(blocks,axis=1)
        for j in range(0,n,6):
            k=j+int(np.argmax(levels[j:j+6]))
            if levels[k]>.15:
                ids.append(i)
                mids.append(k*WIDTH)
                bank.append(blocks[k]/levels[k])
    if not bank:
        return []
    h,_=extract_candidates(z,np.full(len(bank),WIDTH,np.int32),np.int32(mids),
                         np.stack(bank),progress,warnings)
    return [(paths[ids[i]],(p-WIDTH)*DEC,s,1.) for i,p,s in h if s>.205]


def supported_hits(hits,z,sizes,offsets,waves):
    """Discard chance peaks at a boundary between sound and digital silence.

    Require support away from the loudest eighth when nearly the entire
    query is silent. Allow truly impulsive references and strong matches.
    """
    if not hits:
        return []
    energy=np.cumsum(np.r_[0.,z*z],dtype='d')
    i,k,s=np.asarray(hits).T
    i=i.astype(int)
    a=k.astype(int)+offsets[i]
    edges=np.minimum(len(z),a[:,None]+sizes[i,None]*np.arange(9)//8)
    spread=np.diff(energy[edges],axis=1)
    total=spread.sum(1)
    keep=(s>=.4)|(spread.max(1)<.77*total)
    for j in np.flatnonzero(~keep):
        src=z[a[j]:edges[j,-1]]
        ref=waves[i[j],:len(src)]
        if not len(ref):
            continue
        idx=edges[j,:-1]-a[j]
        idx=idx[idx<len(ref)]
        dot=np.add.reduceat(src*ref,idx)
        power=np.add.reduceat(ref*ref,idx)
        den=power*spread[j,:len(dot)]
        if np.count_nonzero((dot>.09*np.sqrt(den+1.e-16))&(spread[j,:len(dot)]>.002*total[j]))>=2:
            keep[j]=True
        elif s[j]>.19 and len(ref)==sizes[i[j]] and power.max()>.75:
            keep[j]=True
    return [hits[j] for j in np.flatnonzero(keep)]


def reveal_overlaps(audio, residual, events, paths, sizes, offsets, waves,
                    fit, progress, warnings, snapshot):
    """Re-open the intervals changed by subtraction until no new stem is supported.

    Only the anchor windows are packed. Fit and test the *whole* template at the
    original sample coordinate, including any tail beyond the current interval.
    """
    frontier = [e for e in events if e.accepted]
    count = 0
    seen = set()
    while frontier:
        def intervals():
            for event in frontier:
                span, _ = event.clip(len(audio))
                yield span.start, span.stop, event
        # A short, faint sound must not be averaged away by a long quiet tail.
        # Only skip a region if *no* subinterval can clear fit()'s stereo RMS
        # floor. Use extrema so the test doesn't allocate a second long clip.
        floor = 5.e-5 / np.sqrt(2)
        regions = [(a, b) for a, b, _ in components(intervals())
                   if residual[a:b].max() >= floor or residual[a:b].min() <= -floor]
        if not regions:
            break
        count += 1
        title = f"重叠复查 · 第 {count} 轮"
        progress(0, title)
        # An anchor can start before the region. Include one guard on each side.
        blocks = ((max(0, a//DEC-WIDTH), min((len(audio)+DEC-1)//DEC, (b+DEC-1)//DEC+WIDTH), None)
                  for a, b in regions)
        pieces, mapping, cursor = [], [], 0
        for a,b,_ in components(blocks):
            z = white(resample(mono(residual[a*DEC:b*DEC]), SR, RATE))
            pieces.append(np.pad(z, (WIDTH, WIDTH)))
            mapping.append((cursor, cursor+len(pieces[-1]), a-WIDTH-cursor))
            cursor += len(pieces[-1])
        packed = np.concatenate(pieces)
        hits, _ = extract_candidates(packed, sizes, offsets, waves,
                                     lambda f,m:progress(.7*f, title+" · "+m), warnings)
        edges = [v[0] for v in mapping]
        starts = [a for a,b in regions]
        def touches(a,b):
            i = bisect_right(starts, b-1)-1
            return i >= 0 and regions[i][1] > a
        candidates = []
        for i,p,score in supported_hits(hits, packed, sizes, offsets, waves):
            anchor = p + int(offsets[i])
            a,b,shift = mapping[bisect_right(edges,anchor)-1]
            if anchor < a or anchor+int(sizes[i]) > b:
                continue
            pos = int(p+shift)*DEC
            left = int(anchor+shift)*DEC
            if not touches(left, left+int(sizes[i])*DEC):
                continue
            candidates.append((paths[i],pos,score,1.))
        if not candidates:
            break
        old = len(events)
        fit(residual, candidates, events, lambda f,m:progress(.7+.2*f, title+" · "+m))
        frontier = []
        for e in events[old:]:
            if not e.accepted:
                continue
            sl, x = e.clip(len(audio))
            stem = e.waveform(x)
            # Reject leakage from a just-subtracted sound, or an unrelated
            # candidate in the padding. Never use the original mix as a stem.
            key = (e.path, e.pos)
            if (key in seen or not touches(sl.start, sl.stop) or
                    norm(residual[sl]) >= norm(residual[sl]+stem)):
                e.accepted = False
                e.reason = "未在重叠段提供独立贡献"
                residual[sl] += stem
            else:
                seen.add(key)
                frontier.append(e)
        if frontier:
            adjust(residual, events, lambda f,m:progress(.9+.1*f, title+" · "+m))
            frontier = [e for e in frontier if e.accepted]
        snapshot(title)


def search(audio, bank, extended, progress, warnings, history=None):
    original=audio
    mode=capture_mode(audio)
    mono_capture=mode!="stereo"
    if mode=="dual_mono":
        audio=np.repeat(mono(audio)[:,None],2,axis=1)
    def fit(residual, candidates, events, callback):
        fit_candidates(residual,candidates,events,callback,mono_capture=mono_capture)
        if mono_capture and candidates:
            revisit_routes(residual,events)
    paths, sizes, offsets, waves, heads = load_bank(bank, 1.0, lambda f,m: progress(.12*f,m), warnings)
    events = []
    previous={}
    def snapshot(stage):
        if history is None:
            return
        for i,e in enumerate(events):
            state=dict(accepted=e.accepted, sample=e.pos, speed=e.speed, delay_samples=e.delay,
                       speed_slope=e.bend, stop=e.stop, gains=e.gains.tolist(), fold_left=e.fold_left,
                       precise=e.precise, envelope=e.envelope or [], reason=e.reason)
            if previous.get(i)!=state:
                history.append(dict(stage=stage, candidate=i+1,
                        template=e.path.relative_to(bank).as_posix(), **state))
                previous[i]=state
    residual = audio.copy()
    speeds = [1., 1.]
    if extended:
        speeds += [.95, .98, 1.02, 1.05]
    backends = set()
    for k, speed in enumerate(speeds):
        title = ('全库搜索' if k == 0 else '查找被盖住的声音') if speed == 1 else f'{speed} 倍速'
        def report(f, m):
            progress(.12+.32*(k+f)/len(speeds), title+' · '+m)
        report(0, '准备音轨')
        if k == 1 and not any(e.accepted for e in events):
            continue
        # Stretch the query instead of maintaining a full template bank for each speed.
        low = resample(mono(residual), SR, round(RATE*speed))
        z = np.pad(white(low), (WIDTH, 0))
        hits, device = extract_candidates(z, sizes, offsets, waves,
                                          lambda f,m: report(.64*f,m), warnings)
        backends.add(device)
        hits=supported_hits(hits,z,sizes,offsets,waves)
        candidates = [(paths[i], round((p-WIDTH)*DEC/speed), s, speed) for i,p,s in hits]
        if k==0:
            # A sampler can stop a long sound before its most distinctive part.
            power=(heads**2).reshape(len(paths),8,-1).sum(2)
            usable=power.max(1)<.82*power.sum(1)
            early=np.array([i for i,p in enumerate(paths) if offsets[i]>600 and usable[i]
                            and not p.parent.name.startswith('voice_')],dtype=int)
            a=heads[early]
            if len(a):
                sub=np.zeros((len(a),WIDTH),dtype='f')
                sub[:,:a.shape[1]]=a / np.maximum(1.e-7,np.linalg.norm(a,axis=1,keepdims=True))
                h,_=extract_candidates(z,np.full(len(a),a.shape[1],np.int32),
                          np.zeros(len(a),np.int32),sub,lambda f,m: report(.64,'核对提前中断的音效'),warnings)
                h=supported_hits([v for v in h if v[2]>.175],z,np.full(len(a),a.shape[1],np.int32),
                                 np.zeros(len(a),np.int32),sub)
                candidates.extend((paths[early[i]],(p-WIDTH)*DEC,s,1.) for i,p,s in h)
            candidates.extend(partial_anchors(z,paths,offsets,
                lambda f,m:report(.64,'检查长音效的中段'),warnings))
        report(.64, f'比对完毕，复核 {len(candidates)} 处候选')
        fit(residual, candidates, events, lambda f,m: report(.64+.36*f,m))
        snapshot(title)
        if k==0:
            check_drift(residual,events,lambda f,m: report(1.,m))
        report(1., f'累计匹配 {sum(e.accepted for e in events)} 条')
    if extended or norm(residual) > .20*norm(audio):
        if any('CUDA' in x for x in backends) and load_pitch():
            pitch = unrestricted(residual,paths,waves,offsets,sizes,lambda f,m:progress(.44+.22*f,m),warnings)
            progress(.66,f'复核 {len(pitch)} 个变速候选')
            fit(residual,pitch,events,lambda f,m:progress(.66+.06*f,m))
            snapshot('连续速度搜索')
            precision_pass(residual,events,lambda f,m: progress(.72,m))
            if phases(events):
                pitch = pitch_candidates(residual,paths,heads,events,lambda f,m:progress(.72+.13*f,m),warnings)
                progress(.85,f'对照录音中重复出现的起点，复核 {len(pitch)} 处候选')
                fit(residual,pitch,events,lambda f,m:progress(.85+.04*f,m))
            elif any(e.speed!=1. and e.accepted for e in events) and norm(residual)>.20*norm(audio):
                # Without a stable onset clock, search the newly exposed sounds again.
                progress(.72,'复查被变速声音遮盖的片段')
                pitch = unrestricted(residual,paths,waves,offsets,sizes,lambda f,m:progress(.72+.13*f,m),warnings)
                fit(residual,pitch,events,lambda f,m:progress(.85+.04*f,m))
            pitch=targeted_recall(residual,paths,waves,offsets,sizes,heads,events,lambda f,m:progress(.89,m),warnings)
            fit(residual,pitch,events,lambda f,m:progress(.89,m))
            backends.add('变速搜索 · cuBLAS')
        else:
            warnings.append('未启用 CUDA 变速搜索，常规匹配仍有效。')
    snapshot('局部复查')
    reveal_overlaps(audio, residual, events, paths, sizes, offsets, waves,
                    fit, lambda f,m:progress(.89,m), warnings, snapshot)
    precision_pass(residual,events,lambda f,m: progress(.89,m))
    snapshot('时钟精调')
    joint_prune(audio,residual,events,lambda f,m: progress(.89+.04*f,m))
    if mono_capture:
        revisit_routes(residual,events)
    check_fragments(residual,events)
    snapshot('联合拟合')
    adjust(residual, events, lambda f,m: progress(.93+.04*f,m))
    validate_contribution(audio,residual,events)
    audit_subtraction(audio,residual,events)
    tail_check(residual,events)
    fit_envelopes(residual,events,lambda f,m:progress(.97+.03*f,m))
    audit_subtraction(audio,residual,events)
    snapshot('重新计算分轨')
    simplify(audio,residual,events,lambda f,m:progress(1.,m))
    snapshot('核对同源声音')
    unique = []
    accepted = {}
    for e in sorted(events,key=lambda a: (not a.accepted,-a.score)):
        if not e.score:
            continue
        times = accepted.setdefault(e.path, [])
        if not e.accepted and any(abs(p-e.pos)<SR*.05 for p in times):
            continue
        times.append(e.pos)
        unique.append(e)
    unique.sort(key=lambda a:a.pos)
    if history is not None:
        mapping={id(e):i+1 for i,e in enumerate(unique)}
        for entry in history:
            entry['final_id']=mapping.get(id(events[entry['candidate']-1]))
    return unique, remix(original,unique), len(paths), ' / '.join(sorted(backends))
