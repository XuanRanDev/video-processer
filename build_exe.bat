@echo off
setlocal
pyinstaller ^
  --noconfirm ^
  --clean ^
  --windowed ^
  --name "视频压缩与配乐助手" ^
  --add-data "app;app" ^
  main.py
endlocal
