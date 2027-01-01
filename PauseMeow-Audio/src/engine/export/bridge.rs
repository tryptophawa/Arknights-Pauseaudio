//! 可选的外部音频桥。一个以源画面第 0 帧为原点的计划驱动画面和混音。
//! 不使用关键帧直通。直通吸附及 B 帧裁剪无法保证逐帧对应。
use super::*;
use std::io::Read;
use std::sync::atomic::{AtomicBool, Ordering};
use std::{fs, thread, time::Duration};

#[derive(Clone, Debug)]
pub struct 音频桥选项 {
    pub 程序: PathBuf,
    pub 参数: Vec<String>,
    /// 原片起点秒、终点秒、播放倍率。与导出范围取交集，删除段不占时长。
    pub 变速: Vec<(f64, f64, f64)>,
    pub 编辑: Option<serde_json::Value>,
    pub 范围: Option<(usize,usize)>,
}

#[derive(Debug, PartialEq, serde::Serialize)]
pub(crate) struct Span {
    pub start: usize,
    pub end: usize,
    pub speed: f64,
    pub out_start: usize,
    pub out_end: usize,
}

pub(crate) fn plan(keeps: &[(usize, usize)], fps: f64, speeds: &[(f64, f64, f64)]) -> Result<Vec<Span>, String> {
    if !fps.is_finite() || fps <= 0.0 || keeps.is_empty() {
        return Err("没有保留的画面或无法确定原片帧率".into());
    }
    let mut rates = Vec::new();
    for &(a, b, speed) in speeds {
        if !a.is_finite() || !b.is_finite() || a < 0. || b <= a || !(0.25..=4.0).contains(&speed) {
            return Err("请使用非负的原片起止秒数，播放倍率范围为 0.25 至 4".into());
        }
        let lo = (a * fps).round_ties_even() as usize;
        let hi = (b * fps).round_ties_even() as usize;
        if lo >= hi {
            return Err(format!("变速区间 {a} 至 {b} 秒不足一帧"));
        }
        rates.push((lo,hi,speed));
    }
    rates.sort_by_key(|r| r.0);
    if rates.windows(2).any(|w|w[0].1>w[1].0) {
        return Err("原片的变速区间不能重叠".into());
    }
    let mut out:Vec<Span> = Vec::new();
    let mut elapsed = 0.0;
    let mut prev = 0;
    let mut pos = 0;
    for &(a,b) in keeps {
        if a>=b || a<prev { return Err("导出画面区间越界或重叠".into()); }
        prev=b;
        let mut p=a;
        while p<b {
            let next=rates.partition_point(|r|r.1<=p);
            let (q,speed)=match rates.get(next) {
                Some(&(lo,_,_)) if p<lo => (b.min(lo),1.),
                Some(&(_,hi,r)) => (b.min(hi),r),
                None => (b,1.),
            };
            elapsed += (q-p) as f64/speed;
            let stop=elapsed.round_ties_even() as usize;
            if stop<=pos {
                return Err(format!("原片第 {p} 帧附近的变速片段不足一个输出帧，请调整区间"));
            }
            out.push(Span{start:p,end:q,speed,out_start:pos,out_end:stop});
            pos=stop;
            p=q;
        }
    }
    Ok(out)
}

pub(crate) fn 变速后帧数(keeps:&[(usize,usize)],fps:f64,speeds:&[(f64,f64,f64)]) -> Result<usize,String> {
    Ok(plan(keeps,fps,speeds)?.last().map_or(0,|s|s.out_end))
}

pub(crate) fn json(spans:&[Span],fps:f64,range:Option<(usize,usize)>,settings:Option<&serde_json::Value>)->String {
    let mut data=serde_json::json!({"fps":fps, "output_frames":spans.last().map_or(0,|s|s.out_end),
        "spans":spans, "source_range":range});
    if let Some(v)=settings {
        data["edits"]=v["edits"].clone();
        data["min_dbfs"]=v["min_dbfs"].clone();
        data["additions"]=v["additions"].clone();
        data["separate"]=v["separate"].clone();
    }
    data.to_string()
}

// 二分选择保留区间。单条解码链，内存不随切点数量倍增。
fn tree(rows:&[(usize,String)],var:&str)->String {
    if rows.len()==1 {return rows[0].1.clone()}
    let m=rows.len()/2;
    format!("if(lt({var},{}),{},{})",rows[m].0,tree(&rows[..m],var),tree(&rows[m..],var))
}

