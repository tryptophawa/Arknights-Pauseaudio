"""Adaptive speed search on recurring audio buffer boundaries observed in the input."""
from pathlib import Path
import ctypes as ct
import os
import numpy as np
from acoustics import RESOURCES, SR, RATE, DEC, white, mono, resample
from fitting import sample, norm


def phases(events):
    # A capture can change phase during recording, e.g. on a dropped audio buffer.
    starts = np.unique([e.pos for e in events if e.accepted and e.score >= .145 and e.pos>=0])
    if len(starts)<4:
        return []
    hist = np.bincount(starts%1024,minlength=1024)
    modes = []
    for _ in range(3):
        i = int(hist.argmax())
        near = np.arange(i-2,i+3)%1024
        if hist[near].sum() < max(3, .075*len(starts)):
            break
        modes.append(i)
        hist[near] = 0
    if hist.sum() > .65*len(starts):
        return []
    return modes


def load_pitch():
    if os.name!='nt' or not (RESOURCES/'pitch_scan.dll').is_file():
        return None
    try:
        lib = ct.CDLL(str(RESOURCES/'pitch_scan.dll'))
        fun = lib.pitchScan
        fun.restype = ct.c_int
        fun.argtypes = [ct.c_void_p,ct.c_int,ct.c_void_p,ct.c_int,ct.c_int,
                        ct.c_float,ct.c_float,ct.c_float,ct.c_void_p,ct.c_int]
        return fun
    except OSError:
        return None


def pitch_rows(track, positions):
    x = np.pad(track,(0,1025))
    rows = np.lib.stride_tricks.sliding_window_view(x,1024)[positions]
    return np.ascontiguousarray(rows/np.maximum(np.linalg.norm(rows,axis=1,keepdims=True),1e-3),'f')


def fine_rate(reference, query, seed):
    # Interpolate a fixed-length whitened reference at progressively finer rates.
    length = min(6200,len(query),int((len(reference)-2)/(seed+.002)))
    if length < 380:
        return 0.,0.
    u = np.arange(length,dtype='f')
    def bank_score(center, step, width):
        rates = center+np.arange(-width,width+1)*step
        at = rates.astype('f')[:,None]*u
        ix = at.astype(np.int32)
        q = reference[ix] + (at-ix)*(reference[ix+1]-reference[ix])
        cc = (q*query[:length]).sum(1) / (np.sqrt((q*q).sum(1))*norm(query[:length])+1e-12)
        best = cc.argmax()
        return float(rates[best]),float(cc[best])
    speed,score = bank_score(seed,.00015,8)
    if score<.065:
        return speed,score
    return bank_score(speed,.000025,5)


