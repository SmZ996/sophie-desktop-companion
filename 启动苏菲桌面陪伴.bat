@echo off
chcp 65001 >nul
set "ELECTRON_RUN_AS_NODE="
title 苏菲 · 异世界炼金桌面陪伴 (Stage 2 · 双形态 + 5槽位大脑 + 观测手账)
cd /d "%~dp0desktop_host"
if not exist "node_modules\electron\dist\electron.exe" (
  echo 首次启动正在准备本地 Electron 桌面运行环境，请稍候...
  set "ELECTRON_MIRROR=https://npmmirror.com/mirrors/electron/"
  call npm install
)
echo 正在唤醒苏菲桌面陪伴悬浮窗与本地共鸣大脑（右下角系统托盘可随时呼出聊天/观测手账/设置/退出）...
start "" "%~dp0desktop_host\node_modules\electron\dist\electron.exe" "%~dp0desktop_host"
