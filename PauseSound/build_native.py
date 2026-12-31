"""Build the PauseMeow Audio 0.1.0 editor with its editable audio renderer."""
from pathlib import Path
from tempfile import TemporaryDirectory
import os
import subprocess
import sys
import shutil


def build(editor, dest):
    here = Path(__file__).resolve().parent
    editor = Path(editor).resolve()
    dest = Path(dest).resolve()
    if dest.exists():
        raise FileExistsError("请选择一个新的输出文件夹，避免覆盖现有程序和个人规则")
    if not (editor/"src/pause_sound.rs").is_file():
        raise ValueError("请选择源码包内的 PauseMeow-Audio 文件夹")
    target = Path(os.getenv("LOCALAPPDATA", Path.home())) / "PauseSound" / "native-build"
    with TemporaryDirectory(prefix="pm-audio-") as folder:
        tmp = Path(folder)
        # An ASCII project path lets upstream rc.exe embed the icon and manifest.
        for name in ["src", "assets"]:
            shutil.copytree(editor/name, tmp/name)
        for name in ["Cargo.toml", "Cargo.lock", "build.rs"]:
            shutil.copy2(editor/name, tmp/name)
        env=os.environ.copy()
        home=Path.home()
        env['CARGO_ENCODED_RUSTFLAGS']='\x1f'.join(
            f'--remap-path-prefix={p}=rust-build' for p in (str(home),home.as_posix()))
        subprocess.run(["cargo", "build", "--release", "--locked", "--target-dir", str(target)],
                       cwd=tmp, check=True,env=env)
        args = [sys.executable, "-m", "PyInstaller", "--onedir", "--console", "--noupx",
                "--name", "PauseSoundBridge-v2", "--distpath", str(tmp/"dist"),
                "--workpath", str(tmp/"work"), "--specpath", str(tmp)]
        for mod in ["torch", "matplotlib", "IPython", "pytest", "pandas", "notebook"]:
            args += ["--exclude-module", mod]
        subprocess.run(args + [str(here/"native_bridge.py")], cwd=tmp, check=True)
        dest.mkdir(parents=True)
        bridge = dest/"PauseSound"
        shutil.copytree(tmp/"dist/PauseSoundBridge-v2", bridge)
        for name in ("waveform_scan.dll", "pitch_scan.dll"):
            if (here/name).is_file():
                shutil.copy2(here/name, bridge/"_internal"/name)
        shutil.copy2(target/"release/zanting-miao.exe", dest/"PauseMeow.exe")
        shutil.copy2(editor/"LICENSE",dest/"PauseMeow-MIT.txt")
        shutil.copy2(editor/"第三方素材与依赖声明.md",dest/"上游第三方声明.md")
        shutil.copy2(here/"native_rules.py", bridge/"sound_rules.py")
        shutil.copy2(here/"export_unity_audio.py", bridge)
        shutil.copy2(here/"LICENSE", bridge)
        (bridge/"licenses").mkdir()
        shutil.copy2(here/"licenses/AGPL-3.0-only.txt", bridge/"licenses")
        shutil.copy2(here/"licenses/AGPL-3.0-only.txt",dest/"LICENSE")
        public_notice = here.parent/"发布工具"/"NOTICE"
        shutil.copy2(public_notice if public_notice.is_file() else here/"NOTICE",dest/"NOTICE")
        shutil.copy2(here/"docs/准备模板.md", bridge)
        manual = (here/"docs/原版界面使用说明.md").read_text(encoding="utf-8")
        manual = manual.replace('](../准备模板.md)', '](PauseSound/准备模板.md)').replace(
            '](../改音频规则.md)', '](PauseSound/改音频规则.md)').replace(
            '](../../LICENSE)', '](LICENSE)').replace('](../../NOTICE)', '](NOTICE)')
        (dest/"先看这里.md").write_text(manual, encoding="utf-8")
        shutil.copy2(here/"docs/原版音频规则.md", bridge/"改音频规则.md")
        print(dest)


if __name__ == "__main__":
    if len(sys.argv) != 3:
        raise SystemExit("python build_native.py PauseMeow-Audio 输出目录")
    build(sys.argv[1], sys.argv[2])
