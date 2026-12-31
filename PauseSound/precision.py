"""Local timing refinement. Coefficients describe playback in 48 kHz sample units."""
from functools import lru_cache
import numpy as np
from scipy.ndimage import map_coordinates
from acoustics import SR, mono, resample


def play_length(samples, speed, delay=0., bend=0.):
    """Number of frames produced by play, without decoding a whole template."""
    if not (.1 <= speed <= 8 and abs(delay)<4096 and abs(bend)<.5):
        raise ValueError('重放速度或时间修正超出可用范围')
    if not delay and not bend and abs(speed*100-round(speed*100))<1.e-7:
        return (samples*100+round(speed*100)-1)//round(speed*100)
    n = (samples+delay*speed)/speed
    if bend:
        rad = speed**2+4*bend*(samples+delay*speed)/SR
        if rad<=0:
            raise ValueError('音调漂移会导致倒放')
        n = 2*(samples+delay*speed)/(speed+np.sqrt(rad))
    return max(0,int(np.ceil(n)))


def play(x, speed, delay=0., bend=0.):
    """For output index t evaluate x[(t-delay)*speed + bend*t*t/SR]."""
    n = play_length(len(x),speed,delay,bend)
    if not delay and not bend and abs(speed*100-round(speed*100))<1.e-7:
        return resample(x,SR,SR,speed)
    t = np.arange(n,dtype='d')
    coord = ((t-delay)*speed+(bend/SR)*t*t)[None,:]
    return np.column_stack([map_coordinates(chan,coord,order=3,mode='constant') for chan in x.T])


def edge(x):
    return x[1:]-.91*x[:-1]


def lags(x,y,radius,block):
    """Boundary-safe normalized block correlation, with parabolic peak location."""
    a,b=edge(mono(x)),edge(mono(y))
    length=min(len(a),len(b))
    if length<block:
        return None
    locations=np.arange(0,length-block+1,block)
    if len(locations)>100:
        locations=locations[::int(np.ceil(len(locations)/100))]
    z=np.pad(b,(radius,radius))
    ab=np.stack([np.correlate(z[t:t+block+2*radius],a[t:t+block],'valid') for t in locations])
    rows=np.arange(len(locations))
    peak=ab.argmax(1)
    high=ab[rows,peak]
    left,right=ab[rows,np.maximum(0,peak-1)],ab[rows,np.minimum(2*radius,peak+1)]
    delta=.5*(right-left)/np.maximum(2*high-right-left,1.e-15)
    offsets=peak-radius+np.clip(delta,-.5,.5)
    ea=np.add.reduceat(a*a,locations) if len(locations)<100 and len(locations)>1 and locations[1]==block else None
    if ea is None:
        ca=np.cumsum(np.r_[0.,a*a],dtype='d')
        ea=ca[locations+block]-ca[locations]
    else:
        ea[-1]=np.dot(a[locations[-1]:locations[-1]+block],a[locations[-1]:locations[-1]+block])
    cb=np.cumsum(np.r_[0.,z*z],dtype='d')
    eb=cb[locations+peak+block]-cb[locations+peak]
    correlation=high/np.sqrt(np.maximum(ea*eb,1.e-21))
    mask=(peak>0)&(peak<2*radius)&(correlation>.135)&(ea>ea.max()*1.e-4)
    if not mask.any():
        return None
    weight = np.minimum(1.,correlation[mask])**3 * np.sqrt(ea[mask])
    return (locations[mask]+block/2)/SR,offsets[mask],weight,correlation[mask]


def regression(data,curve=False):
    if data is None:
        return None
    t,delta,weights,rho=data
    if len(t)<2 or rho.max()<.19:
        return None
    # Robust local fit, suppress blocks dominated by an overlapping sound.
    degree = 2 if curve and len(t)>=5 and np.ptp(t)>.07 else 1
    A=np.column_stack((np.ones(len(t)),t,t*t))[:,:degree+1]
    w=weights/weights.max()
    if len(t)>=5 and degree==1:
        i,j=np.triu_indices(len(t),1)
        select=(t[j]-t[i])>np.ptp(t)*.14
        i,j=i[select],j[select]
        slopes=(delta[j]-delta[i])/(t[j]-t[i])
        ok=np.flatnonzero(abs(slopes)<200)
        if len(ok):
            ix=ok[np.argsort(-(w[i[ok]]*w[j[ok]]))[:64]]
            errs=delta[:,None]-delta[i[ix]]-(t[:,None]-t[i[ix]])*slopes[ix]
            best=np.argmax((w[:,None]/(1+(errs/.75)**2)).sum(axis=0))
            w=w/(1+(errs[:,best]/1.4)**2)
    for width in (1.2,.55,.32):
        co=np.linalg.lstsq(A*w[:,None],delta*w,rcond=1.e-7)[0]
        err=abs(delta-A@co)
        w=(weights/weights.max())/(1+(err/width)**2)**.6
    return np.pad(co,(0,3-len(co))),float(np.average(np.minimum(err,3),weights=weights))


def adjust_clock(base,x,y,speed,permit_drift=True):
    """Use only consistent delay estimates across subintervals, never the absolute file offset."""
    m=min(len(x),len(y))
    if m<1400:
        return None
    r=lags(x,y, min(140,20+m//950), 1152 if m>4800 else 576)
    linear=regression(r)
    if linear is None:
        return None
    coeff,loss=linear
    if permit_drift and loss>.35 and len(r[0])>=6:
        quadratic,err=regression(r,True)
        if err<.4*loss and abs(quadratic[2])<1800:
            coeff=quadratic
    d,s,q=coeff
    if abs(d)>48 or abs(s)>300 or abs(q)>1800 or abs(q)*len(base)/SR>1800:
        return None
    v=speed*(1-s/SR)
    a=-speed*q/SR
    if abs(d)<.06 and abs(s)*m/SR<.13 and not a:
        return None
    if abs(d)<.14:
        d=0.
    scaled=play(base,v,d,a)
    # A second, narrow search removes bias from high-pitched attacks and block centres.
    b=regression(lags(scaled,y,5,864 if m>4000 else 512),bool(a))
    if b is not None:
        (dd,ds,dq),_=b
        if abs(dd)<1.5 and abs(ds)*m/SR<4 and abs(dq)*(m/SR)**2<4:
            d+=dd
            v-=ds*v/SR
            a-=dq*v/SR
    if abs(d)<.085:
        d=0.
    # A playback speed is normally derived from an integer sample clock.
    if abs(v-1)*m<.12:
        v=1.
    return float(v),float(d),float(a)
