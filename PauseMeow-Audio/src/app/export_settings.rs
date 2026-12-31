//! 导出设置组喵 视频音频都在这一块

use super::*;

impl 组件快照 {
    fn 所需组件(&self, 超分: u32, 插帧: u32) -> Vec<(&'static str, &'static str, bool)> {
        use engine::dlss;
        let mut 项 = vec![("NGX 核心", "_nvngx.dll", self.核心)];
        if 超分 == 1 {
            项.push(("DLAA", dlss::DLAA引擎名, self.dlaa.is_some()));
        } else {
            项.push(("DLISR 超分", dlss::引擎名, self.dlisr));
            项.push(("超分工具", dlss::工具名, self.工具超分));
        }
        if 插帧 > 1 {
            项.push(("帧生成", dlss::帧生成引擎名, self.帧生成.is_some()));
        }
        if 超分 == 1 || 插帧 > 1 {
            项.push(("DLSS 工具", dlss::帧生成工具名, self.工具zt));
        }
        项
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn DLSS组件按实际超分和插帧选择() {
        let 快照 = 组件快照 {
            核心: true,
            dlisr: true,
            工具超分: true,
            ..Default::default()
        };
        let 缺少 = |超分, 插帧| {
            快照.所需组件(超分, 插帧).into_iter()
                .filter_map(|(名, _, 存在)| (!存在).then_some(名))
                .collect::<Vec<_>>()
        };
        assert!(缺少(2, 1).is_empty());
        assert_eq!(缺少(2, 2), ["帧生成", "DLSS 工具"]);
        assert_eq!(缺少(1, 1), ["DLAA", "DLSS 工具"]);
        assert_eq!(缺少(1, 4), ["DLAA", "帧生成", "DLSS 工具"]);
        let 仅抗锯齿 = 组件快照 {
            核心: true,
            dlaa: Some(String::new()),
            工具zt: true,
            ..Default::default()
        };
        assert!(仅抗锯齿.所需组件(1, 1).iter().all(|项| 项.2));
    }
}

impl App {
    pub(super) fn 导出DLSS倍率(&self) -> Option<(u32, u32)> {
        use engine::export::{导出硬件, 导出硬件表, 插帧表, 超分倍数表};
        if 导出硬件表.get(self.导出硬件) != Some(&导出硬件::DLSS) {
            return None;
        }
        let 超分 = 超分倍数表.get(self.超分倍数).map_or(2, |档| 档.取倍数());
        let 插帧 = 插帧表.get(self.插帧帧率).map_or(1, |档| 档.取倍数());
        Some((超分, 插帧))
    }

    pub(super) fn DLSS导出限制(&self) -> Option<&'static str> {
        let (超分, _) = self.导出DLSS倍率()?;
        if self.keep_audio && self.pause_sound.enabled {
            return Some(T::DLSS重放冲突);
        }
        if !self.组件快照.核心 {
            return Some(crate::log_text::导出失败_核心缺失);
        }
        if 超分 > 1 && !self.组件快照.dlisr {
            return Some(crate::log_text::导出失败_引擎缺失);
        }
        if self.源信息.as_ref().is_some_and(|v| v.宽.max(v.高) > 8192 / 超分) {
            return Some("输出宽度或高度超过 8192 像素。请降低超分倍数。");
        }
        // 其余文件可在导出时自动查找或下载，缺少本地副本时仍允许尝试。
        None
    }

