@echo off
setlocal
pyinstaller --noconfirm --clean --windowed --name VideoCompressorMusicAssistant --add-data "app;app" main.py
endlocal
