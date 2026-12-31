"""Build auditable, allowlisted Windows and source archives from this source tree."""
import argparse
from collections import defaultdict
from hashlib import sha256
import importlib.metadata as md
import json
import os
from pathlib import Path
import subprocess
import sys
import tomllib
from zipfile import ZipFile, ZIP_DEFLATED
from tempfile import TemporaryDirectory

HERE=Path(__file__).resolve().parent
ROOT=HERE.parent
PM=ROOT/'PauseMeow-Audio'
PS=ROOT/'PauseSound'
VERSION=tomllib.loads((PM/'Cargo.toml').read_text(encoding='utf8'))['package']['version']
BASE='PauseMeow-Audio-'+VERSION

def licenses():
    items={}
    items['PauseMeow-MIT.txt']=PM/'LICENSE'
    items['PauseMeow-第三方素材与依赖声明.md']=PM/'第三方素材与依赖声明.md'
    items['Apache-2.0.txt']=PS/'licenses/Apache-2.0.txt'
    mit=(PM/'LICENSE').read_text(encoding='utf-8-sig')
    items['HUD-MIT.txt']=mit.replace('2026 muimuiYoHo','2026 liemark')
    ui=(PM/'src/ui_text.rs').read_text(encoding='utf8')
    items['Noto-OFL.txt']=ui.split('pub const OFL_原文: &str = r#"',1)[1].split('"#;',1)[0]
    cmd=['cargo','metadata','--locked','--offline','--format-version','1','--filter-platform','x86_64-pc-windows-msvc']
    info=json.loads(subprocess.check_output(cmd+['--manifest-path',str(PM/'Cargo.toml')],cwd=ROOT))
    texts=defaultdict(list)
    records=[]
    for pkg in info['packages']:
        folder=Path(pkg['manifest_path']).parent
        if pkg['name']=='zanting-miao':continue
        name=pkg['name']+' '+pkg['version']
        docs=[f for f in folder.iterdir() if f.is_file() and f.name.upper().startswith(('LICENSE','LICENCE','COPYING','NOTICE','OFL'))]
        if pkg['name']=='epaint_default_fonts':
            docs+=list(folder.rglob('*.txt'))
        for f in sorted(docs):
            text=f.read_text(encoding='utf-8-sig',errors='replace').strip()
            texts[text].append(name+' / '+f.name)
        records.append([name,pkg.get('license') or pkg.get('license_file') or '',pkg.get('repository') or ''])
    items['Rust-dependencies.tsv']='Package\tLicense\tProject\n'+'\n'.join('\t'.join(row) for row in sorted(records))
    items['Rust-notices.txt']='\n\n'.join('\n'.join(labels)+'\n\n'+text for text,labels in texts.items())
    items['CPython.txt']=Path(sys.base_prefix)/'LICENSE.txt'
    for name in ('numpy','scipy','soundfile','cffi','pycparser','pyinstaller','pyinstaller-hooks-contrib'):
        d=md.distribution(name)
        for f in d.files or ():
            if any(k in f.name.lower() for k in ('licen','copying','notice','authors')) and f.suffix not in ('.py','.pyc'):
                p=Path(d.locate_file(f))
                if p.is_file():
                    items['Python/'+name+'/'+f.as_posix().replace('/','_')+'.txt']=p
    return {'licenses/'+k:v for k,v in items.items()}

def get_data(obj):
    return obj.read_bytes() if isinstance(obj,Path) else obj.encode('utf8')

def front(name):
    # In the public source tree the reader-facing documents live at its root.
    return HERE/name if (HERE/name).is_file() else ROOT/name

def manual():
    # The developer copy uses links relative to PauseSound/docs.
    return (PS/'docs/原版界面使用说明.md').read_text(encoding='utf8').replace(
        '](../准备模板.md)','](PauseSound/准备模板.md)').replace(
        '](../改音频规则.md)','](PauseSound/改音频规则.md)').replace(
        '](../../LICENSE)','](LICENSE)').replace('](../../NOTICE)','](NOTICE)')

def put(file,items):
    private=tuple(p.lower().encode(codec) for p in (str(ROOT),str(Path.home()),Path.home().as_posix(),str(ROOT).replace(chr(92),'/')) for codec in ('utf8','utf-16-le'))
    with ZipFile(file,'w',compression=ZIP_DEFLATED,compresslevel=7) as z:
        for name,obj in sorted(items.items()):
            p=Path(name)
            if p.is_absolute() or '..' in p.parts or any(s in name for s in ('__pycache__','.git/','上次音频分析','音频编辑.json','声音重建设置','存档/','日志/','模板中文名.csv','语音索引.csv')):
                raise ValueError('unexpected file '+name)
            if p.suffix.lower() in ('.npz','.wav','.mp4','.ogg','.aac','.mp3','.flac','.mov','.ini','.log','.pyc','.pdb','.muisave'):
                raise ValueError('data file '+name)
            data=get_data(obj)
            buf=data.lower()
            if any(needle in buf for needle in private):
                raise ValueError('local path in '+name)
            z.writestr(file.stem+'/'+name,data)
    with ZipFile(file) as z:
        if (bad:=z.testzip()) is not None:raise ValueError('damaged file '+bad)
        if len({p.casefold() for p in z.namelist()})!=len(z.namelist()):raise ValueError('duplicate paths')
    print(file.name,len(items),'files',file.stat().st_size,'bytes')

