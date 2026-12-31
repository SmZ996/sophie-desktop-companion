@echo off
chcp 65001 >nul
set "ELECTRON_RUN_AS_NODE="
title 苏菲 A17 · 桌面陪伴宿主 (Stage 1C First Playable)
cd /d "%~dp0desktop_host"
if not exist "node_modules\electron\dist\electron.exe" (
  echo 首次启动正在准备本地 Electron 桌面运行环境，请稍候...
  set "ELECTRON_MIRROR=https://npmmirror.com/mirrors/electron/"
  call npm install
)
echo 正在启动苏菲桌面陪伴悬浮窗（右下角系统托盘可随时唤回/切换形态/退出）...
start "" "%~dp0desktop_host\node_modules\electron\dist\electron.exe" "%~dp0desktop_host"
