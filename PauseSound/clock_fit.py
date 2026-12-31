"""Estimate a gently changing playback clock from local waveform delays.

Inputs are 48 kHz audio (mono or stereo), in the same units as precision.play.
No assumption about source frame alignment, note name or exact starting speed.
"""
from functools import lru_cache
from itertools import combinations

import numpy as np
from scipy.ndimage import map_coordinates
from scipy.signal import resample_poly

from acoustics import SR, white


def _mono(x):
    x = np.asarray(x, dtype='f')
    return x.mean(axis=1) if x.ndim == 2 else x


def _lags(x, y, length, width, radius, scale):
    """Peak of normalized correlation in distributed, partly overlapping windows."""
    n = min(len(x), len(y))
    if n < width:
        return None
    starts = np.linspace(0, n-width, min(72, 1+2*(n-width)//width), dtype=np.int32)
    frames = np.lib.stride_tricks.sliding_window_view(x, width)[starts]
    refpower = np.einsum('ij,ij->i', frames, frames)
    valid = refpower > max(1.e-13, refpower.max()*2.e-5)
    if valid.sum() < 6:
        return None
    starts, frames, refpower = starts[valid], frames[valid], refpower[valid]
    y = np.pad(y, (radius,radius))
    cc = np.stack([np.correlate(y[s:s+width+2*radius], a, 'valid')
                   for s,a in zip(starts,frames)])
    power = np.cumsum(np.r_[0, y*y], dtype=np.float64)
    power = power[width:]-power[:-width]
    yy = np.lib.stride_tricks.sliding_window_view(power, 2*radius+1)[starts]
    cc /= np.sqrt(refpower[:,None]*np.maximum(yy, yy.max()*.00001)+1.e-20)
    rows = np.arange(len(cc))
    peak = cc.argmax(1)
    high = cc[rows,peak]
    left = cc[rows,np.maximum(peak-1,0)]
    right = cc[rows,np.minimum(peak+1,2*radius)]
    interp = .5*(right-left)/np.maximum(2*high-left-right,1.e-10)
    lag = (peak-radius+np.clip(interp,-.5,.5))*scale
    center = (starts+width/2)*scale
    good = (peak>0)&(peak<radius*2)&(high>max(.12,2.5/np.sqrt(width)))
    if good.sum()<6:
        return None
    weight = np.minimum(high,.8)**2 * (refpower/refpower.max())**.18
    return (center[good]+lag[good])/length, lag[good], weight[good], high[good]


@lru_cache(maxsize=32)
def _triples(n):
    return np.array(list(combinations(range(n),3)),dtype=np.int32).T


def _consensus(t, d, w, length, velocity):
    """Quadratic hypotheses from well separated triplets; avoid a tail outlier fit."""
    ix = np.sort(np.argsort(-w)[:30])
    i,j,k = ix[_triples(len(ix))]
    sep = np.minimum(t[j]-t[i],t[k]-t[j]) > .045
    i,j,k = i[sep],j[sep],k[sep]
    slope = (d[j]-d[i])/(t[j]-t[i])
    q = ((d[k]-d[j])/(t[k]-t[j])-slope)/(t[k]-t[i])
    s = slope - q*(t[i]+t[j])
    a = d[i]-s*t[i]-q*t[i]*t[i]
    ok = (abs(a)<40*velocity)&(abs(s)<.018*length)&(abs(q)<.016*length)
    if not ok.any():
        return None
    models = np.stack([a[ok],s[ok],q[ok]],axis=1)
    A = np.stack([np.ones_like(t),t,t*t])
    err = models @ A - d
    score = np.sum(w/(1.+(err/2.0)**2),axis=1)
    return models[score.argmax()]


def _update(obs, m, speed, delay, bend, first=False):
    if obs is None:
        return None
    t,lag,w,rho = obs
    # At observed time T, the model's sample shift relative to T-lag is exact.
    # Fit that correction directly to the three coefficients of phase(T).
    d = lag*(speed+bend*(2*t*m-lag)/SR)
    A = np.stack([np.ones_like(t),t,t*t],axis=1)
    co = _consensus(t,d,w,m,speed) if first else np.zeros(3)
    if co is None:
        return None
    for width in ((2.5,1.6,1.,.8) if first else (3.,1.2,.6,.3,.2)):
        err = d-A@co
        wt = np.sqrt(w/(1+(err/width)**2))
        co = np.linalg.lstsq(A*wt[:,None],d*wt,rcond=1.e-8)[0]
    active = abs(d-A@co) < (2.7 if first else .85)
    if active.sum() < 5 or np.ptp(t[active]) < .14 or w[active].sum()<.31*w.sum():
        return None
    a,s,q = co
    v = speed-s/m
    if v<.5:
        return None
    delay = (speed*delay+a)/v
    bend -= q*SR/(m*m)
    if abs(delay)>40 or abs(bend)>.2 or abs(bend)*m/SR>.017:
        return None
    return float(v),float(delay),float(bend)


def fit_clock(base, y, speed):
    """Return (speed, delay_samples, bend) or None for an uncertain fit.

    The template sample at output sample t is speed*(t-delay)+bend*t*t/48000.
    The delay is relative to y[0], including any supplied pre-roll.
    """
    if not (.6 <= speed <= 1.5):
        return None
    base,y = _mono(base),_mono(y)
    m = min(len(y),round(len(base)/speed),SR*3)
    if m < 3200:
        return None
    t = np.arange(m,dtype=np.float64)
    stretched = np.interp(t*speed,np.arange(len(base)),base).astype('f')
    x12 = white(resample_poly(stretched,1,4))
    y12 = white(resample_poly(y[:m],1,4))
    obs = _lags(x12,y12,m,192,min(540,12+round(.0035*m)),4)
    fit = _update(obs,m,speed,0.,0.,True)
    if fit is None:
        return None
    # Refine within a few original samples after compensating the coarse clock.
    edge = y[1:m]-.94*y[:m-1]
    for radius,width in ((12,720),(4,1024)):
        v,delay,bend = fit
        phase = (t-delay)*v+bend*t*t/SR
        x = map_coordinates(base,phase[None,:],order=3,mode='constant')
        obs = _lags(x[1:]-.94*x[:-1],edge,m,width,radius,1)
        updated = _update(obs,m,v,delay,bend)
        if updated is None:
            return None
        fit = updated
    return fit