def pitch_candidates(residual, paths, heads, events, progress, warnings):
    modes = phases(events)
    if not modes:
        return []
    scan = load_pitch()
    if not scan:
        warnings.append('未加载显卡变速模块，已保留常规比对。')
        return []
    ids = [i for i,p in enumerate(paths) if not p.parent.name.startswith('voice_')]
    if not ids:
        return []
    bank = np.ascontiguousarray(heads[ids])
    source = mono(residual)
    hits = np.empty(400000,dtype=[('row','i4'),('template','i4'),('step','i4'),('s','f4')])
    ranked = {}
    tracks = {}
    for i,phase in enumerate(modes):
        offset = phase%DEC
        if offset not in tracks:
            tracks[offset] = white(resample(source[offset:],SR,RATE))
        track = tracks[offset]
        starts = np.arange(phase//DEC,len(track)-300,1024//DEC,dtype=np.int64)
        for j in range(0,len(starts),8192):
            pos = starts[j:j+8192]
            progress(.45*(i+j/len(starts))/len(modes),'根据音轨起点搜索 0.8–1.2 倍变速音效')
            rows = pitch_rows(track,pos)
            n = scan(rows.ctypes.data,len(rows),bank.ctypes.data,len(bank),401,.8,.001,.195,
                     hits.ctypes.data,len(hits))
            if n<0 or n>len(hits):
                warnings.append(f'变速搜索未完成，返回值 {n}。常规匹配仍有效。')
                continue
            for row,t,step,score in hits[:n].tolist():
                if abs(step-200)<3:
                    continue
                start = int(pos[row]*DEC+offset)
                key = (start,ids[t])
                if score > ranked.get(key,(0,0))[0]:
                    ranked[key] = (score,.8+step*.001)
    results = []
    # Read each template once even if its onset occurs hundreds of times.
    # The final waveform fit still ranks by confidence, independent of I/O order.
    for n,((at,idx),(score,seed)) in enumerate(sorted(ranked.items(),key=lambda p:p[0][1])):
        if n%100==0:
            progress(.45+.55*n/len(ranked),f'精调变速 {n} / {len(ranked)}')
        t = sample(paths[idx],1.)[1]
        y = tracks[at%DEC][at//DEC:]
        speed,full = fine_rate(t,y,seed)
        if full>.105 and full*np.sqrt(min(len(t),len(y),6200))>6.6:
            results.append((paths[idx],at,score,round(speed,7)))
    return results


def unrestricted(residual, paths, waves, offsets, sizes, progress, warnings):
    """Search templates at every possible audio position, even without a stable clock.

    Use 3 kHz to generate inexpensive proposals and 12 kHz for time/rate refinement.
    """
    scan = load_pitch()
    if not scan:
        return []
    ids = [i for i,p in enumerate(paths) if not p.parent.name.startswith('voice_')]
    if not ids:
        return []
    z = white(resample(mono(residual),SR,RATE))
    low = resample(z,RATE,3000)
    # Each window begins at an arbitrary sample; pad both ends for clipped sounds.
    low = np.pad(low,(300,1025))
    template = resample(waves[ids].T,RATE,3000).T
    template = np.ascontiguousarray(np.pad(template,((0,0),(0,512))),'f')
    positions = np.arange(len(low)-1025,dtype='i4')
    power = np.cumsum(np.r_[0,low*low],dtype='d')
    positions = positions[power[positions+1024]-power[positions]>.02]
    hits = np.empty(400000,dtype=[('row','i4'),('template','i4'),('step','i4'),('s','f4')])
    ranked = {}
    for j in range(0,len(positions),30000):
        progress(.7*j/len(positions),'搜索时间不规则的变速音效')
        pos = positions[j:j+30000]
        rows = pitch_rows(low,pos)
        n = scan(rows.ctypes.data,len(rows),template.ctypes.data,len(template),101,.8,.004,.24,
                 hits.ctypes.data,len(hits))
        if n<0 or n>len(hits):
            warnings.append(f'全时段变速搜索返回 {n}，该段仅保留其他匹配。')
            continue
        for row,t,step,score in hits[:n].tolist():
            if step==50:
                continue
            start = (int(pos[row])-300)*4
            # The time bin spans 20 ms at 12 kHz. Keep distinct pitches
            # from that bin until the full waveforms can be compared.
            key = (start//240,ids[t],step)
            if score > ranked.get(key,(0,))[0]:
                ranked[key] = (score,.8+step*.004,start)
    candidates = []
    padded = np.pad(z,(1400,6000))
    local_modes={}
    for j,((bucket,idx,step),(score,seed,start)) in enumerate(sorted(ranked.items(),key=lambda p:-p[1][0])):
        prior=local_modes.setdefault((bucket,idx),[])
        if any(abs(step-k)<2 for k in prior) or len(prior)>=3:
            continue
        prior.append(step)
        if j%100==0:
            progress(.7+.3*j/len(ranked),f'复核不规则变速 {j} / {len(ranked)}')
        size = min(int(sizes[idx]),4096)
        t = waves[idx,:size]
        ref = np.arange(size)
        b = padded[start+1384:start+1400+5200]
        best,rate,shift = .0,seed,0
        u = np.arange(min(5000,int((size-1)/(seed+.005))))
        for delta,window in ((.00035,9),(.00005,4)):
            for ratio in rate+np.arange(-window,window+1)*delta:
                x = np.interp(u*ratio,ref,t).astype('f')
                cc = np.correlate(b[:len(u)+32],x,'valid')
                k = int(np.argmax(cc))
                v = float(cc[k]/(norm(x)*norm(b[k:k+len(u)])))
                if v>best:
                    best,rate,shift=v,float(ratio),k-16
            if best<.12:
                break
        if best>.135 and abs(rate-1)>.001:
            at=round((start+shift-offsets[idx]/rate)*DEC)
            candidates.append((paths[idx],at,best,round(rate,7)))
    return candidates


def _attack_strength(x, width=48):
    """Change in energy from the preceding 4 ms to the following 4 ms."""
    energy = np.pad(x*x, ((0, 0), (width+1, width)))
    cumulative = np.cumsum(energy, axis=1, dtype=np.float64)
    return (cumulative[:, 2*width:-1] - 2*cumulative[:, width:-1-width]
            + cumulative[:, :-1-2*width])


def _attack_times(z):
    """Keep local peaks in each block so loud passages cannot crowd out quiet ones."""
    from scipy.signal import find_peaks
    width = 2*RATE
    times = []
    for at in range(0, len(z), width):
        lo = max(0, at-640)
        strength = _attack_strength(z[None, lo:at+width+640])[0]
        peaks = find_peaks(strength, distance=600, height=1.e-5)[0]
        peaks = peaks[(peaks+lo >= at) & (peaks+lo < at+width)]
        if len(peaks):
            times.extend(lo+peaks[np.argsort(strength[peaks])[-5:]])
    return np.sort(np.asarray(times, dtype=np.int64))


def _attack_refine(z, wave, size, mark, position, seed):
    """Fit fractional lag and pitch around a transient with usable samples on either side."""
    span = seed+.004
    left = min(1850, int(mark/span), position)
    right = min(3100, int((size-mark-1)/span), len(z)-position)
    if left+right < 195:
        return None
    u = np.arange(-left, right, dtype='f')
    b = z[position-left:position+right]
    denom = norm(b)
    ref = np.arange(size)
    best, speed, lag = 0., seed, 0.
    for dv, dl, radius in ((.0004, 1., 8), (.00008, .25, 5), (.000025, .0625, 3)):
        speeds = np.clip(speed + np.arange(-radius, radius+1)*dv, .8, 1.2)
        shifts = lag + np.arange(-2, 3)*dl
        indices = mark+(u[None,None,:]-shifts[None,:,None])*speeds[:,None,None]
        x = np.interp(indices, ref, wave[:size], left=0, right=0).astype('f')
        cc = np.einsum('ijk,k->ij', x, b)
        cc /= np.sqrt(np.einsum('ijk,ijk->ij', x, x))*denom+1.e-10
        i, j = np.unravel_index(cc.argmax(), cc.shape)
        if cc[i,j] > best:
            best, speed, lag = float(cc[i,j]), float(speeds[i]), float(shifts[j])
        if best < .11 or best*np.sqrt(len(b)) < 5.:
            return None
    if best < .16 or best*np.sqrt(len(b)) < 7.:
        return None
    # Sharp unrelated clicks can line up at one sample. Require agreement outside
    # that transient as well, scaling the exclusion window down for short clips.
    keep = abs(u) > min(140, len(u)//6)
    other = np.interp(mark+(u[keep]-lag)*speed, ref, wave[:size], left=0, right=0)
    tail = b[keep]
    support = np.dot(other, tail)/(norm(other)*norm(tail))
    if support < max(.105, 4.8/np.sqrt(len(tail))):
        return None
    return best, round(speed, 7), lag


def targeted_recall(residual, paths, waves, offsets, sizes, heads, events, progress, warnings):
    """Recover masked attacks from a later residual without another dense time search.

    Search at 12 kHz, including content above the 3 kHz coarse search's passband.
    A rise inside a clip can serve as the anchor even when its beginning is missing.
    Return proposals for the usual waveform fit, without modifying the residual.
    """
    scan = load_pitch()
    ids = [i for i,p in enumerate(paths) if not p.parent.name.startswith('voice_')]
    if not scan or not ids or len(residual) < 720:
        return []
    progress(0., '查找剩余声音中的瞬态')
    z = white(resample(mono(residual), SR, RATE))
    times = _attack_times(z)
    if not len(times):
        return []
    # Use a landmark in the high-energy section, not the start of the sound
    # file. Build in chunks to bound temporary memory for large template banks.
    marks = np.empty(len(ids), dtype=np.int32)
    bank = np.empty((len(ids), 1536), dtype='f')
    for i in range(0, len(ids), 512):
        group = ids[i:i+512]
        block = waves[group]
        rise = _attack_strength(block[:, :1536])
        mark = rise.argmax(1)
        marks[i:i+len(group)] = mark
        bank[i:i+len(group)] = block[np.arange(len(group))[:,None], mark[:,None]+np.arange(1536)]
    known = {}
    for e in events:
        if e.accepted:
            known.setdefault(e.path, []).append((e.pos,e.speed))
    hits = np.empty(250000, dtype=[('row','i4'),('template','i4'),('step','i4'),('s','f4')])
    candidates = []
    for first in range(0, len(times), 256):
        group = times[first:first+256]
        pos = (group[:,None]+np.arange(-13,14)).ravel()
        pos = pos[(pos>=0) & (pos<len(z))]
        progress(first/len(times), '在局部片段中复查被遮盖的音效')
        rows = pitch_rows(z, pos)
        for floor in (.275, .35, .45):
            n = scan(rows.ctypes.data, len(rows), bank.ctypes.data, len(bank),
                     201, .8, .002, floor, hits.ctypes.data, len(hits))
            if n <= len(hits):
                break
        if n < 0 or n > len(hits):
            warnings.append(f'局部变速复查返回 {n}，已保留其他搜索结果。')
            continue
        seen = set()
        for rank, row in enumerate(hits[:n][np.argsort(-hits['s'][:n])]):
            if rank % 128 == 0:
                progress((first+rank*len(group)/n)/len(times), '核对局部速度和起点')
            t = int(row['template'])
            idx, mark, p = ids[t], int(marks[t]), int(pos[row['row']])
            key = (t, (p+32)//64, int(row['step'])//6)
            if key in seen:
                continue
            seen.add(key)
            seed = .8+.002*int(row['step'])
            origin = mark+int(offsets[idx])
            approx = (p-origin/seed)*DEC
            if any(abs(approx-a)<16 and abs(seed-v)<.002 for a,v in known.get(paths[idx], ())):
                continue
            fit = _attack_refine(z, waves[idx], int(sizes[idx]), mark, p, seed)
            if fit:
                score, speed, lag = fit
                at = round((p+lag-origin/speed)*DEC)
                if not any(abs(at-a)<8 and abs(speed-v)<.001 for a,v in known.get(paths[idx], ())):
                    candidates.append((paths[idx], at, score, speed))
    progress(1., '局部复查完成')
    return candidates
