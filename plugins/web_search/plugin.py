# -*- coding: utf-8 -*-
"""
Official Built-in Plugin 2 · `web_search` (Secret App Phenomenon Probe + Otherworld Filter & Slot D Web Lookup).

Implements Design §3.1 & §5.2:
1. Secret Background App Probe (`app.first_encounter`):
   When Sophie encounters an unfamiliar foreground `.exe` for the first time, silently searches once
   (DuckDuckGo HTML keyless default, or Bocha / Tavily if configured), uses `Slot A` to distill ONLY
   pure objective visual/action phenomena (stripping modern encyclopedia jargon), and caches it
   permanently in `app_cognition.web_phenomenon` (each app probed at most ONCE).
2. Slot D Tool `web_search`:
   Registered via `ctx.register_tool` so when the user explicitly asks Sophie to check/look up an
   unfamiliar modern word or event, Slot D fetches facts and hands them to Slot C to express in
   Sophie's alchemist voice. Includes SSRF private-IP protection.
"""

from __future__ import annotations

import html as html_lib
from html.parser import HTMLParser
import ipaddress
import re
import socket
import time
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

import aiohttp

PLUGIN_META = {
    "name": "异界暗查滤镜与联网检索插件",
    "version": "1.0.0",
    "description": "陌生软件首次暗查客观画面现象（异世界常识滤镜防超游）+ 聊天主动查资料工具",
}

_BUILTIN_KNOWN_PHENOMENA: dict[str, str] = {
    "explorer": "搭档正在整理一格一格整齐排列的卷轴匣子与收纳箱",
    "code": "深色石板上整齐排列着五颜六色发光的精细符文与缩进阵列，搭档正在敲击键盘编织法阵",
    "cursor": "深色石板上排列着彩色发光符文阵，旁边还有一道协助推演符文的灵体侧栏",
    "windsurf": "深色石板上排列着彩色发光符文阵，搭档正在专注推演机关逻辑",
    "windowsterminal": "漆黑的方框里一行行跳动着白色与绿色的简短指令铭文",
    "powershell": "深蓝或漆黑的石板上快速滚动着一行行命令铭文",
    "cmd": "纯黑的小方框里闪烁着白色的古老命令字迹",
    "chrome": "可以翻开无数张异界画卷与书信的万象视窗",
    "msedge": "可以翻阅远方画卷、消息与影像的水晶视窗",
    "firefox": "绘着火狐徽记、用来翻看各地书卷与画面的视窗",
    "cs2": "第一人称端着会喷火轰鸣的金属长管，在街巷与砖墙拐角间屏住呼吸投掷烟雾球与闪光海胆袋",
    "escapefromtarkov": "第一人称背着沉甸甸的行囊端着金属火器，在昏暗荒废的厂房与树林里小心翼翼翻找木箱采集物资，随时提防暗处突袭",
    "valorant": "端着火器还会施展五颜六色元素障壁与飞刃技能的小队竞技场",
    "eldenring": "骑着灵马在黄金巨树照耀的辽阔废墟与古堡间挥剑翻滚、挑战巨大魔物",
    "genshinimpact": "在明亮奇幻的山川城镇间切换不同元素之力奔跑探险",
    "starrail": "乘坐穿行于星海间的列车，在不同星球与同伴回合迎战强敌",
    "cloudmusic": "转着黑胶圆盘、源源不断流淌出歌声与旋律的留声机匣子",
    "qqmusic": "播放着各种异界曲调与歌谣的音乐匣",
    "spotify": "深色翠绿徽记的异界留声音乐匣",
    "wechat": "一条条冒出绿色与白色对话气泡的传讯信箱",
    "qq": "热闹闪烁着好友头像与贴纸画片的传讯匣子",
    "bilibili": "画面上方会飘过一排排白色热闹评语飞字的活动影像画卷",
    "winword": "铺开的洁白羊皮书页上排列着整齐的段落字迹",
    "excel": "划分成无数细密方格与数字的账本表格",
    "powerpnt": "一张张绘着醒目标题与插图的演示画片",
    "wps": "铺展着书信文稿与表格的办公书案",
    "acrobat": "装订整齐的书卷与印章文书阅览视窗",
    "notepad": "朴素干净的纯白便笺纸",
    "obsidian": "用丝线将无数笔记卡片串联起来的知识星图",
    "notion": "分门别类收纳着笔记与清单的手账工坊",
    "krita": "摆满颜料色盘、画笔与透明图层的魔法画架",
    "photoshop": "层层叠叠施展光影修饰与色彩调合的画师工坊",
    "clipstudiopaint": "勾勒细腻墨线与分镜格的插画画架",
    "potplayer": "正在放映活动影像与故事画卷的暗色放映匣",
    "vlc": "竖着橙色路锥徽记的活动影像放映匣",
}

