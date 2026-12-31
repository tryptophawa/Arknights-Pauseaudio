"""Compare a changing loudness against a group of weaker apparent retriggers."""
from collections import defaultdict
from dataclasses import replace

import numpy as np
from acoustics import SR
from fitting import norm, sample, amplitudes, fit_envelopes

def simplify(audio,residual,events,progress):
    groups=defaultdict(list)
    for e in events:
        if e.accepted:
            groups[e.path].append(e)
    for i,(path,group) in enumerate(groups.items()):
        if i%32==0:
            progress(i/len(groups),'对比音量变化与重复触发')
        if len(group)<2:
            continue
        clips={id(e):e.clip(len(audio)) for e in group}
        for main in sorted(group,key=lambda e:-e.score):
            if not main.accepted or main.score<.4 or main.pos<0:
                continue
            sl,x=clips[id(main)]
            stem=main.waveform(x)
            if len(x)>4*SR:
                continue
            rivals=[]
            for t in group:
                if t is main or not t.accepted or abs(t.speed-main.speed)>.002:
                    continue
                st,v=clips[id(t)]
                if not sl.start<=st.start<sl.stop:
                    continue
                alt=t.waveform(v)
                if norm(alt)<.36*norm(stem):
                    rivals.append((t,st,alt))
            if not rivals:
                continue
            end=max([sl.stop]+[st.stop for _,st,_ in rivals])
            local=residual[sl.start:end]
            before=norm(local)
            y=local.copy()
            y[:len(stem)]+=stem
            for t,st,piece in rivals:
                y[st.start-sl.start:st.stop-sl.start]+=piece
            g,_=amplitudes(x,y[:len(x)])
            # Fit an alternative against exactly the same timeline. Accept
            # it only if it beats retaining all independent triggers.
            trial=replace(main,pos=0,stop=len(x),gains=g,envelope=None)
            y[:len(stem)]-=x*g
            fit_envelopes(y,[trial],lambda *args:None)
            if norm(y)<.86*before and norm(y)<.32*norm(stem):
                main.gains,main.envelope=trial.gains,trial.envelope
                local[:]=y
                for t,_,_ in rivals:
                    t.accepted=False
                    t.reason='完整的音量变化能更好地还原同一段录音'

    for e in events:
        if not e.accepted:
            continue
        sl,x=e.clip(len(audio))
        stem=e.waveform(x)
        err=residual[sl]
        tiny=norm(stem)<.025*norm(audio[sl])
        if tiny and norm(stem)<.75*norm(err) and (e.score<.20 or
                (e.stop and len(x)<.34*len(sample(e.path,1.)[0]))):
            err+=stem
            e.accepted=False
            e.reason='被其他音效遮盖，尾段缺乏独立支持'
            continue
        # Retest a quiet tail in the presence of perceptual coding noise.
        if e.stop or e.envelope or len(stem)<4800 or norm(err)<.09*norm(stem):
            continue
        y=err+stem
        benefit=np.einsum('ij,ij->i',stem,2*y-stem)
        cut=int(np.argmax(np.cumsum(benefit,dtype='d')))+1
        if not .15*len(stem)<cut<len(stem)-1200:
            continue
        tail=stem[cut:]
        if norm(tail)<.08*norm(stem) or norm(y[cut:])>.72*norm(tail):
            continue
        if np.sum(tail*y[cut:])>.12*norm(tail)**2 or norm(err[:cut])>.50*norm(stem[:cut]):
            continue
        e.stop=sl.start+cut
        err[cut:]+=tail
