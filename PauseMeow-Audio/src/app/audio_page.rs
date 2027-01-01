//! 音频工作区，使用原片时钟和独立的后台任务。编辑只存到本次分轨旁边。
use super::*;
use crate::audio_edit::{self,Action,Edit,Mix,Outcome,Placement,Session,Task};
use engine::export::bridge::{self,Span};
use egui::{Align2,Color32,FontId,RichText,Sense,Rect,pos2,vec2};
use std::{path::PathBuf,sync::atomic::Ordering,time::Duration};
use crate::theme;

enum Undo{
    Edit(usize,Edit),
    Speed(usize,Vec<(u64,Edit)>),
    Insert{selected:usize,events:Vec<audio_edit::Event>,additions:Vec<serde_json::Value>},
}
#[derive(Default)]
struct Library {
    root:String, items:Vec<audio_edit::Template>, search:String, selected:Option<usize>, at:f64,
}

#[derive(Default)]
pub(super) struct Editor {
    pub session:Option<Session>,
    pub task:Option<Task>,
    pub player:Option<engine::audio::播音>,
    pub recent:Option<String>,
    pub test_file:Option<String>,
    mix:Option<Mix>,
    mix_plan:String,
    pr_events_only:bool,
    pr_file:Option<PathBuf>,
    selected:usize,
    filter:usize,
    query:String,
    feedback:String,
    error:Option<String>,
    zoom:usize,
    output_view:bool,
    dragging:Option<(usize,f32)>,
    reveal:bool,
    playing:String,
    undo:Vec<Undo>,
    side:usize,
    library:Library,
    closed:[bool;4],
    swapped:bool,
    pending_delete:bool,
}

fn accent(ui:&egui::Ui)->Color32 {
    theme::数值色(ui)
}
fn weak(ui:&egui::Ui)->Color32 {super::export_page::导出说明色(ui)}
fn primary(ui:&mut egui::Ui,label:&str,enabled:bool)->bool{
    ui.add_enabled_ui(enabled,|ui|super::绘制主按钮(ui,label)).inner
}
fn time(sec:f64)->String{
    let ms=(sec.max(0.)*1000.).round() as u64;
    format!("{:02}:{:02}.{:03}",ms/60000,ms/1000%60,ms%1000)
}
fn header(ui:&mut egui::Ui,text:&str,swapped:&mut bool){
    ui.horizontal(|ui|{
        let grip=ui.add(egui::Label::new(RichText::new("⠿").color(theme::弱文字色(ui)).size(14.)).sense(Sense::click_and_drag()));
        if grip.double_clicked(){*swapped=false;}
        if grip.drag_stopped() && ui.input(|i|i.pointer.latest_pos().is_some_and(|p|
            (p.x-ui.ctx().content_rect().center().x)*(grip.rect.center().x-ui.ctx().content_rect().center().x)<0.)){
            *swapped=!*swapped;
        }
        grip.on_hover_cursor(egui::CursorIcon::Grab).on_hover_text("拖到另一侧交换两栏，双击恢复");
        ui.label(RichText::new(text).size(14.).strong());
    });
    theme::内部分隔线(ui);
}
fn group(ui:&mut egui::Ui,text:&str,closed:&mut bool)->bool{
    let (toggle,reset)=theme::属性组头(ui,text,!*closed);
    if toggle{*closed=!*closed;}
    reset
}
impl App {
    pub(super) fn 启动音频任务(&mut self,action:Action){
        if self.exporting || self.sound_editor.task.is_some(){return}
        let Some(src)=self.video.clone() else {self.sound_editor.error=Some("请先打开原片".into());return};
        let Some(ff)=engine::decode::resolve_ffmpeg("") else {self.sound_editor.error=Some("请在设置中选择 FFmpeg".into());return};
        if let Action::Recognize(ref bank)|Action::Catalog(ref bank)=action {
            if bank.trim().is_empty() || !std::path::Path::new(bank).is_dir(){
                self.sound_editor.error=Some("请先选择自己的音效模板文件夹".into());return;
            }
            self.保存重放设置();
        }
        self.设置播放(false);
        let editor=&mut self.sound_editor;
        editor.player=None;
        editor.error=None;
        editor.feedback.clear();
        if let Action::Mix(_,plan)=&action {
            editor.mix_plan=plan.clone();
            editor.mix=None;
        }
        editor.task=Some(Task::start(src,ff,self.pause_sound.bank.clone(),action));
    }

    fn 播放分轨(&mut self,path:PathBuf,seconds:f64,what:&str) {
        let editor=&mut self.sound_editor;
        editor.player=None;
        let ff=engine::decode::resolve_ffmpeg("").unwrap_or_else(||"ffmpeg".to_owned());
        match engine::audio::播音::起(&ff,&path.to_string_lossy(),1000.,(seconds*1000.).round() as usize){
            Ok(player)=>{
                editor.player=Some(player);
                editor.playing=what.to_string();
                editor.error=None;
            }
            Err(e)=>editor.error=Some(e),
        }
    }

    pub(super) fn 音频任务步进(&mut self,ctx:&egui::Context){
        if self.dump && self.video.is_some() {
            if let Some(file)=self.sound_editor.test_file.take(){
                self.启动音频任务(Action::Load(file));
            }
        }
        let editor=&mut self.sound_editor;
        if let Some(p)=&mut editor.player {
            ctx.request_repaint_after(Duration::from_millis(35));
            if let Err(e)=p.步进(){
                editor.error=Some(e);
                editor.player=None;
            }else if p.播完(){editor.player=None;}
        }
        let Some(task)=&editor.task else{return};
        ctx.request_repaint_after(Duration::from_millis(85));
        let outcome=match task.rx.try_recv() {
            Ok(result)=>result,
            Err(std::sync::mpsc::TryRecvError::Empty)=>return,
            Err(_)=>Err("音频任务意外退出，请检查声音组件".into()),
        };
        let cancelled=task.cancel.load(Ordering::Relaxed);
        editor.task=None;
        if cancelled {editor.feedback="音频任务已取消，原有分轨不变".into();return}
        match outcome {
            Err(e)=>editor.error=Some(e),
            Ok(Outcome::Loaded(session))=>{
                self.pause_sound.events=session.folder.join("events.json").to_string_lossy().into_owned();
                self.pause_sound.speeds=session.changes.speeds.clone();
                self.pause_sound.enabled=true;
                self.keep_audio=true;
                self.音频完整导出=false;
                self.导出组展开[1]=true;
                if !self.dump {
                    audio_edit::remember(self.video.as_deref().unwrap_or(""),&session.folder);
                }
                let count=session.count();
                let selected=session.events.iter().position(|e|!session.deleted(e.id)).unwrap_or(0);
                *editor=Editor{session:Some(session),selected,recent:Some(self.pause_sound.events.clone()),
                    output_view:self.dump && std::env::var_os("ZT_AUDIO_OUTPUT").is_some(),
                    feedback:format!("已载入 {count} 声。编辑会自动保存到本次分轨旁。"),..Default::default()};
                if self.dump && std::env::var_os("ZT_AUDIO_LIBRARY").is_some(){
                    editor.side=1;
                    editor.library.search=std::env::var("ZT_AUDIO_LIBRARY").unwrap_or_default();
                    self.启动音频任务(Action::Catalog(self.pause_sound.bank.trim().to_owned()));
                }
            }
            Ok(Outcome::Catalog(root,items))=>{
                editor.feedback=format!("找到 {} 条模板，可按音效名、干员名或分类搜索。",items.len());
                editor.library.root=root;
                editor.library.items=items;
                editor.library.selected=None;
            }
            Ok(Outcome::Inserted(result))=>{
                if let Err(msg)=editor.insert_result(result){editor.error=Some(msg);return}
                self.保存音频修改();
                if self.sound_editor.error.is_none(){
                    self.sound_editor.feedback="已添加并保存。相同起音的相似音效会合成一条。".into();
                }
            }
            Ok(Outcome::Premiere(path))=>{
                editor.feedback=format!("PR 导出完成，导入 {}",path.display());
                editor.pr_file=Some(path);
            }
            Ok(Outcome::Rendered(mix))=>{
                editor.mix=Some(mix);
                editor.feedback="试听混音已生成。可以从选中事件附近或片头播放。".into();
            }
            Ok(Outcome::Solo(path,id))=>self.播放分轨(path,0.,&format!("第 {id} 声")),
        }
    }

