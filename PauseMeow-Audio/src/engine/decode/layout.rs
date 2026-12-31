//! PauseSound adaptation of PauseMeow's original HUD geometry.
//! Keep the existing HUD assets, NCC matcher and classifier. Choose a crop once
//! per analysis, before starting any workers. No process-wide video state.

use super::{Detector, HUD_BYTES};
use std::process::Command;

const ORIGINAL: &str = "crop=iw*0.1875:ih*0.13889:iw*0.8125:0";

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum HudLayout {
    Original,
    Height90,
    Height100,
}

impl HudLayout {
    const ALL: [Self; 3] = [Self::Original, Self::Height90, Self::Height100];

    fn crop(self) -> &'static str {
        match self {
            Self::Original => ORIGINAL,
            Self::Height90 => "crop=ih*0.3:ih*0.125:iw-ow:0",
            Self::Height100 => "crop=ih/3:ih*0.13889:iw-ow:0",
        }
    }

    pub(super) fn hud_filter(self) -> String {
        super::vf_hud().replace(ORIGINAL, self.crop())
    }

    pub(crate) fn merged_filter(self) -> String {
        super::vf_合并().replace(ORIGINAL, self.crop())
    }

    fn pick(votes: [usize; 3], score: [f32; 3]) -> Self {
        if votes[0] >= 2 {
            return Self::Original;
        }
        let mut best = 0;
        for i in 1..3 {
            if votes[i] >= 2 && score[i] > score[best] {
                best = i;
            }
        }
        Self::ALL[best]
    }

    pub(crate) fn probe(
        ffmpeg: &str,
        video: &str,
        frames: Option<usize>,
        fps: f32,
        threshold: f32,
    ) -> Result<(Self, [usize; 3]), String> {
        let det = Detector::load()?;
        let mut filter = String::from("format=yuv420p,split=3[a][b][c];");
        for (tag, layout) in ["a", "b", "c"].iter().zip(Self::ALL) {
            filter.push_str(&format!(
                "[{tag}]{}[{}1];", layout.hud_filter(), tag
            ));
        }
        filter.push_str("[a1][b1][c1]vstack=inputs=3");
        let rate = if fps.is_finite() && fps > 1.0 { fps as f64 } else { 60.0 };
        let times = match frames {
            Some(n) if n > 0 => [0.25, 0.5, 0.75].map(|t| ((n as f64 * t - 0.5) / rate).max(0.0)),
            _ => [0.0, 1.0, 5.0],
        };
        let mut votes = [0usize; 3];
        let mut score = [0f32; 3];
        let mut valid = 0;
        for t in times {
            let mut cmd = Command::new(ffmpeg);
            #[cfg(windows)]
            {
                use std::os::windows::process::CommandExt;
                cmd.creation_flags(0x08000000); // CREATE_NO_WINDOW
            }
            let output = cmd.args(["-nostdin", "-loglevel", "error", "-ss", &format!("{t:.6}"), "-i", video])
                .args(["-map", "0:v:0", "-an", "-sn", "-dn", "-vf", &filter,
                    "-frames:v", "1", "-pix_fmt", "gray", "-f", "rawvideo", "pipe:1"])
                .output()
                .map_err(|e| format!("无法启动 HUD 布局探测：{e}"))?;
            if !output.status.success() {
                return Err(format!("HUD 布局探测失败：{}", String::from_utf8_lossy(&output.stderr)));
            }
            if output.stdout.len() != 3 * HUD_BYTES {
                continue;
            }
            valid += 1;
            for (i, img) in output.stdout.chunks_exact(HUD_BYTES).enumerate() {
                let hud = det.detect(img, 360, 150);
                let button = hud.btn_pause.max(hud.btn_run);
                if button >= threshold {
                    votes[i] += 1;
                    score[i] += button + hud.spd1.max(hud.spd2).max(0.0);
                }
            }
        }
        if valid == 0 {
            return Err("HUD 布局探测没有读到画面".to_owned());
        }
        Ok((Self::pick(votes, score), votes))
    }
}

#[cfg(test)]
mod tests {
    use super::HudLayout::*;

    #[test]
    fn preserve_original_and_require_two_votes() {
        assert_eq!(super::HudLayout::pick([2, 3, 0], [2., 5., 0.]), Original);
        assert_eq!(super::HudLayout::pick([0, 1, 1], [0., 1., 1.]), Original);
        assert_eq!(super::HudLayout::pick([0, 3, 0], [0., 5., 0.]), Height90);
        assert_eq!(super::HudLayout::pick([0, 0, 3], [0., 0., 5.]), Height100);
    }

    #[test]
    fn both_paths_select_the_same_crop() {
        assert_eq!(Original.merged_filter(), super::super::vf_合并());
        for layout in [Original, Height90, Height100] {
            assert!(layout.merged_filter().contains(&layout.hud_filter()));
        }
    }
}