fn graph(spans:&[Span],rate:&str,total:usize)->String {
    let mut select=Vec::new();
    let mut pts=Vec::new();
    let mut kept=0;
    for s in spans {
        select.push((s.start,format!("between(n,{},{})",s.start,s.end-1)));
        // 同 PTS 最后一帧被 fps 选中，成片 j 对应 floor(j * 原段长 / 成片段长)。
        pts.push((kept,format!("{}+ceil((N-{kept})*{}/{})",s.out_start,s.out_end-s.out_start,s.end-s.start)));
        kept+=s.end-s.start;
    }
    format!("[0:V:0]trim=end_frame={},select='{}',settb=1/({rate}),setpts='{}',fps=fps={rate}:start_time=0,tpad=stop_mode=clone:stop=4,trim=end_frame={total}[outv]",
            spans.last().unwrap().end,tree(&select,"n"),tree(&pts,"N"))
}

fn command(program:impl AsRef<std::ffi::OsStr>)->Command {
    let mut c=Command::new(program);
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        c.creation_flags(0x08000000);
    }
    c.stdin(Stdio::null());
    c
}

// 优先读原始分数，避免 60000/1001 被显示帧率 59.94 的舍入误差拖偏。
fn frame_rate(ff:&str, source:&str)->Result<(f64,String),String> {
    let probe=if cfg!(windows){"ffprobe.exe"}else{"ffprobe"};
    for file in [Path::new(ff).with_file_name(probe),PathBuf::from(probe)] {
        let Ok(o)=command(file).args(["-v","error","-select_streams","V:0","-show_entries",
            "stream=avg_frame_rate","-of","csv=p=0",source]).output() else {continue};
        if !o.status.success(){continue}
        let text=String::from_utf8_lossy(&o.stdout);
        let Some((n,d))=text.trim().trim_end_matches(',').split_once('/') else {continue};
        if let (Ok(n),Ok(d))=(n.parse::<u32>(),d.parse::<u32>()) {
            if d>0 && n>0 {return Ok((n as f64/d as f64,format!("{n}/{d}")))}
        }
    }
    let (_,fps)=crate::engine::decode::probe_帧数率(ff,source)
        .ok_or_else(||"无法从原片取得帧率，请检查 FFmpeg 或 FFprobe".to_owned())?;
    if !fps.is_finite() || fps<=0. {return Err("原片帧率无效".into())}
    Ok((fps as f64,帧率文本(fps)))
}

fn stage(shared:&Arc<Mutex<Shared>>,fraction:f32,text:&str) {
    if let Ok(mut g)=shared.lock() {
        g.stage=text.trim().chars().take(160).collect();
        g.progress=g.progress.max(fraction.clamp(0.,1.));
    }
}

fn cancelled(cancel:&AtomicBool)->Result<(),String> {
    if cancel.load(Ordering::Relaxed){Err("已取消音频重建和视频导出".into())}else{Ok(())}
}

pub(crate) fn audio_command(program:&Path,ff:&str)->Result<Command,String>{
    let mut audio=command(program);
    audio.env("PAUSEMEOW_PRESET_JSON", &crate::preset::active().snapshot);
    let pair=crate::engine::media_tools::find(ff).ok_or("请到音频页下载配套的 FFmpeg 和 FFprobe，或将两者放进程序旁的 bin 文件夹。")?;
    if let Some(bin)=Path::new(&pair).parent().filter(|p|!p.as_os_str().is_empty()) {
        let old=std::env::var_os("PATH").unwrap_or_default();
        let paths=std::iter::once(绝对路径(bin)).chain(std::env::split_paths(&old));
        audio.env("PATH",std::env::join_paths(paths)
            .map_err(|e|format!("无法为音频桥设置 FFmpeg 的搜索目录，{e}"))?);
    }
    audio.env("PYTHONIOENCODING","utf-8").env("PYTHONUNBUFFERED","1");
    Ok(audio)
}