    fn 音频时间线(&self)->Result<((usize,usize),Vec<Span>),String>{
        let a=self.analysis.as_ref().ok_or("等待画面分析完成")?;
        let range=self.生效范围(a.frames);
        let keeps=engine::export::保留区间(&a.states,a.frames).into_iter()
            .filter_map(|(x,y)|{let u=x.max(range.0);let v=y.min(range.1);(u<v).then_some((u,v))})
            .collect::<Vec<_>>();
        let speeds=crate::pause_sound::parse_speeds(&self.pause_sound.speeds)?;
        let fps=self.sound_editor.session.as_ref().map_or(a.fps as f64,|s|s.fps);
        Ok((range,bridge::plan(&keeps,fps,&speeds)?))
    }

    pub(super) fn PR导出按钮(&mut self,ui:&mut egui::Ui){
        let ready=self.sound_editor.session.is_some() && self.analysis.is_some();
        let busy=self.exporting || self.sound_editor.task.is_some() || self.重放路径选择.is_some();
        if ui.add_enabled(ready && !busy,egui::Button::new("导出 PR 时间线"))
            .on_hover_text("按当前删留、范围和变速导出 XML、独立音效和原声，保存到原片旁的「原片名_PR」。")
            .on_disabled_hover_text("请等待画面分析完成，并在音频页识别或载入分轨。")
            .clicked(){
            let view=View::new(self);
            self.当前页=页面::音频;
            if let Some(plan)=view.plan {
                self.启动音频任务(Action::Premiere(self.pause_sound.events.clone(),plan,
                    self.sound_editor.pr_events_only));
            } else {self.sound_editor.error=view.error;}
        }
        if let Some(xml)=&self.sound_editor.pr_file {
            if ui.button("打开 PR 目录").on_hover_text(xml.display().to_string()).clicked(){
                if let Some(dir)=xml.parent(){
                    let _=std::process::Command::new("explorer.exe").arg(dir).spawn();
                }
            }
        }
    }

    fn 保存音频修改(&mut self){
        let editor=&mut self.sound_editor;
        editor.player=None;
        editor.mix=None;
        if let Some(s)=&mut editor.session {
            s.changes.speeds=self.pause_sound.speeds.clone();
            if let Err(e)=s.save(){editor.error=Some(e);return}
            editor.error=None;
            editor.feedback="已自动保存到 音频编辑.json".into();
        }
    }

    fn 修改事件(&mut self,index:usize,edit:Edit,undo:bool){
        let editor=&mut self.sound_editor;
        let Some(s)=&mut editor.session else{return};
        let id=s.events[index].id;
        let previous=s.changes.edits.get(&id).cloned().unwrap_or_default();
        if previous==edit{return}
        if !undo {
            if editor.undo.len()==200{editor.undo.remove(0);}
            editor.undo.push(Undo::Edit(index,previous));
        }
        s.put_edit(id,edit);
        self.保存音频修改();
    }

    fn 音频导航(&mut self,ui:&mut egui::Ui,busy:bool){
        let has=self.video.is_some();
        let ready=self.sound_editor.session.is_some();
        let muted=weak(ui);
        header(ui,"属性",&mut self.sound_editor.swapped);
        self.准备音视频组件(ui);
        ui.horizontal_wrapped(|ui|{
            if ui.add_enabled(!busy,egui::Button::new("打开视频…")).clicked(){self.选择原片或存档(false);}
            if ui.add_enabled(has&&!busy,egui::Button::new("载入分轨…")).on_hover_text("选择 events.json 或 时间线.json").clicked(){
                self.选择重放路径(ui,false);
            }
            if !ready{
                if let Some(file)=self.sound_editor.recent.clone(){
                    if ui.add_enabled(!busy,egui::Button::new("载入上次")).clicked(){self.启动音频任务(Action::Load(file));}
                }
            }else if ui.button("分轨目录").clicked(){
                if let Some(s)=&self.sound_editor.session{
                    let _=std::process::Command::new("explorer.exe").arg(&s.folder).spawn();
                }
            }
        });
        ui.add(egui::Label::new(RichText::new(if has{self.取视频名()}else{"尚未打开原片".into()}).color(muted)).truncate())
            .on_hover_text(self.video.as_deref().unwrap_or(""));
        theme::内部分隔线(ui);
        ui.horizontal(|ui|{
            ui.label("音效模板库");
            if ui.add_enabled(!busy,egui::Button::new("选择…")).clicked(){self.选择重放路径(ui,true);}
        });
        let path=ui.add_enabled(!busy,egui::TextEdit::singleline(&mut self.pause_sound.bank)
            .hint_text("自备单条音效的文件夹").desired_width(f32::INFINITY));
        if path.lost_focus(){ self.保存重放设置(); }
        path.on_hover_text(&self.pause_sound.bank);
        if ready {
            let mut all=!self.sound_editor.pr_events_only;
            if ui.add_enabled(!busy,egui::Checkbox::new(&mut all,"PR 导入完整模板库"))
                .on_hover_text("默认把所有模板放进 PR 素材箱。大型库可取消勾选，只导出本片的独立音效和原声。").changed(){
                self.sound_editor.pr_events_only=!all;
            }
        }
        ui.add_space(3.);
        if primary(ui,if ready{"重新识别音频"}else{"开始识别音频"},has && !busy){
            self.启动音频任务(Action::Recognize(self.pause_sound.bank.trim().to_owned()));
        }
        if let Some(s)=&self.sound_editor.session{
            let merged=s.events.iter().map(|e|e.members.len().saturating_sub(1)).sum::<usize>();
            let groups=s.events.iter().filter(|e|e.group_size>1).map(|e|e.group).collect::<std::collections::BTreeSet<_>>().len();
            ui.add_space(2.);
            ui.label(format!("共 {} 声    已合并 {} 声    待核对 {}",s.count(),merged,s.review))
                .on_hover_text("相似且几乎同时起音的事件按波形相加。已合并数表示因此减少的行数。");
            ui.label(RichText::new(format!("{groups} 组重叠    已修改 {} 声",s.changes.edits.len())).color(muted))
                .on_hover_text(s.folder.display().to_string());
        }
        ui.add_space(5.);
        ui.add_enabled_ui(ready&&!busy,|ui|{
            let mut floor=self.sound_editor.session.as_ref().map_or_else(audio_edit::default_floor,|s|s.changes.min_dbfs) as f32;
            let before=floor;
            if group(ui,"混音",&mut self.sound_editor.closed[0]){floor=audio_edit::default_floor() as f32;}
            if !self.sound_editor.closed[0]{
                theme::属性行(ui,"最低响度",&mut floor,-72.0..=-24.0,"dBFS",1,false,
                    "按每声最响的 50 毫秒计算。越接近 0，弱音补得越响。静音和删除优先。");
                ui.label(RichText::new("未剪处保留原声，弱音只补差额。剪切、变速或编辑时重建整组。").size(12.).color(muted))
                    .on_hover_text("暂停前的尾音顺延。暂停中起音对齐原片最近剪点。相交关系沿原片一直追到最后一声。");
            }
            if floor!=before{
                if let Some(s)=&mut self.sound_editor.session{s.changes.min_dbfs=(floor as f64*10.).round()/10.;}
                self.保存音频修改();
            }
            let mut changed=group(ui,"画面变速",&mut self.sound_editor.closed[1]);
            if changed{self.pause_sound.speeds.clear();}
            if !self.sound_editor.closed[1]{
                let speeds=ui.add(egui::TextEdit::singleline(&mut self.pause_sound.speeds)
                    .hint_text("原片开始秒,结束秒,倍率").desired_width(f32::INFINITY));
                changed|=speeds.changed();
                speeds.on_hover_text(T::重放_变速提示);
            }
            if changed{self.保存音频修改();}
        });
        ui.add_space(4.);
        if ui.button("打开音频规则").clicked(){
            if let Err(e)=std::process::Command::new("notepad.exe").arg(crate::pause_sound::rules_path()).spawn(){
                self.sound_editor.error=Some(e.to_string());
            }
        }
        if let Some(msg)=&self.重放设置提示{ui.colored_label(ui.visuals().warn_fg_color,msg);}
    }