    pub(super) fn 导出设置_视频(&mut self, ui: &mut egui::Ui) {
        {
            let 名: Vec<&str> = engine::export::编码格式表
                .iter()
                .map(|f| f.取名称())
                .collect();
            let 说: Vec<&str> = engine::export::编码格式表
                .iter()
                .map(|f| f.取说明())
                .collect();
            if let Some(i) = crate::theme::属性下拉(
                ui,
                T::参数_编码格式行,
                &名,
                self.编码格式,
                &说,
                T::说明_编码格式,
                false,
                &[],
            ) {
                self.编码格式 = i;
                self.selftest
                    .mark("编码格式下拉", engine::export::编码格式表[i].取名称());
                self.存性能设置();
            }
        }
        {

            let 名: Vec<String> = engine::export::导出硬件表
                .iter()
                .map(|h| h.取显示名())
                .collect();
            let 名: Vec<&str> = 名.iter().map(String::as_str).collect();
            let 说: Vec<&str> =
                engine::export::导出硬件表.iter().map(|h| h.取说明()).collect();

            if let Some(i) = crate::theme::属性下拉(
                ui,
                "导出硬件",
                &名,
                self.导出硬件,
                &说,
                T::说明_导出硬件,
                false,
                &[],
            ) {
                self.导出硬件 = i;
                self.selftest
                    .mark("导出硬件下拉", engine::export::导出硬件表[i].取短名());
                self.存性能设置();

                if self.导出DLSS倍率().is_some() {
                    self.刷新组件快照();
                }
            }
        }

        {
            let dlss = engine::export::导出硬件表.get(self.导出硬件)
                == Some(&engine::export::导出硬件::DLSS);
            let 重放 = self.keep_audio && self.pause_sound.enabled;
            let 锁定 = 重放 || dlss;
            let mut 名: Vec<&str> = engine::export::编码效率表
                .iter()
                .map(|m| m.取名称())
                .collect();
            let 说: Vec<&str> = engine::export::编码效率表
                .iter()
                .map(|m| m.取说明())
                .collect();
            let 浮层 = if 重放 {
                名[1] = "视觉无损重编码";
                "音频重建需要按帧对齐画面和音效。已使用视觉无损重编码，切点不会吸附到关键帧。关闭事件重放和 DLSS 后可恢复原有选择。".to_owned()
            } else if dlss {
                format!(
                    "{}\n\n【当前不可用】DLSS 超分/插帧必须重新编码（无法关键帧直通）——已自动使用「视觉无损」",
                    T::说明_编码效率
                )
            } else {
                T::说明_编码效率.to_owned()
            };
            if let Some(i) = crate::theme::属性下拉(
                ui,
                T::参数_编码效率行,
                &名,
                if 锁定 { 1 } else { self.编码效率 },
                &说,
                &浮层,
                锁定,
                &[],
            ).filter(|_| !锁定) {
                self.编码效率 = i;
                self.selftest.mark(
                    "编码效率选择",
                    engine::export::编码效率表[i].取名称(),
                );
                self.存性能设置();
            }
        }

        {
            let dlss = engine::export::导出硬件表.get(self.导出硬件)
                == Some(&engine::export::导出硬件::DLSS);
            let 名: Vec<&str> = engine::export::超分倍数表
                .iter()
                .map(|m| m.取名称())
                .collect();
            let 说: Vec<&str> = engine::export::超分倍数表
                .iter()
                .map(|m| m.取说明())
                .collect();
            let 浮层 = if dlss {
                T::说明_超分分辨率.to_owned()
            } else {
                format!("【当前不可用】{}", T::超分插帧_禁用于)
            };
            if let Some(i) = crate::theme::属性下拉(
                ui,
                T::参数_超分分辨率行,
                &名,
                self.超分倍数,
                &说,
                &浮层,
                !dlss,
                &[],
            ) {
                self.超分倍数 = i;
                self.selftest
                    .mark("超分分辨率", engine::export::超分倍数表[i].取名称());
                self.存性能设置();
            }
        }
        {
            let dlss = engine::export::导出硬件表.get(self.导出硬件)
                == Some(&engine::export::导出硬件::DLSS);
            let 名: Vec<&str> = engine::export::插帧表
                .iter()
                .map(|m| m.取名称())
                .collect();
            let 说: Vec<&str> = engine::export::插帧表
                .iter()
                .map(|m| m.取说明())
                .collect();
            let 浮层 = if dlss {
                T::说明_插帧帧率.to_owned()
            } else {
                format!("【当前不可用】{}", T::超分插帧_禁用于)
            };
            if let Some(i) = crate::theme::属性下拉(
                ui,
                T::参数_插帧帧率行,
                &名,
                self.插帧帧率,
                &说,
                &浮层,
                !dlss,
                &[],
            ) {
                self.插帧帧率 = i;
                self.selftest
                    .mark("插帧帧率", engine::export::插帧表[i].取名称());
                self.存性能设置();
            }
        }

        if let Some((超分, 插帧)) = self.导出DLSS倍率() {
            let 项 = self.组件快照.所需组件(超分, 插帧);
            let 齐 = 项.iter().all(|项| 项.2);
            let 可下载: Vec<_> = 项.iter()
                .filter(|项| !项.2 && matches!(项.1, engine::dlss::帧生成引擎名 | engine::dlss::DLAA引擎名))
                .map(|项| 项.1)
                .collect();
            let 限制 = self.DLSS导出限制();
            let 就绪 = 齐 && 限制.is_none();
            ui.horizontal(|ui| {
                ui.add_space(26.0);
                ui.label(
                    egui::RichText::new(T::参数_AI引擎行)
                        .color(if ui.visuals().dark_mode {
                            crate::theme::弱文字色(ui)
                        } else {
                            super::export_page::导出说明色(ui)
                        })
                        .size(12.5),
                );
                ui.with_layout(
                    egui::Layout::right_to_left(egui::Align::Center),
                    |ui| {
                        if let Some((_名, 已, 总)) = &self.dlss下载 {
                            ui.spinner();
                            if *总 > 0 {
                                crate::theme::下载进度条(ui, *已, *总);
                            } else {
                                ui.label("下载准备中…");
                            }
                        } else {
                            if ui.small_button("重检").on_hover_text("重新检查驱动和插件文件").clicked() {
                                self.刷新组件快照();
                                ui.ctx().request_repaint();
                            }
                            if !可下载.is_empty() && ui
                                .button(T::AI引擎_下载按钮)
                                .on_hover_text(format!("下载 {}", 可下载.join("、")))
                                .clicked()
                            {
                                self.开始下载dlss引擎们(可下载);
                            }
                        }
                        let 色 = if 就绪 {
                            egui::Color32::from_rgb(80, 190, 110)
                        } else {
                            egui::Color32::from_rgb(230, 170, 70)
                        };
                        let 色 = if ui.visuals().dark_mode {
                            色
                        } else {
                            crate::palette::派生::压暗(色, if 就绪 { 50 } else { 56 })
                        };
                        ui.add(egui::Label::new(egui::RichText::new(T::AI引擎_状态(&项)).size(12.0).color(色)).wrap())
                            .on_hover_text(T::AI引擎_提示(&项));
                    },
                );
            });
            if let Some(原因) = 限制 {
                ui.colored_label(ui.visuals().warn_fg_color, 原因);
            } else if !齐 && self.dlss下载.is_none() {
                ui.small("导出时将尝试查找缺少的组件，部分工具需要联网下载。");
            }
        }
    }

