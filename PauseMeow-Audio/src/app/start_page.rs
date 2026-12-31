//! 开始页喵 最近存档和工作区

use super::*;

impl App {
    pub(super) fn 准备音视频组件(&mut self,ui:&mut egui::Ui){
        if self.音频组件可用{return}
        if let Some((done,total,_))=&self.下载{
            ui.label("正在准备音视频组件");
            if *total==0{ui.spinner();}else{crate::theme::下载进度条(ui,*done,*total);}
        }else if self.ff_探测中 || !self.ff_已检测 {
            ui.label("正在检查音视频组件…");
        }else{
            ui.label(if self.ff.is_some(){"音频编辑需要配套组件"}else{"首次使用需要 FFmpeg 和 FFprobe"});
            if ui.button(crate::ui_text::ffmpeg_下载按钮)
                .on_hover_text(crate::ui_text::ffmpeg_缺失说明).clicked(){self.开始下载();}
            ui.horizontal(|ui|{
                if ui.small_button("重新检测").clicked(){
                    engine::ffmpeg_setup::清理缓存();
                    self.ff_已检测=false;
                }
                if ui.small_button("指定位置…").clicked(){self.选ffmpeg();}
            });
            if !self.ff_不可用原因.is_empty(){
                ui.colored_label(crate::theme::警示色(ui),"下载或检测失败，悬停查看原因").on_hover_text(&self.ff_不可用原因);
            }
        }
        ui.add_space(6.);
    }