    fn 音频属性(&mut self,ui:&mut egui::Ui,busy:bool,view:&View){
        let editor=&mut self.sound_editor;
        header(ui,"操作",&mut editor.swapped);
        let Some(s)=editor.session.as_ref() else{return};
        let deleted=s.events.len()-s.count();
        let mut scan=false;
        ui.horizontal_wrapped(|ui|{
            ui.selectable_value(&mut editor.side,0,"事件属性");
            if ui.selectable_value(&mut editor.side,1,"搜索添加").clicked(){
                editor.library.at=s.events.get(editor.selected).map_or(self.cur as f64/s.fps,|e|s.source(e)).max(0.);
                scan=editor.library.root!=self.pause_sound.bank.trim()||editor.library.items.is_empty();
            }
            ui.selectable_value(&mut editor.side,2,format!("已删除 {deleted}"));
        });
        theme::内部分隔线(ui);
        let muted=weak(ui);
        if editor.side==1{
            let lib=&mut editor.library;
            let bank=self.pause_sound.bank.trim().to_owned();
            let mut play=None;
            let mut insert=None;
            let reset_scroll=ui.horizontal(|ui|{
                if ui.add_enabled(!busy,egui::Button::new("刷新")).clicked(){scan=true;}
                let search=ui.add(egui::TextEdit::singleline(&mut lib.search).desired_width(f32::INFINITY)
                    .hint_text("搜索音效、干员、分类…"));
                if search.changed(){lib.selected=None;}
                search.changed()
            }).inner;
            if bank!=lib.root || lib.items.is_empty(){
                ui.label(if busy{"正在读取模板…"}else{"在左栏选择模板库，然后点刷新。"});
            }else{
                let q=lib.search.trim().to_lowercase();
                let rows=lib.items.iter().enumerate().filter_map(|(i,t)|(q.is_empty()||t.matches(&q)).then_some(i)).collect::<Vec<_>>();
                if lib.selected.is_none(){lib.selected=rows.first().copied();}
                ui.label(RichText::new(format!("{} 个结果",rows.len())).size(12.).color(muted));
                let h=(ui.available_height()-166.).clamp(115.,465.);
                let mut scroll=egui::ScrollArea::vertical().id_salt("模板列表").max_height(h).auto_shrink([false,false]);
                if reset_scroll{scroll=scroll.vertical_scroll_offset(0.);}
                scroll
                    .show_rows(ui,37.,rows.len(),|ui,visible|{
                    for row in visible{
                        let i=rows[row];let t=&lib.items[i];
                        let (r,res)=ui.allocate_exact_size(vec2(ui.available_width(),37.),Sense::click());
                        if res.clicked(){lib.selected=Some(i);}
                        let color=crate::palette::配色(ui.visuals().dark_mode);
                        let fill=if lib.selected==Some(i){color.选中底}else if res.hovered(){color.行悬停}
                            else if row%2==1{color.交替底}else{Color32::TRANSPARENT};
                        ui.painter().rect_filled(r,2.,fill);
                        let name=if t.label.is_empty(){&t.name}else{&t.label};
                        fit_text(ui,r.translate(vec2(0.,-8.)),6.,r.width()-9.,name,13.,color.文本主色);
                        fit_text(ui,r.translate(vec2(0.,9.)),6.,r.width()-9.,&format!("{}   {}",t.category,t.template),11.,muted);
                        res.on_hover_text(&t.template);
                    }
                });
                theme::内部分隔线(ui);
                ui.horizontal_wrapped(|ui|{
                    ui.label("原片起点");
                    ui.add(egui::DragValue::new(&mut lib.at).speed(0.001).range(0.0..=604800.).fixed_decimals(4).suffix(" 秒"));
                });
                ui.horizontal_wrapped(|ui|{
                    if ui.button("当前画面").clicked(){lib.at=self.cur as f64/s.fps;}
                    if let Some(e)=s.events.get(editor.selected){
                        if ui.button("选中声起点").clicked(){lib.at=s.source(e).max(0.);}
                    }
                });
                if let Some(t)=lib.selected.and_then(|i|lib.items.get(i)){
                    ui.horizontal_wrapped(|ui|{
                        if ui.add_enabled(!busy,egui::Button::new("试听模板")).clicked(){play=Some(PathBuf::from(&bank).join(&t.template));}
                        if primary(ui,"添加音效",!busy){
                            let mut settings=s.mix_settings();
                            settings["source_sec"]=serde_json::json!(lib.at);
                            insert=Some(Action::Insert{events:self.pause_sound.events.clone(),plan:settings.to_string(),
                                library:bank.clone(),template:t.template.clone()});
                        }
                    });
                    ui.label(RichText::new("添加后可调响度和起点。原片文件保持不变。").size(12.).color(muted));
                }
            }
            if scan && !busy{self.启动音频任务(Action::Catalog(bank));}
            if let Some(path)=play{self.播放分轨(path,0.,"模板");}
            if let Some(a)=insert{self.启动音频任务(a);}
            return
        }
        if editor.side==2{
            if deleted==0{ui.label("没有已删除的音效。");}
            let mut restore=None;
            for (idx,e) in s.events.iter().enumerate().filter(|(_,e)|s.deleted(e.id)){
                ui.horizontal(|ui|{
                    if ui.add_enabled(!busy,egui::Button::new("恢复")).clicked(){restore=Some(idx);}
                    ui.add(egui::Label::new(format!("{}  {}",time(s.source(e)),e.title())).truncate()).on_hover_text(&e.name);
                });
            }
            if let Some(idx)=restore{
                let mut change=s.changes.edits.get(&s.events[idx].id).cloned().unwrap_or_default();
                change.deleted=false;
                editor.focus(idx);
                self.修改事件(idx,change,false);
            }
            return
        }
        let idx=editor.selected;
        let Some(e)=s.events.get(idx).filter(|e|!s.deleted(e.id)) else{
            ui.label("暂无事件。可以搜索添加，或在「已删除」恢复。");return
        };
        let src=s.source(e);
        let loc=view.locations.get(idx).and_then(Option::as_ref);
        let mut edit=s.changes.edits.get(&e.id).cloned().unwrap_or_default();
        let old=edit.clone();
        let id=e.id;let fps=s.fps;
        let merged=if e.members.len()>1{format!("    合并 {} 声",e.members.len())}else{String::new()};
        let typ=if e.manual{"手动添加".to_owned()}else{format!("第 {id} 声")};
        ui.add(egui::Label::new(RichText::new(e.title()).strong().size(14.)).truncate()).on_hover_text(e.aliases.join("\n"));
        ui.label(RichText::new(format!("{typ}    {}    第 {} 组{merged}",e.category,e.group)).color(muted).size(12.))
            .on_hover_text(format!("组内 {} 声   匹配分 {:.3}   原编号 {:?}",e.group_size,e.score,e.members));
        ui.label(format!("原片  {}    时长 {:.3} 秒",time(src),e.duration()));
        if let Some(pos)=loc{
            let dest=edit.at.unwrap_or(pos.output)+edit.offset_ms/1000.;
            let text=if edit.mute {"已静音".to_owned()}else if dest>=view.duration {"超出成片末尾".to_owned()}
                else if let Some((frame,left))=pos.cut{format!("成片  {}    暂停{} · 第 {frame} 帧",time(dest),if left{"起点"}else{"终点"})}
                else {format!("预计成片  {}",time(dest))};
            ui.label(RichText::new(text).color(accent(ui))).on_hover_text("按默认规则估算。手写规则以试听混音为准。");
        } else if view.plan.is_some(){ui.colored_label(theme::警示色(ui),"超出本次导出范围");}
        if let Some(detail)=editor.mix.as_ref().filter(|_|view.plan.as_deref()==Some(editor.mix_plan.as_str()))
            .and_then(|mix|mix.detail(id)){
            ui.label(RichText::new(detail).size(12.).color(accent(ui))).on_hover_text("试听中单声的实际电平，按最响 50 毫秒计算。");
        }
        let mut solo=false;let mut jump=false;let mut remove=std::mem::take(&mut editor.pending_delete);
        let mut apply_all=None;
        ui.horizontal_wrapped(|ui|{
            solo=ui.add_enabled(!busy,egui::Button::new("单听分轨")).on_hover_text("单听所选模板速度、播放长度和增益模式。最终响度、播放上限、画面变速和剪点请用底部的试听混音。").clicked();
            jump=ui.button("定位").on_hover_text("在工作页定位到原片起音").clicked();
            remove|=ui.add_enabled(!busy,egui::Button::new("删除")).on_hover_text("Delete 删除，Ctrl+Z 撤销。分轨文件会保留。").clicked();
        });
        ui.add_space(4.);
        ui.add_enabled_ui(!busy,|ui|{
            if group(ui,"声音",&mut editor.closed[2]){
                edit.level_dbfs=None;edit.gain_pct=100.;edit.mute=false;edit.template_speed="auto".into();
                edit.play_full=false;edit.follow_envelope=false;
            }
            if !editor.closed[2]{
                if e.can_extend || edit.play_full{
                    if let Some(i)=theme::属性开关(ui,"播放长度",&["按识别","完整播完"],edit.play_full as usize,
                        "从当前起音位置播放到模板结尾。完整播完会忽略播放上限，超出成片的尾音仍会截断。",busy){
                        edit.play_full=i==1;
                    }
                    let current=e.play_duration(&edit.template_speed);
                    let full=e.full_duration(&edit.template_speed).map_or("需模板库".into(),|v|format!("{v:.3} 秒"));
                    ui.label(RichText::new(format!("中途停止 {current:.3} 秒    完整 {full}")).size(11.5)
                        .color(if edit.play_full{accent(ui)}else{theme::警示色(ui)}));
                }
                if !e.manual && !e.template.is_empty(){
                    let choices=["auto","initial","original"];
                    let disabled:&[usize]=if e.can_initial{&[]}else{&[1]};
                    if let Some(i)=theme::属性下拉(ui,"模板速度",&["自动精修","不精修 · 初速","原速 1×"],
                        choices.iter().position(|&v|v==edit.template_speed).unwrap_or(0),
                        &["沿用已匹配分轨的速度和漂移","保留初次匹配到的固定倍率，去掉后续微调和漂移","直接以模板本身的 1 倍速重放"],
                        "只影响选中的声音。下面的重放方式仍可单独控制与画面变速的关系。",busy,disabled){
                        edit.template_speed=choices[i].into();
                    }
                    let initial=e.initial_speed.map_or_else(||"无记录".to_owned(),|v|format!("{v:.6}×"));
                    let speed=e.speed.unwrap_or(1.);
                    let hint=if e.can_initial{"不精修时使用初速。原速 1× 会取消游戏中的变调。"}
                        else{"旧识别目录缺少初速。可恢复修订记录.json 或选择原速 1×。"};
                    ui.label(RichText::new(format!("初速 {initial}    匹配结果 {speed:.6}×")).color(muted).size(11.5)).on_hover_text(hint);
                    let ids=s.matching_ids(&e.template);
                    ui.horizontal_wrapped(|ui|{
                        if ids.len()>1{
                            let unavailable=edit.template_speed=="initial" && s.events.iter()
                                .any(|v|v.template==e.template&&!v.manual&&!s.deleted(v.id)&&!v.can_initial);
                            if ui.add_enabled(!busy&&!unavailable,egui::Button::new(format!("应用到同模板的 {} 声",ids.len())).small())
                                .on_hover_text(format!("只同步本片中同一模板的速度选项，保留各声自己的初速、响度和时间。\n{}",e.template))
                                .on_disabled_hover_text("有事件缺少初速记录，无法统一使用初速").clicked(){
                                apply_all=Some((ids,edit.template_speed.clone()));
                            }
                        }
                        if edit.template_speed!="auto" && !e.can_extend{
                            ui.label(RichText::new(format!("重放 {:.3} 秒",e.replay_duration(&edit))).color(accent(ui)).size(12.));
                        }
                    });
                }
                let base=e.level_dbfs.map_or("静音".into(),|v|format!("{v:.1} dBFS"));
                theme::属性只读行(ui,"分轨响度",&base,"最响 50 毫秒的双声道均方根电平");
                let tip="默认每次播放只设一次增益，保留模板本身的强弱。跟随识别会重现这一次录音的音量变化。未重建的区域直接使用原声。";
                if e.has_envelope{
                    if let Some(i)=theme::属性开关(ui,"增益模式",&["固定","跟随识别"],edit.follow_envelope as usize,tip,busy){
                        edit.follow_envelope=i==1;
                    }
                }else{
                    theme::属性只读行(ui,"增益模式","固定",tip);
                }
                let mut db=e.requested(&edit).max(s.changes.min_dbfs).min(0.) as f32;
                if theme::属性行(ui,"播放响度",&mut db,s.changes.min_dbfs as f32..=0.,"dBFS",1,false,
                    "拖动或单击输入分贝值，最低响度在左栏设置。"){
                    edit.gain_pct=100.;edit.level_dbfs=Some(((db as f64*10.).round()/10.).max(s.changes.min_dbfs));
                }
                if let Some(v)=theme::属性开关(ui,"静音",&["关","开"],edit.mute as usize,"静音优先于最低响度",busy){edit.mute=v==1;}
            }
            if group(ui,"时间",&mut editor.closed[3]){
                edit.offset_ms=0.;edit.at=None;edit.limit_ms=0.;edit.mode="auto".into();
            }
            if !editor.closed[3]{
                let modes=["auto","natural","tempo","rate"];
                if let Some(i)=theme::属性下拉(ui,"重放方式",&["按规则","原速顺延","变速保调","变速变调"],
                    modes.iter().position(|&m|m==edit.mode).unwrap_or(0),&["使用音频规则","尾音跨剪点","变速并保持音高","音高随速度变化"],
                    "默认使用音频规则",busy,&[]){edit.mode=modes[i].into();}
                ui.horizontal_wrapped(|ui|{
                    ui.label("起点微调");
                    ui.add(egui::DragValue::new(&mut edit.offset_ms).range(-86400000.0..=86400000.).speed(1.).suffix(" ms"));
                    if ui.small_button("−1 帧").clicked(){edit.offset_ms-=1000./fps;}
                    if ui.small_button("+1 帧").clicked(){edit.offset_ms+=1000./fps;}
                });
                ui.horizontal_wrapped(|ui|{
                    let mut fixed=edit.at.is_some();
                    if ui.checkbox(&mut fixed,"指定成片起点").changed(){edit.at=fixed.then(||loc.map_or(0.,|p|p.output));}
                    if let Some(at)=edit.at.as_mut(){ui.add(egui::DragValue::new(at).speed(0.001).range(0.0..=604800.).fixed_decimals(3).suffix(" 秒"));}
                });
                if edit.play_full{
                    theme::属性只读行(ui,"播放上限","已忽略","切回按识别可恢复手动上限。");
                }else{
                    ui.horizontal_wrapped(|ui|{
                        ui.label("播放上限");
                        ui.add(egui::DragValue::new(&mut edit.limit_ms).range(0.0..=86400000.).speed(2.).suffix(" ms"));
                        if edit.limit_ms>0.{
                            if ui.small_button("取消上限").clicked(){edit.limit_ms=0.;}
                        }else{ui.small("0 为不限");}
                    });
                }
            }
            if ui.button("恢复这条的默认设置").clicked(){edit=Edit::default();}
        });
        let render_solo=solo&&e.needs_replay(&edit);
        let path=(solo&&!render_solo).then(||s.stem(e));
        let solo_plan=render_solo.then(||s.mix_settings().to_string());
        if remove&&!busy{
            edit.deleted=true;
            editor.selected=s.events.iter().enumerate().filter(|(j,v)|*j!=idx&&!s.deleted(v.id))
                .min_by_key(|(j,_)|(j.abs_diff(idx),*j<idx)).map_or(0,|(j,_)|j);
            editor.reveal=true;
        }
        if let Some(path)=path{
            match path{Ok(p)=>self.播放分轨(p,0.,&format!("第 {id} 声")),Err(e)=>self.sound_editor.error=Some(e)}
        }
        if let Some(plan)=solo_plan{
            self.启动音频任务(Action::Solo(self.pause_sound.events.clone(),plan,id));
        }
        if jump{
            if let Some(a)=&self.analysis{
                self.cur=((src*fps).floor().max(0.) as usize).min(a.frames.saturating_sub(1));
                self.当前页=页面::工作;
            }
        }
        if old!=edit{self.修改事件(idx,edit,false);}
        if let Some((ids,choice))=apply_all{
            let editor=&mut self.sound_editor;
            if let Some(s)=&mut editor.session{
                let prior=s.set_speed(&ids,&choice);
                if !prior.is_empty(){
                    if editor.undo.len()==200{editor.undo.remove(0);}
                    editor.undo.push(Undo::Speed(idx,prior));
                    self.保存音频修改();
                }
                if self.sound_editor.error.is_none(){
                    self.sound_editor.feedback=format!("本片同模板的 {} 声已使用相同的速度选项。",ids.len());
                }
            }
        }
    }

