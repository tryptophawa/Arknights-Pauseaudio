//! Per-recognition event edits and independent, cancellable audio jobs.
use crate::engine::{export::bridge::{self,Span}, Shared};
use serde::{Deserialize,Serialize};
use std::collections::BTreeMap;
use std::path::{Path,PathBuf};
use std::sync::{Arc,Mutex,mpsc,atomic::{AtomicBool,Ordering}};
use std::{fs,time::SystemTime};

#[derive(Deserialize,Debug)]
pub struct Event {
    pub id: u64,
    pub name: String,
    #[serde(default)] pub template:String,
    pub initial_speed:Option<f64>,
    pub speed:Option<f64>,
    #[serde(default)] pub can_initial:bool,
    pub initial_samples:Option<usize>,
    pub original_samples:Option<usize>,
    #[serde(default)] pub initial_changes:bool,
    #[serde(default)] pub original_changes:bool,
    #[serde(default)] pub can_extend:bool,
    pub auto_full_samples:Option<usize>,
    pub initial_full_samples:Option<usize>,
    pub original_full_samples:Option<usize>,
    #[serde(default)] pub has_envelope:bool,
    pub fixed_dbfs:Option<f64>,
    #[serde(default)] pub label: String,
    #[serde(default)] pub category: String,
    pub file: PathBuf,
    pub sample: i64,
    pub end: f64,
    pub score: f64,
    pub group: usize,
    pub group_size: usize,
    #[serde(default)] pub members:Vec<u64>,
    #[serde(default)] pub aliases:Vec<String>,
    #[serde(default)] pub manual:bool,
    pub level_dbfs:Option<f64>,
}
impl Event {
    pub fn title(&self)->&str {
        if self.label.is_empty(){&self.name}else{&self.label}
    }
    pub fn duration(&self)->f64 { self.end-self.sample as f64/48000. }
    pub fn play_duration(&self,choice:&str)->f64 {
        match choice {
            "initial"=>self.initial_samples,
            "original"=>self.original_samples,
            _=>None,
        }.map_or_else(||self.duration(),|n|n as f64/48000.)
    }
    pub fn speed_changed(&self,choice:&str)->bool{
        match choice {"initial"=>self.initial_changes,"original"=>self.original_changes,_=>false}
    }
    pub fn full_duration(&self,choice:&str)->Option<f64>{
        match choice {
            "initial"=>self.initial_full_samples,
            "original"=>self.original_full_samples,
            _=>self.auto_full_samples,
        }.map(|n|n as f64/48000.)
    }
    pub fn replay_duration(&self,edit:&Edit)->f64{
        if edit.play_full {
            if let Some(d)=self.full_duration(&edit.template_speed){return d}
        }
        self.play_duration(&edit.template_speed)
    }
    pub fn needs_replay(&self,edit:&Edit)->bool{
        !self.manual && (edit.play_full || self.speed_changed(&edit.template_speed)
            || (self.has_envelope && !edit.follow_envelope))
    }
    pub fn requested(&self,edit:&Edit)->f64{
        let old_gain=if edit.gain_pct>0. {20.*(edit.gain_pct/100.).log10()}else{0.};
        let base=if edit.follow_envelope{self.level_dbfs}else{self.fixed_dbfs.or(self.level_dbfs)};
        edit.level_dbfs.unwrap_or_else(||base.unwrap_or(-96.)+old_gain)
    }
}

#[derive(Clone,Debug,PartialEq,Serialize,Deserialize)]
#[serde(default,deny_unknown_fields)]
pub struct Edit {
    pub mute:bool,
    pub deleted:bool,
    pub level_dbfs:Option<f64>,
    pub gain_pct:f64,
    pub offset_ms:f64,
    pub limit_ms:f64,
    pub mode:String,
    pub template_speed:String,
    pub play_full:bool,
    pub follow_envelope:bool,
    pub at:Option<f64>,
}
impl Default for Edit {
    fn default()->Self {
        Self {mute:false,deleted:false,level_dbfs:None,gain_pct:100.,offset_ms:0.,limit_ms:0.,mode:"auto".into(),
            template_speed:"auto".into(),play_full:false,follow_envelope:false,at:None}
    }
}
#[derive(Serialize,Deserialize)]
pub struct Changes {
    pub edits:BTreeMap<u64,Edit>,
    #[serde(default)] pub speeds:String,
    #[serde(default="default_floor")] pub min_dbfs:f64,
    #[serde(default)] pub additions:Vec<serde_json::Value>,
    pub separate:Option<Vec<u64>>,
}
pub fn default_floor()->f64 { crate::preset::active().audio.min_dbfs }
impl Default for Changes {
    fn default()->Self {
        Self{edits:BTreeMap::new(),speeds:String::new(),min_dbfs:default_floor(),additions:vec![],separate:Some(vec![])}
    }
}
#[derive(Deserialize)]
pub struct Session {
    pub folder:PathBuf,
    pub fps:f64,
    pub offset:f64,
    pub review:usize,
    pub events:Vec<Event>,
    pub inserted:Option<u64>,
    #[serde(default)] pub additions:Vec<serde_json::Value>,
    #[serde(skip)] pub changes:Changes,
}