pub(crate) fn run(mut cmd:Command, shared:&Arc<Mutex<Shared>>,cancel:&AtomicBool, frames:Option<usize>,scale:f32)->Result<usize,String>{
    cancelled(cancel)?;
    let name=if frames.is_some(){"FFmpeg"}else{"音频桥"};
    let mut child=cmd.stdout(Stdio::piped()).stderr(Stdio::piped()).spawn()
        .map_err(|e|format!("无法运行{name} {:?}，{e}",cmd.get_program()))?;
    let stdout=child.stdout.take().unwrap();
    let stderr=child.stderr.take().unwrap();
    let state=shared.clone();
    let reader=thread::spawn(move||{
        let mut count=0;
        let mut last=String::new();
        for line in BufReader::new(stdout).lines().map_while(Result::ok) {
            if let Some(total)=frames {
                if let Some(v)=line.strip_prefix("frame=") {
                    count=v.trim().parse::<usize>().unwrap_or(count);
                    stage(&state,0.6+0.39*count as f32/total as f32,&format!("正在封装混音和画面 · {count} / {total} 帧"));
                }
            } else {
                last=line.chars().take(500).collect();
                if let Some((f,text))=line.strip_prefix("PROGRESS ").and_then(|s|s.split_once(' ')) {
                    if let Ok(f)=f.parse::<f32>() {
                        stage(&state,f.clamp(0.,1.)*scale,text);
                    }
                }
            }
        }
        (count,last)
    });
    let errors=thread::spawn(move||{
        let mut buf=[0;4096];
        let mut tail=Vec::new();
        let mut pipe=stderr;
        while let Ok(n)=pipe.read(&mut buf) {
            if n==0 {break}
            tail.extend_from_slice(&buf[..n]);
            if tail.len()>8192 {tail.drain(..tail.len()-8192);}
        }
        String::from_utf8_lossy(&tail).trim().to_owned()
    });
    let status=loop {
        if let Some(done)=child.try_wait().map_err(|e|format!("查询{name}状态失败，{e}"))? {break done}
        if cancel.load(Ordering::Relaxed) {
            #[cfg(windows)]
            if let Some(root)=std::env::var_os("SystemRoot") {
                // Python 可能有正在解码的 FFmpeg 子进程，只终止本次启动的子树。
                let _=command(PathBuf::from(root).join("System32/taskkill.exe"))
                    .args(["/PID",&child.id().to_string(),"/T","/F"]).output();
            }
            let _=child.kill();
            let _=child.wait();
            return Err("已取消导出".into());
        }
        thread::sleep(Duration::from_millis(90));
    };
    let (count,last)=reader.join().unwrap_or_default();
    let detail=errors.join().unwrap_or_default();
    cancelled(cancel)?;
    if !status.success() {
        return Err(format!("{name}失败（{status}）\n{last}\n{detail}"));
    }
    Ok(count)
}

/// 仅清理本次新建的暂存目录及其已知文件。成功前不触碰目标成片。
struct Work(PathBuf);
impl Drop for Work {
    fn drop(&mut self) {
        for file in ["plan.json","video.txt","audio.wav","encoded.mp4","encoded.mkv"] {
            let _=fs::remove_file(self.0.join(file));
        }
        let _=fs::remove_dir(&self.0);
    }
}

fn engine(ff:&str,mp4:bool)->Result<String,String> {
    let mut candidates=crate::engine::ffmpeg_setup::收集候选(ff);
    candidates.push("ffmpeg".into());
    for path in candidates {
        if path!="ffmpeg" && !Path::new(&path).is_file(){continue}
        if !crate::engine::media_tools::compatible(&path){continue}
        let Ok(filters)=command(&path).args(["-hide_banner","-filters"]).output() else {continue};
        let list=String::from_utf8_lossy(&filters.stdout);
        if !["select","settb","setpts","fps","trim","tpad"].iter()
            .all(|name|list.lines().any(|line|line.split_whitespace().nth(1)==Some(*name))) {
            continue
        }
        if mp4 && !判断编码器是否可用(&path,"aac"){continue}
        return Ok(path);
    }
    Err("音频重建需要完整版 FFmpeg，包含 select、settb、setpts、fps、trim、tpad 滤镜和 MP4 的 AAC 编码器。请在设置中选择完整版 FFmpeg。".into())
}

fn graph_input(version:&str)->&'static str {
    let major=version.split_whitespace().nth(2)
        .and_then(|v|v.trim_start_matches('n').split('.').next()?.parse::<u32>().ok());
    if major.is_some_and(|m|m<7){"-filter_complex_script"}else{"-/filter_complex"}
}