def package(exe,bridge,out):
    if not (bridge/'PauseSoundBridge-v2.exe').is_file():raise FileNotFoundError(bridge)
    if not (bridge/'_internal/python313.dll').is_file():raise ValueError('expected CPython 3.13 x64')
    if os.name=='nt':
        version=subprocess.check_output(['powershell.exe','-NoProfile','-Command',
            '(Get-Item -LiteralPath $env:APP_EXE).VersionInfo.ProductVersion'],env={**os.environ,'APP_EXE':str(exe)},text=True).strip()
        if version!=VERSION:raise ValueError(f'wrong executable version {version}')
    common={'LICENSE':PS/'licenses/AGPL-3.0-only.txt','NOTICE':HERE/'NOTICE','更新说明.md':HERE/'更新说明.md',
            '第三方组件.md':front('第三方组件.md'),**licenses()}
    runtime={**common,'PauseMeow.exe':exe,'先看这里.txt':HERE/'先看这里.txt','使用说明.md':manual(),
             'PauseSound/PauseSoundBridge-v2.exe':bridge/'PauseSoundBridge-v2.exe',
             'PauseSound/sound_rules.py':PS/'native_rules.py','PauseSound/改音频规则.md':PS/'docs/原版音频规则.md',
             'PauseSound/准备模板.md':PS/'docs/准备模板.md','PauseSound/export_unity_audio.py':PS/'export_unity_audio.py'}
    for f in (bridge/'_internal').rglob('*'):
        if f.is_file() and f.suffix.lower() not in ('.pyc','.pdb'):
            runtime['PauseSound/'+f.relative_to(bridge).as_posix()]=f
    for f in ('waveform_scan.dll','pitch_scan.dll'):
        if (PS/f).is_file():runtime['PauseSound/_internal/'+f]=PS/f
    runtime['bin/说明.txt']='可选离线安装位置。请将配套的 ffmpeg.exe 与 ffprobe.exe 放在此处，然后重新检测。\n'
    source={**common,'README.md':front('README.md'),'使用说明.md':manual()}
    for folder,patterns in [(PM,('src/**/*.rs','assets/*','Cargo.lock','Cargo.toml','build.rs','LICENSE','第三方素材与依赖声明.md')),
                            (PS,('*.py','*.cu','build_cuda.cmd','build_pitch.cmd','tests/*.py','docs/原版界面使用说明.md','docs/原版音频规则.md','docs/准备模板.md','docs/固定帧率.md','requirements.txt','licenses/AGPL-3.0-only.txt','licenses/Apache-2.0.txt','LICENSE')),
                            (HERE,('打包.py','NOTICE','先看这里.txt','更新说明.md','build-requirements.txt'))]:
        for pattern in patterns:
            for f in folder.glob(pattern):
                if f.is_file() and f.name not in ('app.py','build_windows.py'):
                    source[f.relative_to(ROOT).as_posix()]=f
    source['PauseSound/NOTICE']=HERE/'NOTICE'
    source['PauseSound/准备模板.md']=PS/'docs/准备模板.md'
    source['PauseSound/改音频规则.md']=PS/'docs/原版音频规则.md'
    source['PauseSound/docs/改音频规则.md']=PS/'docs/原版音频规则.md'
    # The manual also lives in the source subdirectory, with different relative links.
    source['PauseSound/docs/原版界面使用说明.md']=(PS/'docs/原版界面使用说明.md').read_text(encoding='utf8').replace(
        '](PauseSound/','](../').replace('](LICENSE)','](../../LICENSE)').replace('](NOTICE)','](../../NOTICE)')
    source['.gitignore']='**/__pycache__/\n*.pyc\n*.dll\n*.exe\n*.pdb\n**/target/\n**/scratch/\n**/dist/\n*.zip\n*.wav\n*.mp4\n*.ogg\n*.npz\n*.MuiSave\n.venv/\nrelease/\n'
    out.mkdir(parents=True,exist_ok=True)
    with TemporaryDirectory(dir=out) as temp:
        t=Path(temp)
        put(t/(BASE+'-source.zip'),source)
        put(t/(BASE+'-windows-x64.zip'),runtime)
        (t/'发布说明.md').write_bytes((HERE/'更新说明.md').read_bytes())
        checks=[sha256(f.read_bytes()).hexdigest()+'  '+f.name for f in sorted(t.glob('*.zip'))]
        (t/'SHA256SUMS.txt').write_text('\n'.join(checks)+'\n',encoding='ascii')
        for f in t.iterdir():f.replace(out/f.name)

if __name__=='__main__':
    p=argparse.ArgumentParser()
    p.add_argument('--exe',required=True,type=Path)
    p.add_argument('--bridge',required=True,type=Path)
    p.add_argument('--out',type=Path,default=ROOT/'release')
    a=p.parse_args()
    package(a.exe.resolve(),a.bridge.resolve(),a.out.resolve())
