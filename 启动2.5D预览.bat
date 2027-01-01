@echo off
chcp 65001 >nul
title 苏菲 A17 双形态陪伴预览服务 (Stage 2 · 全身2.5D + Q版果冻 + 离线日语真语音)
echo 正在启动苏菲 A17 双形态本地预览服务 (http://127.0.0.1:8765/?v=26) ...
start "" "http://127.0.0.1:8765/?v=26"
if exist "E:\Python3.14\python.exe" (
  "E:\Python3.14\python.exe" -X utf8 -m http.server 8765 --bind 127.0.0.1 --directory "%~dp0web_25d"
) else (
  python -X utf8 -m http.server 8765 --bind 127.0.0.1 --directory "%~dp0web_25d"
)
