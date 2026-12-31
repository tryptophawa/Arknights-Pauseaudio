"""Signal routing for mono captures of stereo assets. No track-specific presets."""
import numpy as np


def capture_mode(x):
    """Infer the observed signal, not the channel-count tag on the container."""
    if x.shape[1] == 1 or np.array_equal(x[:,0],x[:,1]):
        return "mono"
    # Some encoders store a mono recording as stereo and occasionally
    # encode the channels differently. Require side power below -30 dB
    # and identical samples in most of the active track, not just silence.
    a,b=x[:,0],x[:,1]
    active=(abs(a)+abs(b)) > 1.e-5
    if np.count_nonzero((a!=b)&active) > .1*np.count_nonzero(active):
        return "stereo"
    side=np.sum((a-b)**2,dtype='d')
    return "dual_mono" if side < .002*np.sum(x*x,dtype='d') else "stereo"


def fold(x, left):
    """Retain a single spatial mixture for the lifetime of one voice."""
    if left is None or x.shape[1] == 1:
        return x
    if not 0 <= left <= 1:
        raise ValueError("单声道混合的左侧比例必须在 0 到 1 之间")
    return x[:, :1] * np.float32(left) + x[:, 1:] * np.float32(1. - left)


def estimate_left(x, target):
    """Estimate a positive two-input/one-output mix, checked on held-out blocks.

    Use M=(L+R)/2 and S=(L-R)/2. In these coordinates the routing rule
    aL+bR, a,b>=0 is gain*(M + balance*S), |balance|<=1. Orthogonalize S
    against M before asking if S brings independent evidence. The gain is
    estimated separately by the normal event gain stage.
    """
    if x.shape[1] != 2 or len(x) < 384:
        return .5
    y = target[:, 0]
    m = (x[:, 0] + x[:, 1]) * .5
    s = (x[:, 0] - x[:, 1]) * .5
    if not np.any(s):
        return .5
    edges = np.arange(0, len(m), 96)
    def blocks(v):
        return np.add.reduceat(v, edges, dtype=np.float64)
    mm, ss, ms = blocks(m*m), blocks(s*s), blocks(m*s)
    my, sy, yy = blocks(m*y), blocks(s*y), blocks(y*y)
    if mm.sum() < 1.e-14 or ss.sum() < 1.e-6*mm.sum():
        return .5
    energy = max(yy.mean()*1.e-5, 1.e-18)
    # Each partition has its own interference weights. No sample is used
    # both for learning a balance and scoring that balance.
    def solve(part):
        a,b,c,u,v,r = (z[part] for z in (mm,ss,ms,my,sy,yy))
        w = 1/np.sqrt(r+energy)
        for _ in range(4):
            aa,bb,cc,uu,vv = (np.sum(w*z) for z in (a,b,c,u,v))
            if aa < 1.e-14 or bb-cc*cc/aa < 1.e-6*aa:
                return None
            side = (vv-cc*uu/aa)/(bb-cc*cc/aa)
            gain = (uu-cc*side)/aa
            if gain <= 1.e-9:
                return None
            side = max(-gain,min(gain,side))
            residual = r+gain*gain*a+side*side*b+2*(gain*side*c-gain*u-side*v)
            w = 1/np.sqrt(np.maximum(residual,0)+energy)
        return float(side/gain)
    parts = [slice(0,None,2),slice(1,None,2)]
    votes = [solve(part) for part in parts]
    if any(v is None for v in votes) or votes[0]*votes[1] <= 0:
        return .5
    for part, balance in zip(parts, votes[::-1]):
        # Compare the two one-gain projections on the other partition.
        a,b,c,u,v = (float(z[part].sum()) for z in (mm,ss,ms,my,sy))
        mid_only = max(0.,u)**2 / max(a,1.e-16)
        routed = max(0.,u+balance*v)**2 / max(a+balance*(2*c+balance*b),1.e-16)
        if routed <= mid_only*1.00001:
            return .5
    return .5 + .25*sum(votes)
