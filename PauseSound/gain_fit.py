"""Refine a dominant, time-aligned template's gain after fitting its neighbours."""

import numpy as np
from scipy import fft

_WINDOW = np.hanning(1024).astype('f')


def _band(x,n=23):
    # Keep the low, usually more coherent, frequencies of 48 kHz recordings.
    w = len(_WINDOW)
    padded = np.pad(x, ((w//2,w//2),(0,0)))
    frames = np.lib.stride_tricks.sliding_window_view(padded,w,axis=0)[::w//2]
    return fft.rfft(frames*_WINDOW,axis=2)[:,:,:n]


def dominant_gains(x, y, prev):
    """Return per-channel gain for x against y, or keep the robust previous fit.

    x is the unscaled, time-aligned template. y is the residual plus this
    event's prior estimate, after subtracting other events. Both are 2-D.
    Only try this on events with constant gain, before fitting envelopes.
    """
    if len(x)<3072 or len(x)!=len(y):
        return prev
    # Require strong agreement over the whole event before considering inverse
    # regression. Otherwise energy from neighbours can inflate the result.
    xx = np.sum(x*x,axis=0,dtype=np.float64)
    yy = np.sum(y*y,axis=0,dtype=np.float64)
    xy = np.sum(x*y,axis=0,dtype=np.float64)
    valid = (xy > .94*np.sqrt(xx*yy)) & (prev>0)
    usable=(xy>.90*np.sqrt(xx*yy)) & (prev>0)
    if not usable.any():
        return prev
    a,b = _band(x),_band(y)
    low_power=np.sum(abs(a)**2,axis=(0,2),dtype='d')
    if np.all(low_power<12*xx):
        a,b=_band(x,129),_band(y,129)
        strength=np.sum((a.conj()*b).real,axis=(0,2),dtype='d')
        scale=np.sqrt(np.sum(abs(a)**2,axis=(0,2),dtype='d')*
                      np.sum(abs(b)**2,axis=(0,2),dtype='d'))
        valid=usable & (strength>.95*scale)
    aa = np.sum(abs(a)**2,axis=2,dtype=np.float64)
    bb = np.sum(abs(b)**2,axis=2,dtype=np.float64)
    ab = np.sum((a.conj()*b).real,axis=2,dtype=np.float64)
    rho = np.clip(ab/np.sqrt(aa*bb+1.e-20),-1.,1.)
    # Low coherence often indicates an unrelated transient or a displaced tail.
    weights = np.where(rho>.95, aa/(1.00035-rho), 0.)
    total = weights.sum(0)
    # Regress x on y, then invert. Ordinary regression on the noisy recording
    # underestimates gain when the encoder removes some of the template.
    slopes = bb/np.maximum(ab,1.e-16)
    gain = (weights*slopes).sum(0)/np.maximum(total,1.e-16)
    valid &= (total>0) & (np.sum(aa,axis=0) > xx*3.)
    valid &= (weights>total*.001).sum(0)>=3
    valid &= (abs(gain-prev) < .06*prev)
    return np.where(valid,gain,prev).astype(prev.dtype)
