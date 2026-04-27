# 视频压缩与配乐助手

基于 `PySide6 + FFmpeg` 的 Windows 桌面 GUI 视频处理工具，适合压缩无人机和 Insta360 等设备拍摄的大体积视频，并支持批量加背景音乐、替换原音轨或原声混音。

## 功能特性

- 批量导入视频文件，支持拖拽
- 自动读取文件大小、分辨率、时长、音轨信息
- 自动检测 `NVIDIA NVENC / AMD AMF / Intel QuickSync / CPU`
- 支持 `H.264` 与 `H.265 / HEVC` 输出
- 背景音乐支持 `mp3 / wav / flac / aac / m4a / ogg`
- 音频模式支持：
  - 仅保留原声
  - 完全替换为背景音乐
  - 原声 + 背景音乐混合（`amix`）
- 默认输出目录持久化保存到 `config.json`
- 浅色主题、日志实时输出、封面预览、处理进度显示

## 运行环境

- Python 3.10+
- Windows 10 / 11
- 本机已安装 FFmpeg，或将 `ffmpeg.exe` 与 `ffprobe.exe` 放到以下任一位置：
  - 程序根目录
  - `ffmpeg/bin/`
  - 系统 `PATH`

## 安装依赖

```powershell
pip install -r requirements.txt
```

## 运行程序

```powershell
python main.py
```

## 打包为 EXE

先安装 PyInstaller：

```powershell
pip install pyinstaller
```

然后执行：

```powershell
build_exe.bat
```

打包完成后，生成目录在 `dist/视频压缩与配乐助手/`。

## 打包说明

- 若希望分发时不依赖系统 PATH，建议把 `ffmpeg.exe` 和 `ffprobe.exe` 一起放到打包输出目录，或内置到 `ffmpeg/bin/`
- 首次启动会自动生成：
  - `config.json`
  - `output/`
  - `temp_previews/`