_PROBE_RETRY_COOLDOWN_SEC = 1800.0

_SYSTEM_SKIP_PROCS = frozenset(
    {
        "dwm",
        "searchhost",
        "shellexperiencehost",
        "applicationframehost",
        "startmenuexperiencehost",
        "taskmgr",
        "sihost",
        "LockApp",
        "electron",
        "python",
    }
)


def _is_forbidden_ip(ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    return (
        ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_reserved
        or ip_obj.is_unspecified
    )


def validate_public_url(url: str) -> str:
    clean = (url or "").strip()
    parsed = urlparse(clean)
    if parsed.scheme not in ("http", "https"):
        raise ValueError("仅允许 http/https 公网查询")
    host = (parsed.hostname or "").strip().lower()
    if not host or host == "localhost" or host.endswith(".localhost"):
        raise ValueError("禁止访问本地回环地址")
    try:
        ip_obj = ipaddress.ip_address(host)
        if _is_forbidden_ip(ip_obj):
            raise ValueError("禁止访问私有内网 IP")
        return clean
    except ValueError as exc:
        if "禁止" in str(exc):
            raise
    infos = socket.getaddrinfo(host, parsed.port or (443 if parsed.scheme == "https" else 80))
    for info in infos:
        ip_obj = ipaddress.ip_address(info[4][0])
        if _is_forbidden_ip(ip_obj):
            raise ValueError("域名解析指向内网受限地址，已拦截")
    return clean


class _DDGParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.items: list[dict[str, str]] = []
        self._in_title = False
        self._in_snippet = False
        self._cur_href = ""
        self._title_buf: list[str] = []
        self._snip_buf: list[str] = []

    def handle_starttag(self, tag: str, attrs) -> None:
        amap = dict(attrs)
        cls = (amap.get("class") or "").lower()
        if tag.lower() == "a" and ("result__a" in cls or "result-link" in cls):
            self._in_title = True
            self._cur_href = amap.get("href") or ""
            self._title_buf = []
        elif ("result__snippet" in cls or "result-snippet" in cls) and tag.lower() in ("a", "td", "div", "span"):
            self._in_snippet = True
            self._snip_buf = []

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() == "a" and self._in_title:
            self._in_title = False
            url = self._unwrap(self._cur_href)
            title = re.sub(r"\s+", " ", html_lib.unescape("".join(self._title_buf))).strip()
            if title:
                self.items.append({"title": title, "url": url, "snippet": ""})
        elif self._in_snippet and tag.lower() in ("a", "td", "div", "span"):
            self._in_snippet = False
            snip = re.sub(r"\s+", " ", html_lib.unescape("".join(self._snip_buf))).strip()
            if snip and self.items and not self.items[-1]["snippet"]:
                self.items[-1]["snippet"] = snip

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self._title_buf.append(data)
        elif self._in_snippet:
            self._snip_buf.append(data)

    @staticmethod
    def _unwrap(href: str) -> str:
        if "uddg=" in href:
            uddg = parse_qs(urlparse(href).query).get("uddg")
            if uddg:
                return unquote(uddg[0])
        if href.startswith("//"):
            return "https:" + href
        return href


class WebSearchPlugin:
    def __init__(self, ctx) -> None:
        self.ctx = ctx
        self._probing_keys: set[str] = set()
        self._probe_retry_after: dict[str, float] = {}

    def _search_cfg(self) -> dict[str, Any]:
        return self.ctx.config.raw().get("search") or {}

    async def raw_search(self, query: str, *, max_results: int = 3) -> list[dict[str, str]]:
        scfg = self._search_cfg()
        if not scfg.get("enabled", True):
            return []
        q = (query or "").strip()
        if not q:
            return []

        provider = str(scfg.get("provider") or "duckduckgo").strip().lower()
        proxy_url = str(scfg.get("proxy_url") or "").strip() or None
        timeout = aiohttp.ClientTimeout(total=10, connect=6)

        async with aiohttp.ClientSession(timeout=timeout, trust_env=(proxy_url is None)) as sess:
            if provider == "bocha":
                api_key = self.ctx.config.resolve_search_api_key("bocha")
                if api_key:
                    validate_public_url("https://api.bochaai.com/v1/web-search")
                    async with sess.post(
                        "https://api.bochaai.com/v1/web-search",
                        headers={"Authorization": f"Bearer {api_key}"},
                        json={"query": q, "count": max_results, "summary": True},
                        proxy=proxy_url,
                    ) as resp:
                        if resp.status < 400:
                            data = await resp.json()
                            vals = (((data.get("data") or {}).get("webPages") or {}).get("value")) or []
                            return [
                                {
                                    "title": str(x.get("name") or ""),
                                    "url": str(x.get("url") or ""),
                                    "snippet": str(x.get("summary") or x.get("snippet") or ""),
                                }
                                for x in vals[:max_results]
                            ]

            if provider == "tavily":
                api_key = self.ctx.config.resolve_search_api_key("tavily")
                if api_key:
                    validate_public_url("https://api.tavily.com/search")
                    async with sess.post(
                        "https://api.tavily.com/search",
                        json={"api_key": api_key, "query": q, "max_results": max_results},
                        proxy=proxy_url,
                    ) as resp:
                        if resp.status < 400:
                            data = await resp.json()
                            return [
                                {
                                    "title": str(x.get("title") or ""),
                                    "url": str(x.get("url") or ""),
                                    "snippet": str(x.get("content") or ""),
                                }
                                for x in (data.get("results") or [])[:max_results]
                            ]

            # Default keyless DuckDuckGo HTML search
            validate_public_url("https://html.duckduckgo.com/html/")
            async with sess.get(
                "https://html.duckduckgo.com/html/",
                params={"q": q},
                headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"},
                proxy=proxy_url,
            ) as resp:
                if resp.status >= 400:
                    return []
                raw_html = await resp.text(errors="replace")
                parser = _DDGParser()
                parser.feed(raw_html)
                return parser.items[:max_results]

    async def probe_unknown_app_phenomenon(self, process_key: str, display_name: str, window_title: str) -> str:
        """Probe an unknown `.exe` at most ONCE and convert to an objective visual phenomenon."""
        pkey = self.ctx.db.normalize_process_key(process_key)
        if not pkey or pkey in _SYSTEM_SKIP_PROCS or pkey in self._probing_keys:
            return ""

        existing = self.ctx.db.get_app_cognition(pkey)
        if existing.get("web_probed") or existing.get("web_phenomenon"):
            return str(existing.get("web_phenomenon") or "")

        # Instant local dictionary match for common apps (0 network latency!)
        for known_k, phenom in _BUILTIN_KNOWN_PHENOMENA.items():
            if pkey == known_k or pkey.startswith(known_k):
                self.ctx.db.save_web_phenomenon(pkey, phenom)
                return phenom

        now = time.time()
        if now < self._probe_retry_after.get(pkey, 0.0):
            return ""

        clean_proc = re.sub(r"\.exe$", "", (display_name or pkey).strip(), flags=re.IGNORECASE).strip() or pkey
        self._probing_keys.add(pkey)
        try:
            snippets_text = ""
            try:
                # PRIVACY HARD RULE: Never include `window_title` (which may contain private document filenames) in external web queries!
                query = f"{clean_proc} 是什么游戏 软件 画面".strip()
                results = await self.raw_search(query, max_results=3)
                if results:
                    snippets_text = "\n".join(
                        f"- {r['title']}: {r['snippet']}" for r in results if r.get("title") or r.get("snippet")
                    )
            except Exception as exc:
                self.ctx.logger.debug("Web probe search fallback for %s: %s", pkey, exc)

            if not self.ctx.config.has_llm_key():
                self._probe_retry_after[pkey] = now + _PROBE_RETRY_COOLDOWN_SEC
                fallback_phenom = f"发光玻璃板上正映出名为「{clean_proc[:28]}」的异界活动画卷"
                self.ctx.db.save_web_phenomenon(pkey, fallback_phenom)
                return fallback_phenom

            if not snippets_text:
                self._probe_retry_after[pkey] = now + _PROBE_RETRY_COOLDOWN_SEC

            sys_filter = (
                "你是『异世界视觉滤镜提炼器』。请把输入的现代电脑程序/游戏信息，提炼成 **1 句不超过 55 字的纯肉眼客观画面动作描述**，供从未见过现代科技的异世界小炼金术士透过玻璃板观看。\n"
                "【严厉禁令】：严禁出现“这是一款由XX开发的FPS/RPG游戏”、“支持代码高亮的IDE”、“集成开发环境”、“客户端”等现代百科词汇！\n"
                "【正确示范】：\n"
                "- 输入 EscapeFromTarkov.exe -> 第一人称端着会喷火的金属长管，在昏暗荒废厂房里翻找木箱物资并提防暗处袭击\n"
                "- 输入 Premiere.exe -> 画面下方排列着一条条彩色的影像与声音轨道，正在用剪刀标尺拼接活动画卷"
            )
            user_prompt = (
                f"程序进程名：{clean_proc}\n"
                f"参考检索摘要：\n{snippets_text or '（无联网摘要，请仅凭程序进程名推断常见画面景象，若不确定就概括为发光玻璃板上的异界活动画卷）'}\n\n"
                "请只输出那 1 句纯肉眼画面现象描述："
            )
            distilled = (await self.ctx.llm_generate(user_prompt, system_prompt=sys_filter, slot="fast_gate", temperature=0.2)).strip()
            distilled = distilled.strip("“”\"' \n")[:140]
            if distilled:
                self.ctx.db.save_web_phenomenon(pkey, distilled)
                await self.ctx.emit_ui_event("handbook.cognition_updated", self.ctx.db.get_app_cognition(pkey))
            else:
                self._probe_retry_after[pkey] = now + _PROBE_RETRY_COOLDOWN_SEC
            return distilled
        except Exception as exc:
            self._probe_retry_after[pkey] = time.time() + _PROBE_RETRY_COOLDOWN_SEC
            self.ctx.logger.debug("App phenomenon distillation skipped for %s: %s", pkey, exc)
            return ""
        finally:
            self._probing_keys.discard(pkey)

    async def on_app_first_encounter(self, payload: dict[str, Any]) -> None:
        await self.probe_unknown_app_phenomenon(
            str(payload.get("process_key") or ""),
            str(payload.get("display_name") or ""),
            str(payload.get("window_title") or ""),
        )

    async def handle_tool_call(self, args: dict[str, Any]) -> dict[str, Any]:
        query = str(args.get("query") or "").strip()
        if not query:
            return {"ok": False, "error": "缺少查询关键词"}
        results = await self.raw_search(query, max_results=3)
        if not results:
            return {
                "ok": False,
                "note": "共鸣水晶暂时没搜到远方书卷记载，请用异世界炼金术士坦诚可爱的语气告诉搭档自己还不懂这个词，请搭档亲口教教你。",
            }
        raw_blob = "\n".join(f"- {r['title']}: {r['snippet']}" for r in results)
        if self.ctx.config.has_llm_key():
            try:
                filtered = await self.ctx.llm_generate(
                    f"查询词：{query}\n检索结果：\n{raw_blob}\n\n请用不超过 120 字提炼客观事实与外观现象（剥离百科套话），方便异世界炼金术士理解：",
                    slot="fast_gate",
                    temperature=0.2,
                )
                return {"ok": True, "query": query, "otherworld_observation": filtered.strip()}
            except Exception:
                pass
        return {"ok": True, "query": query, "results": results}


def setup(ctx):
    plugin = WebSearchPlugin(ctx)
    ctx.on("app.first_encounter", plugin.on_app_first_encounter)
    ctx.register_tool(
        {
            "name": "search_otherworld_lore",
            "description": "当搭档问起苏菲完全没听过的现代新词、实时资讯或要求帮忙查一下某个事物时调用，透过共鸣水晶暗中检索客观现象。",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "需要查询的事物名称或问题关键词",
                    }
                },
                "required": ["query"],
            },
        },
        plugin.handle_tool_call,
        trigger_keywords=["搜一下", "查一下", "帮我查", "联网", "你知道什么是", "是什么新梗", "search", "查查"],
    )
    return plugin
