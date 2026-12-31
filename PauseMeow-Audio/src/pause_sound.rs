//! Native export settings. Keep per-recording choices out of global preferences.
use crate::engine::export::音频桥选项;
use std::path::{Path, PathBuf};

#[derive(Default, Debug, Clone)]
pub struct Settings {
    pub enabled: bool,
    pub bank: String,
    pub events: String,
    pub speeds: String,
}

fn preferences() -> PathBuf {
    crate::paths::依赖目录().join("声音重建设置.txt")
}

pub fn load() -> Settings {
    let text = std::fs::read_to_string(preferences()).unwrap_or_default();
    let mut settings = Settings::default();
    for line in text.trim_start_matches('\u{feff}').lines() {
        if let Some(path) = line.strip_prefix("bank=") {
            settings.bank = path.trim().to_owned();
        }
        if line == "enabled=1" {
            settings.enabled = true;
        }
    }
    settings
}

pub fn save(s: &Settings) -> Result<(), String> {
    if s.bank.contains(['\r', '\n']) {return Err("音效目录不能包含换行".into());}
    std::fs::create_dir_all(crate::paths::依赖目录())
        .and_then(|_| std::fs::write(preferences(),format!("enabled={}\nbank={}\n",u8::from(s.enabled),s.bank.trim())))
        .map_err(|e|format!("无法保存音频设置，{e}"))
}

pub fn rules_path() -> PathBuf {
    crate::paths::exe旁().join("PauseSound").join("sound_rules.py")
}

// v2 adds speed overrides and single-event playback. A running v1 recognition
// must keep its original executable while a newer editor is installed.
pub fn bridge_path() -> PathBuf {
    rules_path().with_file_name("PauseSoundBridge-v2.exe")
}

pub(crate) fn parse_speeds(s:&str) -> Result<Vec<(f64,f64,f64)>,String> {
    let mut out = Vec::new();
    for part in s.split([';', '；', '\n']).map(str::trim).filter(|p|!p.is_empty()) {
        let values = part.split([',','，']).map(|v|v.trim().parse::<f64>()).collect::<Result<Vec<_>,_>>();
        match values.as_deref() {
            Ok(&[a,b,k]) if a.is_finite() && b.is_finite() && a >= 0. && b > a && (0.25..=4.).contains(&k) => out.push((a,b,k)),
            _ => return Err(format!("变速段「{part}」无效。请填原片开始秒,结束秒,倍率（0.25 到 4），多段用分号隔开。")),
        }
    }
    out.sort_by(|a,b|a.0.total_cmp(&b.0));
    if out.windows(2).any(|pair|pair[0].1>pair[1].0) {return Err("变速段有重叠，请检查原片起止秒数".into());}
    Ok(out)
}

pub fn options(s: &Settings) -> Result<Option<音频桥选项>,String> {
    if !s.enabled {return Ok(None);}
    let 变速 = parse_speeds(&s.speeds)?;
    let 程序 = bridge_path();
    if !程序.is_file() || !rules_path().is_file() {
        return Err("音频组件缺失，请把 PauseSound 文件夹和暂停喵程序放在一起".into());
    }
    let (flag,path) = if !s.events.trim().is_empty() {
        let p = Path::new(s.events.trim());
        if !(p.is_file() && (p.ends_with("events.json") || p.ends_with("时间线.json"))
            || p.join("events.json").is_file() || p.join("时间线.json").is_file()) {
            return Err("请选择这段原片对应的 events.json 或清空旧分轨".into());
        }
        ("--reuse",p)
    } else {
        let p = Path::new(s.bank.trim());
        if s.bank.trim().is_empty() || !p.is_dir() {return Err("请先选择自己的音效模板文件夹".into());}
        ("--bank",p)
    };
    let absolute = std::path::absolute(path).map_err(|e|e.to_string())?;
    let mut 参数=vec![flag.to_owned(),absolute.to_string_lossy().into_owned()];
    if flag=="--reuse" && !s.bank.trim().is_empty(){
        参数.extend(["--library".into(),s.bank.trim().into()]);
    }
    Ok(Some(音频桥选项 {程序,参数,变速,编辑:None,范围:None}))
}

pub fn from_args(args: &[String]) -> Result<Option<音频桥选项>,String> {
    if !args.iter().any(|s| s=="--pause-sound") {return Ok(None);}
    if args.iter().any(|s| s=="--no-audio" || s=="--audio-full") {
        return Err("--pause-sound 不能同时关闭音频或导出完整原声".into());
    }
    let mut s = load();
    s.enabled = true;
    for (i,arg) in args.iter().enumerate() {
        let field = match arg.as_str() {
            "--bank" => &mut s.bank, "--reuse" => &mut s.events, "--speeds" => &mut s.speeds, _ => continue,
        };
        *field=args.get(i+1).filter(|s|!s.starts_with("--")).ok_or_else(||format!("{arg} 缺少参数"))?.to_owned();
    }
    options(&s)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn original_export_stays_available() {
        assert!(options(&Settings::default()).unwrap().is_none());
        assert!(from_args(&[]).unwrap().is_none());
    }
    #[test]
    fn speed_validation() {
        assert_eq!(parse_speeds(" 6,7,0.5； 0，6，1.5; ").unwrap(),vec![(0.,6.,1.5),(6.,7.,0.5)]);
        for bad in ["0,2,0","2,2,1","0,3,2;2,4,1","0,inf,1","0,2,NaN","oops"] {
            assert!(parse_speeds(bad).is_err());
        }
    }
}