    fn 音频底栏(&mut self,ui:&mut egui::Ui,busy:bool,view:&View){
        let editor=&mut self.sound_editor;
        if let Some(task)=&editor.task {
            let (v,msg)=task.state.lock().map(|s|(s.progress,s.stage.clone())).unwrap_or_default();
            ui.horizontal(|ui|{
                ui.label(task.name);
                ui.add(egui::ProgressBar::new(v).desired_width(180.).show_percentage());
                if ui.button("取消").clicked(){task.cancel.store(true,Ordering::Relaxed);}
                ui.add(egui::Label::new(msg).truncate());
            });
            return
        }
        let mut request=None;
        let mut play=None;
        let mut undo=!busy&&!ui.ctx().egui_wants_keyboard_input()&&ui.input(|i|i.modifiers.command&&i.key_pressed(egui::Key::Z));
        ui.horizontal(|ui|{
            if let Some(session)=&editor.session{
                let id=session.events.get(editor.selected).map(|e|e.id);
                if ui.add_enabled(!busy&&!editor.undo.is_empty(),egui::Button::new("撤销上次修改")).clicked(){undo=true;}
                theme::内部竖线(ui);
                if ui.add_enabled(!busy && view.plan.is_some(),egui::Button::new("生成试听混音"))
                    .on_hover_text("按当前画面删留、变速和音频编辑生成临时 WAV，无需导出视频").clicked(){
                    if let Some(plan)=&view.plan{request=Some(Action::Mix(self.pause_sound.events.clone(),plan.clone()));}
                }
                if let Some(mix)=editor.mix.as_ref().filter(|_|view.plan.as_deref()==Some(editor.mix_plan.as_str())){
                    if ui.button("从头听").clicked(){play=Some((mix.file(),0.));}
                    let at=id.and_then(|id|mix.onset(id));
                    if ui.add_enabled(at.is_some(),egui::Button::new("从选中处听")).on_hover_text("从实际混音起点前半秒播放").clicked(){
                        play=Some((mix.file(),(at.unwrap_or(0.)-0.5).max(0.)));
                    }
                }
            }
            if let Some(player)=&editor.player{
                theme::内部竖线(ui);
                ui.label(format!("{}  {:.1} 秒",editor.playing,player.位置秒()));
                if ui.button("停止试听").clicked(){editor.player=None;}
            }else{
                let text=if let Some(err)=editor.error.as_ref().or(view.error.as_ref()){
                    RichText::new(err).color(ui.visuals().warn_fg_color)
                }else{RichText::new(&editor.feedback).color(weak(ui))};
                ui.add(egui::Label::new(text.clone()).truncate()).on_hover_text(text);
            }
        });
        if undo {
            match editor.undo.pop(){
                Some(Undo::Edit(idx,edit))=>{
                    editor.focus(idx);
                    self.修改事件(idx,edit,true);
                }
                Some(Undo::Speed(idx,prior))=>{
                    if let Some(s)=&mut editor.session{
                        for (id,edit) in prior{s.put_edit(id,edit);}
                    }
                    editor.focus(idx);
                    self.保存音频修改();
                }
                Some(Undo::Insert{selected,events,additions})=>{
                    if let Some(s)=&mut editor.session{
                        s.events=events;
                        s.changes.additions=additions;
                    }
                    editor.focus(selected);
                    self.保存音频修改();
                }
                None=>{}
            }
        }
        if let Some(action)=request{self.启动音频任务(action);}
        if let Some((path,start))=play{self.播放分轨(path,start,"混音");}
    }