    pub(super) fn 导出设置_音频(&mut self, ui: &mut egui::Ui) {
        if let Some(i) = crate::theme::属性开关(
            ui,
            "保留音频",
            &["开", "关"],
            if self.keep_audio { 0 } else { 1 },
            T::说明_音频,
            false,
        ) {
            self.keep_audio = i == 0;
            self.存性能设置();
        }

        {
            let 卡因 = if self.keep_audio {
                None
            } else {
                Some(T::音频处理_禁用于_音频关)
            };

            let 浮层 = match 卡因.filter(|f| !f.is_empty()) {
                Some(因) => format!("【当前不可用】{因}\n\n{}", T::说明_音频处理),
                None => T::说明_音频处理.to_owned(),
            };
            if let Some(i) = crate::theme::属性下拉(
                ui,
                T::参数_音频处理行,
                &T::参数_音频处理_选项,
                if self.pause_sound.enabled { 2 } else if self.音频完整导出 { 1 } else { 0 },
                &[],
                &浮层,
                卡因.is_some(),
                &[],
            ) {
                self.音频完整导出 = i == 1;
                self.pause_sound.enabled = i == 2;
                self.保存重放设置();
                self.selftest.mark(
                    "音频处理方式",
                    T::参数_音频处理_选项[i.min(2)],
                );
                self.存性能设置();
            }
        }

        if self.keep_audio && self.pause_sound.enabled {
            self.导出设置_事件重放(ui);
            return;
        }
        {
            let 卡因 = if !self.keep_audio {
                Some(T::音频处理_禁用于_音频关)
            } else if !self.音频完整导出 {
                Some(T::音频格式_禁用于_非完整导出)
            } else {
                None
            };
            let 名: Vec<&str> = engine::export::音频格式表
                .iter()
                .map(|f| f.名称)
                .collect();

            let 浮层 = match 卡因.filter(|f| !f.is_empty()) {
                Some(因) if !T::说明_音频格式.is_empty() => {
                    format!("【当前不可用】{因}\n\n{}", T::说明_音频格式)
                }
                Some(因) => format!("【当前不可用】{因}"),
                None => T::说明_音频格式.to_owned(),
            };
            if let Some(i) = crate::theme::属性下拉(
                ui,
                T::参数_音频格式行,
                &名,
                self.音频导出格式.min(名.len().saturating_sub(1)),
                &[],
                &浮层,
                卡因.is_some(),
                &[],
            ) {
                self.音频导出格式 = i.min(名.len().saturating_sub(1));
                self.selftest
                    .mark("音频导出格式", engine::export::音频格式表[self.音频导出格式].名称);
                self.存性能设置();
            }
        }
    }
}
