"""Check candidates against the changing residual. Amplitudes are estimated, not isolated ground truth."""
from functools import lru_cache
from dataclasses import dataclass

import numpy as np
from scipy import fft, signal
from scipy.linalg import solveh_banded
from acoustics import DEC, SR, RATE, white, resample, mono, decode
from precision import adjust_clock, play
from clock_fit import fit_clock
from gain_fit import dominant_gains
from channel_mix import fold, estimate_left


@lru_cache(maxsize=640)
def sample(path, speed):
    data = decode(path) if speed==1. else resample(sample(path,1.)[0],SR,SR,speed)
    return data, white(resample(mono(data), SR, RATE))


@lru_cache(maxsize=768)
def warped(path,speed,delay,bend):
    return play(sample(path,1.)[0],speed,delay,bend)


def norm(x):
    return float(np.sqrt(np.sum(x*x))) + 1e-12


def refine(source, x, at):
    # Small lag search at 48 kHz. High-pass the signals for more robust time lock.
    radius = 7
    lo, hi = max(0, radius-at), min(len(x), len(source)-at-radius)
    if hi-lo < 720:
        return at
    a = mono(x[lo:hi])
    b = mono(source[at+lo-radius:at+hi+radius])
    d = np.correlate(b[1:]-0.96*b[:-1], a[1:]-0.96*a[:-1], 'valid')
    return at + int(np.argmax(d)) - radius


def clock_fit(source, path, speed, at, x):
    """A rounded playback rate can remove a slow phase slip on long notes.

    Evaluate the alternative on the actual recording. Keep it only if the
    high-frequency waveform agrees better over the full usable duration.
    """
    rounded = round(speed,2)
    if speed==rounded or abs(rounded-speed)>.00035:
        return speed,at
    other = sample(path,rounded)[0]
    length = min(len(x),len(other),len(source)-at-12)
    if at<12 or length<1000:
        return speed,at
    b = mono(source[at-12:at+length+12])
    b = b[1:]-.95*b[:-1]
    def corr(wave):
        a = mono(wave[:length])
        a = a[1:]-.95*a[:-1]
        z = np.correlate(b,a,'valid')
        return float(z.max()/norm(a)),int(z.argmax())-12
    old,_ = corr(x)
    new,shift = corr(other)
    if new>old*1.015 and new>0.:
        return rounded,at+shift
    return speed,at


WINDOW = np.hanning(1024).astype('f')[:, None]
GAIN_LOWPASS = signal.butter(6,4000,fs=SR,output='sos')