fn verify_wave(path:&Path, samples:u64)->Result<(),String> {
    use std::io::{Seek,SeekFrom};
    let mut file=fs::File::open(path).map_err(|e|format!("音频桥未生成可用的 WAV，{e}"))?;
    let invalid=||"音频桥未返回完整的 48 kHz 双声道 WAV".to_owned();
    let mut head=[0;12];
    file.read_exact(&mut head).map_err(|_|invalid())?;
    if &head[..4]!=b"RIFF" || &head[8..]!=b"WAVE" {return Err(invalid())}
    let len=file.metadata().map_err(|_|invalid())?.len();
    let mut block=0;
    loop {
        let mut chunk=[0;8];
        file.read_exact(&mut chunk).map_err(|_|invalid())?;
        let n=u32::from_le_bytes(chunk[4..].try_into().unwrap()) as u64;
        let at=file.stream_position().map_err(|_|invalid())?;
        if at+n>len {return Err(invalid())}
        if &chunk[..4]==b"fmt " && n>=16 {
            let mut fmt=[0;16];
            file.read_exact(&mut fmt).map_err(|_|invalid())?;
            if fmt[2..4]!=2u16.to_le_bytes() || fmt[4..8]!=48000u32.to_le_bytes(){return Err(invalid())}
            block=u16::from_le_bytes([fmt[12],fmt[13]]) as u64;
        } else if &chunk[..4]==b"data" {
            if block==0 || n%block!=0 {return Err(invalid())}
            if (n/block).abs_diff(samples)>1 {
                return Err(format!("混音长度与画面不符，预期 {samples} 采样，实际 {} 采样",n/block));
            }
            return Ok(())
        }
        file.seek(SeekFrom::Start(at+n+n%2)).map_err(|_|invalid())?;
    }
}

