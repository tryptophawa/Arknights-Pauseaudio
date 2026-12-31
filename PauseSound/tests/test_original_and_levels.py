"""Regression tests for the editor. Independent, generated audio only."""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import soundfile as sf

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from audio_events import catalog, insert, level, prepare
from edit_timeline import SR, make_plan
from native_bridge import saved_settings
import native_rules
from sound_edit import render_audio

RULES=SimpleNamespace(FADE_MS=0,choose=native_rules.choose,background=native_rules.background)


class Playback(unittest.TestCase):
    def setUp(self):
        d=tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.path=Path(d.name)
        self.events=[]
        self.x=np.random.default_rng(33).uniform(-.002,.002,(SR*4,2)).astype('f')

    def add(self, start, length=4800, amp=.035, shape=None, status='已匹配'):
        n=len(self.events)+1
        y=np.full((length,2),amp,'f') if shape is None else np.asarray(shape,dtype='f')
        file=f'{n}.wav'
        sf.write(self.path/file,y,SR,subtype='FLOAT')
        self.x[start:start+len(y)]+=y
        self.events.append(dict(id=n,sample=start,name=f'voice{n}',file=file,status=status,end=(start+len(y))/SR))
        return y

    def render(self, cuts=(), speeds=(), edits=None, rules=RULES, **opts):
        plan=make_plan(240,60,cuts,speeds=speeds)
        plan.update(dict(audio_offset=0,edits=edits or {}))
        plan.update(opts)
        sf.write(self.path/'原声.wav',self.x,SR,subtype='FLOAT')
        (self.path/'events.json').write_text(json.dumps(dict(events=self.events)),encoding='utf8')
        a=render_audio(self.path,self.path,plan,rules,lambda *_:None)
        y=sf.read(self.path/'成片混音.wav',dtype='float32')[0]
        self.assertEqual(len(y),a['samples'])
        return y,a

    def test_independent_untouched_and_offset(self):
        self.add(7000)
        self.add(18000,status='待核对')
        y,a=self.render(rules=native_rules)
        np.testing.assert_array_equal(y,self.x)
        self.assertEqual(a['original_samples'],len(y))
        y,_=self.render(audio_offset=.01)
        np.testing.assert_array_equal(y[480:],self.x[:-480])
        self.assertFalse(y[:480].any())
        y,_=self.render(audio_offset=-.01)
        np.testing.assert_array_equal(y[:-480],self.x[480:])

    def test_original_inside_empty_and_review_only(self):
        y,a=self.render([[60,120]])
        np.testing.assert_array_equal(y,np.r_[self.x[:SR],self.x[2*SR:]])
        self.assertFalse(a['events'])
        self.add(125000,status='待核对')
        y,a=self.render()
        np.testing.assert_array_equal(y,self.x)

    def test_annotation_A_through_E_F_separate(self):
        # B lies inside A. C links A to D, D contains E. Only A and B touch
        # the cut. F starts at the exact right edge of D, a separate group.
        positions=[(38000,56000),(48100,49200),(55000,71000),(70000,83000),(81000,82300),(83000,88300)]
        for i,(a,b) in enumerate(positions):
            self.add(a,b-a,(i+1)/50.)
        y,a=self.render([[60,64]])
        rows=a['events']
        self.assertEqual([r['group_size'] for r in rows],[5,5,5,5,5,1])
        self.assertEqual([r['route'] for r in rows],['整组重建']*5+['原声'])
        self.assertEqual(rows[1]['output_sample'],48000)
        self.assertEqual(rows[1]['cut_side'],'left')
        expected=np.r_[self.x[:48000],self.x[51200:]]
        expected[38000:83000-3200]=0.
        for i,(lo,hi) in enumerate(positions[:5]):
            dest=[38000,48000,51800,66800,77800][i]
            expected[dest:dest+hi-lo]+=(i+1)/50.
        np.testing.assert_array_equal(y,expected)
        np.testing.assert_array_equal(y[79800:],self.x[83000:])
        # Editing only E also makes the entire original group eligible, not F.
        y,a=self.render(edits={'5':dict(deleted=True)})
        self.assertEqual(a['events'][4]['samples'],0)
        self.assertTrue(all(r['route']=='整组重建' for r in a['events'][:4]))
        np.testing.assert_array_equal(y[83000:],self.x[83000:])
        self.assertAlmostEqual(float(y[81900,0]),.08,6)

    def test_tail_can_land_on_an_unrelated_original(self):
        self.add(47000,10000,.05)
        self.add(95000,3000,.08)
        self.add(98500,4200,.07)
        y,a=self.render([[60,120]])
        self.assertEqual(a['events'][1]['cut_side'],'right')
        self.assertEqual(a['events'][1]['output_sample'],SR)
        self.assertAlmostEqual(y[48999,1],.13,6)
        # F remains original even when a newly shifted tail lands on top.
        np.testing.assert_allclose(y[51000:53000],self.x[99000:101000]+.05,atol=1e-7)
        np.testing.assert_array_equal(y[58000:],self.x[106000:])

    def test_single_floor_adds_only_difference(self):
        y1=self.add(17000,12000,.001)
        self.add(19000,11000,.05)
        y,a=self.render(min_dbfs=-40.)
        expected=self.x.copy()
        expected[17000:29000]+=(.01-y1)
        np.testing.assert_allclose(y,expected,atol=2e-8)
        self.assertEqual(a['events'][0]['route'],'原声补强')
        self.assertAlmostEqual(a['events'][0]['boost_db'],20.,5)
        self.assertEqual(a['events'][0]['effective_dbfs'],-40.)
        self.assertEqual(a['events'][1]['boost_db'],0.)
        self.assertEqual(len(a['events']),2)
        np.testing.assert_array_equal(y[:17000],self.x[:17000])

    def test_level_after_edits_silence_and_peak(self):
        self.add(0,5000,.05)
        self.add(8000,7500,.04)
        self.add(18000,7000,.04)
        self.add(32000,2000,0.)
        self.add(37000,5000,.95)
        self.add(39000,5000,.8)
        self.add(66000,4800,.02)
        y,a=self.render(edits={'1':dict(level_dbfs=-30.),'2':dict(mute=True),
                              '3':dict(gain_pct=0.),'7':dict(level_dbfs=-60.)},min_dbfs=-40.)
        self.assertAlmostEqual(level(y[:5000]),-30.,5)
        self.assertFalse(y[8000:15500].any())
        self.assertFalse(y[18000:25000].any())
        self.assertIsNone(a['events'][3]['effective_dbfs'])
        self.assertTrue(a['limited_ranges'])
        self.assertLessEqual(np.max(abs(y)),1.)
        self.assertAlmostEqual(level(y[66000:70800]),-40.,5)
        np.testing.assert_array_equal(y[80000:],self.x[80000:])
        self.assertRaises(ValueError,self.render,min_dbfs=float('nan'))

    def test_duplicate_folds_before_floor_and_not_real_retrigger(self):
        rng=np.random.default_rng(7)
        x=rng.normal(0,.001,size=(5000,2)).astype('f')
        self.add(60000,shape=x)
        self.add(60001,shape=x*1.5)
        self.add(60000,shape=x*.5+rng.normal(0,.00002,size=x.shape))
        self.add(60000,shape=rng.normal(0,.04,size=x.shape))
        self.add(60300,shape=x)
        y,a=self.render(min_dbfs=-72.)
        self.assertEqual(len(a['events']),3)
        self.assertEqual(set(a['events'][0]['members']),{1,2,3})
        np.testing.assert_array_equal(y,self.x)
        y,a=self.render(min_dbfs=-40.,edits={'1':dict(level_dbfs=-27.)})
        self.assertEqual(len(a['events']),3)
        self.assertEqual(a['events'][0]['effective_dbfs'],-27.)
        # An individually muted member in a legacy edit stays separate.
        y,a=self.render(edits={'1':dict(gain_pct=0.)})
        self.assertEqual(len(a['events']),4)
        self.assertEqual(a['events'][0]['members'],[1])
        self.assertEqual(a['events'][0]['samples'],0)

    def test_merge_sums_waveforms_once(self):
        self.add(12000,5000,.025)
        self.add(12000,5000,.025)
        y,a=self.render()
        self.assertEqual(len(a['events']),1)
        np.testing.assert_array_equal(y,self.x)
        self.assertAlmostEqual(a['events'][0]['effective_dbfs'],20*np.log10(.05),5)
        y,a=self.render([[16,18]])
        np.testing.assert_allclose(y[12000:15400],.05,atol=1e-7)
        # Removing 1,600 samples shifts the unrelated original after the group
        # under the reconstructed tail. Only the original group's bed is removed.
        np.testing.assert_allclose(y[15400:17000]-self.x[17000:18600],.05,atol=1e-7)

    def test_search_add_overlay_delete_save_and_reopen(self):
        settings=dict(edits={},min_dbfs=-46.,separate=[])
        bank=self.path/'库'
        bank.mkdir()
        x=np.full(2400,.001,'f')
        sf.write(bank/'b_char_set.wav',x,24000,subtype='FLOAT')
        rel=catalog(bank)[0]
        self.assertEqual(rel['label'],'干员部署')
        ident=insert(self.path,settings,bank,rel['template'],1.,0,4.)
        self.assertRaises(ValueError,insert,self.path,settings,bank,rel['template'],8.,0,4.)
        (self.path/'音频编辑.json').write_text(json.dumps(settings),encoding='utf8')
        loaded=saved_settings(self.path,{})
        self.assertEqual(loaded,settings)
        self.assertNotIn('additions',saved_settings(self.path,{'edits':{}}))
        y,a=self.render(**loaded)
        self.assertEqual(a['events'][0]['output_sample'],SR)
        self.assertAlmostEqual(level(y[SR:SR+4800]-self.x[SR:SR+4800]),-30.,5)
        insert(self.path,settings,bank,rel['template'],1.,0,4.)
        b=prepare(self.path,settings,receipt=True)
        self.assertEqual(len(b),1)
        self.assertEqual(len(b[0]['members']),2)
        self.assertAlmostEqual(b[0]['level_dbfs'],-30+20*np.log10(2),5)
        settings['edits'][str(ident)]={'deleted':True}
        y,a=self.render(**settings)
        np.testing.assert_array_equal(y,self.x)
        sf.write(self.path/'outside.wav',x,SR,subtype='FLOAT')
        self.assertRaises(ValueError,insert,self.path,settings,bank,'../outside.wav',1.,0,4.)

    def test_speed_rebuild_and_level_after_trimming(self):
        x=np.full((5000,2),.0001,'f')
        x[3000:]=.4
        self.add(55000,shape=x)
        y,a=self.render(speeds=[(1.,2.,2.)],edits={'1':dict(limit_ms=25.)})
        self.assertEqual(a['events'][0]['route'],'整组重建')
        self.assertEqual(a['events'][0]['output_sample'],51500)
        self.assertAlmostEqual(level(y[51500:52700]),-42.,5)
        np.testing.assert_array_equal(y[:48000],self.x[:48000])
        np.testing.assert_array_equal(y[72000:],self.x[96000:])

    def test_old_recording_receives_new_display_names_without_reanalysis(self):
        bank=self.path/'user'
        bank.mkdir()
        self.add(4000,2400,.01)
        self.add(4000,2400,.02)
        self.events[0]['template']='dir/x.wav'
        self.events[1]['template']='dir/y.wav'
        (bank/'dir').mkdir()
        sf.write(bank/'dir/x.wav',self.x[:2400],SR)
        (bank/'模板中文名.csv').write_text('path,label\ndir/x.wav,中文甲\ndir/y.wav,中文乙\n',encoding='utf-8-sig')
        y,a=self.render(library=str(bank))
        self.assertEqual(catalog(bank)[0]['label'],'中文甲')
        self.assertEqual(a['events'][0]['label'],'中文甲')
        self.assertIn('中文乙',a['events'][0]['aliases'])
        self.assertEqual(prepare(self.path,{'library':str(bank)},receipt=True)[0]['label'],'中文甲')
        self.assertIn('中文甲',(self.path/'声音去向.csv').read_text(encoding='utf-8-sig'))
        np.testing.assert_array_equal(y,self.x)

if __name__=='__main__':
    unittest.main()