fn stamp()->u128 {
    SystemTime::now().duration_since(SystemTime::UNIX_EPOCH).unwrap_or_default().as_nanos()
}
fn read<T:serde::de::DeserializeOwned>(path:&Path)->Result<T,String>{
    let bytes=fs::read(path).map_err(|e|format!("读取 {} 失败，{e}",path.display()))?;
    serde_json::from_slice(&bytes).map_err(|e|format!("无法读取 {}，{e}",path.display()))
}
fn write(path:&Path,data:&impl Serialize)->Result<(),String>{
    let text=serde_json::to_vec_pretty(data).map_err(|e|e.to_string())?;
    let tmp=path.with_extension(format!("{}.tmp",stamp()));
    fs::write(&tmp,text).and_then(|()|fs::rename(&tmp,path)).map_err(|e|{
        let _=fs::remove_file(&tmp);
        format!("无法保存 {}，{e}",path.display())
    })
}

impl Session {
    fn load(path:&Path)->Result<Self,String> {
        let mut s:Self=read(path)?;
        let edits=s.folder.join("音频编辑.json");
        if edits.is_file() {
            s.changes=read(&edits)?;
            if !(-72.0..=-24.0).contains(&s.changes.min_dbfs) {
                return Err("音频编辑文件的最低响度需要在 -72 到 -24 dBFS 之间".into())
            }
            if s.changes.separate.is_none(){s.changes.separate=Some(s.changes.edits.keys().copied().collect());}
            for (id,change) in &mut s.changes.edits {
                if !s.events.iter().any(|e|e.id==*id)
                    || !matches!(change.mode.as_str(),"auto"|"natural"|"tempo"|"rate")
                    || !matches!(change.template_speed.as_str(),"auto"|"initial"|"original")
                    || change.level_dbfs.is_some_and(|level|!(-96.0..=0.).contains(&level))
                    || !(0.0..=400.0).contains(&change.gain_pct) {
                    return Err(format!("音频编辑文件中第 {id} 声与当前识别不符"));
                }
                if change.gain_pct==0. { change.mute=true; change.gain_pct=100.; }
            }
        }
        Ok(s)
    }
    pub fn save(&self)->Result<(),String>{
        write(&self.folder.join("音频编辑.json"),&self.changes)
    }
    pub fn mix_settings(&self)->serde_json::Value {
        serde_json::json!({"edits":self.changes.edits,"min_dbfs":self.changes.min_dbfs,
            "additions":self.changes.additions,"separate":self.changes.separate})
    }
    pub fn deleted(&self,id:u64)->bool {self.changes.edits.get(&id).is_some_and(|e|e.deleted)}
    pub fn matching_ids(&self,template:&str)->Vec<u64>{
        self.events.iter().filter(|e|!template.is_empty() && !e.manual && !self.deleted(e.id) && e.template==template)
            .map(|e|e.id).collect()
    }
    pub fn set_speed(&mut self,ids:&[u64],choice:&str)->Vec<(u64,Edit)>{
        let mut old=Vec::new();
        for id in ids{
            let edit=self.changes.edits.get(id).cloned().unwrap_or_default();
            if edit.template_speed==choice{continue}
            old.push((*id,edit.clone()));
            self.put_edit(*id,Edit{template_speed:choice.to_owned(),..edit});
        }
        old
    }
    pub fn put_edit(&mut self,id:u64,edit:Edit){
        if edit==Edit::default(){self.changes.edits.remove(&id);}else{self.changes.edits.insert(id,edit);}
    }
    pub fn count(&self)->usize {self.events.iter().filter(|e|!self.deleted(e.id)).count()}
    pub fn source(&self,e:&Event)->f64{e.sample as f64/48000.+self.offset}
    pub fn stem(&self,e:&Event)->Result<PathBuf,String>{
        let path=self.folder.join(&e.file);
        let canonical=fs::canonicalize(&path).map_err(|_|"找不到单独音效文件")?;
        if canonical.extension()!=Some(std::ffi::OsStr::new("wav")) ||
            !canonical.starts_with(fs::canonicalize(&self.folder).map_err(|e|e.to_string())?){
            return Err("分轨路径无效".into());
        }
        Ok(path)
    }
}

