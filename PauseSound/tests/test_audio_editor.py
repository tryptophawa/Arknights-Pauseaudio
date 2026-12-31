import json
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np
import soundfile as sf

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import native_rules
from edit_timeline import Clock, make_plan, SR
from sound_edit import render_audio
from overlap import mark_groups
from matcher import run_job


class AudioEditor(unittest.TestCase):
    def test_nested_and_transitive(self):
        events = [dict(sample=a, end=b/SR, status='已匹配')
                  for a,b in [(0,100),(32,53),(85,155),(147,240),(240,280)]]
        mark_groups(events)
        self.assertEqual([e['group_size'] for e in events],[4,4,4,4,1])
        self.assertEqual([e['group'] for e in events],[1,1,1,1,2])

    def test_original_edges_before_retiming(self):
        p=make_plan(360,60,[[60,180],[210,270]],speeds=[(0,1,2),(3,3.5,.5)])
        c=Clock(p,.015)
        for frame,cut,side,dest in [(60,60,'left',.5),(120,60,'left',.5),
                                     (121,180,'right',.5),(179,180,'right',.5),
                                     (211,210,'left',1.5),(268,270,'right',1.5)]:
            w=c.locate(frame*800-720)
            self.assertEqual((w['cut_frame'],w['cut_side'],w['seam']),(cut,side,dest))
        self.assertTrue(c.locate(180*800-720)['kept'])
        self.assertTrue(c.locate(59*800-720)['kept'])

    def test_stems_only_edit_and_crop(self):
        with tempfile.TemporaryDirectory() as tmp:
            f=Path(tmp)
            p=make_plan(240,60,[[0,30],[60,120],[210,240]])
            p.update(audio_offset=0,source_range=[30,210],
                     edits={'3':dict(gain_pct=50,offset_ms=50,limit_ms=100),
                            '4':dict(mute=True),'5':dict(at=1.75,mode='natural')})
            events=[]
            for i,t in enumerate([0,42000,82000,99000,124000,175000],1):
                name=f'{i}.wav'
                x=np.full((24000,2),.1,'f')
                sf.write(f/name,x,SR,subtype='FLOAT')
                events.append(dict(id=i,name=name,file=name,sample=t,status='已匹配'))
            (f/'events.json').write_text(json.dumps(dict(events=events)),encoding='utf8')
            # Deliberately no residual file. A long tail must survive the cut intact.
            a=render_audio(f,f,p,native_rules,lambda *_:None)
            self.assertEqual([r['output_sample'] for r in a['events']],[None,18000,26400,None,84000,None])
            self.assertEqual(a['events'][2]['cut_frame'],120)
            self.assertEqual(a['events'][2]['samples'],4800)
            y=sf.read(f/'成片混音.wav')[0]
            self.assertAlmostEqual(y[27000,0],.15,6)
            self.assertAlmostEqual(y[39500,0],.1,6)
            self.assertAlmostEqual(y[84200,0],.1,6)
            self.assertEqual(np.count_nonzero(y[44000:84000]),0)
            # Unmatched residual must stay excluded even for timeline mode.
            sf.write(f/'剩余.wav',np.full((SR*4,2),.3,'f'),SR,subtype='FLOAT')
            class Policy:
                FADE_MS=0
                background=staticmethod(native_rules.background)
                choose=staticmethod(lambda e,w: dict(mode='timeline') if e['id']==2 else dict(mode='drop'))
            p['edits']={}
            render_audio(f,f,p,Policy,lambda *_:None)
            y=sf.read(f/'成片混音.wav')[0]
            self.assertAlmostEqual(y[19000,0],.1,6)
            self.assertEqual(np.count_nonzero(y[24000:]),0)

    def test_hidden_layers(self):
        self._layers(.11)
        self._layers(.08, require_extra_pass=True)
        self._layers(.075, require_extra_pass=True)
        self._layers(.07, require_extra_pass=True)

    def _layers(self, ratio, require_extra_pass=False):
        with tempfile.TemporaryDirectory() as tmp:
            f=Path(tmp)
            bank=f/'bank'
            bank.mkdir()
            rng=np.random.default_rng(152)
            mix=np.zeros((SR*2,2),'f')
            starts=[2400,9600,14300,18732]
            for i,(t,n) in enumerate(zip(starts,[72000,48000,31500,19800])):
                wave=rng.normal(0,.13,size=(n,2)).astype('f')
                sf.write(bank/f'{i}.wav',wave,SR,subtype='FLOAT')
                mix[t:t+n]+=wave*(ratio**i)
            sf.write(f/'mix.wav',mix,SR,subtype='FLOAT')
            result=run_job(f/'mix.wav',bank,f/'out')
            doc=json.loads((result/'events.json').read_text(encoding='utf8'))
            hits=[(e['name'],e['sample']) for e in doc['events'] if e['status']=='已匹配']
            self.assertEqual(hits,[(str(i),p) for i,p in enumerate(starts)])
            history=json.loads((result/'修订记录.json').read_text(encoding='utf8'))
            if require_extra_pass:
                self.assertTrue(any(e['stage'].startswith('重叠复查') and e['accepted'] for e in history))

if __name__=='__main__':
    unittest.main()