    pub(super) fn 绘制音频页(&mut self,ui:&mut egui::Ui){
        let busy=self.sound_editor.task.is_some()||self.重放路径选择.is_some()||self.exporting;
        let width=ui.available_width();
        let ready=self.sound_editor.session.is_some();
        let dlss=self.导出DLSS倍率().is_some();
        let mut view=View::new(self);
        egui::Panel::bottom("音频底栏").exact_size(46.).resizable(false).show(ui,|ui|{
            ui.horizontal_centered(|ui|{
                if ready{
                    ui.with_layout(egui::Layout::right_to_left(egui::Align::Center),|ui|{
                        let label=if dlss{"切换 GPU 并前往导出"}else{"前往导出"};
                        if primary(ui,label,!busy && self.analysis.is_some()){
                            if dlss{self.导出硬件=1;}
                            self.keep_audio=true;self.pause_sound.enabled=true;
                            self.音频完整导出=false;self.导出组展开[1]=true;
                            self.当前页=页面::导出;
                        }
                        self.PR导出按钮(ui);
                        ui.with_layout(egui::Layout::left_to_right(egui::Align::Center),|ui|self.音频底栏(ui,busy,&view));
                    });
                }else{self.音频底栏(ui,busy,&view);}
            });
        });
        // An undo can replace the full list of events. Rebuild its projection
        // before rendering any control using the changed indices.
        if ready && view.locations.len()!=self.sound_editor.session.as_ref().unwrap().events.len(){
            view=View::new(self);
        }
        if !busy&&!ui.ctx().egui_wants_keyboard_input()&&self.sound_editor.side==0{
            self.sound_editor.pending_delete=ui.input(|i|i.key_pressed(egui::Key::Delete));
        }
        if self.sound_editor.session.as_ref().is_some_and(|s|s.count()>0){
            let mut moved=None;
            egui::Panel::bottom("音效时间线").exact_size(201.).resizable(false).show(ui,|ui|{
                moved=self.sound_editor.timeline(ui,&view,busy);
            });
            if let Some((index,edit))=moved{self.修改事件(index,edit,false);}
        }
        let swap=self.sound_editor.swapped && ready;
        for controls in [false,true]{
            if controls&&!ready{continue}
            let id=if controls{"音频属性"}else{"音频库"};
            let size=if controls{(width*0.25).clamp(262.,358.)}else{(width*0.21).clamp(209.,304.)};
            let panel=if controls!=swap{egui::Panel::right(id)}else{egui::Panel::left(id)};
            panel.default_size(size).min_size(if controls{252.}else{183.}).max_size((width*0.36).max(size))
                .resizable(true).show(ui,|ui|{
                egui::ScrollArea::vertical().id_salt(id).auto_shrink([false,false]).show(ui,|ui|{
                    ui.set_width(ui.available_width());
                    if controls{self.音频属性(ui,busy,&view);}else{self.音频导航(ui,busy);}
                });
            });
        }
        egui::CentralPanel::default_margins().show(ui,|ui|{
            if ready{
                self.sound_editor.center(ui,&view,busy);
            }else{
                ui.add_space((ui.available_height()*0.31).max(10.));
                let busy=self.sound_editor.task.is_some();
                ui.vertical_centered(|ui|{
                    ui.label(RichText::new(if busy{"正在分析原片音轨"}else{"音效事件"}).size(22.).strong());
                    ui.add_space(10.);
                    if busy {ui.spinner();ui.label("可以返回工作页调整画面，识别会继续运行。");}
                    else if self.video.is_none(){ui.label("先打开原片，再选择音效模板库。");}
                    else{
                        ui.label("从左侧开始识别，或载入这条原片的已有分轨。");
                        ui.label(RichText::new("可以试听、搜索添加、删除和调整每一声。").color(weak(ui)));
                    }
                    if let Some(e)=&self.sound_editor.error{ui.colored_label(ui.visuals().warn_fg_color,e);}
                });
            }
        });
    }
}

