//! Audio page paths and the export page's summary. Export never starts a scan.
use super::*;
use crate::audio_edit::{self,Action};

impl App {
    pub(super) fn 切换重放原片(&mut self, 新源: &str) {
        if self.video.as_deref() != Some(新源) {
            self.pause_sound.events.clear();
            self.pause_sound.speeds.clear();
            self.重放路径选择 = None;
            self.重放设置提示 = None;
            self.sound_editor = Default::default();
            self.sound_editor.recent=audio_edit::recent(新源);
            if self.dump {
                self.sound_editor.test_file=std::env::var("ZT_AUDIO_EVENTS").ok();
            }
        }
    }

    pub(super) fn 保存重放设置(&mut self) {
        self.重放设置提示=crate::pause_sound::save(&self.pause_sound).err();
    }

    pub(super) fn 选择重放路径(&mut self,ui:&egui::Ui,模板:bool){
        if self.重放路径选择.is_some(){return}
        let (tx,rx)=std::sync::mpsc::channel();
        self.重放路径选择=Some(rx);
        let ctx=ui.ctx().clone();
        std::thread::spawn(move||{
            let picker=rfd::FileDialog::new();
            let file=if 模板 {
                picker.set_title(T::重放_选择模板).pick_folder()
            }else{
                picker.set_title(T::重放_选择分析).add_filter("events.json 或 时间线.json",&["json"]).pick_file()
            };
            let _=tx.send((模板,file));
            ctx.request_repaint();
        });
    }

    pub(super) fn 接收重放路径(&mut self) {
        let Some(rx)=&self.重放路径选择 else{return};
        let response=rx.try_recv();
        if matches!(response, Err(std::sync::mpsc::TryRecvError::Empty)){return}
        self.重放路径选择=None;
        if let Ok((bank,Some(path)))=response {
            let path=path.to_string_lossy().into_owned();
            if bank {
                self.pause_sound.bank=path;
                self.保存重放设置();
            }else{
                self.启动音频任务(Action::Load(path));
            }
        }
    }

    pub(super) fn 导出设置_事件重放(&mut self,ui:&mut egui::Ui) {
        ui.indent("已识别音频",|ui|{
            ui.set_max_width((ui.available_width()-8.).max(80.));
            if let Some(s)=&self.sound_editor.session {
                ui.label(format!("保留 {} 声，已删除 {} 声",s.count(),s.events.len()-s.count()))
                    .on_hover_text(self.pause_sound.events.as_str());
                ui.small(format!("剪辑预设「{}」，最低响度 {:.1} dBFS。",crate::preset::active().name,s.changes.min_dbfs));
                if !self.pause_sound.speeds.is_empty(){
                    ui.small(format!("变速区间  {}",self.pause_sound.speeds));
                }
            } else {
                ui.label("请先识别音频，或载入已保存的分轨。");
            }
            if ui.button("打开音频编辑页").clicked(){self.当前页=页面::音频;}
        });
    }
}
