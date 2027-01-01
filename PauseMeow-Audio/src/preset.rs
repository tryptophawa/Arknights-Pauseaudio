//! One immutable preset per editor process, including all bridge subprocesses.
use serde::{Deserialize, Serialize};
use std::{fs, io::ErrorKind, path::Path, sync::OnceLock};

static ACTIVE: OnceLock<Preset> = OnceLock::new();

#[derive(Clone, Copy, Debug, Deserialize, Serialize, PartialEq)]
#[serde(rename_all = "lowercase")]
pub enum Cut { Trim, Keep, Delete }

#[derive(Clone, Copy, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub struct Operation {
    pub min_speed_ms: usize,
    pub max_idle_ms: usize,
    pub intro_lead_ms: usize,
}

#[derive(Clone, Copy, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub struct Pause {
    pub enabled: bool,
    pub freeze_diff: f32,
    pub signature_diff: f32,
    pub segment_diff: f32,
    pub hud_threshold: f32,
    pub use_hud: bool,
    pub per_frame: bool,
    pub min_frames: usize,
    pub buffer_frames: usize,
    pub delete_invalid: bool,
    pub detect_jump: bool,
    pub jump: Cut,
    pub action: Cut,
    pub other: Cut,
    pub operation: Option<Operation>,
}

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub struct Preset {
    version: u32,
    pub name: String,
    pub pause: Pause,
    pub audio: Audio,
    #[serde(skip)]
    pub snapshot: String,
}

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub struct Audio {
    source: String,
    normal: String,
    during_cut: String,
    speed_changed: String,
    timeline: String,
    #[serde(rename = "merge_similar")]
    _merge_similar: bool,
    pub min_dbfs: f64,
    #[serde(default)]
    max_boost_db: f64,
    fade_ms: f64,
    shift_ms: f64,
    rules: Vec<Rule>,
}

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Rule {
    prefix: String,
    when: String,
    mode: String,
    #[serde(default)]
    gain_db: f64,
    #[serde(default)]
    offset_ms: f64,
    #[serde(default)]
    limit_ms: u32,
}

impl Default for Preset {
    fn default() -> Self {
        let mut preset = Self {
            version: 1,
            name: "默认剪辑".into(),
            pause: Pause {
                enabled: true,
                freeze_diff: 0.05,
                signature_diff: 0.12,
                segment_diff: 0.3,
                hud_threshold: 0.85,
                use_hud: true,
                per_frame: true,
                min_frames: 3,
                buffer_frames: 4,
                delete_invalid: true,
                detect_jump: true,
                jump: Cut::Trim,
                action: Cut::Trim,
                other: Cut::Trim,
                operation: None,
            },
            audio: Audio {
                source: "preserve".into(),
                normal: "natural".into(),
                during_cut: "snap".into(),
                speed_changed: "natural".into(),
                timeline: "tempo".into(),
                _merge_similar: true,
                min_dbfs: -42.0,
                max_boost_db: 0.0,
                fade_ms: 4.0,
                shift_ms: 0.0,
                rules: Vec::new(),
            },
            snapshot: String::new(),
        };
        preset.snapshot = serde_json::to_string_pretty(&preset).expect("无法生成内置预设");
        preset
    }
}

fn check(ok: bool, field: &str) -> Result<(), String> {
    if ok { Ok(()) } else { Err(format!("字段 {field} 的值无效，请对照默认预设")) }
}

fn parse(input: &str) -> Result<Preset, String> {
    let input = input.trim_start_matches('\u{feff}');
    // The Windows bridge receives this exact text in one environment variable.
    check(input.len() <= 24 * 1024, "文件大小（最多 24 KiB）")?;
    let mut preset: Preset = serde_json::from_str(input).map_err(|e|e.to_string())?;
    check(preset.version == 1, "version")?;
    check(!preset.name.trim().is_empty() && preset.name.chars().count() <= 64
        && !preset.name.chars().any(char::is_control), "name")?;
    let p = preset.pause;
    check((0.005..=0.5).contains(&p.freeze_diff), "pause.freeze_diff")?;
    check((0.0..=255.0).contains(&p.signature_diff), "pause.signature_diff")?;
    check((0.0..=255.0).contains(&p.segment_diff), "pause.segment_diff")?;
    check((0.5..=0.99).contains(&p.hud_threshold), "pause.hud_threshold")?;
    check((1..=60).contains(&p.min_frames), "pause.min_frames")?;
    check(p.buffer_frames <= 60, "pause.buffer_frames")?;
    if let Some(op) = p.operation {
        check((1..=2000).contains(&op.min_speed_ms), "pause.operation.min_speed_ms")?;
        check((op.min_speed_ms..=10000).contains(&op.max_idle_ms), "pause.operation.max_idle_ms")?;
        check(op.intro_lead_ms <= 5000, "pause.operation.intro_lead_ms")?;
    }
    let a = &preset.audio;
    let mode = |m: &str| matches!(m, "natural" | "tempo" | "rate" | "drop" | "timeline");
    check(matches!(a.source.as_str(), "preserve" | "events_only"), "audio.source")?;
    check(mode(&a.normal), "audio.normal")?;
    check(mode(&a.speed_changed), "audio.speed_changed")?;
    check(matches!(a.during_cut.as_str(), "snap" | "drop" | "timeline" | "carry"), "audio.during_cut")?;
    check(matches!(a.timeline.as_str(), "rate" | "tempo" | "mute"), "audio.timeline")?;
    check((-72.0..=-24.0).contains(&a.min_dbfs), "audio.min_dbfs")?;
    check((0.0..=24.0).contains(&a.max_boost_db), "audio.max_boost_db")?;
    check((0.0..=100.0).contains(&a.fade_ms), "audio.fade_ms")?;
    check((-60000.0..=60000.0).contains(&a.shift_ms), "audio.shift_ms")?;
    for (i,r) in a.rules.iter().enumerate() {
        let valid = !r.prefix.trim().is_empty()
            && matches!(r.when.as_str(), "always" | "cut" | "kept" | "speed_changed")
            && mode(&r.mode) && (-96.0..=24.0).contains(&r.gain_db)
            && (-60000.0..=60000.0).contains(&r.offset_ms) && r.limit_ms <= 86400000
            && (!matches!(r.mode.as_str(), "drop" | "timeline") || (r.offset_ms == 0.0 && r.limit_ms == 0));
        check(valid, &format!("audio.rules[{i}]"))?;
    }
    preset.snapshot = input.to_owned();
    Ok(preset)
}