#[derive(Default)]
struct View {
    locations:Vec<Option<Placement>>, spans:Vec<Span>, duration:f64,
    plan:Option<String>,error:Option<String>,
}
impl View {
    fn new(app:&App)->Self {
        let Some(s)=&app.sound_editor.session else{return Self::default()};
        match app.音频时间线(){
            Ok((range,spans))=>{
                let locations=s.events.iter().map(|e|audio_edit::place(e.sample,s.offset,s.fps,range,&spans)).collect();
                let duration=spans.last().unwrap().out_end as f64/s.fps;
                let plan=Some(bridge::json(&spans,s.fps,(app.导出范围==1).then_some(range),Some(&s.mix_settings())));
                Self{locations,spans,duration,plan,error:None}
            }
            Err(e)=>Self{error:Some(e),..Default::default()},
        }
    }
}

fn fit_text(ui:&egui::Ui,rect:Rect,x:f32,width:f32,text:&str,size:f32,color:Color32) {
    let bound=Rect::from_min_size(pos2(rect.left()+x,rect.top()),vec2(width.max(0.),rect.height()));
    ui.painter().with_clip_rect(bound.intersect(ui.clip_rect())).text(
        pos2(bound.left(),bound.center().y),Align2::LEFT_CENTER,text,FontId::proportional(size),color);
}

fn projected(s:&Session,idx:usize,view:&View)->Option<(f64,f64)>{
    let pos=view.locations.get(idx)?.as_ref()?;
    let e=&s.events[idx];
    let mut start=pos.output;
    let mut duration=e.duration();
    if let Some(c)=s.changes.edits.get(&e.id) {
        duration=e.replay_duration(c);
        start=c.at.unwrap_or(start)+c.offset_ms/1000.;
        if c.mode=="rate" || c.mode=="tempo"{
            duration/=pos.ratio;
        }
        if !c.play_full && c.limit_ms>0. {duration=duration.min(c.limit_ms/1000.);}
    }
    Some((start,duration))
}

