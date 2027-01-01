# 暂停喵音频版 0.1.0

给原片匹配自备音效，编辑单模板，再按剪暂停或变速后的画面重放。想直接使用软件请下载同版本的 Windows x64 便携包。操作步骤见[使用说明](使用说明.md)和[模板准备指南](PauseSound/docs/准备模板.md)。

注：必须自己找明日方舟的音频模板库，至于这个模板库怎么来我就不知道了

## PR 导出版本

兼容目标为 Adobe Premiere Pro 2023（23.x）及以上。导出 FCP 7 XML 和独立音轨。MKV 等容器中的常规 H.264 优先换封装，其他需要兼容处理的素材会生成独立的 H.264 MP4 副本。

在「音频」或「导出」页点 **导出 PR 时间线**，把生成的 Premiere.xml 导入 Premiere Pro。默认包含完整模板库、独立音效、视频保留段、跟随画面的参考声和未拆分的原始录音。详见[导出到 Premiere Pro](使用说明.md#导出到-premiere-pro)。

有现成分轨和逐帧计划时，可直接执行以下命令。计划使用本项目生成的「时间线.json」或「测试样例」的 plan.json。指定 --library 可以更换模板库，--events-only 可跳过素材箱中的完整模板库。

```powershell
.\.venv\Scripts\python.exe PauseSound/native_bridge.py --premiere --source 录屏.mp4 --reuse 识别目录/events.json --plan 时间线.json --library 模板目录 --result-root PR输出
```

数据由 PauseSound/premiere.py 和 premiere_xml.py 写出。桌面程序以音频页当前剪辑计划为准。新旧便携版请分目录解压，避免混用不同版本的音频桥。

## 从源码构建

这是完整的源码树，如果你是日常使用，不需要再次下载上游或打补丁。

构建机器使用 Windows x64、Rust MSVC 1.100.0、Visual Studio 2022 Build Tools（含 C++ 工具和 Windows SDK）、CPython 3.13.7 x64。建议解压到可以写入的英文短路径（不过我的机器上中文的也没问题）。然后在项目根目录使用 PowerShell。

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r 发布工具/build-requirements.txt
```

可选 GPU 模块在准备好 CUDA Toolkit 12.2 和对应的 Visual Studio 工具后构建。仅用 CPU 时可以跳过以下三步。

```powershell
Push-Location PauseSound
New-Item -ItemType Directory -Force scratch
.\build_cuda.cmd
.\build_pitch.cmd
Pop-Location
```

生成一个新的可运行目录。每次构建请选择不存在的目标目录，以免覆盖个人音频规则。

```powershell
.\.venv\Scripts\python.exe PauseSound/build_native.py PauseMeow-Audio native-dist
.\native-dist\PauseMeow.exe
```

在系统 PATH 中准备 ffmpeg.exe 和 ffprobe.exe 后运行测试。Rust 测试使用独立构建目录以免混入程序设置。

```powershell
cargo test --manifest-path PauseMeow-Audio/Cargo.toml --release --locked
.\.venv\Scripts\python.exe -m unittest discover -s PauseSound/tests -v
```

想单独试一遍重叠音效识别和剪点对齐，可以[生成 4 秒测试样例](测试样例.md)。脚本会在本机生成视频、四个独立模板和预期结果，无需游戏文件。

生成便携包、全量源码包、校验值和发布说明。在已构建过的同一台机器运行，打包脚本会离线读取 Cargo 本地缓存和 Python 安装包中的许可文件。

```powershell
.\.venv\Scripts\python.exe 发布工具/打包.py --exe native-dist/PauseMeow.exe --bridge native-dist/PauseSound --out release
```

## 代码位置

- PauseMeow-Audio/src/app/audio_page.rs 和 src/audio_edit.rs 实现音频编辑页、撤销、保存及试听。src/engine/export/bridge.rs 生成逐帧导出计划。
- PauseSound/matcher.py、search.py 和 fitting.py 负责识别。audio_events.py 处理分轨。speed_choice.py 负责速度、尾音和增益的重放。sound_edit.py 负责按时间线混音。
- **修改桌面版规则**　源码中改 `PauseSound/native_rules.py`。构建时它会被复制到便携版的 `PauseSound/sound_rules.py`。使用便携版时直接改该副本即可。源码中的同名文件 `PauseSound/sound_rules.py` 仅用于早期命令行流程和回归测试。详见[音频规则说明](PauseSound/docs/原版音频规则.md)。
- 可选的 template_names.py 根据使用者自己的映射表建立中文索引。普通 Unity 音频导出辅助脚本 export_unity_audio.py 需要使用者另行安装 UnityPy。

## 许可

新增代码按 [AGPL-3.0-only](LICENSE) 提供。上游暂停喵及其素材和依赖保留原许可，详见 [NOTICE](NOTICE) 与[第三方组件](第三方组件.md)。个人录屏、游戏音效库及识别缓存不随本项目发布。
