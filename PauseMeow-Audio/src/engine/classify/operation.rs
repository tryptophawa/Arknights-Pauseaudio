//! 按暂停内的操作过程剪辑。跳帧时 HUD 可能沿用上一帧的结果，明暗边界用逐帧签名校正。
use super::*;
use crate::engine::decode::签名字节;
use crate::preset::Operation;

fn frames(ms: usize, fps: f32) -> usize {
    (ms as f32 * fps / 1000.).round() as usize
}

fn light_change(sig: &[u8], i: usize) -> f32 {
    if i == 0 || (i + 1) * 签名字节 > sig.len() {
        return 0.;
    }
    let (a, b) = sig.split_at(i * 签名字节);
    let sum: i32 = a[a.len() - 签名字节..].iter().zip(b)
        .map(|(&x, &y)| y as i32 - x as i32).sum();
    sum as f32 / 签名字节 as f32
}

// 只在开场 30 秒内查找首次稳定的运行按钮，并用倍速图标确认战斗界面。
// 开场已经暂停或没有可靠的 HUD 时，不裁片头。
fn intro(hud: &[HudState], fps: f32, t: f32, lead: usize) -> usize {
    let window = frames(200, fps).max(3);
    let mut count = 0;
    for (i, h) in hud.iter().take(frames(30000, fps)).enumerate() {
        if h.paused(t) {
            break;
        }
        count = if h.running(t) { count + 1 } else { 0 };
        if count == window {
            let start = i + 1 - window;
            let end = (start + frames(5000, fps)).min(hud.len());
            if hud[start..end].iter().any(|x| x.has_speed(t)) {
                return start.saturating_sub(frames(lead, fps));
            }
            break;
        }
    }
    0
}

fn candidates(
    states: &[u8], sig: &[u8], skip: usize, candidate: impl Fn(&[u8], usize) -> bool,
) -> Vec<(usize, usize)> {
    let mut ranges = Vec::new();
    let mut i = 0;
    let mut last_end = 0;
    while i < states.len() {
        if !candidate(states, i) {
            i += 1;
            continue;
        }
        let start = i;
        while i < states.len() && candidate(states, i) {
            i += 1;
        }
        let mut s = (start.saturating_sub(skip).max(last_end)..=start).rev()
            .find(|&k| light_change(sig, k) < -10.).unwrap_or(start);
        let e = (i.saturating_sub(skip).max(s + 1)..=i).rev()
            .find(|&k| light_change(sig, k) > 10.).unwrap_or(i);
        // 很短的恢复可能完全落在两次 HUD 采样之间。要求先亮后暗，并回到同一暂停画面。
        if skip > 0 {
            for k in s + 1..e {
                if k <= s || light_change(sig, k) <= 10. {
                    continue;
                }
                if let Some(next) = (k + 1..(k + skip + 2).min(e)).find(|&j| {
                    light_change(sig, j) < -10. && 对拍统计(sig, k, j).is_some_and(|d| d < 5.)
                }) {
                    ranges.push((s, k));
                    s = next;
                }
            }
        }
        ranges.push((s, e));
        last_end = e;
    }
    ranges
}

fn has_operation(hud: &[HudState], threshold: f32, min_speed: usize) -> bool {
    let mut visible = 0;
    let mut hidden = 0;
    let mut speed = false;
    let mut panel = false;
    for h in hud {
        let paused = h.paused(跳跃_按钮线);
        visible = if paused && h.has_speed(threshold) { visible + 1 } else { 0 };
        hidden = if paused && !h.has_speed(状态_低) { hidden + 1 } else { 0 };
        speed |= visible >= min_speed;
        panel |= hidden >= (min_speed / 2).max(1);
    }
    speed && panel
}

// 只压缩明显超长的静止段。保留切换面板的动画，取消后回到同一面板的试选可随等待删去。
fn idle_cuts(
    hud: &[HudState], sig: &[u8], s: usize, e: usize, limit: usize, threshold: f32,
    add: &mut impl FnMut(usize, usize, 段类型),
) {
    let mut lo = s;
    while lo < e {
        let mut hi = lo + 1;
        while hi < e && 签名相邻差(sig, hi).is_some_and(|d| d < threshold) {
            hi += 1;
        }
        if hi - lo > 2 * limit {
            let mut stop = hi;
            // 只折叠短暂试选。若等待后出现新的大幅画面变化，继续保留后续操作。
            let retry = e - hi <= 2 * limit
                && !(hi..e).any(|k| 签名相邻差(sig, k).is_some_and(|d| d >= 10.));
            if lo > s && retry && 对拍统计(sig, hi, e - 1).is_some_and(|d| d < 2.) {
                stop = e;
            } else if lo == s && retry && hud[lo].has_speed(状态_高) {
                // 长时间停在地图上，保留最后一次选中干员前的过渡。
                if let Some(k) = (hi..e).rev().find(|&i| {
                    !hud[i].has_speed(状态_高) && hud[i - 1].has_speed(状态_高)
                }) {
                    stop = k.saturating_sub(3).max(hi);
                }
            }
            add(lo + limit, stop, 段类型::行为核心);
            hi = stop;
        }
        lo = hi;
    }
}

