"""Frame coordinates are half open. Audio coordinates always refer to the first decoded sample."""
import math
from bisect import bisect_right

SR=48000

def seconds_ranges(items, fps, frames, rates=False):
    result=[]
    for row in items:
        if len(row)!=(3 if rates else 2):
            raise ValueError("每段需要起、止秒数，变速段另加倍率。")
        a,b=map(float,row[:2])
        if not (0<=a<b and math.isfinite(b) and b<=frames/fps+1/fps):
            raise ValueError(f"时间区间越界 {row}，原片长 {frames/fps:.4f} 秒")
        lo,hi=round(a*fps),min(frames,round(b*fps))
        if hi<=lo:raise ValueError(f"区间不足一帧 {row}")
        if rates:
            rate=float(row[2])
            if not .25<=rate<=4:raise ValueError("画面倍率应介于 0.25 和 4 之间")
            result.append((lo,hi,rate))
        else:result.append((lo,hi))
    return sorted(result)

def merge_cuts(cuts,frames):
    result=[]
    for a,b in sorted(cuts):
        if not (type(a) is int and type(b) is int and 0<=a<b<=frames):
            raise ValueError(f"剪切区间超出原片帧界 {a} 到 {b}，共 {frames} 帧")
        if result and a<=result[-1][1]:
            result[-1][1]=max(result[-1][1],b)
        else:result.append([a,b])
    return result

def make_plan(frames,fps,auto=(),*,cuts=(),keep=(),speeds=()):
    if frames<=0 or not math.isfinite(fps) or fps<=0:
        raise ValueError("原片帧数或帧率异常")
    # A keep override only cancels automatic deletion. Explicit cuts win.
    blocked=merge_cuts(auto,frames)
    for lo,hi in seconds_ranges(keep,fps,frames):
        rest=[]
        for a,b in blocked:
            if hi<=a or lo>=b:rest.append([a,b]);continue
            if a<lo:rest.append([a,lo])
            if hi<b:rest.append([hi,b])
        blocked=rest
    blocked=merge_cuts(blocked+[list(x) for x in seconds_ranges(cuts,fps,frames)],frames)
    rates=seconds_ranges(speeds,fps,frames,True)
    if any(y[0]<x[1] for x,y in zip(rates,rates[1:])):
        raise ValueError("两个变速区间重叠，请先拆成互不重叠的原片时间段")
    edges=sorted({0,frames}|{x for a,b,*_ in blocked+rates for x in (a,b)})
    intervals=[]
    for a,b in zip(edges,edges[1:]):
        if any(x<=a<y for x,y in blocked):continue
        speed=next((r for x,y,r in rates if x<=a<y),1.)
        if intervals and intervals[-1][1]==a and speed==intervals[-1][2]:
            intervals[-1][1]=b
        else:intervals.append([a,b,speed])
    if not intervals:raise ValueError("所有画面都会被删除，请检查剪切区间")
    spans=[];tally=0.;pos=0
    for a,b,r in intervals:
        tally+=(b-a)/r
        stop=round(tally)
        if stop<=pos:raise ValueError(f"原片第 {a} 帧附近的片段在变速后不足一帧，请增大区间")
        spans.append(dict(start=a,end=b,speed=r,out_start=pos,out_end=stop))
        pos=stop
    return dict(fps=fps,frames=frames,output_frames=pos,cuts=blocked,spans=spans)

class Clock:
    def __init__(self,plan,offset):
        self.fps=plan['fps']; self.offset=offset
        # A rendered plan may also include a final freeze outside the edited spans.
        self.frames=plan['spans'][-1]['out_end']
        self.length=round(self.frames*SR/self.fps)
        self.first_sample=-round(offset*SR)
        self.end_sample=round(plan['frames']*SR/self.fps)+self.first_sample
        self.crop = tuple(plan.get('source_range') or (0, plan['frames']))
        self.crop_samples = tuple(self.first_sample+round(f*SR/self.fps) for f in self.crop)
        self.segments=[];self.edges=[]
        self.cuts=[(a/self.fps,b/self.fps) for a,b in plan['cuts']]
        for i,s in enumerate(plan['spans']):
            a,b=[round(k*SR/self.fps)+self.first_sample for k in (s['start'],s['end'])]
            u,v=[round(k*SR/self.fps) for k in (s['out_start'],s['out_end'])]
            self.edges.append(a)
            self.segments.append(dict(s,index=i,lo=a,hi=b,dst=u,stop=v,ratio=(b-a)/(v-u),
                time_in=s['start']/self.fps,time_out=s['end']/self.fps))
    def tail_frames(self,samples):
        """Smallest number of extra whole frames covering the last written sample."""
        if samples<=self.length:return 0
        frames=round(samples*self.fps/SR)
        if round(frames*SR/self.fps)<samples:frames+=1
        return frames-self.frames
    def locate(self,t,group_start=None):
        i=bisect_right(self.edges,t)-1
        s=self.segments[i] if i>=0 else None
        visible=s is not None and t<s['hi']
        dest=min(s['stop']-1,s['dst']+round((t-s['lo'])/s['ratio'])) if visible else None
        edge=s['stop'] if s is not None else 0
        inside = self.crop_samples[0] <= t < self.crop_samples[1]
        cut_frame = side = None
        carry_delay = None
        if not visible and inside:
            # Compare the original sound onset with the two original boundaries.
            # First/last crop boundaries aren't pause edits. Ties go left.
            choices = []
            if s is not None:
                choices.append((t-s['hi'], s['end'], 'left', s['stop']))
                if group_start is not None and group_start < s['hi']:
                    carry_delay = (t-s['hi'])/SR
            if i+1 < len(self.segments):
                right=self.segments[i+1]
                choices.append((right['lo']-t, right['start'], 'right', right['dst']))
            _,cut_frame,side,edge=min(choices)
        return dict(source=t/SR+self.offset,kept=visible,at=dest/SR if visible else None,
            in_source=self.first_sample<=t<self.end_sample, in_range=inside,
            cut_frame=cut_frame,cut_side=side,carry_delay=carry_delay,
            cut_source=cut_frame/self.fps if cut_frame is not None else None,
            seam=edge/SR,speed=s['speed'] if visible else None,ratio=s['ratio'] if visible else None,
            span=s['index'] if visible else None,near_cut=any(abs(t/SR+self.offset-a)<.12 or
                abs(t/SR+self.offset-b)<.12 for a,b in self.cuts))