fn read(dir: &Path, explicit: Option<&str>) -> Result<Preset, String> {
    let path = match explicit {
        Some(value) => std::path::PathBuf::from(value),
        None => dir.join("presets/active.json"),
    };
    let data = match fs::read_to_string(&path) {
        Ok(v) => v,
        Err(e) if e.kind() == ErrorKind::NotFound && explicit.is_none() => {
            let default = dir.join("presets/default.json");
            if !default.try_exists().map_err(|e| e.to_string())? {
                return Ok(Preset::default());
            }
            return read(dir, Some(default.to_str().ok_or("预设路径无效")?))
        }
        Err(e) => return Err(format!("无法读取 {}，{e}",path.display())),
    };
    parse(&data).map_err(|e|format!("{}\n{e}",path.display()))
}

pub fn init(args: &[String]) -> Result<(), String> {
    let path = args.iter().position(|s|s=="--preset")
        .map(|i| args.get(i+1).map(String::as_str).filter(|s|!s.starts_with("--") && !s.is_empty())
            .ok_or("--preset 后面需要 JSON 路径")).transpose()?;
    let preset=read(&crate::paths::exe旁(), path)?;
    ACTIVE.set(preset).map_err(|_|"预设已加载".into())
}

pub fn active() -> &'static Preset {
    ACTIVE.get_or_init(Preset::default)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn built_in_preset_round_trips_and_invalid_fields_are_rejected() {
        let preset = Preset::default();
        assert_eq!(parse(&preset.snapshot).unwrap().pause.buffer_frames, 4);
        let mut data: serde_json::Value = serde_json::from_str(&preset.snapshot).unwrap();
        for (key,val) in [("min_frames", "0"), ("buffer_frames","-1"), ("typo", "1")] {
            let mut bad=data.clone();
            bad["pause"][key]=serde_json::from_str(val).unwrap();
            assert!(parse(&bad.to_string()).is_err());
        }
        data["audio"]["normal"]=serde_json::json!("typo");
        assert!(parse(&data.to_string()).is_err());
    }

    #[test]
    fn operation_settings_are_optional_and_bounded() {
        let preset = Preset::default();
        assert!(parse(&preset.snapshot).unwrap().pause.operation.is_none());
        let mut data: serde_json::Value = serde_json::from_str(&preset.snapshot).unwrap();
        data["pause"]["operation"] = serde_json::json!({
            "min_speed_ms": 200, "max_idle_ms": 1500, "intro_lead_ms": 50
        });
        data["audio"]["during_cut"] = serde_json::json!("carry");
        assert!(parse(&data.to_string()).is_ok());
        data["audio"]["max_boost_db"] = serde_json::json!(25);
        assert!(parse(&data.to_string()).is_err());
        data["audio"]["max_boost_db"] = serde_json::json!(15.5);
        data["pause"]["operation"]["max_idle_ms"] = serde_json::json!(100);
        assert!(parse(&data.to_string()).is_err());
    }

    #[test]
    fn preset_priority_and_corrupt_override() {
        let dir=std::env::temp_dir().join(format!("pm-json-{}",std::process::id()));
        let presets=dir.join("presets");
        fs::create_dir_all(&presets).unwrap();
        let default = Preset::default();
        assert_eq!(read(&dir, None).unwrap().snapshot, default.snapshot);
        fs::write(presets.join("default.json"), &default.snapshot).unwrap();
        let mut custom: serde_json::Value = serde_json::from_str(&default.snapshot).unwrap();
        custom["pause"]["min_frames"] = serde_json::json!(2);
        fs::write(presets.join("active.json"), custom.to_string()).unwrap();
        assert_eq!(read(&dir,None).unwrap().pause.min_frames,2);
        fs::write(presets.join("active.json"),"{}").unwrap();
        assert!(read(&dir,None).is_err());
        assert_eq!(read(&dir,presets.join("default.json").to_str()).unwrap().pause.min_frames,3);
        for file in ["default.json","active.json"] { fs::remove_file(presets.join(file)).unwrap(); }
        fs::remove_dir(presets).unwrap();
        fs::remove_dir(dir).unwrap();
    }
}
