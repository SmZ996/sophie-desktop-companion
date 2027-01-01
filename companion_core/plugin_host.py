# -*- coding: utf-8 -*-
"""
`PluginContext v1` · 5-Socket Minimalist Plugin & MCP Power-Strip Architecture (Design §5.2).

Permanently locks 5 dead-simple sockets with per-plugin exception isolation so future community
plugins never break the core pet and never need core edits:
1. `ctx.on(event, handler)`                     — Listen to touch, window switch, user chat, reply done, heartbeat
2. `ctx.add_prompt_block(provider)`             — Inject dynamic worldbook/state blocks into Slot C
3. `ctx.llm_generate(prompt, slot="fast_gate")` — Run lightweight background inference
4. `ctx.perform(text, ja, exp, posture, motion)`— Drive Sophie's bubble, voice, expression, posture & motion
5. `ctx.register_tool(schema, handler)` + `ctx.add_tray_toggle(...)`
   — Zero-overhead OpenAI Tool / External MCP passthrough (0 tokens when no tools registered!)
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
import importlib.util
import inspect
import json
import logging
import os
from pathlib import Path
import re
import subprocess
import sys
from typing import Any

import aiohttp

from companion_core.config import REPO_ROOT, ConfigStore
from companion_core.llm_router import ChatMsg, FiveSlotRouter, ToolSchema
from companion_core.storage import CompanionDatabase

logger = logging.getLogger("sophie.plugins")

PLUGINS_DIR = REPO_ROOT / "plugins"


@dataclass
class TrayToggleSpec:
    toggle_id: str
    label: str
    checked: bool
    callback: Callable[[bool], Any]
    plugin_id: str


class PluginContext:
    """Scoped 5-socket context object handed to `setup(ctx)` of each `plugins/<plugin_id>/plugin.py`."""

    api_version = 1

    def __init__(self, plugin_id: str, host: "PluginHost") -> None:
        self.plugin_id = plugin_id
        self._host = host
        self.config: ConfigStore = host.config
        self.db: CompanionDatabase = host.db
        self.logger = logging.getLogger(f"sophie.plugin.{plugin_id}")

    # Socket 1: Listen to companion lifecycle & desktop events
    def on(self, event: str, handler: Callable[[dict[str, Any]], Any]) -> None:
        self._host.register_event_handler(self.plugin_id, event, handler)

    # Socket 2: Inject dynamic worldbook / attitude prompt block before Slot C replies
    def add_prompt_block(self, provider: Callable[[dict[str, Any]], Any]) -> None:
        self._host.register_prompt_provider(self.plugin_id, provider)

    # Socket 3: Invoke lightweight background inference (`fast_gate` / `memory_archivist`)
    async def llm_generate(
        self,
        prompt: str,
        *,
        system_prompt: str = "",
        slot: str = "fast_gate",
        temperature: float | None = 0.2,
    ) -> str:
        slot_map = {
            "fast": "fast_gate",
            "fast_gate": "fast_gate",
            "archivist": "memory_archivist",
            "memory_archivist": "memory_archivist",
            "replyer": "persona_replyer",
        }
        resolved_slot = slot_map.get(slot, "fast_gate")
        msgs: list[ChatMsg] = []
        if system_prompt.strip():
            msgs.append(ChatMsg(role="system", content=system_prompt.strip()))
        msgs.append(ChatMsg(role="user", content=prompt))
        res = await self._host.router.complete(resolved_slot, msgs, temperature=temperature)
        return res.text

    # Socket 4: Make Sophie perform a bubble + Japanese voice + expression/posture/motion
    async def perform(
        self,
        text: str,
        *,
        ja: str = "",
        exp: str = "normal",
        posture: str | None = None,
        motion: str | None = None,
        offline_audio_url: str | None = None,
    ) -> None:
        await self._host.perform_callback(
            text=text,
            ja=ja,
            exp=exp,
            posture=posture,
            motion=motion,
            offline_audio_url=offline_audio_url,
            source=f"plugin:{self.plugin_id}",
        )

    # Socket 5a: Register AI tool / external MCP passthrough for Slot D
    def register_tool(
        self,
        schema: dict[str, Any],
        handler: Callable[[dict[str, Any]], Any],
        *,
        trigger_keywords: list[str] | tuple[str, ...] = (),
    ) -> None:
        self._host.register_tool(self.plugin_id, schema, handler, trigger_keywords=tuple(trigger_keywords))

    # Socket 5b: Expose quick toggle in Settings / System Tray
    def add_tray_toggle(
        self,
        toggle_id: str,
        label: str,
        *,
        initial: bool = True,
        on_toggle: Callable[[bool], Any],
    ) -> None:
        self._host.register_tray_toggle(self.plugin_id, toggle_id, label, initial, on_toggle)

    # Helper to broadcast lightweight state updates (e.g. affection score badge) to UI
    async def emit_ui_event(self, event_type: str, payload: dict[str, Any]) -> None:
        await self._host.ui_broadcast_callback(event_type, payload)


_GENERIC_MCP_VERB_TOKENS = frozenset(
    {"get", "set", "list", "read", "write", "run", "call", "create", "update", "delete", "fetch", "post", "put", "mcp", "tool", "from"}
)
_MCP_DOMAIN_ZH_SYNONYMS: dict[str, tuple[str, ...]] = {
    "calendar": ("日历", "日程", "安排", "会议", "约会"),
    "event": ("日程", "安排", "活动", "日历", "会议"),
    "events": ("日程", "安排", "活动", "日历", "会议"),
    "schedule": ("日程", "排期", "安排", "时间表"),
    "agenda": ("日程", "议程", "安排"),
    "meeting": ("会议", "开会", "日程"),
    "reminder": ("提醒", "备忘", "待办"),
    "todo": ("待办", "清单", "任务"),
    "todos": ("待办", "清单", "任务"),
    "task": ("任务", "待办"),
    "tasks": ("任务", "待办"),
    "weather": ("天气", "气温", "下雨", "温度"),
    "forecast": ("天气", "预报", "气温"),
    "mail": ("邮件", "邮箱", "收件箱"),
    "email": ("邮件", "邮箱", "收件箱"),
    "gmail": ("邮件", "邮箱", "收件箱"),
    "note": ("笔记", "备忘", "手记"),
    "notes": ("笔记", "备忘", "手记"),
    "file": ("文件", "文档"),
    "files": ("文件", "文档"),
    "search": ("搜一下", "查一下", "查询", "搜索"),
    "browser": ("网页", "浏览器", "打开网站"),
    "time": ("几点", "时间", "日期"),
    "clock": ("几点", "时间"),
}


def build_mcp_trigger_keywords(
    server_id: str,
    tool_name: str,
    description: str = "",
    custom_keywords: list[str] | tuple[str, ...] = (),
) -> tuple[str, ...]:
    """Derive rich bilingual wake keywords from server config, tool name stems, and tool description."""
    kws: list[str] = []
    seen: set[str] = set()

    def _add(val: str) -> None:
        clean = (val or "").strip().lower()
        if len(clean) >= 2 and clean not in seen:
            seen.add(clean)
            kws.append(clean)

    _add(server_id)
    _add(tool_name)
    for ck in custom_keywords:
        _add(str(ck))

    # Split snake_case / kebab-case / camelCase stems from server_id and tool_name
    camel_split = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", f"{server_id}_{tool_name} {description}")
    for stem in re.findall(r"[A-Za-z0-9]+", camel_split):
        low_stem = stem.lower()
        if len(low_stem) >= 3 and low_stem not in _GENERIC_MCP_VERB_TOKENS:
            _add(low_stem)
        for zh_kw in _MCP_DOMAIN_ZH_SYNONYMS.get(low_stem, ()):
            _add(zh_kw)

    # Extract 2~6 char Chinese phrases & 2-char bigrams from tool description
    for cjk_run in re.findall(r"[\u4e00-\u9fff]{2,}", description or ""):
        if len(cjk_run) <= 6:
            _add(cjk_run)
        else:
            for idx in range(0, min(len(cjk_run) - 1, 10)):
                _add(cjk_run[idx : idx + 2])

    return tuple(kws)


class SimpleMCPClientBridge:
    """Built-in lightweight JSON-RPC 2.0 MCP passthrough (stdio & HTTP) mounting external MCP tools into Socket 5."""

    def __init__(self, host: "PluginHost") -> None:
        self.host = host
        self._stdio_procs: list[asyncio.subprocess.Process] = []

    async def sync_configured_servers(self) -> int:
        mcp_cfg = self.host.config.raw().get("mcp") or {}
        if not mcp_cfg.get("enabled"):
            return 0
        servers = mcp_cfg.get("servers") or []
        mounted = 0
        for srv in servers:
            if not isinstance(srv, dict) or not srv.get("enabled", True):
                continue
            sid = str(srv.get("id") or srv.get("name") or "mcp").strip().lower()
            transport = str(srv.get("transport") or ("http" if srv.get("url") else "stdio")).strip().lower()
            raw_kws = srv.get("keywords") or srv.get("trigger_keywords") or []
            custom_kws = [str(k).strip() for k in raw_kws if str(k).strip()] if isinstance(raw_kws, list) else []
            try:
                if transport == "http" and srv.get("url"):
                    mounted += await self._mount_http_mcp(
                        sid,
                        str(srv["url"]).strip(),
                        srv.get("headers") or {},
                        custom_keywords=custom_kws,
                    )
                elif transport == "stdio" and srv.get("command"):
                    mounted += await self._mount_stdio_mcp(
                        sid,
                        str(srv["command"]).strip(),
                        [str(a) for a in (srv.get("args") or [])],
                        custom_keywords=custom_kws,
                    )
            except Exception as exc:
                logger.warning("External MCP server %s skipped due to error: %s", sid, exc)
        return mounted

    async def _mount_http_mcp(
        self,
        server_id: str,
        url: str,
        extra_headers: dict[str, str],
        *,
        custom_keywords: list[str] | tuple[str, ...] = (),
    ) -> int:
        headers = {"Content-Type": "application/json", "Accept": "application/json", **extra_headers}
        timeout = aiohttp.ClientTimeout(total=10)
        async with aiohttp.ClientSession(timeout=timeout) as sess:
            await sess.post(
                url,
                headers=headers,
                json={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {
                        "protocolVersion": "2024-11-05",
                        "capabilities": {},
                        "clientInfo": {"name": "sophie-companion", "version": "0.2.0"},
                    },
                },
            )
            async with sess.post(
                url,
                headers=headers,
                json={"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
            ) as resp:
                data = await resp.json()
                tools = ((data.get("result") or {}).get("tools")) or []

        count = 0
        for item in tools:
            tname = str(item.get("name") or "").strip()
            if not tname:
                continue
            full_name = f"mcp_{server_id}_{tname}"[:60]
            desc = str(item.get("description") or f"MCP tool {tname} from {server_id}")
            params = item.get("inputSchema") if isinstance(item.get("inputSchema"), dict) else {"type": "object", "properties": {}}
            kws = build_mcp_trigger_keywords(server_id, tname, desc, custom_keywords)

            async def _call_http(args: dict[str, Any], _tname: str = tname) -> str:
                async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15)) as cs:
                    async with cs.post(
                        url,
                        headers=headers,
                        json={
                            "jsonrpc": "2.0",
                            "id": 3,
                            "method": "tools/call",
                            "params": {"name": _tname, "arguments": args},
                        },
                    ) as cresp:
                        cdata = await cresp.json()
                        res = cdata.get("result") or {}
                        blocks = res.get("content") or []
                        if isinstance(blocks, list):
                            return "\n".join(str(b.get("text") or b) for b in blocks if isinstance(b, dict))
                        return json.dumps(res, ensure_ascii=False)

            self.host.register_tool(
                f"mcp:{server_id}",
                {"name": full_name, "description": desc, "parameters": params},
                _call_http,
                trigger_keywords=kws,
            )
            count += 1
        return count

    async def _mount_stdio_mcp(
        self,
        server_id: str,
        command: str,
        args: list[str],
        *,
        custom_keywords: list[str] | tuple[str, ...] = (),
    ) -> int:
        flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
        proc = await asyncio.create_subprocess_exec(
            command,
            *args,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            creationflags=flags,
        )
        self._stdio_procs.append(proc)
        io_lock = asyncio.Lock()
        seq = [1]

        async def _rpc(method: str, params: dict[str, Any], expect_reply: bool = True) -> dict[str, Any]:
            assert proc.stdin and proc.stdout
            async with io_lock:
                rid = seq[0]
                seq[0] += 1
                msg: dict[str, Any] = {"jsonrpc": "2.0", "method": method, "params": params}
                if expect_reply:
                    msg["id"] = rid
                proc.stdin.write((json.dumps(msg, ensure_ascii=False) + "\n").encode("utf-8"))
                await proc.stdin.drain()
                if not expect_reply:
                    return {}
                async with asyncio.timeout(12.0):
                    while True:
                        line = await proc.stdout.readline()
                        if not line:
                            raise RuntimeError("MCP stdio EOF")
                        obj = json.loads(line.decode("utf-8", errors="replace"))
                        if obj.get("id") == rid:
                            return obj.get("result") or {}

        await _rpc(
            "initialize",
            {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "sophie-companion", "version": "0.2.0"},
            },
        )
        await _rpc("notifications/initialized", {}, expect_reply=False)
        res = await _rpc("tools/list", {})
        tools = res.get("tools") or []
        count = 0
        for item in tools:
            tname = str(item.get("name") or "").strip()
            if not tname:
                continue
            full_name = f"mcp_{server_id}_{tname}"[:60]
            desc = str(item.get("description") or f"MCP tool {tname}")
            params = item.get("inputSchema") if isinstance(item.get("inputSchema"), dict) else {"type": "object", "properties": {}}

            async def _call_stdio(call_args: dict[str, Any], _tname: str = tname) -> str:
                r = await _rpc("tools/call", {"name": _tname, "arguments": call_args})
                blocks = r.get("content") or []
                if isinstance(blocks, list):
                    return "\n".join(str(b.get("text") or b) for b in blocks if isinstance(b, dict))
                return json.dumps(r, ensure_ascii=False)

            self.host.register_tool(
                f"mcp:{server_id}",
                {"name": full_name, "description": desc, "parameters": params},
                _call_stdio,
                trigger_keywords=build_mcp_trigger_keywords(server_id, tname, desc, custom_keywords),
            )
            count += 1
        return count

    async def close(self) -> None:
        for p in self._stdio_procs:
            try:
                if p.returncode is None:
                    p.terminate()
                    await asyncio.wait_for(p.wait(), timeout=1.5)
            except Exception:
                try:
                    p.kill()
                except Exception:
                    pass
        self._stdio_procs.clear()


class PluginHost:
    """Discovers, isolates, and dispatches all `plugins/<plugin_id>/plugin.py` modules."""

    def __init__(
        self,
        *,
        config: ConfigStore,
        db: CompanionDatabase,
        router: FiveSlotRouter,
        perform_callback: Callable[..., Awaitable[None]],
        ui_broadcast_callback: Callable[[str, dict[str, Any]], Awaitable[None]],
        plugins_dir: Path = PLUGINS_DIR,
    ) -> None:
        self.config = config
        self.db = db
        self.router = router
        self.perform_callback = perform_callback
        self.ui_broadcast_callback = ui_broadcast_callback
        self.plugins_dir = plugins_dir

        self._event_handlers: dict[str, list[tuple[str, Callable[[dict[str, Any]], Any]]]] = {}
        self._prompt_providers: list[tuple[str, Callable[[dict[str, Any]], Any]]] = []
        self._tools: dict[str, ToolSchema] = {}
        self._tray_toggles: dict[str, TrayToggleSpec] = {}
        self.loaded_plugins: dict[str, dict[str, Any]] = {}
        self.plugin_instances: dict[str, Any] = {}
        self.mcp_bridge = SimpleMCPClientBridge(self)

    def register_event_handler(self, plugin_id: str, event: str, handler: Callable[[dict[str, Any]], Any]) -> None:
        self._event_handlers.setdefault(event, []).append((plugin_id, handler))

    def register_prompt_provider(self, plugin_id: str, provider: Callable[[dict[str, Any]], Any]) -> None:
        self._prompt_providers.append((plugin_id, provider))

    def register_tool(
        self,
        plugin_id: str,
        schema: dict[str, Any],
        handler: Callable[[dict[str, Any]], Any],
        *,
        trigger_keywords: tuple[str, ...] = (),
    ) -> None:
        name = str(schema.get("name") or "").strip()
        if not name:
            raise ValueError(f"Plugin {plugin_id} registered tool without name")
        params = schema.get("parameters")
        if not isinstance(params, dict):
            params = {"type": "object", "properties": {}}

        async def _async_wrapper(args: dict[str, Any]) -> Any:
            res = handler(args)
            if inspect.isawaitable(res):
                return await res
            return res

        self._tools[name] = ToolSchema(
            name=name,
            description=str(schema.get("description") or ""),
            parameters=params,
            handler=_async_wrapper,
            trigger_keywords=tuple(k.lower() for k in trigger_keywords if k),
            plugin_id=plugin_id,
        )

    def register_tray_toggle(
        self,
        plugin_id: str,
        toggle_id: str,
        label: str,
        initial: bool,
        on_toggle: Callable[[bool], Any],
    ) -> None:
        full_id = f"{plugin_id}.{toggle_id}"
        self._tray_toggles[full_id] = TrayToggleSpec(
            toggle_id=full_id,
            label=label,
            checked=bool(initial),
            callback=on_toggle,
            plugin_id=plugin_id,
        )

    def load_all(self) -> list[str]:
        self._event_handlers.clear()
        self._prompt_providers.clear()
        self._tools.clear()
        self._tray_toggles.clear()
        self.loaded_plugins.clear()
        self.plugin_instances.clear()

        if not self.plugins_dir.is_dir():
            return []

        enabled_cfg = set((self.config.raw().get("plugins") or {}).get("enabled") or [])
        for folder in sorted(self.plugins_dir.iterdir()):
            if not folder.is_dir() or folder.name.startswith("_") or folder.name.startswith("."):
                continue
            entry = folder / "plugin.py"
            if not entry.is_file():
                continue
            pid = folder.name
            if enabled_cfg and pid not in enabled_cfg:
                self.loaded_plugins[pid] = {"id": pid, "enabled": False, "status": "disabled"}
                continue

            try:
                spec = importlib.util.spec_from_file_location(f"sophie_plugin_{pid}", entry)
                if spec is None or spec.loader is None:
                    continue
                mod = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(mod)
                setup_fn = getattr(mod, "setup", None)
                if not callable(setup_fn):
                    raise RuntimeError("Missing `setup(ctx)` function")
                ctx = PluginContext(pid, self)
                inst = setup_fn(ctx)
                self.plugin_instances[pid] = inst if inst is not None else mod
                meta = getattr(mod, "PLUGIN_META", {})
                self.loaded_plugins[pid] = {
                    "id": pid,
                    "name": str(meta.get("name") or pid),
                    "description": str(meta.get("description") or ""),
                    "version": str(meta.get("version") or "1.0.0"),
                    "enabled": True,
                    "status": "active",
                }
            except Exception as exc:
                logger.exception("Plugin %s failed to load (isolated): %s", pid, exc)
                self.loaded_plugins[pid] = {
                    "id": pid,
                    "name": pid,
                    "enabled": True,
                    "status": "error",
                    "error": str(exc)[:200],
                }
        return [k for k, v in self.loaded_plugins.items() if v.get("status") == "active"]

    async def emit_event(self, event: str, payload: dict[str, Any]) -> None:
        handlers = list(self._event_handlers.get(event) or [])
        for pid, fn in handlers:
            try:
                res = fn(payload)
                if inspect.isawaitable(res):
                    await res
            except Exception as exc:
                logger.warning("Plugin %s handler on %r isolated error: %s", pid, event, exc)

    async def collect_prompt_blocks(self, context: dict[str, Any]) -> list[str]:
        blocks: list[str] = []
        for pid, provider in self._prompt_providers:
            try:
                res = provider(context)
                if inspect.isawaitable(res):
                    res = await res
                if isinstance(res, str) and res.strip():
                    blocks.append(res.strip())
            except Exception as exc:
                logger.warning("Plugin %s prompt provider isolated error: %s", pid, exc)
        return blocks

    def registered_tools(self) -> list[ToolSchema]:
        return list(self._tools.values())

    def should_wake_tool_slot(self, user_text: str) -> list[ToolSchema]:
        """Zero-overhead guard: only wake Slot D when registered tools exist AND user utterance matches intent."""
        all_tools = self.registered_tools()
        if not all_tools:
            return []
        low = (user_text or "").lower()
        matched: list[ToolSchema] = []
        for t in all_tools:
            if not t.trigger_keywords:
                matched.append(t)
            elif any(kw in low for kw in t.trigger_keywords):
                matched.append(t)
        return matched

    async def execute_tool(self, name: str, arguments: dict[str, Any]) -> str:
        tool = self._tools.get(name)
        if not tool:
            return json.dumps({"ok": False, "error": f"未知工具: {name}"}, ensure_ascii=False)
        try:
            res = await tool.handler(arguments or {})
            if isinstance(res, str):
                return res
            return json.dumps(res, ensure_ascii=False)
        except Exception as exc:
            logger.warning("Tool %s (plugin %s) isolated error: %s", name, tool.plugin_id, exc)
            return json.dumps({"ok": False, "error": str(exc)[:220]}, ensure_ascii=False)

    def list_tray_toggles(self) -> list[dict[str, Any]]:
        return [
            {
                "id": t.toggle_id,
                "label": t.label,
                "checked": t.checked,
                "plugin_id": t.plugin_id,
            }
            for t in self._tray_toggles.values()
        ]

    async def set_tray_toggle(self, toggle_id: str, checked: bool) -> bool:
        spec = self._tray_toggles.get(toggle_id)
        if not spec:
            return False
        spec.checked = bool(checked)
        res = spec.callback(spec.checked)
        if inspect.isawaitable(res):
            await res
        return True

    async def close(self) -> None:
        await self.mcp_bridge.close()