    pub(super) fn 绘制开始页(&mut self, ui: &mut egui::Ui) {
        let 蓝 = egui::Color32::from_rgb(0x2D, 0x8C, 0xFF);
        let 弱 = ui.visuals().weak_text_color();
        let 强 = ui.visuals().strong_text_color();

        egui::Panel::left("开始_左栏")
            .exact_size(220.0)
            .resizable(false)

            .show_separator_line(false)

            .frame(
                egui::Frame::NONE
                    .fill(crate::theme::页底(self.dark))
                    .inner_margin(egui::Margin::symmetric(10, 8)),
            )
            .show(ui, |ui| {
                let 全部 = self.存档列表.clone();
                ui.add_space(18.0);
                self.准备音视频组件(ui);
                ui.spacing_mut().button_padding = egui::vec2(14.0, 9.0);

                if ui
                    .add(
                        egui::Button::new(
                            egui::RichText::new("打开视频")
                                .color(egui::Color32::WHITE)
                                .size(13.0),
                        )
                        .fill(蓝)
                        .corner_radius(egui::CornerRadius::same(17)),
                    )
                    .clicked()
                {
                    self.open_system_dialog();
                }
                ui.add_space(6.0);
                if ui.add(egui::Button::new(egui::RichText::new("新建项目").size(13.0)).fill(egui::Color32::TRANSPARENT).stroke(egui::Stroke::NONE)).clicked() {
                    self.新建项目();
                }
                ui.add_space(6.0);

                if ui
                    .add(
                        egui::Button::new(egui::RichText::new("打开项目").size(13.0))
                            .fill(egui::Color32::TRANSPARENT)

                            .stroke(egui::Stroke::NONE)
                            .corner_radius(egui::CornerRadius::same(17)),
                    )
                    .clicked()
                {
                    self.选择原片或存档(true);
                }
                ui.add_space(12.0);
                crate::theme::内部分隔线(ui);
                ui.add_space(8.0);

                let mut 工作区们: Vec<String> = vec![String::new()];
                for e in &全部 {
                    if !e.工作区.is_empty() && !工作区们.iter().any(|w| w == &e.工作区) {
                        工作区们.push(e.工作区.clone());
                    }
                }
                ui.spacing_mut().button_padding = egui::vec2(8.0, 6.0);
                for ws in 工作区们 {
                    let 显示 = if ws.is_empty() {
                        "主页".to_string()
                    } else {
                        ws.clone()
                    };
                    let 选 = self.当前工作区 == ws;

                    let (行, 回) = ui.allocate_exact_size(
                        egui::vec2(ui.available_width(), 28.0),
                        egui::Sense::click(),
                    );
                    if 回.hovered() {
                        ui.painter().rect_filled(
                            行,
                            4.0,
                            ui.visuals().widgets.hovered.bg_fill,
                        );
                        ui.ctx().set_cursor_icon(egui::CursorIcon::PointingHand);
                    }
                    if 选 {

                        ui.painter().rect_filled(
                            行,
                            4.0,
                            if self.dark {
                                egui::Color32::from_rgb(0x2E, 0x2E, 0x2E)
                            } else {
                                egui::Color32::from_rgb(0xE2, 0xE2, 0xE2)
                            },
                        );
                    }
                    ui.painter().text(
                        egui::pos2(行.left() + 9.0, 行.center().y),
                        egui::Align2::LEFT_CENTER,
                        &显示,
                        egui::FontId::proportional(13.0),
                        ui.visuals().text_color(),
                    );
                    if 回.clicked() {
                        self.当前工作区 = ws.clone();
                    }

                    if 选 {
                        let mut 清单: Vec<(String, u64)> = 全部
                            .iter()
                            .filter(|e| e.工作区 == ws)
                            .map(|e| (e.名.clone(), e.最后操作))
                            .collect();
                        清单.sort_by(|a, b| b.1.cmp(&a.1));
                        for (名, 时) in 清单 {

                            let (回, r) = crate::theme::列表行(ui, 26.0);
                            {
                                let p = ui.painter();
                                p.text(
                                    egui::pos2(r.left() + 16.0, r.center().y),
                                    egui::Align2::LEFT_CENTER,
                                    &名,
                                    egui::FontId::proportional(12.0),
                                    ui.visuals().text_color(),
                                );
                                p.text(
                                    egui::pos2(r.right() - 8.0, r.center().y),
                                    egui::Align2::RIGHT_CENTER,
                                    相对时间(时),
                                    egui::FontId::proportional(10.0),
                                    弱,
                                );
                            }
                            ui.add_space(6.0);
                            if 回.clicked() {
                                self.打开存档(&名);
                            }
                        }
                    }
                }

                ui.with_layout(egui::Layout::bottom_up(egui::Align::LEFT), |ui| {
                    ui.add_space(10.0);
                    if ui
                        .add_sized(
                            [ui.available_width(), 30.0],
                            egui::Button::new(egui::RichText::new(T::开始_新建工作区).size(12.0))
                                .frame(false),
                        )
                        .clicked()
                    {

                    }
                });
            });

        egui::Panel::left("开始_分隔带")
            .exact_size(40.0)
            .resizable(false)
            .show_separator_line(false)

            .frame(
                egui::Frame::NONE
                    .fill(crate::theme::页底(self.dark)),
            )
            .show(ui, |_ui| {});

        egui::CentralPanel::default_margins()
            .frame(
                egui::Frame::NONE
                    .fill(crate::theme::页底(self.dark))
                    .inner_margin(egui::Margin::symmetric(20, 0)),
            )
            .show(ui, |ui| {
            ui.add_space(108.0);
            ui.vertical_centered(|ui| {

                ui.label(egui::RichText::new(T::开始_欢迎).size(24.0).color(强));
            });
            ui.add_space(14.0);
            ui.vertical_centered(|ui| {
                ui.label(egui::RichText::new("拖入原片或点击「打开视频」，自动进入工作页分析。").color(crate::theme::弱文字色(ui)));
                ui.add_space(4.0);
                ui.label(egui::RichText::new("在「音频」页选择自己的音效模板，开始识别或载入上次分轨。").color(crate::theme::弱文字色(ui)));
            });
            ui.add_space(44.0);
            ui.horizontal(|ui| {

                ui.label(egui::RichText::new(T::开始_最近使用).size(16.0).strong());

            });

            ui.add_space(8.0);

            ui.horizontal(|ui| {
                ui.label(egui::RichText::new(T::开始_列_名称).size(12.0).color(弱));
                ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {

                    ui.label(egui::RichText::new(T::开始_列_最后操作).size(12.0).color(弱));
                });
            });

            ui.add_space(4.0);
            crate::theme::内部分隔线(ui);
            ui.add_space(4.0);
            if self.存档列表.is_empty() {
                ui.add_space(24.0);
                ui.vertical_centered(|ui| {
                    ui.label(egui::RichText::new(T::开始_空_没有存档).size(12.0).color(弱));
                });
            } else {
                let mut 行: Vec<crate::save::索引条> = self
                    .存档列表
                    .iter()
                    .filter(|e| e.工作区 == self.当前工作区)
                    .cloned()
                    .collect();
                行.sort_by(|a, b| b.最后操作.cmp(&a.最后操作));
                for e in 行 {

                    let (回, r) = crate::theme::列表行(ui, 68.0);
                    {
                        let p = ui.painter();
                        p.text(
                            egui::pos2(r.left() + 8.0, r.center().y),
                            egui::Align2::LEFT_CENTER,
                            &e.名,
                            egui::FontId::proportional(14.0),
                            ui.visuals().text_color(),
                        );
                        p.text(
                            egui::pos2(r.right() - 8.0, r.center().y),
                            egui::Align2::RIGHT_CENTER,
                            相对时间(e.最后操作),
                            egui::FontId::proportional(11.0),
                            弱,
                        );
                    }

                    crate::theme::内部分隔线(ui);
                    if 回.clicked() {
                        self.打开存档(&e.名);
                    }
                }
            }
        });
    }
}