fn last_path()->PathBuf{crate::paths::依赖目录().join("上次音频分析.json")}
pub fn remember(source:&str,folder:&Path){
    let _=write(&last_path(),&(source,folder.join("events.json")));
}
pub fn recent(source:&str)->Option<String>{
    let (video,file):(String,PathBuf)=read(&last_path()).ok()?;
    (video==source && file.is_file()).then(||file.to_string_lossy().into_owned())
}

pub struct Placement {
    pub output:f64,
    pub ratio:f64,
    pub cut:Option<(usize,bool)>, // original frame, true for pause entry
}
/// Same rounded sample clock as edit_timeline.Clock. Choose the side in source time.
pub fn place(sample:i64,offset:f64,fps:f64,range:(usize,usize),spans:&[Span])->Option<Placement>{
    let at=|f:usize|(f as f64*48000./fps).round_ties_even() as i64;
    let t=sample+(offset*48000.).round_ties_even() as i64;
    if spans.is_empty() || t<at(range.0) || t>=at(range.1) {return None}
    let i=spans.partition_point(|s|at(s.start)<=t);
    let left=i.checked_sub(1).and_then(|j|spans.get(j));
    if let Some(s)=left.filter(|s|t<at(s.end)) {
        let a=at(s.start); let b=at(s.end);
        let u=at(s.out_start); let v=at(s.out_end);
        let dest=(u+((t-a) as f64/((b-a) as f64/(v-u) as f64)).round_ties_even() as i64).min(v-1);
        return Some(Placement{output:dest as f64/48000.,ratio:(b-a) as f64/(v-u) as f64,cut:None})
    }
    let right=spans.get(i);
    let (frame,entry,out)=match (left,right) {
        (Some(l),r) if r.is_none_or(|s| t-at(l.end)<=at(s.start)-t)=>(l.end,true,l.out_end),
        (_,Some(r))=>(r.start,false,r.out_start),
        _=>return None,
    };
    Some(Placement{output:at(out) as f64/48000.,ratio:1.,cut:Some((frame,entry))})
}

