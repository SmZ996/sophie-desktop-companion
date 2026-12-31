@echo off
chcp 65001 >nul
title 苏菲 2.5D WebGL2 动态立绘预览服务
echo 正在启动苏菲 2.5D 本地预览服务 (http://127.0.0.1:8765) ...
start "" "http://127.0.0.1:8765/?v=6"
"E:\Python3.14\python.exe" -X utf8 -m http.server 8765 --bind 127.0.0.1 --directory "%~dp0web_25d"
