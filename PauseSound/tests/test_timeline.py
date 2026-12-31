"""Time, gain, cuts, residual and editable-code regression. No game files needed."""
from pathlib import Path
import sys,tempfile,json,unittest,types,threading
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import numpy as np
import soundfile as sf
import sound_rules
from edit_timeline import make_plan,Clock
from sound_edit import render_audio,conform
class Timing(unittest.TestCase):
    def test_intersection(self):
        p=make_plan(300,60,[[60,120],[120,180]],keep=[(1.5,2.5)],cuts=[(2,2.1)],speeds=[(0,1.5,2),(3,5,.5)])
        self.assertEqual(p['cuts'],[[60,90],[120,126],[150,180]])
        self.assertEqual(p['output_frames'],324)
        self.assertRaises(ValueError,make_plan,10,30,[[0,10]])
        self.assertRaises(ValueError,make_plan,100,30,speeds=[(0,1,2),(.5,1.5,3)])
    def test_stream_offset_and_boundary(self):
        c=Clock(make_plan(240,60,[[60,120]],speeds=[(2,4,.5)]),.1)
        self.assertAlmostEqual(c.locate(0)['at'],.1)
        self.assertFalse(c.locate(43200)['kept'])
        self.assertTrue(c.locate(91200)['kept'])
        self.assertEqual(c.locate(91200)['at'],1)
        self.assertEqual(c.locate(139200)['at'],3)
        self.assertEqual(c.locate(44000)['seam'],1)
        self.assertEqual(c.length,240000)
    def test_fractional(self):
        c=Clock(make_plan(20001,30000/1001,[[30,45],[1100,1200]],speeds=[(3,6,1.35)]),-.05)
        self.assertFalse(c.locate(0)['kept'])
        self.assertEqual(sound_rules.choose({},c.locate(0))['mode'],'drop')
        self.assertEqual(c.locate(2400)['at'],0)
        self.assertTrue(all(x['stop']==y['dst'] for x,y in zip(c.segments,c.segments[1:])))
        for n in range(1,10):
            end=round((c.frames+n)*48000/c.fps)
            self.assertEqual(c.tail_frames(end),n)
            self.assertEqual(c.tail_frames(end+1),n+1)
    def test_pause_boundaries(self):
        c=Clock(make_plan(240,60,[[0,30],[90,120]],speeds=[(.5,1.5,2)]),0)
        for event in (dict(name='b_ui_applypause',template='b_common/b_ui_applypause.wav'),
                      dict(name='a_bat_rain',template='ambience/a_bat_rain.wav')):
            with self.subTest(name=event['name']):
                self.assertEqual(sound_rules.choose(event,c.locate(0)),dict(mode='natural',at=0))
                self.assertEqual(sound_rules.choose(event,c.locate(71999)),dict(mode='natural'))
                for sample in (72000,84000,95999):
                    self.assertEqual(sound_rules.choose(event,c.locate(sample)),dict(mode='natural',at=.5))
                self.assertEqual(sound_rules.choose(event,c.locate(96000)),dict(mode='natural'))
    def test_rate_tempo(self):
        x=(np.sin(np.arange(48000)*2*np.pi*660/48000)*.25).astype('f')
        for speed in (.5,1.5,2):
            for mode in ['tempo','rate']:
                y=conform(np.stack((x,x),axis=1),round(48000/speed),mode)
                self.assertEqual(len(y),round(48000/speed))
                f=np.argmax(abs(np.fft.rfft(y[:,0])))*48000/len(y)
                self.assertLess(abs(f-660*(1 if mode=='tempo' else speed)),5)
    def test_full_tails_at_final_cut(self):
        with tempfile.TemporaryDirectory() as temp:
            f=Path(temp)
            p=make_plan(120,60,[[60,120]]);p['audio_offset']=0.
            sf.write(f/'剩余.wav',np.zeros((96000,2),'f'),48000,subtype='FLOAT')
            events=[]
            # One stem crosses the final cut. Two others start inside it and overlap.
            for i,(t,n) in enumerate(((47900,500),(48000,801),(55000,700))):
                sf.write(f/f'{i}.wav',np.full((n,2),.125,'f'),48000,subtype='FLOAT')
                events.append(dict(id=i,sample=t,name='x',file=f'{i}.wav',status='已匹配'))
            (f/'events.json').write_text(json.dumps(dict(events=events)),encoding='utf8')
            a=render_audio(f,f,p,sound_rules,lambda *_:None)
            self.assertEqual([e['output_sample'] for e in a['events']],[47900,48000,48000])
            self.assertEqual([e['samples'] for e in a['events']],[500,801,700])
            self.assertEqual((a['tail_frames'],a['samples']),(2,49600))
            y=sf.read(f/'成片混音.wav')[0]
            expected=np.zeros_like(y)
            expected[47900:48400]+=.125
            expected[48000:48801]+=.125
            expected[48000:48700]+=.125
            np.testing.assert_array_equal(y,expected)
            fixed=types.SimpleNamespace(FADE_MS=4,KEEP_TAILS=False,choose=sound_rules.choose,
                                        background=sound_rules.background)
            b=render_audio(f,f,p,fixed,lambda *_:None)
            self.assertEqual((b['tail_frames'],b['samples']),(0,48000))
    def test_replay(self):
        with tempfile.TemporaryDirectory() as temp:
            f=Path(temp);ev=[]
            ramp=np.linspace(.05,.15,12000,dtype='f')
            stem=np.column_stack((ramp,ramp[::-1]))
            for i,t in enumerate((42000,49000,109000)):
                p=f/f'{i}.wav'
                sf.write(p,stem,48000,subtype='FLOAT')
                ev.append(dict(id=i,sample=t,name='x',file=p.name,template='p_atk/x.wav',status='已匹配'))
            bg=np.zeros((144000,2),'f');bg[24000]=.25;bg[98000]=.25
            sf.write(f/'剩余.wav',bg,48000,subtype='FLOAT')
            (f/'events.json').write_text(json.dumps(dict(events=ev)),encoding='utf8')
            p=make_plan(180,60,[[60,120]]);p['audio_offset']=0.
            def make(rule):
                a=render_audio(f,f,p,rule,lambda *_:None)
                return sf.read(f/'成片混音.wav')[0],a
            y,a=make(sound_rules)
            self.assertEqual(len(y),96000)
            self.assertEqual(a['tail_frames'],0)
            self.assertEqual([e['output_sample'] for e in a['events']],[42000,48000,61000])
            self.assertEqual([e['samples'] for e in a['events']],[12000]*3)
            expected=np.zeros_like(y)
            for start in (42000,48000,61000):
                expected[start:start+len(stem)]+=stem
            np.testing.assert_allclose(y,expected,atol=1e-7)
            mod=types.SimpleNamespace(FADE_MS=0,background=lambda s:dict(mode='mute'),
               choose=lambda e,w:dict(mode='natural',at=.4,offset_ms=100,gain=.5) if e['id']==1 else dict(mode='drop'))
            y,a=make(mod)
            self.assertAlmostEqual(y[24000,1],.075)
            self.assertEqual(np.count_nonzero(y[:,0]),12000)
if __name__=='__main__':unittest.main()