struct Scratch(PathBuf);
impl Drop for Scratch {
    fn drop(&mut self){
        for file in ["收据.json","计划.json","试听/成片混音.wav","试听/声音去向.csv","试听/声音去向.json"] {
            let _=fs::remove_file(self.0.join(file));
        }
        let _=fs::remove_dir(self.0.join("试听"));
        let _=fs::remove_dir(&self.0);
    }
}
#[derive(Deserialize)]
struct Audition {
    id:u64,output_sec:Option<f64>,samples:Option<usize>,
    #[serde(default)] route:String,
    #[serde(default)] boost_db:f64,
    effective_dbfs:Option<f64>,
}
#[derive(Deserialize)]
struct MixInfo {events:Vec<Audition>}
pub struct Mix {
    work:Scratch,
    info:MixInfo,
}
impl Mix{
    pub fn file(&self)->PathBuf{self.work.0.join("试听/成片混音.wav")}
    pub fn onset(&self,id:u64)->Option<f64>{
        self.info.events.iter().find(|e|e.id==id && e.samples.unwrap_or(0)>0)?.output_sec
    }
    pub fn detail(&self,id:u64)->Option<String>{
        let e=self.info.events.iter().find(|e|e.id==id)?;
        let Some(level)=e.effective_dbfs else{return Some("本次混音中未播放这声".into())};
        let gain=if e.boost_db>0. {format!("  补强 {:.1} dB",e.boost_db)}else{String::new()};
        Some(format!("{}  {:.1} dBFS{gain}",e.route,level))
    }
}
#[derive(Deserialize)]
pub struct Template{pub template:String,pub name:String,pub label:String,pub category:String}
impl Template{
    pub fn matches(&self,query:&str)->bool{
        query.split_whitespace().all(|q| self.label.to_lowercase().contains(q) ||
            self.category.to_lowercase().contains(q) || self.template.to_lowercase().contains(q))
    }
}
pub enum Action {
    Recognize(String), Load(String), Mix(String,String), Catalog(String),
    Solo(String,String,u64),
    Premiere(String,String,bool),
    Insert{events:String,plan:String,library:String,template:String},
}
pub enum Outcome { Premiere(PathBuf), Loaded(Session), Rendered(Mix), Catalog(String,Vec<Template>), Inserted(Session), Solo(PathBuf,u64) }
pub struct Task {
    pub state:Arc<Mutex<Shared>>,
    pub cancel:Arc<AtomicBool>,
    pub rx:mpsc::Receiver<Result<Outcome,String>>,
    pub name:&'static str,
}
impl Drop for Task {
    fn drop(&mut self){self.cancel.store(true,Ordering::Relaxed)}
}
impl Task {
    pub fn start(source:String,ff:String,bank:String,what:Action)->Self{
        let state=Arc::new(Mutex::new(Shared::default()));
        let cancel=Arc::new(AtomicBool::new(false));
        let (tx,rx)=mpsc::channel();
        let name=match &what {Action::Recognize(_)=>"识别音频",Action::Load(_)=>"载入分轨",Action::Mix(..)=>"生成试听",
            Action::Catalog(_)=>"读取模板库", Action::Insert{..}=>"添加音效", Action::Solo(..)=>"单听分轨",
            Action::Premiere(..)=>"导出 PR 工程"};
        let shared=state.clone();
        let flag=cancel.clone();
        std::thread::spawn(move||{
            let result=(||{
                let exe=crate::pause_sound::bridge_path();
                if !exe.is_file(){return Err("请将 PauseSound 文件夹放在暂停喵程序旁边".into())}
                let tmp=std::env::temp_dir().join(format!("pm-sound-{}-{}",std::process::id(),stamp()));
                fs::create_dir(&tmp).map_err(|e|e.to_string())?;
                let work=Scratch(tmp);
                let receipt=work.0.join("收据.json");
                let mut cmd=bridge::audio_command(&exe,&ff)?;
                cmd.arg("--source").arg(&source).arg("--receipt").arg(&receipt);
                if matches!(&what,Action::Load(_)|Action::Mix(..)|Action::Solo(..)|Action::Premiere(..)) && !bank.trim().is_empty(){
                    cmd.arg("--library").arg(bank.trim());
                }
                match &what {
                    Action::Recognize(bank)=>{cmd.arg("--recognize").arg("--bank").arg(bank);}
                    Action::Load(events)=>{cmd.arg("--recognize").arg("--reuse").arg(events);}
                    Action::Catalog(bank)=>{cmd.arg("--catalog").arg("--bank").arg(bank);}
                    Action::Insert{events,plan,library,template}=>{
                        let p=work.0.join("计划.json");
                        fs::write(&p,plan).map_err(|e|e.to_string())?;
                        cmd.arg("--insert").arg(template).arg("--library").arg(library)
                            .arg("--reuse").arg(events).arg("--plan").arg(p);
                    }
                    Action::Mix(events,plan)|Action::Solo(events,plan,_)|Action::Premiere(events,plan,_)=>{
                        let p=work.0.join("计划.json");
                        fs::write(&p,plan).map_err(|e|e.to_string())?;
                        if let Action::Solo(_,_,id)=&what{cmd.arg("--solo").arg(id.to_string());}
                        else if let Action::Premiere(_,_,events_only)=&what {
                            cmd.arg("--premiere");
                            if *events_only {cmd.arg("--events-only");}
                        } else {cmd.arg("--preview");}
                        cmd.arg("--reuse").arg(events).arg("--plan").arg(p);
                    }
                }
                bridge::run(cmd,&shared,&flag,None,1.)?;
                match what {
                    Action::Catalog(bank)=>Ok(Outcome::Catalog(bank,read(&receipt)?)),
                    Action::Insert{..}=>Ok(Outcome::Inserted(read(&receipt)?)),
                    Action::Solo(_,_,id)=>Ok(Outcome::Solo(read(&receipt)?,id)),
                    Action::Premiere(..)=>Ok(Outcome::Premiere(read(&receipt)?)),
                    Action::Mix(..)=>{
                        let info=read(&receipt)?;
                        Ok(Outcome::Rendered(Mix{work,info}))
                    }
                    _=>Ok(Outcome::Loaded(Session::load(&receipt)?)),
                }
            })();
            let _=tx.send(result);
        });
        Self{state,cancel,rx,name}
    }
}

