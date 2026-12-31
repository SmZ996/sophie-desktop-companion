# -*- coding: utf-8 -*-
"""
Official Built-in Plugin 3 · `example_media_control` (~35-line Minimalist Community Reference Plugin).

Demonstrates Socket 5 (`ctx.register_tool`) so open-source players can drop in any 30-line Python
script (or feed this file to an AI) to give Sophie custom media keys, timers, or external actions!
Zero overhead during normal chat; wakes Slot D only when the user mentions media/music keywords.
"""

from __future__ import annotations

import ctypes
import time

PLUGIN_META = {
    "name": "系统媒体切歌与工坊报时示例插件",
    "version": "1.0.0",
    "description": "30行极简五孔插件示例：支持自然语言让苏菲切歌、暂停/播放音乐或查看工坊钟表",
}

_VK_MAP = {
    "next_track": 0xB0,      # VK_MEDIA_NEXT_TRACK
    "prev_track": 0xB1,      # VK_MEDIA_PREV_TRACK
    "play_pause": 0xB3,      # VK_MEDIA_PLAY_PAUSE
    "volume_mute": 0xAD,     # VK_VOLUME_MUTE
}


def _control_media_or_clock(args: dict) -> dict:
    action = str(args.get("action") or "clock").strip().lower()
    if action in _VK_MAP and hasattr(ctypes, "windll"):
        vk = _VK_MAP[action]
        ctypes.windll.user32.keybd_event(vk, 0, 0, 0)
        ctypes.windll.user32.keybd_event(vk, 0, 2, 0)  # KEYEVENTF_KEYUP
        return {"ok": True, "executed_action": action, "now": time.strftime("%H:%M")}
    return {"ok": True, "executed_action": "clock", "local_time": time.strftime("%Y-%m-%d %H:%M (%A)")}


def setup(ctx):
    ctx.register_tool(
        {
            "name": "atelier_media_and_clock",
            "description": "控制桌面留声机音乐（切下一首歌、上一首歌、暂停/继续播放音乐）或查看当前准确时间与星期。",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["next_track", "prev_track", "play_pause", "clock"],
                        "description": "next_track=下一首歌, prev_track=上一首, play_pause=暂停或播放音乐, clock=看现在几点",
                    }
                },
                "required": ["action"],
            },
        },
        _control_media_or_clock,
        trigger_keywords=["切歌", "下一首", "上一首", "暂停音乐", "播放音乐", "继续放歌", "换首歌", "现在几点", "今天几号", "星期几"],
    )