def spectrum(a):
    # Non-overlapping frames with tapered edges. No waveform synthesis from STFT.
    if len(a) < len(WINDOW):
        a = np.pad(a, ((0, len(WINDOW)-len(a)), (0, 0)))
    a = a[:len(a)//1024*1024].reshape(-1, 1024, a.shape[1])
    return np.asfortranarray(fft.rfft(a*WINDOW, axis=1)[:, 1:260].reshape(-1, a.shape[-1]))


def amplitudes(x, y):
    """Robust per-channel fit. Reject bins dominated by unrelated sounds."""
    a, b = spectrum(x), spectrum(y)
    xx, yy = abs(a)**2, abs(b)**2
    xy = (a.conj()*b).real
    # Make each channel's template explicit even for a mono sample.
    xx = np.broadcast_to(xx, xy.shape)
    g = (xy.sum(0) / (xx.sum(0) + 1e-10)).clip(0., 20.)
    floor = yy.mean(0)*0.0003 + 1e-10
    for i in range(4):
        noise = np.maximum(yy - (2*xy - xx*g)*g, 0)
        w = 1 / (np.sqrt(noise + floor) + 1e-8)
        g = ((w*xy).sum(0) / ((w*xx).sum(0)+1e-10)).clip(0., 20.)
    # Measure how much of the reference is present, including its less prominent regions.
    floor = xx.mean(0)*0.05 + 1e-10
    w = 1 / np.sqrt(xx + floor)
    ab = (w*xy).sum(0)
    aa = (w*xx).sum(0)
    bb = (w*yy).sum(0)
    rho = float(ab.sum()/max(1e-10, np.sqrt((aa*bb).clip(0)).sum()))
    return g, rho


@dataclass
class Event:
    path: object
    pos: int
    speed: float
    score: float
    gains: np.ndarray
    accepted: bool
    anchor: float
    full: float
    raw: float
    envelope: list | None = None
    delay: float = 0.
    bend: float = 0.
    precise: bool = False
    stop: int | None = None
    reason: str = ''
    checked: bool = False
    fold_left: float | None = None
    initial_speed: float | None = None

    def clip(self, n):
        x = warped(self.path,self.speed,self.delay,self.bend) if self.precise else sample(self.path,self.speed)[0]
        lo, hi = max(0, self.pos), min(n, self.pos+len(x))
        if self.stop is not None:
            hi = min(hi,self.stop)
        return slice(lo,hi), fold(x[lo-self.pos:hi-self.pos], self.fold_left)

    def waveform(self, x):
        stem = x*self.gains
        if self.envelope:
            pos,gain = zip(*self.envelope)
            stem *= np.interp(np.arange(len(x)),pos,gain).astype('f')[:,None]
        return stem


def remix(audio, events):
    """Rebase the residual on the original samples, including all parameter edits."""
    residual=audio.copy()
    for e in events:
        if e.accepted:
            sl,x=e.clip(len(audio))
            residual[sl]-=e.waveform(x)
    return residual


def check_drift(residual,events,progress):
    """Compare a stopped/steady sound and one with a gradually changing rate."""
    active=sorted((e for e in events if e.accepted and e.pos>=0 and not e.checked),
                  key=lambda e:-e.score)
    for i,e in enumerate(active):
        if i%48==0:
            progress(i/len(active),'区分变调和中途停止')
        e.checked=True
        sl,x=e.clip(len(residual))
        old=x*e.gains
        if e.score<.18 or (not e.stop and (e.score>.90 or norm(residual[sl])<.10*norm(old))):
            continue
        base=fold(sample(e.path,1.)[0],e.fold_left)
        if not 3200<len(base)<=3*SR:
            continue
        y=residual[e.pos:e.pos+round(len(base)/e.speed)+64].copy()
        y[:len(old)]+=old
        found=fit_clock(base,y,e.speed)
        if not found:
            continue
        v,d,a=found
        if abs(a)*len(base)**2/SR<.55:
            continue
        shift=round(d)
        pos=e.pos+shift
        if pos<0:
            continue
        v2=v+2*shift*a/SR
        d2=(v*(d-shift)-shift*shift*a/SR)/v2
        new=fold(warped(e.path,v2,d2,a)[:len(residual)-pos],e.fold_left)
        ss=slice(pos,pos+len(new))
        rem=residual[sl]
        rem+=old
        g,rho=amplitudes(new,residual[ss])
        stem=new*g
        gain=np.sum(stem*(2*residual[ss]-stem))-np.sum(old*(2*rem-old))
        if rho>.08 and gain>.006*norm(old)**2:
            e.pos,e.speed,e.delay,e.bend,e.precise,e.gains=pos,v2,d2,a,True,g
            e.stop=None
            residual[ss]-=stem
        else:
            rem-=old


def precision_pass(residual,events,progress):
    check_drift(residual,events,progress)
    active=[e for e in events if e.accepted and not e.precise and e.pos>=0]
    for i,e in enumerate(active):
        if i%40==0:
            progress(i/len(active),f'核对起点和尾音漂移 {i} / {len(active)}')
        sl,x=e.clip(len(residual))
        old=x*e.gains
        rem=residual[sl]
        if norm(rem)<.035*norm(old):
            continue
        y=rem+old
        base=fold(sample(e.path,1.)[0],e.fold_left)
        adjusted=adjust_clock(base,x,y,e.speed)
        if adjusted is None:
            if e.speed==1.:
                continue
            adjusted=(e.speed,0.,0.)
        v,d,a=adjusted
        if not .75<v<1.25 or abs(d)>50:
            continue
        shift=round(d)
        v2=v+2*shift*a/SR
        d2=(v*(d-shift)-shift*shift*a/SR)/v2
        if abs(v2-1.)<1e-8 and abs(d2)<1e-4 and not a and not shift and e.speed==1.:
            continue
        new_at=e.pos+shift
        if new_at<0:
            continue
        new=fold(warped(e.path,v2,d2,a),e.fold_left)
        ss=slice(new_at,min(new_at+len(new),len(residual),e.stop or len(residual)))
        new=new[:ss.stop-ss.start]
        if len(new)<960:
            continue
        # Compare old and new explanations with the same untouched background.
        rem+=old
        g,_=amplitudes(new,residual[ss])
        stem=new*g
        gain=float(np.sum(stem*(2*residual[ss]-stem))-np.sum(old*(2*rem-old)))
        if gain>.00002*norm(old)**2:
            e.pos,e.speed,e.delay,e.bend,e.precise,e.gains=new_at,v2,d2,a,True,g
            residual[ss]-=stem
        else:
            rem-=old


def prefix_length(a,b):
    """Locate sustained loss of coherence, e.g. a sampler stopped mid-effect.

    Fit the start gain using correlated 10 ms frames. Require evidence for
    both the prefix and the removal of the tail before shortening a stem.
    """
    n=min(len(a),len(b))
    hop=480
    if n<8*hop:
        return n
    x,y=mono(a[:n]),mono(b[:n])
    x=x[1:]-.91*x[:-1]
    y=y[1:]-.91*y[:-1]
    nb=len(x)//hop
    def frames(z):
        return z[:nb*hop].reshape(nb,hop).sum(axis=1)
    xy,xx,yy=frames(x*y),frames(x*x),frames(y*y)
    cor=xy/np.sqrt(np.maximum(1.e-18,xx*yy))
    keep=(cor>.32)&(xx>xx.max()*.001)
    if keep.sum()<3 or np.where(keep)[0][0]>max(8,nb//4):
        return n
    g=np.median(xy[keep]/xx[keep])
    if g<=0:
        return n
    # Winsorize comparisons with unrelated high-energy events.
    support=(2*(xy/g)-xx).clip(-1.7*xx,2*xx)
    stop=int(np.argmax(np.cumsum(support)))+1
    if stop<3 or stop>nb-3:
        return n
    if xx[stop:].sum()<.006*xx.sum() or np.sum(support[stop:])>-.54*xx[stop:].sum():
        return n
    if np.sum(xy[stop:])>.13*g*xx[stop:].sum() or np.mean(cor[stop:])>.12:
        return n
    lo=max(0,(stop-2)*hop)
    hi=min(n-1,(stop+2)*hop)
    score=x[lo:hi]*(2*y[lo:hi]-g*x[lo:hi])
    cut=lo+1+int(np.argmax(np.cumsum(score)))
    return cut if cut>1200 else n


def fit(residual, candidates, events, progress, *, mono_capture=False):
    # If an effect triggered repeatedly, its side lobes disappear after subtracting
    # the first hit, but actual later hits remain. Avoid counting a peak twice.
    seen, verified = {}, {}
    for e in events:
        if e.accepted:
            verified.setdefault(e.path, []).append(e)
    def contribution(c):
        path,pos,peak,speed=c
        if speed!=1. or peak<.14:
            return peak*.0001
        # Shared attacks can score higher on a short anchor. Let the
        # candidate that explains more of the recording go first.
        x=sample(path,1.)[0]
        at=refine(residual,x,pos)
        lo,hi=max(at,0),min(at+len(x),len(residual))
        if hi<=lo:
            return 0.
        a=x[lo-at:hi-at]
        if mono_capture:
            # Compete on the same signal layout. Multiplying a one-channel
            # template by a two-column target before normalizing would give
            # it a spurious sqrt(2) advantage over a stereo alternative.
            target=residual[lo:hi,:1]
            if a.shape[1]==2:
                a=fold(a,estimate_left(a,target))
            return float(np.sum(a*target))/norm(a)
        return float(np.sum(a*residual[lo:hi]))/norm(a)
    by_score = sorted(candidates, key=contribution, reverse=True)
    for i,(path, pos, peak, speed) in enumerate(by_score):
        if i%100 == 0:
            progress(i/len(by_score), f'复核重叠声音 {i} / {len(by_score)}')
        close = [t for t in verified.get(path, ()) if abs(t.pos-pos) < 240]
        if any(abs(t.speed-speed)<.001 and abs(t.pos-pos)<8 for t in close):
            continue
        pts = seen.setdefault((path,speed), [])
        if any(abs(p-pos) < (16 if close else 384) for p in pts):
            continue
        pts.append(pos)
        initial_speed=speed
        x, wx = sample(path,speed)
        at = refine(residual,x,pos)
        if speed!=1. and peak > .28:
            speed,at = clock_fit(residual,path,speed,at,x)
            x,wx = sample(path,speed)
        lo, hi = max(at,0), min(at+len(x),len(residual))
        if hi-lo < 960 or hi-lo < min(len(x)*.3, SR*.22):
            continue
        a, b = x[lo-at:hi-at], residual[lo:hi]
        if norm(b) < 0.00005*np.sqrt(len(b)):
            continue
        stop=None
        if peak>.17 and speed==1.:
            end=prefix_length(a,b)
            if end<len(a):
                stop=lo+end
                a,b=a[:end],b[:end]
        # Validate across the full effect, not only its loudest third of a second.
        q = white(resample(mono(b), SR, RATE))
        t = wx[(lo-at)//DEC:][:len(q)]
        q = q[:len(t)]
        full = float(np.dot(q, t)/(norm(q)*norm(t)))
        strength = full*np.sqrt(len(t))
        if strength < 4.2 and full < .085:
            continue
        left=None
        if mono_capture and a.shape[1]==2:
            left=estimate_left(a,b)
            a=fold(a,left)
        g, rho = amplitudes(a,b)
        if np.max(g) < 0.00001:
            continue
        stem = a*g
        if close:
            # Never explain a leftover copy twice. Distinct speeds can share
            # a start if both waveforms have independent support.
            if not separate_arrival(close,stem,b,lo,len(residual)):
                continue
        projection = float(np.sum(stem*b)/(norm(stem)*norm(b)))
        fit_ratio = float(np.sum(stem*b)/max(1e-10,np.sum(stem*stem)))
        if (fit_ratio < .53 and not (full>.60 and rho>.42 and projection>.19)) or norm(stem) < .00004*np.sqrt(len(a)):
            continue
        score = min(1., max(0., .23*peak + .47*full + .30*projection))
        good = (strength >= 7.5 and full >= .065 and projection > .029 and rho > .014
                and (score >= .117 or strength > 14)) or (
                full > .23 and projection > .18 and rho > .05)
        if not good and not (score > .09 and strength > 5.2 and projection > .015):
            continue
        if good:
            b -= stem
        event=Event(path, at, speed, score, g, bool(good), peak, full, projection,
                    stop=stop,fold_left=left,initial_speed=initial_speed)
        if good:
            verified.setdefault(path, []).append(event)
        events.append(event)


def separate_arrival(neighbours,stem,remaining,start,n):
    """Require independent waveform evidence beyond the initial transient."""
    if len(stem)<1920:
        return False
    basis=[]
    for e in neighbours:
        sl,x=e.clip(n)
        lo,hi=max(sl.start,start),min(sl.stop,start+len(stem))
        if hi-lo<960:
            return False
        v=np.zeros_like(stem)
        v[lo-start:hi-start]=e.waveform(x)[lo-sl.start:hi-sl.start]
        for other in basis:
            v-=other*np.sum(other*v)
        magnitude=norm(v)
        if magnitude>1.e-8:
            basis.append(v/magnitude)
    # Remove the space spanned by previous arrivals from both signals.
    # Only evidence that a new arrival contributes beyond those voices
    # counts; the previous trigger may be loud and highly correlated.
    fresh=stem.copy()
    remaining=remaining.copy()
    for v in basis:
        fresh-=v*np.sum(fresh*v)
        remaining-=v*np.sum(remaining*v)
    if norm(fresh)<.1*norm(stem):
        return False
    stem=fresh
    # Split by energy, so long releases cannot substitute for an attack
    # and heavily front-loaded sounds still have a useful second test.
    power=np.cumsum(np.einsum('ij,ij->i',stem,stem),dtype='d')
    boundary=int(np.searchsorted(power,.5*power[-1]))
    if boundary<96 or boundary>len(stem)-96:
        return False
    for part in (slice(None,boundary),slice(boundary,None)):
        s=stem[part]
        if np.sum(s*(2*remaining[part]-s)) <= 0:
            return False
    return True


def revisit_routes(residual,events):
    """Remove neighbouring voices before rechecking the physical channel mix."""
    for e in events:
        if e.fold_left is None or not e.accepted or e.envelope:
            continue
        sl,x=e.clip(len(residual))
        raw=warped(e.path,e.speed,e.delay,e.bend) if e.precise else sample(e.path,e.speed)[0]
        raw=raw[sl.start-e.pos:sl.stop-e.pos]
        err=residual[sl]
        y=err+x*e.gains
        ratio=estimate_left(raw,y)
        if abs(ratio-e.fold_left)<1.e-5:
            continue
        alt=fold(raw,ratio)
        g,_=amplitudes(alt,y)
        candidate=y-alt*g
        if norm(candidate)<norm(err):
            e.fold_left=ratio
            e.gains=g
            err[:]=candidate


def clear_after_subtraction(e, residual, stem_norm):
    # A quiet, full-length match can be obvious once the louder stems are gone.
    # Require independent waveform support, not just a small absolute residual.
    return (not e.stop and e.full > .48 and e.raw > .50 and
            stem_norm > .00004*np.sqrt(len(residual)) and norm(residual) < .45*stem_norm)


def joint_prune(audio, residual, events, progress):
    """Compare competing templates via local two-channel Gram matrices.

    Use the joint solution to detect shared material / spurious weak hits.
    A robust fit is retained when unrelated, unmodelled audio dominates.
    """
    hits = sorted((e for e in events if e.accepted), key=lambda e:e.pos)
    if not hits:
        return
    clips = [e.clip(len(audio))[0] for e in hits]
    for start in range(0, len(hits), 60):
        progress(start/len(hits), '重新检查相似模板和微弱残留')
        stop = min(start+60, len(hits))
        begin = clips[start].start
        end = max(s.stop for s in clips[start:stop])
        group = [i for i,s in enumerate(clips) if s.stop>begin and s.start<end]
        size = len(group)
        mat = np.zeros((2,size,size), dtype='d')
        rhs = np.zeros((2,size), dtype='d')
        signals = []
        for j,key in enumerate(group):
            sl,x = hits[key].clip(len(audio))
            x = np.asfortranarray(x)
            signals.append(x)
            rhs[:,j] = np.sum(x*audio[sl],axis=0,dtype='d')
            for m in range(j,-1,-1):
                other = clips[group[m]]
                length = min(other.stop,sl.stop)-sl.start
                if length <= 0:
                    continue
                k = sl.start-other.start
                mat[:,m,j] = mat[:,j,m] = np.sum(x[:length]*signals[m][k:k+length],axis=0,dtype='d')
        energy = np.diagonal(mat,axis1=1,axis2=2).copy()
        mat[:,np.arange(size),np.arange(size)] += energy*.00001 + 1e-10
        coeff = np.linalg.solve(mat,rhs[...,None])[...,0]
        if coeff.min()<0 or coeff.max()>20:
            coeff=coeff.clip(0,20)
            # Projected coordinate descent on the Gram system. A clipped
            # unconstrained solution alone biases overlapping templates.
            for _ in range(10):
                prev=coeff.copy()
                for j in range(size):
                    delta=rhs[:,j]-(mat[:,j]*coeff).sum(1)
                    coeff[:,j]=(coeff[:,j]+delta/mat[:,j,j]).clip(0,20)
                if abs(coeff-prev).max()<1.e-7:
                    break
        coeff=coeff.T
        for j,key in enumerate(group):
            if key<start or key>=stop:
                continue
            ev = hits[key]
            sl,x = clips[key],signals[j]
            approx = float(np.sqrt(np.sum(coeff[j]**2*energy[:,j])))
            observed = norm(audio[sl])
            old = norm(x*ev.gains)
            # Relative to the original mixture, so quiet recordings stay usable.
            stable = .70*old <= approx <= 1.3*old and clear_after_subtraction(ev,residual[sl],old)
            if not stable and (approx < .012*observed and (old < .04*observed or approx < .10*old)
                               or old < .005*observed):
                residual[sl] += x*ev.gains
                ev.accepted = False
                ev.score = 0.
                ev.reason='联合拟合后缺少独立贡献'
            elif norm(residual[sl]) < .3*observed:
                residual[sl] += x*(ev.gains-coeff[j])
                ev.gains = coeff[j].astype('f')


def adjust(residual, events, progress):
    # Coordinate descent on overlapping channel gains with the latest estimates.
    hits = [e for e in events if e.accepted]
    for i,e in enumerate(reversed(hits)):
        if i % 50 == 0:
            progress(i/len(hits), f'联合调整左右声道 {i} / {len(hits)}')
        sl,x = e.clip(len(residual))
        b = residual[sl]
        b += x*e.gains
        g,_ = amplitudes(x,b)
        if ((np.sum((x*g)*b) > .5*np.sum((x*g)**2) or (e.full>.60 and e.raw>.19)) and np.max(g) >= .00001
                and norm(x*g) >= .000025*np.sqrt(len(x))):
            e.gains = g
            b -= x*g
        else:
            e.accepted = False
            e.reason='重新估计后没有足够的独立信号'


def validate_contribution(audio,residual,events):
    """Test for a leftover copy of an earlier fit before allowing a retrigger."""
    for e in events:
        if not e.accepted:
            continue
        sl,x=e.clip(len(audio))
        b=residual[sl]
        stem=x*e.gains
        n=norm(stem)
        observed=norm(audio[sl])
        if e.stop and n<.20*observed and len(x)<.23*len(sample(e.path,1.)[0]):
            if any(t is not e and t.accepted and abs(t.pos-e.pos)<48 and
                   t.score>e.score+.17 for t in events):
                b+=stem
                e.accepted=False
                e.reason='同一起点另有更强匹配，短片段证据不足'
                continue
        if max(e.gains)>2 and norm(b)>n and e.score<.52:
            b+=stem
            e.accepted=False
            e.reason='放大后仍只解释局部，可能是共享素材'
            continue
        weak=n<.045*observed or (e.stop and len(x)<.025*len(sample(e.path,1.)[0]))
        if weak:
            same=any(t is not e and t.accepted and t.path==e.path and
                     t.pos<sl.stop and t.clip(len(audio))[0].stop>sl.start for t in events)
            if ((n<.005*observed and not clear_after_subtraction(e,b,n)) or (n<.02*observed and
                    ((norm(b)>.8*n and e.score<.22) or (norm(b)>2.8*n and e.score<.36)))
                or (same and e.stop and len(x)<.09*len(sample(e.path,1.)[0]))):
                b+=stem
                e.accepted=False
                e.reason='与已匹配声音重叠，剩余证据不足'
                continue
        if .012*n<norm(b)<.41*n:
            g=dominant_gains(x,b+stem,e.gains)
            b+=x*(e.gains-g)
            e.gains=g


def tail_check(residual,events):
    """Revisit cuts after removing the interference that hid the stop."""
    for e in events:
        if not e.accepted or e.stop:
            continue
        sl,x=e.clip(len(residual))
        old=x*e.gains
        b=residual[sl]
        if len(old)<4200 or norm(b)<.06*norm(old):
            continue
        y=b+old
        cut=prefix_length(old,y)
        if cut==len(old):
            # A formerly bright sound may have a soft, low-frequency tail
            # below the pre-emphasis threshold. Check that part at full band.
            benefit=np.einsum('ij,ij->i',old,2*y-old)
            last=np.argmax(np.cumsum(benefit,dtype='d'))+1
            if last<len(old)-600 and norm(old[last:])>.045*norm(old):
                cut=int(last)
        if cut==len(old) or cut<.06*len(old):
            continue
        tail=old[cut:]
        if (norm(y[cut:])<.38*norm(tail) and
                norm(y[:cut]-old[:cut])<.25*norm(old[:cut])):
            e.stop=sl.start+cut
            b[cut:]+=tail


def check_fragments(residual,events):
    """Competing effects can contain the same attack printed into two files."""
    live=[e for e in events if e.accepted]
    for e in live:
        if not e.stop or not e.accepted:
            continue
        sl,x=e.clip(len(residual))
        fraction=len(x)/len(sample(e.path,1.)[0])
        if fraction>.50:
            continue
        stem=x*e.gains
        for t in live:
            if t is e or not t.accepted or t.path==e.path or abs(t.pos-e.pos)>.09*SR:
                continue
            ss,z=t.clip(len(residual))
            lo,hi=max(sl.start,ss.start),min(sl.stop,ss.stop)
            if hi-lo<1024:
                continue
            other=z[lo-ss.start:hi-ss.start]*t.gains
            sub=stem[lo-sl.start:hi-sl.start]
            related=float(np.sum(other*sub))/(norm(other)*norm(stem))
            shared=(related>.985 and not t.stop and abs(t.pos-e.pos)<48 and t.score>=e.score)
            if shared or (norm(stem)<.40*norm(other) and (related>.72 or (fraction<.05 and related>.22))):
                residual[sl]+=stem
                e.accepted=False
                e.reason='片段与另一条连续发声共享波形'
                break


def gain_curve(x,y):
    """Piecewise linear multiplier, regularised in curvature and absolute level.

    Fit interleaved partitions independently. Reject a change if it cannot
    predict held-out frames or it explains just a few unrelated transients.
    """
    n=len(x)
    hop=min(1104,max(224,n//38))
    t=np.arange(n)
    k=t//hop
    f=(t%hop)/hop
    size=int(k[-1]+2)
    xx=np.einsum('ij,ij->i',x,x)
    xy=np.einsum('ij,ij->i',x,y)
    reg=xx.sum()/size+1.e-14
    mask=(t//96)%2
    def fit(w):
        def sums(a):
            return np.bincount(k,w*a,minlength=size-1)
        mat=np.zeros((3,size))
        mat[0,:-1]=sums(xx*(1-f)**2)
        mat[0,1:]+=sums(xx*f*f)
        mat[1,:-1]=sums(xx*f*(1-f))
        rhs=np.r_[sums(xy*(1-f)),0.]
        rhs[1:]+=sums(xy*f)
        smooth=.025*reg
        mat[0]+=.002*reg
        mat[0,:-2]+=smooth
        mat[0,1:-1]+=4*smooth
        mat[0,2:]+=smooth
        mat[1,:-2]-=2*smooth
        mat[1,1:-1]-=2*smooth
        mat[2,:-2]+=smooth
        return solveh_banded(mat,rhs,lower=True,check_finite=False).clip(-1.,5.)
    nodes=np.arange(size)*hop
    halves=[]
    for part in (0,1):
        w=mask==part
        g=fit(w)
        d=np.interp(t,nodes,g)
        valid=np.sum((d*(2*xy-d*xx))[~w])
        if valid<.005*xx.sum():
            return None
        halves.append(g)
    d=np.interp(t,nodes,halves[0]-halves[1])
    g=(halves[0]+halves[1])*.5
    v=np.interp(t,nodes,g)
    if np.sum(xx*d*d)>.4*np.sum(xx*v*v):
        return None
    return [[int(u),float(1.+q)] for u,q in zip(nodes,g)]


def fit_envelopes(residual, events, progress):
    """Accept a smooth gain curve only when it also improves held-out subframes."""
    for i,e in enumerate(events):
        if i%60==0:
            progress(i/max(len(events),1),'核对被压低和提前结束的尾音')
        if not e.accepted:
            continue
        sl,x = e.clip(len(residual))
        if len(x)<2400:
            continue
        old = x*e.gains
        err = residual[sl]
        if norm(err) < .045*norm(old):
            continue
        curve=gain_curve(old,err)
        if curve:
            # Perceptual encoders often remove high frequencies. A true gain
            # change should also be supported in the lower part of the spectrum.
            u,g=zip(*curve)
            delta=(np.interp(np.arange(len(x)),u,g)-1.).astype('f')
            change=old*delta[:,None]
            # Don't spend a gain curve on a small, poorly explained part of
            # a much louder unknown sound. It must predict the residual.
            if norm(err)>.70*norm(old) and np.sum(change*(2*err-change))<.12*norm(err)**2:
                continue
            def smooth(a):
                return signal.sosfilt(GAIN_LOWPASS,a,axis=0)
            low=smooth(change)
            if np.sum(low*(2*smooth(err)-low))<=0 or (e.full>.60 and e.raw<.5):
                continue
            e.envelope=curve
            # Re-estimate left/right balance after the common envelope is
            # known. A loud passage no longer dominates the pan estimate.
            shaped=x*(1.+delta[:,None])
            g,_=amplitudes(shaped,err+old)
            if (np.all(abs(g-e.gains)<=.18*np.maximum(1.e-7,e.gains))
                    and norm(err+old-shaped*g)<=1.025*norm(err-change)):
                e.gains=g
            err+=old-e.waveform(x)


def audit_subtraction(audio,residual,events):
    """Undo weak proposals whose contribution vanished after fitting a neighbour."""
    for e in reversed(events):
        if not e.accepted:
            continue
        sl,x=e.clip(len(audio))
        stem=e.waveform(x)
        magnitude=norm(stem)/norm(audio[sl])
        if magnitude>.12:
            continue
        b=residual[sl]
        if (magnitude<.005 and not clear_after_subtraction(e,b,norm(stem))) or np.sum(stem*(2*b+stem))<=0:
            e.accepted=False
            e.reason='复查音量变化和相邻事件后，未发现足够的独立贡献'
            b+=stem