#[cfg(test)]
mod tests{
    use super::*;
    #[test]
    fn restore_tail_and_fixed_gain_are_independent_of_speed(){
        let e:Event=serde_json::from_value(serde_json::json!({
            "id":8,"name":"sample","file":"sample.wav","sample":0,"end":0.25,
            "group":1,"group_size":1,"score":0.9,"can_extend":true,
            "has_envelope":true,"level_dbfs":-30.0,"fixed_dbfs":-26.0,
            "auto_full_samples":96000,"initial_full_samples":72000,"original_full_samples":48000
        })).unwrap();
        let mut edit:Edit=serde_json::from_str(r#"{"limit_ms":60}"#).unwrap();
        assert!(e.needs_replay(&edit));
        assert_eq!(e.replay_duration(&edit),0.25);
        assert_eq!(e.requested(&edit),-26.);
        edit.follow_envelope=true;
        assert!(!e.needs_replay(&edit));
        assert_eq!(e.requested(&edit),-30.);
        edit.play_full=true;
        assert!(e.needs_replay(&edit));
        assert_eq!(e.replay_duration(&edit),2.);
        edit.template_speed="initial".into();
        assert_eq!(e.replay_duration(&edit),1.5);
        edit.template_speed="original".into();
        assert_eq!(e.replay_duration(&edit),1.);
        assert_eq!(serde_json::from_value::<Edit>(serde_json::to_value(&edit).unwrap()).unwrap(),edit);
    }
    #[test]
    fn template_speed_batch_preserves_other_edits_and_is_reversible(){
        let events=(1..=5).map(|n|serde_json::json!({
            "id":n,"name":"sample","template":if n==3{"other/sample.wav"}else{"bank/sample.wav"},
            "file":"sample.wav","sample":0,"end":1.0,"group":n,"group_size":1,
            "manual":n==4,"initial_samples":43200,"original_samples":38400,"score":0.9
        })).collect::<Vec<_>>();
        let mut s:Session=serde_json::from_value(serde_json::json!({
            "folder":"demo","fps":60.,"offset":0.,"review":0,"events":events
        })).unwrap();
        s.put_edit(2,Edit{mute:true,offset_ms:17.,..Edit::default()});
        s.put_edit(5,Edit{deleted:true,..Edit::default()});
        let ids=s.matching_ids("bank/sample.wav");
        assert_eq!(ids,vec![1,2]);
        let previous=s.set_speed(&ids,"initial");
        assert_eq!(s.changes.edits[&2].offset_ms,17.);
        assert!(s.changes.edits[&2].mute);
        assert_eq!(s.events[0].play_duration("initial"),0.9);
        assert_eq!(s.events[0].play_duration("original"),0.8);
        assert_eq!(s.events[0].play_duration("auto"),1.);
        assert_eq!(s.mix_settings()["edits"]["1"]["template_speed"],"initial");
        for (id,e) in previous{s.put_edit(id,e);}
        assert!(!s.changes.edits.contains_key(&1));
        assert_eq!(s.changes.edits[&2].template_speed,"auto");
        assert_eq!(serde_json::from_str::<Edit>(r#"{"gain_pct":75}"#).unwrap().template_speed,"auto");
    }
    #[test]
    fn placement_uses_original_boundaries(){
        let spans=bridge::plan(&[(30,60),(180,210),(270,360)],60.,&[(0.,1.,2.),(3.,3.5,0.5)]).unwrap();
        for (f,cut,out) in [(59,None,0.2416666667),(60,Some((60,true)),0.25),
            (120,Some((60,true)),0.25),(121,Some((180,false)),0.25),
            (180,None,0.25),(268,Some((270,false)),1.25)] {
            let p=place(f*800-720,0.015,60.,(30,360),&spans).unwrap();
            assert_eq!(p.cut,cut);assert!((p.output-out).abs()<1e-6);
        }
        assert!(place(0,0.,60.,(30,360),&spans).is_none());
    }
    #[test]
    fn edit_round_trip(){
        let mut changes:Changes=serde_json::from_str(r#"{"edits":{},"speeds":""}"#).unwrap();
        assert_eq!(changes.min_dbfs,-42.);
        changes.min_dbfs=-39.5;
        changes.edits.insert(12,Edit{offset_ms:-35.,gain_pct:80.,..Default::default()});
        let bytes=serde_json::to_vec(&changes).unwrap();
        let restored:Changes=serde_json::from_slice(&bytes).unwrap();
        assert_eq!(restored.edits[&12].offset_ms,-35.);
        assert_eq!(restored.min_dbfs,-39.5);
        let session=Session{folder:"test".into(),fps:60.,offset:0.,review:0,events:vec![],changes:restored,inserted:None,additions:vec![]};
        let spans=bridge::plan(&[(0,100)],60.,&[]).unwrap();
        let plan:serde_json::Value=serde_json::from_str(&bridge::json(&spans,60.,None,Some(&session.mix_settings()))).unwrap();
        assert_eq!(plan["min_dbfs"],-39.5);
        assert_eq!(plan["edits"]["12"]["offset_ms"],-35.);
    }
}