struct StripResult{selected:Option<usize>,moved:Option<(usize,Edit)>}
fn strip(ui:&mut egui::Ui,s:&Session,selected:usize,view:&View,zoom:usize,
         output:bool,drag:&mut Option<(usize,f32)>,busy:bool)->StripResult{
    let spans=&view.spans;
    let draggable=output && !busy;
    if !draggable {*drag=None;}
    let (area,response)=ui.allocate_exact_size(vec2(ui.available_width(),155.),if draggable{Sense::click_and_drag()}else{Sense::click()});
    let colors=crate::palette::配色(ui.visuals().dark_mode);
    let p=ui.painter_at(area);
    p.rect_filled(area,2.,colors.交替底);
    let current=&s.events[selected];
    let start=if output{projected(s,selected,view).map_or(0.,|p|p.0)}else{s.source(current)};
    let duration=[6.,2.,12.,30.][zoom];
    let left=(start-duration*0.34).max(0.);
    let right=left+duration;
    let px=|sec:f64| area.left()+((sec-left)/duration) as f32*area.width();
    if output && view.duration<right {
        let x=px(view.duration).max(area.left());
        p.rect_filled(Rect::from_min_max(pos2(x,area.top()+18.),area.max),0.,Color32::from_black_alpha(32));
    }
    let bg=crate::palette::带透明(colors.危险红,36);
    let mut prev=0usize;
    for span in spans{
        if output && span.start>prev{
            let x=px(span.out_start as f64/s.fps);
            p.line_segment([pos2(x,area.top()+18.),pos2(x,area.bottom())],(1.,colors.危险红));
        } else if !output && span.start>prev{
            let a=px(prev as f64/s.fps).max(area.left());
            let b=px(span.start as f64/s.fps).min(area.right());
            if a<b{
                p.rect_filled(Rect::from_min_max(pos2(a,area.top()+18.),pos2(b,area.bottom())),0.,bg);
                if b-a>38. {
                    p.text(pos2((a+b)/2.,area.bottom()-9.),Align2::CENTER_CENTER,"剪去",FontId::proportional(11.),weak(ui));
                }
            }
        }
        prev=span.end;
    }
    let step=duration/6.;
    for i in 0..=6{
        let t=((left/step).ceil()+i as f64)*step;
        let x=px(t);
        p.line_segment([pos2(x,area.top()+18.),pos2(x,area.bottom())],(1.,ui.visuals().widgets.noninteractive.bg_stroke.color));
        p.text(pos2(x+3.,area.top()+9.),Align2::LEFT_CENTER,format!("{t:.2} s"),FontId::proportional(11.),weak(ui));
    }
    let mut next=StripResult{selected:None,moved:None};
    let mut lanes=[f32::NEG_INFINITY;5];
    let mut overflow=0;
    let mut hover=None;
    let point=response.hover_pos();
    let origin=ui.input(|i|i.pointer.press_origin());
    let pointer=ui.input(|i|i.pointer.latest_pos());
    if response.drag_started() {*drag=None;}
    for (idx,e) in s.events.iter().enumerate(){
        if s.deleted(e.id){continue;}
        let (t,len)=if output{
            let Some(v)=projected(s,idx,view) else{continue}; v
        }else{(s.source(e),e.duration())};
        let len=if output{len.min(view.duration-t)}else{len};
        if len<=0. || t>=right || t+len<=left{continue}
        let x=px(t).max(area.left());
        let end=px(t+len).min(area.right()).max(x+2.);
        let lane=if idx==selected {0} else {
            let Some(lane)=lanes.iter().position(|v|x>=*v+2.) else{overflow+=1;continue};
            lanes[lane]=end;lane+1
        };
        let r=Rect::from_min_size(pos2(x,area.top()+21.+lane as f32*19.),vec2(end-x,17.));
        if draggable && response.drag_started() {
            if let Some(pos)=origin.filter(|pt|r.contains(*pt)){*drag=Some((idx,pos.x));}
        }
        let muted=s.changes.edits.get(&e.id).is_some_and(|c|c.mute || c.gain_pct==0.);
        let (fill,fg)=if idx==selected {(colors.选中底,colors.文本主色)}
            else if muted{(colors.描边,colors.文本主色)}
            else{(crate::palette::派生::混合(colors.主题青,colors.交替底,25),colors.文本主色)};
        p.rect_filled(r,3.,fill);
        if r.width()>24.{fit_text(ui,r,4.,r.width()-6.,&format!("{}  {}",e.id,e.title()),11.,fg);}
        if point.is_some_and(|pt|r.contains(pt)){
            hover=Some(format!("第 {} 声 · {}\n{}    {:.3} 秒",e.id,e.title(),time(t),len));
            if draggable {ui.ctx().set_cursor_icon(egui::CursorIcon::Grab);}
            if response.clicked(){next.selected=Some(idx);}
        }
    }
    if let (Some((idx,x)),Some(pt))=(*drag,pointer){
        if let Some((t,len))=projected(s,idx,view){
            let delta=(pt.x-x) as f64/area.width() as f64*duration;
            let dest=(t+delta).clamp(0.,(view.duration-1./s.fps).max(0.));
            let a=px(dest);
            p.rect_filled(Rect::from_min_max(pos2(a,area.top()+21.),pos2(px(dest+len),area.top()+38.)),
                3.,crate::palette::带透明(colors.主题青,210));
            p.line_segment([pos2(a,area.top()),pos2(a,area.bottom())],(2.,accent(ui)));
            hover=Some(format!("移动到 {}  ({:+.1} ms)",time(dest),(dest-t)*1000.));
            ui.ctx().set_cursor_icon(egui::CursorIcon::Grabbing);
            if response.drag_stopped(){
                let mut change=s.changes.edits.get(&s.events[idx].id).cloned().unwrap_or_default();
                change.offset_ms=((change.offset_ms+(dest-t)*1000.)*1000.).round()/1000.;
                next.selected=Some(idx);
                next.moved=Some((idx,change));
            }
        }
    }
    if !response.dragged(){*drag=None;}
    p.line_segment([pos2(px(start),area.top()+15.),pos2(px(start),area.bottom())],(1.5,accent(ui)));
    if overflow>0 {
        p.text(area.right_bottom()-vec2(6.,9.),Align2::RIGHT_CENTER,format!("另有 {overflow} 声见列表"),FontId::proportional(11.),weak(ui));
    }
    if let Some(text)=hover{response.on_hover_text(text);}
    next
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn add_merge_and_keep_an_undo_snapshot(){
        let session=|inserted:Option<u64>,members:Vec<u64>|->Session{
            serde_json::from_value(serde_json::json!({
                "folder":"test","fps":60.0,"offset":0.0,"review":0,"inserted":inserted,
                "additions":if inserted.is_some(){vec!["local.wav"]}else{vec![]},
                "events":[{"id":1,"name":"abc","file":"a.wav","label":"部署","sample":24000,
                  "end":1.0,"score":1.0,"group":1,"group_size":1,"level_dbfs":-34.0,"members":members}]
            })).unwrap()
        };
        let mut editor=Editor{session:Some(session(None,vec![1])),side:1,..Editor::default()};
        editor.insert_result(session(Some(88),vec![1,88])).unwrap();
        let current=editor.session.as_ref().unwrap();
        assert_eq!(current.count(),1);
        assert_eq!(current.events[0].title(),"部署");
        assert_eq!(current.changes.additions.len(),1);
        assert_eq!(editor.side,0);
        let Some(Undo::Insert{events,additions,..})=editor.undo.pop() else{panic!("missing undo")};
        assert!(additions.is_empty());
        assert_eq!(events[0].members,vec![1]);
        let edit=Edit{gain_pct:50.,..Edit::default()};
        assert!((events[0].requested(&edit)+40.0206).abs()<0.001);
    }
    #[test]
    fn drag_output_keeps_source_and_moves_one_event() {
        let session:Session=serde_json::from_value(serde_json::json!({
            "folder":"test","fps":60.0,"offset":0.0,"review":0,
            "events":[{"id":1,"name":"effect","file":"a.wav","sample":48000,
              "end":2.0,"score":1.0,"group":1,"group_size":1}]
        })).unwrap();
        let spans=bridge::plan(&[(0,600)],60.,&[]).unwrap();
        let locations=vec![audio_edit::place(48000,0.,60.,(0,600),&spans)];
        let view=View{spans,locations,duration:10.,..Default::default()};
        let ctx=egui::Context::default();
        let mut drag=None;
        let mut moved=None;
        let button=|x,pressed|egui::Event::PointerButton{
            pos:pos2(x,28.),button:egui::PointerButton::Primary,pressed,modifiers:Default::default(),
        };
        for events in [vec![],vec![egui::Event::PointerMoved(pos2(120.,28.)),button(120.,true)],
            vec![egui::Event::PointerMoved(pos2(150.,28.))],vec![button(150.,false)]] {
            let input=egui::RawInput{screen_rect:Some(Rect::from_min_size(pos2(0.,0.),vec2(600.,400.))),
                events,..Default::default()};
            let _=ctx.run_ui(input,|ui|{
                let result=strip(ui,&session,0,&view,0,true,&mut drag,false);
                if result.moved.is_some(){moved=result.moved;}
            });
        }
        let (idx,change)=moved.expect("30 像素拖动未提交");
        assert_eq!(idx,0);
        assert!((change.offset_ms-300.).abs()<0.01);
        assert_eq!(session.events[0].sample,48000);
    }
}

