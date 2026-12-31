//! User-initiated installation. The release archive contains neither binary.
use super::ffmpeg_setup as setup;
use std::{fs, io::{self,Read}, path::{Path,PathBuf}, process::{Command,Stdio}};

const SIZE:u64=119467219;
const HASH:&str="b9bbbb3acece000cbeec994f856649354e52c773807841e78908374b24d658fd";
const SOURCES:[&str;2]=[
    "https://www.gyan.dev/ffmpeg/builds/packages/ffmpeg-9.1-essentials_build.zip",
    "https://github.com/GyanD/codexffmpeg/releases/download/9.1/ffmpeg-9.1-essentials_build.zip",
];
const FILES:[&str;2]=["ffprobe.exe","ffmpeg.exe"];

pub fn local()->PathBuf{
    crate::paths::依赖目录().join("media-9.1").join("ffmpeg.exe")
}

fn check(exe:&Path,name:&str,args:&[&str])->Option<String>{
    let mut cmd=Command::new(exe);
    #[cfg(windows)] {
        use std::os::windows::process::CommandExt;
        cmd.creation_flags(0x08000000);
    }
    let out=cmd.stdin(Stdio::null()).args(args).output().ok()?;
    let msg=String::from_utf8_lossy(&out.stdout);
    (out.status.success() && msg.contains(name)).then(||msg.into_owned())
}

pub fn compatible(ff:&str)->bool{
    let path=Path::new(ff);
    let name=path.file_name().and_then(|p|p.to_str()).unwrap_or_default();
    if !name.eq_ignore_ascii_case("ffmpeg.exe") && name!="ffmpeg"{return false}
    if path.is_absolute() && !path.is_file(){return false}
    let probe=path.with_file_name(if cfg!(windows){"ffprobe.exe"}else{"ffprobe"});
    if check(&probe,"ffprobe version",&["-version"]).is_none(){return false}
    let Some(filters)=check(path,"select",&["-hide_banner","-filters"]) else{return false};
    ["select","fps","trim","tpad","setpts","settb","atempo","crop","scale","format"].iter()
        .all(|f|filters.lines().any(|l|l.split_whitespace().nth(1)==Some(*f)))
}

pub fn find(preferred:&str)->Option<String>{
    setup::收集候选(preferred).into_iter().find(|path|compatible(path))
}

fn verified(zip:&Path)->Result<fs::File,String>{
    use std::io::Seek;
    let mut file=fs::File::open(zip).map_err(|e|e.to_string())?;
    let mut hash=setup::Sha256::new();
    let mut buffer=vec![0;262144];
    let mut size=0u64;
    while size<=SIZE{
        let n=file.read(&mut buffer).map_err(|e|e.to_string())?;
        if n==0{break}
        size+=n as u64;
        hash.update(&buffer[..n]);
    }
    if size!=SIZE || setup::十六进制(&hash.finish()).to_lowercase()!=HASH{
        return Err(format!("组件校验失败，请移走 {} 再重试。",zip.display()))
    }
    file.rewind().map_err(|e|e.to_string())?;
    Ok(file)
}

fn extract(file:fs::File,dir:&Path)->Result<(),String>{
    let mut archive=zip::ZipArchive::new(file).map_err(|e|e.to_string())?;
    for name in FILES{
        let mut src=archive.by_name(&format!("ffmpeg-9.1-essentials_build/bin/{name}"))
            .map_err(|e|format!("组件包里没有 {name}，{e}"))?;
        let mut dst=fs::File::create_new(dir.join(name)).map_err(|e|e.to_string())?;
        let n=io::copy(&mut src,&mut dst).map_err(|e|format!("写入 {name} 失败，{e}"))?;
        if n!=src.size() || n==0{return Err(format!("{name} 文件不完整"))}
    }
    Ok(())
}

pub fn install(progress:setup::进度回调)->Result<(String,PathBuf),String>{
    let dest=local();
    let dir=dest.parent().unwrap();
    let parent=dir.parent().unwrap();
    let ready=||Ok(("Gyan FFmpeg Essentials 9.1".to_owned(),dest.clone()));
    if dir.exists(){
        if compatible(&dest.to_string_lossy()){return ready()}
        return Err(format!("请把不完整的 {} 文件夹移走后重试。",dir.display()))
    }
    fs::create_dir_all(parent).map_err(|e|format!("程序目录不可写，{e}"))?;
    let zip=parent.join("ffmpeg-9.1-essentials_build.zip");
    let cached=zip.exists();
    if !cached{
        let mut downloaded=Err(String::new());
        for source in SOURCES{
            downloaded=setup::直链下载文件(&zip,source,SIZE,HASH,progress);
            if downloaded.is_ok(){break}
        }
        downloaded.map_err(|e|format!("下载失败，可手动将 ffmpeg.exe 和 ffprobe.exe 放入程序旁的 bin 文件夹。{e}"))?;
    }
    let file=verified(&zip)?;
    // Windows can keep an executable's directory locked after the probe exits.
    // Extract only into a newly created directory and launch at the final path.
    fs::create_dir(dir).map_err(|e|format!("无法创建组件目录，已保留下载包。{e}"))?;
    if let Err(e)=extract(file,dir){
        for name in FILES{let _=fs::remove_file(dir.join(name));}
        let _=fs::remove_dir(dir);
        return Err(format!("已保留下载包，可重试。{e}"))
    }
    if !compatible(&dest.to_string_lossy()){
        return Err("组件已解压，但尚未就绪。请稍后点「重新检测」。".into())
    }
    if !cached {let _=fs::remove_file(&zip);}
    setup::清理缓存();
    ready()
}

#[cfg(test)]
mod tests{
    use super::*;
    #[test]
    fn missing_probe_or_wrong_program_is_not_a_pair(){
        assert!(!compatible("not-a-media-tool.exe"));
        assert!(!compatible(&std::env::temp_dir().join("absent-media-pair").join("ffmpeg.exe").to_string_lossy()));
    }
    #[test]
    fn invalid_cached_archive_is_rejected_before_extraction(){
        assert!(verified(&std::env::current_exe().unwrap()).is_err());
    }
}
