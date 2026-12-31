//! 文件选择与项目创建都在主窗口里完成，无需第二个透明 OpenGL 窗口。
use super::*;
use std::path::{Path, PathBuf};
use std::sync::mpsc::{channel, Receiver, TryRecvError};

pub(super) fn 选择文件(存档: bool) -> Receiver<Option<PathBuf>> {
    let (tx,rx) = channel();
    std::thread::spawn(move || {
        let mut dialog = rfd::FileDialog::new();
        if 存档 {
            dialog = dialog.set_title("打开项目").add_filter("暂停喵项目", &[crate::save::扩展名]);
            let dir = crate::save::存档目录();
            if dir.is_dir() { dialog = dialog.set_directory(dir); }
        } else {
            dialog = dialog.set_title("打开视频");
        }
        let result = dialog.add_filter("视频", &["mp4","mkv","mov","avi","flv","ts","m4s","webm","m4v"])
            .add_filter("所有文件", &["*"]).pick_file();
        let _ = tx.send(result);
    });
    rx
}

fn 可用项目名(name:&str, dir:&Path) -> String {
    let mut candidate = name.to_owned();
    let mut i = 1;
    while dir.join(format!("{}.{}",candidate,crate::save::扩展名)).exists() {
        i += 1;
        candidate = format!("{name} ({i})");
    }
    candidate
}

impl App {
    pub(super) fn 检查忙碌(&mut self) -> bool {
        if self.export_rx.is_some() || self.shared.lock().unwrap_or_else(|e|e.into_inner()).running {
            self.打开错误 = Some("当前任务还在运行，请在工作页查看进度，完成后再切换视频。".into());
            return true;
        }
        false
    }

    /// 系统对话框、拖放、双击关联文件和 --open 共用。显式重新分析仍沿用原项目。
    pub(super) fn 打开用户文件(&mut self, file:&str) {
        if self.检查忙碌() { return; }
        if crate::save::是存档路径(file) {
            match std::path::absolute(file) {
                Ok(path) => self.打开存档(&path.to_string_lossy()),
                Err(e) => self.打开错误 = Some(format!("项目路径无效，{e}")),
            }
            return;
        }
        if !Path::new(file).is_file() {
            self.打开错误 = Some(T::新建_错_找不到(file));
            return;
        }
        let name = if self.video.is_none() && self.当前项目.is_some() {
            self.当前项目.clone().unwrap_or_default()
        } else {
            文件名主干(file)
        };
        let name = 可用项目名(&name, &crate::save::存档目录());
        self.start_real(file);
        if self.打开错误.is_none() { self.当前项目 = Some(name); }
    }

    pub(super) fn 新建项目窗(&mut self, ctx:&egui::Context) {
        if !self.新建窗 { return; }
        let g = &mut self.新建态;
        if let Some(rx) = &g.选择中 {
            match rx.try_recv() {
                Ok(Some(path)) => {
                    g.源 = path.to_string_lossy().into_owned();
                    if g.名称.trim().is_empty() { g.名称 = 文件名主干(&g.源); }
                    g.错误.clear();
                    g.选择中 = None;
                },
                Ok(None) | Err(TryRecvError::Disconnected) => g.选择中 = None,
                Err(TryRecvError::Empty) => ctx.request_repaint_after(std::time::Duration::from_millis(80)),
            }
        }
        let mut create = false;
        let mut cancel = false;
        let modal = egui::Modal::new(egui::Id::new("新建项目对话框")).show(ctx, |ui| {
            ui.set_width(475.);
            ui.add_space(5.);
            ui.heading(T::新建_标题);
            ui.add_space(10.);
            ui.label(T::新建_项目名);
            ui.add_sized([ui.available_width(),30.], egui::TextEdit::singleline(&mut g.名称)
                .hint_text(T::新建_项目名提示));
            ui.add_space(8.);
            ui.label(T::新建_源视频);
            ui.horizontal(|ui| {
                ui.add_sized([ui.available_width()-94.,30.],egui::TextEdit::singleline(&mut g.源)
                    .hint_text(T::新建_源提示));
                if ui.add_enabled(g.选择中.is_none(),egui::Button::new("选择视频…")).clicked() {
                    g.选择中 = Some(选择文件(false));
                }
            });
            ui.add_space(6.);
            if g.错误.is_empty() {
                ui.label(egui::RichText::new("可以只选视频，项目会自动取名。已有的同名项目会保留。")
                    .size(12.).color(crate::theme::弱文字色(ui)));
            } else {
                ui.colored_label(ui.visuals().error_fg_color, &g.错误);
            }
            ui.add_space(12.);
            ui.allocate_ui_with_layout(egui::vec2(ui.available_width(), 31.),
                egui::Layout::right_to_left(egui::Align::Center), |ui| {
                create = ui.add_enabled(g.选择中.is_none(),egui::Button::new(egui::RichText::new(T::新建_创建)
                    .color(egui::Color32::WHITE)).fill(crate::palette::原子色::按钮蓝)
                    .min_size(egui::vec2(88.,31.))).clicked();
                cancel = ui.add_sized([80.,31.],egui::Button::new(T::新建_取消)).clicked();
            });
            ui.add_space(4.);
        });
        if cancel || (g.选择中.is_none() && modal.should_close()) {
            self.新建窗 = false;
            self.新建态 = 新建窗态::default();
            ctx.request_repaint();
            return;
        }
        if !create { return; }
        let src = g.源.trim().trim_matches('"').to_owned();
        let mut name = g.名称.trim().to_owned();
        if name.is_empty() && src.is_empty() {
            g.错误 = T::新建_错_都空.into();
            return;
        }
        if !src.is_empty() && !Path::new(&src).is_file() {
            g.错误 = T::新建_错_找不到(&src);
            return;
        }
        if name.is_empty() { name = 文件名主干(&src); }
        if name.contains(['\\','/',':','*','?','"','<','>','|','\n','\r']) || name.ends_with('.') {
            g.错误 = "请使用不含路径分隔符或特殊符号的项目名称".into();
            return;
        }
        let name = 可用项目名(&name,&crate::save::存档目录());
        if self.检查忙碌() { return; }
        self.新建窗 = false;
        self.新建态 = 新建窗态::default();
        self.当前页 = 页面::工作;
        码::记日志(码::新建项目, format!("{name}（源：{src}）"));
        if !src.is_empty() {
            self.start_real(&src);
            if self.打开错误.is_some() { return; }
        } else {
            self.设置播放(false);
            self.analysis = None;
            self.切换重放原片("");
            self.video = None;
            self.live = None;
            self.tex = None;
            self.tex_ver = None;
            self.previewer = None;
            self.源信息 = None;
            self.cur = 0;
            self.pause_sound.events.clear();
            self.pause_sound.speeds.clear();
            let mut state = self.shared.lock().unwrap_or_else(|e| e.into_inner());
            state.result = None;
            state.preview = None;
            state.progress = 0.;
            state.stage.clear();
        }
        self.当前项目 = Some(name);
        ctx.request_repaint();
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn 同名视频保留旧项目() {
        let dir = std::env::temp_dir().join(format!("pm-route-test-{}",std::process::id()));
        std::fs::create_dir(&dir).unwrap();
        let p = dir.join("录屏.MuiSave");
        std::fs::write(&p, b"original").unwrap();
        assert_eq!(可用项目名("录屏",&dir), "录屏 (2)");
        assert_eq!(可用项目名("新录屏",&dir), "新录屏");
        std::fs::remove_file(&p).unwrap();
        std::fs::remove_dir(&dir).unwrap();
    }
}