impl Editor {
    fn focus(&mut self,idx:usize){
        self.side=0;self.filter=0;self.selected=idx;self.reveal=true;
        self.dragging=None;self.query.clear();
    }
    fn insert_result(&mut self,result:Session)->Result<(),String>{
        let session=self.session.as_mut().ok_or("没有打开分轨")?;
        if session.folder!=result.folder{return Err("原片已经切换，请重新添加".into())}
        let id=result.inserted.ok_or("缺少新增事件编号")?;
        let idx=result.events.iter().position(|e|e.members.contains(&id)).ok_or("找不到新增事件")?;
        if session.deleted(result.events[idx].id){
            return Err("相同起点已有此音效，请先从已删除里恢复。".into());
        }
        if self.undo.len()==200{self.undo.remove(0);}
        self.undo.push(Undo::Insert{selected:self.selected,
            events:std::mem::replace(&mut session.events,result.events),
            additions:std::mem::replace(&mut session.changes.additions,result.additions)});
        self.focus(idx);
        Ok(())
    }
    fn timeline(&mut self,ui:&mut egui::Ui,view:&View,busy:bool)->Option<(usize,Edit)>{
        let s=self.session.as_ref().unwrap();
        ui.horizontal_wrapped(|ui|{
            ui.label(RichText::new("时间线").strong());
            ui.selectable_value(&mut self.output_view,false,"原片");
            ui.selectable_value(&mut self.output_view,true,"成片");
            let tip=if self.output_view{"拖动音效条修改起点，竖线为剪点"}else{"红底为剪去的画面"};
            ui.label(RichText::new(tip).size(11.5).color(weak(ui)));
            ui.with_layout(egui::Layout::right_to_left(egui::Align::Center),|ui|{
                for (i,d) in [(3,"30 秒"),(2,"12 秒"),(0,"6 秒"),(1,"2 秒")]{
                    ui.selectable_value(&mut self.zoom,i,d);
                }
            });
        });
        ui.add_space(5.);
        let result=strip(ui,s,self.selected,view,self.zoom,self.output_view,&mut self.dragging,busy);
        if let Some(i)=result.selected{
            self.focus(i);
        }
        result.moved
    }
    fn center(&mut self,ui:&mut egui::Ui,view:&View,busy:bool){
        let s=self.session.as_ref().unwrap();
        if s.count()==0{
            ui.label("暂无可编辑事件，可在右栏搜索添加或恢复已删除事件。");
            return
        }
        let previous_filter=self.filter;
        ui.horizontal_wrapped(|ui|{
            ui.label(RichText::new("音效事件").strong());
            ui.add(egui::TextEdit::singleline(&mut self.query).desired_width(140.).hint_text("名称、分类或编号"));
            for (i,name) in ["全部","有重叠","暂停中","已修改","同组","中途停止"].iter().enumerate(){
                ui.selectable_value(&mut self.filter,i,*name);
            }
        });
        let query=self.query.trim().to_lowercase();
        let rows:Vec<_>=s.events.iter().enumerate().filter(|(i,e)|{
            let include=match self.filter{
                1=>e.group_size>1,
                2=>view.locations.get(*i).and_then(Option::as_ref).is_some_and(|p|p.cut.is_some()),
                3=>s.changes.edits.contains_key(&e.id),
                4=>e.group==s.events[self.selected].group,
                5=>e.can_extend,
                _=>true,
            };
            include && !s.deleted(e.id) && (query.is_empty() || e.name.to_lowercase().contains(&query)
                || e.aliases.iter().any(|a|a.to_lowercase().contains(&query))
                || e.label.to_lowercase().contains(&query) || e.category.contains(&query) || e.id.to_string()==query
                || e.members.iter().any(|n|n.to_string()==query))
        }).map(|(i,_)|i).collect();
        if previous_filter!=self.filter && self.filter==5 && !rows.is_empty() && !rows.contains(&self.selected){
            self.selected=rows[0];
            self.side=0;
            self.reveal=true;
        }
        if !busy&&!ui.ctx().egui_wants_keyboard_input()&&!rows.is_empty(){
            let key=ui.input(|i|(i.key_pressed(egui::Key::ArrowUp),i.key_pressed(egui::Key::ArrowDown)));
            if key.0||key.1{
                let current=rows.iter().position(|i|*i==self.selected).unwrap_or(0);
                self.selected=rows[if key.0{current.saturating_sub(1)}else{(current+1).min(rows.len()-1)}];
                self.reveal=true;
            }
        }
        let muted=weak(ui);
        let tone=accent(ui);
        let width=ui.available_width()-12.;
        let third=width-155.;
        let fourth=width-65.;
        let (r,_)=ui.allocate_exact_size(vec2(width,26.),Sense::hover());
        fit_text(ui,r,7.,77.,"原片起点",11.5,muted);
        fit_text(ui,r,87.,third-90.,&format!("模板  ·  {} 声",rows.len()),11.5,muted);
        fit_text(ui,r,third,88.,"起音位置",11.5,muted);
        fit_text(ui,r,fourth,63.,"编辑",11.5,muted);
        theme::内部分隔线(ui);
        if rows.is_empty(){ui.label("没有符合条件的音效。");return}
        let mut scroll=egui::ScrollArea::vertical().id_salt("音效列表").auto_shrink([false,false]);
        if self.reveal{
            if let Some(pos)=rows.iter().position(|&i|i==self.selected){
                scroll=scroll.vertical_scroll_offset(((40.+ui.spacing().item_spacing.y)*pos as f32-ui.available_height()*0.4).max(0.));
            }
            self.reveal=false;
        }
        scroll.show_rows(ui,40.,rows.len(),|ui,range|{
            for row in range {
                let idx=rows[row];
                let e=&s.events[idx];
                let (r,response)=ui.allocate_exact_size(vec2(width,40.),Sense::click());
                if response.clicked(){self.selected=idx;self.side=0;}
                let selected=self.selected==idx;
                let colors=crate::palette::配色(ui.visuals().dark_mode);
                if selected || response.hovered(){
                    ui.painter().rect_filled(r,2.,if selected{colors.选中底}else{colors.行悬停});
                }else if row%2==1{ui.painter().rect_filled(r,0.,colors.交替底);}
                let color=ui.visuals().text_color();
                fit_text(ui,r,7.,77.,&time(s.source(e)),12.,color);
                fit_text(ui,r.translate(vec2(0.,-8.)),87.,third-93.,e.title(),13.,color);
                let tag=if e.manual{"添加".into()}else{format!("#{}",e.id)};
                let level=e.level_dbfs.map_or(String::new(),|db|format!(" · {db:.1} dBFS"));
                fit_text(ui,r.translate(vec2(0.,9.)),87.,third-93.,&format!("{tag}   {} · {:.2} 秒{level}",e.category,e.duration()),11.,muted);
                let loc=match view.locations.get(idx).and_then(Option::as_ref){
                    Some(Placement{cut:Some((_,true)),..})=>"暂停起点",
                    Some(Placement{cut:Some((_,false)),..})=>"暂停终点",
                    Some(_)=>"保留段",
                    None if view.plan.is_none()=>"待计算",
                    None=>"范围外",
                };
                fit_text(ui,r,third,88.,loc,12.,if loc.starts_with("暂停"){theme::警示色(ui)}else{muted});
                let state=match s.changes.edits.get(&e.id){
                    Some(c) if c.mute || c.gain_pct==0.=>"静音",
                    Some(c) if c.play_full=>"完整播完",
                    _ if e.can_extend=>"中途停止",
                    Some(_)=>"已修改",
                    None if e.members.len()>1=>"已合并",
                    None if e.manual=>"已添加",
                    None=>"默认",
                };
                fit_text(ui,r,fourth,63.,state,12.,if state=="默认"{muted}else if state=="中途停止"{theme::警示色(ui)}else{tone});
                response.on_hover_text(format!("{}\n第 {} 组 · {} 声相交\n{}",e.aliases.join("\n"),e.group,e.group_size,e.file.display()));
            }
        });
    }
}