pub(super) fn 导出(shared:&Arc<Mutex<Shared>>,ffmpeg:&str,opts:&选项,bridge:&音频桥选项,cancel:&AtomicBool)->Result<(usize,String),String>{
    cancelled(cancel)?;
    if !opts.要音频 || opts.音频完整导出 {
        return Err("重建音效需要开启音频并选择跟随剪切。导出无声视频或独立原音轨时，请关闭音频重建。".into());
    }
    if opts.硬件()==导出硬件::DLSS {
        return Err("音频重建暂不支持 DLSS 超分或插帧，请改选 CPU、GPU 或 CUDA。".into());
    }
    let target=绝对路径(&opts.输出);
    let source=绝对路径(Path::new(&opts.视频));
    if source==target || (target.exists() && fs::canonicalize(&target).ok()==fs::canonicalize(&source).ok()) {
        return Err("成片路径不可覆盖原片".into());
    }
    let dir=target.parent().ok_or("没有输出目录")?;
    fs::create_dir_all(dir).map_err(|e|format!("无法建立成片目录，{e}"))?;
    let suffix=opts.容器().扩展名;
    let mp4=suffix=="mp4";
    if let Ok(mut g)=shared.lock() {
        g.progress=0.;
        g.并行中=false;
    }
    stage(shared,0.,"检查原片帧率及导出引擎");
    let ff=engine(ffmpeg,mp4)?;
    let version=command(&ff).arg("-version").output().map_err(|e|format!("不能读取 FFmpeg 版本，{e}"))?;
    let graph_arg=graph_input(&String::from_utf8_lossy(&version.stdout));
    let (fps,rate)=frame_rate(&ff,&opts.视频)?;
    let spans=plan(&opts.区间,fps,&bridge.变速)?;
    let total=spans.last().unwrap().out_end;
    let info=crate::engine::decode::probe_source_video(&ff,&opts.视频);
    let desired=opts.解析编码器名(info.编码.as_deref());
    if let Ok(mut g)=shared.lock() {
        g.总帧=total;
        g.源编码=info.编码;
        g.源码率_kbps=info.码率_kbps;
    }
    if opts.编码效率==编码效率::关键帧直通 {
        码::记日志(码::直通回退,"为保持音画逐帧同步，音频重建使用视觉无损重编码，不吸附到关键帧。");
    }
    let seed=std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).unwrap_or_default().as_nanos();
    let path=dir.join(format!(".pm-{}-{seed}",std::process::id()));
    fs::create_dir(&path).map_err(|e|format!("无法创建音频重建临时目录，{e}"))?;
    let work=Work(path);
    let timeline=work.0.join("plan.json");
    let script=work.0.join("video.txt");
    let wav=work.0.join("audio.wav");
    let encoded=work.0.join(format!("encoded.{suffix}"));
    fs::write(&timeline,json(&spans,fps,bridge.范围,bridge.编辑.as_ref())).map_err(|e|format!("写时间线失败，{e}"))?;
    fs::write(&script,graph(&spans,&rate,total)).map_err(|e|format!("写视频滤镜失败，{e}"))?;
    stage(shared,0.01,"正在按最终画面时间线重建声音");
    let mut audio=audio_command(&bridge.程序,&ff)?;
    audio.args(&bridge.参数).arg("--source").arg(&source).arg("--plan").arg(&timeline)
        .arg("--wav").arg(&wav).arg("--output-video").arg(&target);
    run(audio,shared,cancel,None,0.6)?;
    verify_wave(&wav,(48000.*total as f64/fps).round_ties_even() as u64)?;
    let mut last="没有可用的视频编码器".to_owned();
    for encoder in std::iter::once(desired).chain(取回退链(desired).iter().copied()){
        if !判断编码器是否可用(&ff,encoder){continue}
        let cuda=opts.硬件().要硬解() && encoder.ends_with("_nvenc");
        for hard in [true,false] {
            if hard && !cuda {continue}
            cancelled(cancel)?;
            stage(shared,0.6,&format!("帧精确导出 · {encoder} · {fps:.3} fps"));
            let mut cmd=command(&ff);
            cmd.args(["-nostdin","-hide_banner","-loglevel","error","-nostats","-y","-xerror","-progress","pipe:1"]);
            if hard {cmd.args(["-hwaccel","cuda"]);}
            cmd.arg("-i").arg(&source).arg("-i").arg(&wav)
                .arg(graph_arg).arg(&script)
                .args(["-map","[outv]","-map","1:a:0","-fps_mode:v","passthrough"])
                .args(编码参数(encoder,0));
            if mp4 {
                cmd.args(["-c:a","aac","-b:a","320k"]);
            } else {
                cmd.args(["-c:a","copy"]);
            }
            cmd.args(opts.容器().附加).arg(&encoded);
            match run(cmd,shared,cancel,Some(total),1.) {
                Ok(n) if n==total => {
                    cancelled(cancel)?;
                    fs::rename(&encoded,&target).map_err(|e|format!("无法保存成片 {}，{e}",target.display()))?;
                    stage(shared,1.,"已按同一时间线导出声音和画面");
                    return Ok((total,encoder.to_owned()))
                }
                Ok(n)=>return Err(format!("导出帧数不符，计划 {total} 帧，实际 {n} 帧。已停止保存。")),
                Err(e)=>{
                    cancelled(cancel)?;
                    码::记日志(码::编码器不可用,format!("{encoder} 导出失败，{e}"));
                    last=e;
                }
            }
        }
    }
    Err(last)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn filter_file_switch_matches_ffmpeg_generation(){
        assert_eq!(graph_input("ffmpeg version 6.1.1"),"-filter_complex_script");
        assert_eq!(graph_input("ffmpeg version 8.1.1-full_build"),"-/filter_complex");
        assert_eq!(graph_input("ffmpeg version 9.1-essentials_build"),"-/filter_complex");
    }
    #[test]
    fn 原片时间交集与变速() {
        assert_eq!(变速后帧数(&[(60,180),(210,300)],60.,&[(2.,4.,1.5),(4.,5.,0.5)]).unwrap(),240);
        let v=plan(&[(60,180),(210,300)],60.,&[(2.,4.,1.5),(4.,5.,0.5)]).unwrap();
        let ranges:Vec<_>=v.iter().map(|s|(s.start,s.end,s.out_start,s.out_end)).collect();
        assert_eq!(ranges,[(60,120,0,60),(120,180,60,100),(210,240,100,120),(240,300,120,240)]);
        assert!(json(&v,60.,None,None).contains("\"out_end\":240"));
        assert!(graph(&v,"60/1",240).contains("trim=end_frame=240[outv]"));
    }
    #[test]
    fn 拒绝重叠和空区间(){
        assert!(plan(&[(0,60)],60.,&[(0.,2.,1.5),(1.,3.,2.)]).is_err());
        assert!(plan(&[(0,60),(20,30)],60.,&[]).is_err());
        assert!(plan(&[],60.,&[]).is_err());
    }
}