pub(super) fn plan(
    states: &mut [u8], diffs: &[f32], hud: &[HudState], sig: &[u8],
    cfg: &Cfg, op: Operation, fps: f32, delete_invalid: bool,
    candidate: impl Fn(&[u8], usize) -> bool,
) -> Vec<Segment> {
    let fps = if fps.is_finite() && fps > 1. { fps.min(1000.) } else { 60. };
    let p = cfg.pause;
    let min_speed = frames(op.min_speed_ms, fps).max(1);
    let idle = frames(op.max_idle_ms, fps).max(1);
    let ranges = candidates(states, sig, cfg.skip, candidate);
    置为保留(states, 0, states.len());
    let mut segments = Vec::new();
    let mut add = |start: usize, end: usize, kind| {
        if start >= end {
            return;
        }
        置为删除(states, start, end);
        let bd = diffs.get(end).copied().unwrap_or_default();
        segments.push(Segment {
            index: segments.len(), start, end, boundary_diff: bd, gradient: bd < p.freeze_diff * 5.,
            keep_head: 0, keep_tail: 0, 类型: kind,
        });
    };
    let opening = intro(hud, fps, p.hud_threshold, op.intro_lead_ms);
    add(0, opening, 段类型::杂鱼);
    for (index, &(s, e)) in ranges.iter().enumerate() {
        if e - s < p.min_frames || s < opening {
            continue;
        }
        let jump = matches!((状态_前(hud, s), 状态_后(hud, e)), (Some(x), Some(y)) if x != y);
        let cancelled = ranges.get(index + 1).is_some_and(|&(a, b)| {
            a - e <= frames(50, fps) && 对拍统计(sig, s, e).is_some_and(|d| d <= 交叉_冻结)
                && has_operation(&hud[a..b], p.hud_threshold, min_speed)
        });
        let (kind, policy) = if jump {
            (段类型::跳跃, p.jump)
        } else if !cancelled && has_operation(&hud[s..e], p.hud_threshold, min_speed) {
            (段类型::行为, p.action)
        } else if delete_invalid {
            (段类型::无效外壳, Cut::Delete)
        } else {
            (段类型::杂鱼, p.other)
        };
        match policy {
            Cut::Keep if kind != 段类型::杂鱼 => idle_cuts(hud, sig, s, e, idle, p.segment_diff, &mut add),
            Cut::Keep => (),
            Cut::Trim => add(s + p.buffer_frames, e.saturating_sub(p.buffer_frames), kind),
            Cut::Delete => add(s, e, kind),
        }
    }
    segments
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::engine::FRAME_MANUAL_KEEP;

    fn cfg() -> Cfg {
        let mut cfg = Cfg::default();
        cfg.pause.operation = Some(Operation {
            min_speed_ms: 200, max_idle_ms: 1500, intro_lead_ms: 50,
        });
        cfg.pause.action = Cut::Keep;
        cfg.pause.jump = Cut::Keep;
        cfg
    }

    fn button(paused: bool, speed: bool) -> HudState {
        HudState {
            btn_pause: if paused { 1. } else { 0. },
            btn_run: if paused { 0. } else { 1. },
            spd1: if speed { 1. } else { 0. },
            spd2: 0.,
        }
    }

    fn apply(hud: &[HudState], light: &[u8], fps: f32, manual: Option<usize>) -> Vec<u8> {
        let cfg = cfg();
        let sig: Vec<u8> = light.iter().flat_map(|v| std::iter::repeat_n(*v, 签名字节)).collect();
        let diffs = vec![0.; hud.len()];
        let mut states = classify(&diffs, hud, &sig, &cfg);
        if let Some(i) = manual {
            states[i] = FRAME_MANUAL_KEEP;
        }
        let segs = build_segments(&mut states, &diffs, hud, &sig, &cfg, fps);
        assert!(segs.windows(2).all(|w| w[0].end <= w[1].start));
        states
    }

    #[test]
    fn panel_cycle_survives_static_edges_and_short_flickers_do_not() {
        for rate in [30, 60, 120] {
            let mut hud = vec![button(true, false); rate];
            hud[3..3 + rate / 5].fill(button(true, true));
            let light = vec![35; rate];
            assert_eq!(apply(&hud, &light, rate as f32, None), vec![FRAME_NORMAL; rate]);
            hud[3] = button(true, false);
            assert_eq!(apply(&hud, &light, rate as f32, None), vec![FRAME_AUTO_DEL; rate]);
        }
    }

    #[test]
    fn skipped_resume_and_manual_keep_are_protected() {
        let hud = vec![button(true, false); 32];
        let mut light = vec![35; 32];
        light[10..12].fill(60);
        light[30..].fill(60);
        let mut expected = vec![FRAME_AUTO_DEL; 32];
        expected[10..12].fill(FRAME_NORMAL);
        expected[30..].fill(FRAME_NORMAL);
        expected[18] = FRAME_MANUAL_KEEP;
        assert_eq!(apply(&hud, &light, 60., Some(18)), expected);
    }

    #[test]
    fn trim_loading_only_with_stable_hud() {
        let mut hud = vec![HudState::default(); 90];
        hud[30..].fill(button(false, true));
        let result = apply(&hud, &[], 60., None);
        assert_eq!(&result[..27], &[FRAME_AUTO_DEL; 27]);
        assert_eq!(&result[27..], &[FRAME_NORMAL; 63]);
        hud[30..].fill(button(false, false));
        assert_eq!(apply(&hud, &[], 60., None), vec![FRAME_NORMAL; 90]);
    }

    #[test]
    fn long_wait_preserves_first_hold_and_final_selection() {
        let mut hud = vec![button(true, true); 260];
        hud[220..].fill(button(true, false));
        let mut light = vec![35; 260];
        light[220..].fill(39);
        let mut expected = vec![FRAME_NORMAL; 260];
        expected[90..220].fill(FRAME_AUTO_DEL);
        assert_eq!(apply(&hud, &light, 60., None), expected);
    }
}
