"""A speed edit must use the asset, preserve the source mask and be reversible."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from types import SimpleNamespace

import numpy as np
import soundfile as sf

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from acoustics import resample
from audio_events import prepare, playback_wave
from edit_timeline import make_plan, SR
from native_bridge import saved_settings
from sound_edit import render_audio
import native_rules


class SpeedChoice(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.f=Path(tmp.name)
        self.bank=self.f/'bank'
        self.bank.mkdir()
        self.orig=np.random.default_rng(54).normal(0,.075,(12000,2)).astype('f')
        sf.write(self.bank/'x.wav',self.orig,SR,subtype='FLOAT')
        self.fit=np.random.default_rng(377).normal(0,.04,(15000,2)).astype('f')
        self.bg=np.full((2*SR,2),.001,dtype='f')
        self.bg[12000:27000]+=self.fit
        sf.write(self.f/'原声.wav',self.bg,SR,subtype='FLOAT')
        sf.write(self.f/'1.wav',self.fit,SR,subtype='FLOAT')
        self.event=dict(status='已匹配',id=7,name='x',file='1.wav',template='x.wav',sample=12000,
                        template_offset=0,speed=.8,precise=True,delay_samples=.34,speed_slope=.001,
                        initial_speed=.75,stop=None,gain_l=.6,gain_r=.3,fold_left=None,envelope=[])
        self.settings=dict(library=str(self.bank),audio_offset=0.,min_dbfs=-65.,edits={})
        self.rules=SimpleNamespace(FADE_MS=0,choose=native_rules.choose,background=native_rules.background)
        self.write()

    def write(self,extra=None):
        (self.f/'events.json').write_text(json.dumps({'events':[self.event]+(extra or [])}),encoding='utf8')

    def render(self,mode,cuts=(),**kwargs):
        self.settings['edits']={'7':dict(template_speed=mode,**kwargs)}
        plan=dict(make_plan(120,60,cuts),**self.settings)
        a=render_audio(self.f,self.f,plan,self.rules,lambda *_:None)
        return sf.read(self.f/'成片混音.wav',dtype='float32')[0],a['events'][0]

    def test_three_choices_and_direct_mask(self):
        auto,a=self.render('auto')
        np.testing.assert_array_equal(auto,self.bg)
        expected=self.orig*np.array([.6,.3],'f')
        raw,r=self.render('original')
        self.assertEqual((r['output_sample'],r['samples'],r['playback_speed'],r['speed_slope']),(12000,12000,1.,0.))
        np.testing.assert_array_equal(raw[12000:24000],expected)
        self.assertFalse(raw[24000:27000].any()) # no old stretched tail left
        np.testing.assert_array_equal(raw[27000:],self.bg[27000:])
        initial,i=self.render('initial')
        expected=resample(self.orig,SR,SR,.75)*np.array([.6,.3],'f')
        self.assertEqual(i['samples'],len(expected))
        self.assertEqual(i['playback_speed'],.75)
        np.testing.assert_array_equal(initial[12000:27000],expected[:15000])
        np.testing.assert_array_equal(initial[27000:28000],expected[15000:]+self.bg[27000:28000])
        restored,_=self.render('auto')
        np.testing.assert_array_equal(auto,restored)
        np.testing.assert_array_equal(sf.read(self.f/'1.wav',dtype='float32')[0],self.fit)

    def test_old_ids_use_history_not_row_order(self):
        del self.event['initial_speed'],self.event['stop']
        self.write()
        rows=[dict(final_id=7,template='different.wav',speed=.94,precise=False),
              dict(final_id=18,template='x.wav',speed=.81,precise=False),
              dict(final_id=7,template='x.wav',speed=.75,precise=False),
              dict(final_id=7,template='x.wav',speed=.8,precise=True,stop=17000)]
        (self.f/'修订记录.json').write_text(json.dumps(rows),encoding='utf8')
        receipt=prepare(self.f,self.settings,receipt=True)[0]
        self.assertEqual(receipt['initial_speed'],.75)
        self.assertEqual(receipt['original_samples'],5000)
        self.assertEqual(receipt['initial_samples'],5000)
        _,a=self.render('initial')
        self.assertEqual(a['samples'],5000)

    def test_no_initial_or_incorrect_bank(self):
        self.event.pop('initial_speed')
        self.write()
        self.assertFalse(prepare(self.f,self.settings,receipt=True)[0]['can_initial'])
        with self.assertRaisesRegex(ValueError,'匹配初速'):self.render('initial')
        self.render('original')
        self.settings['library']=''
        with self.assertRaisesRegex(ValueError,'模板库'):self.render('original')
        self.render('auto')
        self.event['template']='../1.wav'
        self.settings['library']=str(self.bank)
        self.write()
        with self.assertRaisesRegex(ValueError,'模板库'):self.render('original')

    def test_speed_changes_respect_gain_clock_and_stop(self):
        self.event.update(fold_left=.4,envelope=[[0,.6],[3999,.9]],stop=16000)
        self.write()
        y,a=self.render('original',cuts=[[12,18]],offset_ms=5.,follow_envelope=True)
        t=9600+240
        self.assertEqual((a['samples'],a['output_sample']),(4000,t))
        x=(self.orig[:4000,:1]*.4+self.orig[:4000,1:]*.6)*np.array([.6,.3],'f')
        x*=np.linspace(.6,.9,4000,dtype='f')[:,None]
        np.testing.assert_allclose(y[t:t+4000],x,atol=2e-8)
        _,a=self.render('original',level_dbfs=-27.,limit_ms=50.)
        self.assertEqual(a['effective_dbfs'],-27.)
        self.assertEqual(a['samples'],2400)
        _,a=self.render('original',mute=True)
        self.assertEqual(a['samples'],0)

    def test_merged_variants_are_summed_once_and_reloaded(self):
        extra=dict(self.event,id=8,gain_l=.2,gain_r=.1,sample=12001)
        self.write([extra])
        data={'edits':{'7':{'template_speed':'original'}}}
        (self.f/'音频编辑.json').write_text(json.dumps(data),encoding='utf8')
        p=saved_settings(self.f,{})
        event=prepare(self.f,p)[0]
        self.assertEqual(event['members'],[7,8])
        x=playback_wave(self.f,event,self.bank)
        y=np.zeros((12001,2),'f')
        y[:-1]+=self.orig*np.array([.6,.3],'f')
        y[1:]+=self.orig*np.array([.2,.1],'f')
        np.testing.assert_array_equal(x,y)
        receipt=prepare(self.f,dict(p,library=str(self.bank)),receipt=True)[0]
        self.assertEqual(receipt['original_samples'],len(y))

    def test_no_op_uses_unchanged_original(self):
        self.event.update(speed=1.,initial_speed=1.,delay_samples=0.,speed_slope=0.)
        self.write()
        self.settings['library']=''
        for mode in ('original','initial'):
            y,a=self.render(mode)
            self.assertEqual(a['route'],'原声')
            np.testing.assert_array_equal(y,self.bg)

    def test_restore_precise_tail_without_restarting_the_head(self):
        from precision import play
        self.event.update(stop=16000,template_offset=120,speed_slope=.001,delay_samples=.34)
        sf.write(self.f/'1.wav',self.fit[:4000],SR,subtype='FLOAT')
        self.write()
        orig=play(self.orig,.8,.34,.001)[120:]*np.array([.6,.3],'f')
        receipt=prepare(self.f,self.settings,receipt=True)[0]
        self.assertTrue(receipt['can_extend'])
        self.assertEqual(receipt['auto_full_samples'],len(orig))
        y,a=self.render('auto',play_full=True,limit_ms=20.,cuts=[[12,18]])
        self.assertEqual((a['samples'],a['output_sample'],a['play_full']),(len(orig),9600,True))
        # The pause ends at 14400, so 1600 samples of the original stop
        # window remain after the cut. The restored tail then overlays the next scene.
        np.testing.assert_array_equal(y[9600:11200],orig[:1600])
        np.testing.assert_array_equal(y[11200:9600+len(orig)],orig[1600:]+self.bg[16000:14400+len(orig)])
        for choice in ('original','initial'):
            _,row=self.render(choice,play_full=True)
            self.assertEqual(row['samples'],receipt[choice+'_full_samples'])
        _,short=self.render('auto',limit_ms=20.)
        self.assertEqual(short['samples'],960)
        self.assertEqual(sf.info(self.f/'1.wav').frames,4000)

    def test_each_trigger_has_its_own_constant_gain_even_after_a_zero(self):
        self.event.update(speed=1.,precise=False,speed_slope=0.,delay_samples=0.,
                          stop=16000,envelope=[[0,1.],[500,0.],[3000,0.],[3999,.45]])
        sf.write(self.f/'1.wav',self.fit[:4000],SR,subtype='FLOAT')
        self.write([dict(self.event,id=8,sample=33000,stop=37000,gain_l=.12,gain_r=.23)])
        cfg=dict(self.settings,edits={str(k):dict(play_full=True) for k in (7,8)})
        a,b=prepare(self.f,cfg)
        for event,channels in ((a,[.6,.3]),(b,[.12,.23])):
            out=playback_wave(self.f,event,self.bank)
            np.testing.assert_array_equal(out,self.orig*np.array(channels,'f'))
        cfg['edits']['7']['follow_envelope']=True
        a,b=prepare(self.f,cfg)
        self.assertFalse(playback_wave(self.f,a,self.bank)[1000:2500].any())
        np.testing.assert_array_equal(playback_wave(self.f,b,self.bank),self.orig*np.array([.12,.23],'f'))

    def test_unchanged_direct_audio_and_fixed_rebuilt_clip(self):
        self.event.update(envelope=[[0,.2],[2500,.9],[3999,.55]],stop=16000)
        sf.write(self.f/'1.wav',self.fit[:4000],SR,subtype='FLOAT')
        self.write()
        y,a=self.render('auto')
        np.testing.assert_array_equal(y,self.bg)
        self.assertEqual(a['gain_mode'],'原声')
        expected=self.orig[:4000]*np.array([.6,.3],'f')
        y,a=self.render('original')
        self.assertEqual((a['samples'],a['gain_mode']),(4000,'固定增益'))
        np.testing.assert_array_equal(y[12000:16000],expected)
        y,a=self.render('original',level_dbfs=-27.,play_full=True)
        self.assertAlmostEqual(a['effective_dbfs'],-27.)
        np.testing.assert_allclose(y[12000:16000],expected*a['gain'],atol=1e-7)
        _,a=self.render('original',play_full=True,mute=True)
        self.assertEqual(a['samples'],0)

    def test_missing_stop_merging_and_end_of_movie(self):
        self.event.pop('stop')
        self.event.update(speed=1.,precise=False,delay_samples=0.,speed_slope=0.)
        sf.write(self.f/'1.wav',self.fit[:4000],SR,subtype='FLOAT')
        self.write([dict(self.event,id=9,sample=12001)])
        entry=prepare(self.f,self.settings,receipt=True)[0]
        self.assertEqual((entry['members'],entry['can_extend'],entry['auto_full_samples']),([7,9],True,12001))
        y,a=self.render('auto',play_full=True,at=1.92)
        self.assertEqual((len(y),a['samples']),(96000,3840))
        x=self.orig*np.array([.6,.3],'f')
        np.testing.assert_array_equal(y[-3839:],(x[1:3840]+x[:3839])+self.bg[-3839:])
        with self.assertRaisesRegex(ValueError,'开关'):
            self.render('auto',play_full='false')

if __name__=='__main__':
    unittest.main()
