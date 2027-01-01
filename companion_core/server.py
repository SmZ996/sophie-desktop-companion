# -*- coding: utf-8 -*-
"""
Local `127.0.0.1:18790` HTTP + WebSocket Companion Server (`aiohttp.web`).

Exposes:
- `GET  /health`                 — Secret-free readiness, active era/skin, affection tier & plugin count
- `WS   /ws`                     — Realtime streaming chat (`user.chat`, `user.stop`, `user.touch`, `desktop.telemetry`)
- `GET  /api/bootstrap`          — Full secret-masked state for renderer startup (settings, eras/skins, handbook, affection, plugins)
- `POST /api/settings`           — Atomic TOML update with live hot-reload (LLM 5-slot, TTS, shortcuts, UI font tier, auto-launch)
- `POST /api/llm/probe`          — 1-turn connectivity test for Wizard Step 1 & Settings Console
- `POST /api/tts/probe`          — Live TTS audition (Fish Audio Sophie voice / local GPT-SoVITS / offline pre-baked clip)
- `POST /api/era-skin/switch`    — Zero-code `EraPersona × OutfitSkin` hot switch (same-era keeps RAM history; cross-era switches tone & memory space)
- `POST /api/affection/manual`   — Manual affection score / lock adjustment
- `GET  /api/handbook`           — Full 《苏菲观测手账》 snapshot (`app_cognitions`, `recipes`, `entries`, `affection`)
- `POST /api/handbook/pin`       — Pin any bubble quote ("📖 记入手账") or manual note
- `POST /api/handbook/app-note`  — Edit Sophie's app cognition note or trigger a recipe inspiration preview
- `DELETE /api/handbook/entry/{id}` — Delete a handbook entry
- `POST /api/plugins/toggle`     — Toggle plugin tray switches
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import hmac
import json
import logging
import os
import secrets
import sys
import time
from typing import Any
from urllib.parse import urlparse

from aiohttp import WSMsgType, web

from companion_core.config import SLOT_NAMES, ConfigStore, EraSkinCatalog
from companion_core.llm_router import FiveSlotRouter, probe_llm_connection
from companion_core.orchestrator import MAJOR_TOUCH_ZONES, CompanionOrchestrator
from companion_core.storage import CompanionDatabase
from companion_core.tts import TTSService, synthesize_demo_chime_wav

logger = logging.getLogger("sophie.server")

_ALLOWED_HOSTS = frozenset({"127.0.0.1", "localhost", "[::1]", "::1"})
_ALLOWED_ORIGIN_HOSTNAMES = frozenset({"127.0.0.1", "localhost", "::1"})


def is_allowed_request_origin(origin: str, *, has_valid_token: bool = False) -> bool:
    """Strict hostname-parsed Origin check blocking `Origin: null` and `http://localhost.evil.example`."""
    clean = (origin or "").strip()
    if not clean:
        return True
    low = clean.lower()
    if low == "null":
        # Electron `file://` renderer may emit `Origin: null`; only permit when paired with valid session token!
        return bool(has_valid_token)
    try:
        parsed = urlparse(clean)
    except Exception:
        return False
    scheme = (parsed.scheme or "").lower()
    if scheme == "file":
        return bool(has_valid_token)
    if scheme not in ("http", "https"):
        return False
    hostname = (parsed.hostname or "").strip().lower()
    return hostname in _ALLOWED_ORIGIN_HOSTNAMES


def set_windows_auto_launch(enabled: bool, bat_path: str) -> bool:
    """User-level `HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Run` toggle (zero admin elevation!)."""
    if sys.platform != "win32":
        return False
    try:
        import winreg

        key_path = r"Software\Microsoft\Windows\CurrentVersion\Run"
        val_name = "SophieDesktopCompanion"
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path, 0, winreg.KEY_SET_VALUE) as reg_key:
            if enabled:
                winreg.SetValueEx(reg_key, val_name, 0, winreg.REG_SZ, f'"{bat_path}"')
            else:
                try:
                    winreg.DeleteValue(reg_key, val_name)
                except FileNotFoundError:
                    pass
        return True
    except Exception as exc:
        logger.warning("Auto-launch registry update failed: %s", exc)
        return False


class CompanionServer:
    def __init__(
        self,
        *,
        config: ConfigStore | None = None,
        db: CompanionDatabase | None = None,
        auth_token: str | None = None,
    ) -> None:
        self.config = config or ConfigStore()
        env_tok = os.environ.get("SOPHIE_SESSION_TOKEN", "").strip()
        resolved_tok = auth_token if auth_token is not None else (env_tok or None)
        self.auth_token: str | None = resolved_tok.strip() if resolved_tok and resolved_tok.strip() else None
        self.catalog = EraSkinCatalog()
        db_rel = (self.config.raw().get("memory") or {}).get("db_path") or "data/sophie_companion.db"
        self.db = db or CompanionDatabase(db_rel)
        self.tts = TTSService(self.config)
        self.router = FiveSlotRouter(self.config)
        self.ws_clients: set[web.WebSocketResponse] = set()
        self.orchestrator = CompanionOrchestrator(
            config=self.config,
            catalog=self.catalog,
            db=self.db,
            tts=self.tts,
            router=self.router,
            ws_broadcast_fn=self.broadcast_ws,
        )

    async def broadcast_ws(self, obj: dict[str, Any]) -> None:
        if not self.ws_clients:
            return
        raw = json.dumps(obj, ensure_ascii=False)
        stale: list[web.WebSocketResponse] = []
        for ws in list(self.ws_clients):
            if ws.closed:
                stale.append(ws)
                continue
            try:
                await ws.send_str(raw)
            except Exception:
                stale.append(ws)
        for ws in stale:
            self.ws_clients.discard(ws)

    def _affection_snapshot(self) -> dict[str, Any]:
        aff_p = self.orchestrator.plugin_host.plugin_instances.get("affection_system")
        if aff_p and hasattr(aff_p, "get_snapshot"):
            return aff_p.get_snapshot()
        row = self.db.get_affection_row()
        return {"score": row.get("score", 10.0), "locked": bool(row.get("locked", 0)), "logs": []}

    def _build_bootstrap_payload(self) -> dict[str, Any]:
        self.catalog.refresh()
        era_id = self.orchestrator.active_era_id()
        skin_id = self.orchestrator.active_skin_id()
        return {
            "ok": True,
            "settings": self.config.masked_view(),
            "active_era": self.catalog.get_era(era_id),
            "active_skin": self.catalog.skins.get(skin_id) or next(iter(self.catalog.skins.values()), {}),
            "eras": list(self.catalog.eras.values()),
            "skins": list(self.catalog.skins.values()),
            "offline_clips": self.catalog.builtin_clips.get(era_id) or self.catalog.builtin_clips.get("a17_novice") or [],
            "affection": self._affection_snapshot(),
            "embedding_status": self.orchestrator.get_embedding_status(),
            "stt_status": self.orchestrator.stt.health_status(),
            "rhythm_spectrum": self.orchestrator.rhythm.get_spectrum_snapshot(limit=20),
            "game_companion": self.orchestrator.get_game_companion_state(),
            "plugins": list(self.orchestrator.plugin_host.loaded_plugins.values()),
            "plugin_toggles": self.orchestrator.plugin_host.list_tray_toggles(),
            "handbook": {
                "cognitions": self.db.list_app_cognitions(limit=40),
                "concept_cards": self.orchestrator.cognition_v2.list_concept_cards(limit=50),
                "open_threads": self.orchestrator.cognition_v2.list_open_threads(era_id=era_id, status="open", limit=30),
                "partner_letters": self.orchestrator.timeline.list_partner_letters(era_id=era_id, limit=30),
                "recipes": self.db.list_recipes(),
                "entries": self.db.list_handbook_entries(limit=60),
                "embedding_status": self.orchestrator.get_embedding_status(),
            },
        }

    def _request_has_valid_token(self, request: web.Request) -> bool:
        if not self.auth_token:
            return False
        supplied = (
            request.headers.get("X-Sophie-Token")
            or request.query.get("token")
            or ""
        ).strip()
        if not supplied:
            return False
        return hmac.compare_digest(supplied, self.auth_token)

    @web.middleware
    async def _security_cors_middleware(self, request: web.Request, handler):
        host_raw = (request.headers.get("Host") or "").strip().lower()
        if host_raw.startswith("["):
            host_hdr = host_raw.split("]")[0] + "]" if "]" in host_raw else host_raw
        else:
            host_hdr = host_raw.split(":")[0].strip()
        if host_hdr and host_hdr not in _ALLOWED_HOSTS:
            return web.json_response({"ok": False, "error": "Forbidden host"}, status=403)

        token_valid = self._request_has_valid_token(request)
        origin = (request.headers.get("Origin") or "").strip()
        if origin and not is_allowed_request_origin(origin, has_valid_token=token_valid):
            return web.json_response({"ok": False, "error": "Forbidden cross-site origin"}, status=403)

        if request.method == "OPTIONS":
            resp = web.Response(status=204)
        else:
            # Enforce session token on all API & WebSocket endpoints when active (`/health` remains secret-free readiness check)
            if self.auth_token and request.path != "/health" and not token_valid:
                return web.json_response({"ok": False, "error": "Unauthorized: missing or invalid session token"}, status=401)
            # Block browser simple-request CSRF (`text/plain` / `<form>`) on all JSON POST endpoints
            if request.method == "POST" and request.path.startswith("/api/"):
                ctype = (request.headers.get("Content-Type") or "").strip().lower()
                if not ctype.startswith("application/json"):
                    return web.json_response(
                        {"ok": False, "error": "Content-Type must be application/json"},
                        status=415,
                    )
            try:
                resp = await handler(request)
            except web.HTTPException as http_exc:
                resp = http_exc
            except Exception as exc:
                logger.exception("API error on %s: %s", request.path, exc)
                resp = web.json_response({"ok": False, "error": str(exc)[:240]}, status=500)

        if origin and is_allowed_request_origin(origin, has_valid_token=token_valid):
            resp.headers["Access-Control-Allow-Origin"] = origin
        elif not origin:
            resp.headers["Access-Control-Allow-Origin"] = "http://127.0.0.1"
        resp.headers["Access-Control-Allow-Methods"] = "GET, POST, DELETE, OPTIONS"
        resp.headers["Access-Control-Allow-Headers"] = "Content-Type, X-Sophie-Token"
        return resp

    def build_app(self) -> web.Application:
        app = web.Application(middlewares=[self._security_cors_middleware], client_max_size=12 * 1024 * 1024)
        app.router.add_get("/health", self.handle_health)
        app.router.add_get("/ws", self.handle_ws)
        app.router.add_get("/ws/audio", self.handle_ws_audio)
        app.router.add_get("/api/bootstrap", self.handle_bootstrap)
        app.router.add_post("/api/settings", self.handle_save_settings)
        app.router.add_post("/api/llm/probe", self.handle_llm_probe)
        app.router.add_post("/api/tts/probe", self.handle_tts_probe)
        app.router.add_post("/api/embedding/probe", self.handle_embedding_probe)
        app.router.add_post("/api/era-skin/switch", self.handle_switch_era_skin)
        app.router.add_post("/api/affection/manual", self.handle_manual_affection)
        app.router.add_get("/api/handbook", self.handle_get_handbook)
        app.router.add_post("/api/handbook/pin", self.handle_pin_handbook)
        app.router.add_post("/api/handbook/app-note", self.handle_save_app_note)
        app.router.add_post("/api/handbook/concept-card", self.handle_manage_concept_card)
        app.router.add_post("/api/handbook/open-thread/resolve", self.handle_resolve_open_thread)
        app.router.add_post("/api/handbook/letter/read", self.handle_mark_letter_read)
        app.router.add_post("/api/rhythm/reset", self.handle_reset_rhythm)
        app.router.add_delete("/api/handbook/entry/{entry_id}", self.handle_delete_handbook_entry)
        app.router.add_post("/api/plugins/toggle", self.handle_plugin_toggle)
        app.on_startup.append(self._on_startup)
        app.on_cleanup.append(self._on_cleanup)
        return app

    async def _on_startup(self, _app: web.Application) -> None:
        await self.orchestrator.plugin_host.mcp_bridge.sync_configured_servers()
        await self.orchestrator.plugin_host.emit_event("companion.startup", {"ts": time.time()})
        self.orchestrator._spawn_bg(self.orchestrator.warmup_embedding_and_backfill())
        self.orchestrator._spawn_bg(self.orchestrator.flush_pending_unarchived_turns())

    async def _on_cleanup(self, _app: web.Application) -> None:
        await self.orchestrator.stop_generation("server_shutdown")
        await self.orchestrator.shutdown_background_tasks()
        await self.orchestrator.plugin_host.close()
        await self.tts.close()
        for ws in list(self.ws_clients):
            try:
                await ws.close()
            except Exception:
                pass
        self.db.close()

    async def handle_health(self, _req: web.Request) -> web.Response:
        return web.json_response(
            {
                "ok": True,
                "service": "sophie-companion-core",
                "version": "0.2.0",
                "llm_configured": self.config.has_llm_key(),
                "tts_mode": self.tts.active_mode(),
                "active_era": self.orchestrator.active_era_id(),
                "active_skin": self.orchestrator.active_skin_id(),
                "affection": self._affection_snapshot()["score"],
                "embedding": self.orchestrator.get_embedding_status(),
                "stt": self.orchestrator.stt.health_status(),
                "plugins_active": len(
                    [p for p in self.orchestrator.plugin_host.loaded_plugins.values() if p.get("status") == "active"]
                ),
                "registered_tools": [t.name for t in self.orchestrator.plugin_host.registered_tools()],
            }
        )

    async def handle_bootstrap(self, _req: web.Request) -> web.Response:
        return web.json_response(self._build_bootstrap_payload())

    async def handle_save_settings(self, req: web.Request) -> web.Response:
        body = await req.json()
        if not isinstance(body, dict):
            return web.json_response({"ok": False, "error": "Invalid JSON body"}, status=400)

        if isinstance(body.get("mcp"), dict):
            mcpin = body["mcp"]
            if isinstance(mcpin.get("servers"), list):
                existing_servers = ((self.config.raw().get("mcp") or {}).get("servers")) or []
                existing_by_id = {
                    str(s.get("id") or s.get("name") or "").strip(): s
                    for s in existing_servers
                    if isinstance(s, dict) and str(s.get("id") or s.get("name") or "").strip()
                }
                for srv_in in mcpin["servers"]:
                    if not isinstance(srv_in, dict):
                        return web.json_response({"ok": False, "error": "Invalid MCP server item"}, status=400)
                    sid_in = str(srv_in.get("id") or srv_in.get("name") or "").strip()
                    ex_srv = existing_by_id.get(sid_in)
                    in_cmd = str(srv_in.get("command") or "").strip()
                    ex_cmd = str((ex_srv or {}).get("command") or "").strip()
                    in_args = [str(a) for a in (srv_in.get("args") or [])] if "args" in srv_in else None
                    ex_args = [str(a) for a in ((ex_srv or {}).get("args") or [])]
                    if (in_cmd and in_cmd != ex_cmd) or (in_args is not None and in_args != ex_args) or ("env" in srv_in and srv_in.get("env") != (ex_srv or {}).get("env")):
                        return web.json_response(
                            {
                                "ok": False,
                                "error": "安全保护：禁止通过网页接口写入或修改本地 MCP 启动命令，请在本地 config/settings.toml 中编辑。",
                            },
                            status=403,
                        )
                    if ex_srv is None and (in_cmd or str(srv_in.get("transport") or "").lower() == "stdio"):
                        return web.json_response(
                            {
                                "ok": False,
                                "error": "安全保护：禁止通过网页接口新增 stdio 本地进程命令，请在本地 config/settings.toml 中配置。",
                            },
                            status=403,
                        )

        def _apply(cur: dict[str, Any]) -> None:
            if isinstance(body.get("app"), dict):
                ain = body["app"]
                asec = cur.setdefault("app", {})
                if "first_run_completed" in ain:
                    asec["first_run_completed"] = bool(ain["first_run_completed"])
                if "auto_launch" in ain:
                    auto_b = bool(ain["auto_launch"])
                    asec["auto_launch"] = auto_b
                    bat_file = str(self.config.example_path.parents[1] / "启动苏菲桌面陪伴.bat")
                    set_windows_auto_launch(auto_b, bat_file)
                if "active_era" in ain and str(ain["active_era"]).strip():
                    asec["active_era"] = str(ain["active_era"]).strip()
                if "active_skin" in ain and str(ain["active_skin"]).strip():
                    asec["active_skin"] = str(ain["active_skin"]).strip()

            if isinstance(body.get("ui"), dict):
                uin = body["ui"]
                usec = cur.setdefault("ui", {})
                if uin.get("bubble_font_tier") in ("normal", "large", "xlarge"):
                    usec["bubble_font_tier"] = uin["bubble_font_tier"]
                if "show_bubble_with_voice" in uin:
                    usec["show_bubble_with_voice"] = bool(uin["show_bubble_with_voice"])
                if "auto_roam_interval_minutes" in uin:
                    try:
                        usec["auto_roam_interval_minutes"] = max(1, min(180, int(uin["auto_roam_interval_minutes"])))
                    except (TypeError, ValueError):
                        pass

            if isinstance(body.get("shortcuts"), dict):
                sin = body["shortcuts"]
                ssec = cur.setdefault("shortcuts", {})
                for k in ("toggle_chat", "toggle_handbook", "emergency_mute"):
                    if k in sin:
                        ssec[k] = str(sin[k] or "").strip()

            if isinstance(body.get("models"), dict):
                min_d = body["models"]
                msec = cur.setdefault("models", {})
                if isinstance(min_d.get("primary"), dict):
                    pin = min_d["primary"]
                    pcur = msec.setdefault("primary", {})
                    if pin.get("kind") in ("openai_compatible", "gemini"):
                        pcur["kind"] = pin["kind"]
                    if "base_url" in pin:
                        pcur["base_url"] = str(pin["base_url"] or "").strip()
                    if "model" in pin:
                        pcur["model"] = str(pin["model"] or "").strip()
                    if pin.get("clear_api_key"):
                        pcur["api_key"] = ""
                    elif str(pin.get("api_key") or "").strip():
                        pcur["api_key"] = str(pin["api_key"]).strip()

                if isinstance(min_d.get("secondary"), dict):
                    sin2 = min_d["secondary"]
                    scur = msec.setdefault("secondary", {})
                    if "enabled" in sin2:
                        scur["enabled"] = bool(sin2["enabled"])
                    if sin2.get("kind") in ("openai_compatible", "gemini"):
                        scur["kind"] = sin2["kind"]
                    if "base_url" in sin2:
                        scur["base_url"] = str(sin2["base_url"] or "").strip()
                    if "model" in sin2:
                        scur["model"] = str(sin2["model"] or "").strip()
                    if sin2.get("clear_api_key"):
                        scur["api_key"] = ""
                    elif str(sin2.get("api_key") or "").strip():
                        scur["api_key"] = str(sin2["api_key"]).strip()

                if isinstance(min_d.get("slot_overrides"), dict):
                    ovin = min_d["slot_overrides"]
                    ovcur = msec.setdefault("slot_overrides", {})
                    for sname in SLOT_NAMES:
                        if isinstance(ovin.get(sname), dict):
                            sin_slot = ovin[sname]
                            existing = ovcur.setdefault(sname, {})
                            src = str(sin_slot.get("source") or existing.get("source") or "primary").strip()
                            if src not in ("primary", "secondary", "custom"):
                                src = "primary"
                            existing["source"] = src
                            if "enabled" in sin_slot:
                                existing["enabled"] = bool(sin_slot["enabled"])
                            if sin_slot.get("kind") in ("openai_compatible", "gemini"):
                                existing["kind"] = sin_slot["kind"]
                            if "base_url" in sin_slot:
                                existing["base_url"] = str(sin_slot["base_url"] or "").strip()
                            if "model" in sin_slot:
                                existing["model"] = str(sin_slot["model"] or "").strip()
                            if sin_slot.get("clear_api_key"):
                                existing["api_key"] = ""
                            elif str(sin_slot.get("api_key") or "").strip():
                                existing["api_key"] = str(sin_slot["api_key"]).strip()

            if isinstance(body.get("tts"), dict):
                tin = body["tts"]
                tsec = cur.setdefault("tts", {})
                if tin.get("mode") in ("fish_audio", "gpt_sovits", "bubble_only"):
                    tsec["mode"] = tin["mode"]
                    if tin["mode"] != "bubble_only":
                        tsec["preferred_engine"] = tin["mode"]
                if tin.get("preferred_engine") in ("fish_audio", "gpt_sovits"):
                    tsec["preferred_engine"] = tin["preferred_engine"]
                if isinstance(tin.get("fish_audio"), dict):
                    fin = tin["fish_audio"]
                    fcur = tsec.setdefault("fish_audio", {})
                    for fk in ("base_url", "model", "reference_id", "format", "proxy_url"):
                        if fk in fin:
                            fcur[fk] = str(fin[fk] or "").strip()
                    if fin.get("clear_api_key"):
                        fcur["api_key"] = ""
                    elif str(fin.get("api_key") or "").strip():
                        fcur["api_key"] = str(fin["api_key"]).strip()
                if isinstance(tin.get("gpt_sovits"), dict):
                    gin = tin["gpt_sovits"]
                    gcur = tsec.setdefault("gpt_sovits", {})
                    for gk in (
                        "base_url",
                        "endpoint",
                        "default_ref_audio_path",
                        "default_prompt_text",
                        "prompt_lang",
                        "text_lang",
                        "gpt_weights_path",
                        "sovits_weights_path",
                    ):
                        if gk in gin:
                            gcur[gk] = str(gin[gk] or "").strip()

            if isinstance(body.get("perception"), dict):
                pin_p = body["perception"]
                psec = cur.setdefault("perception", {})
                if pin_p.get("banter_frequency") in ("high", "normal", "quiet", "off"):
                    psec["banter_frequency"] = pin_p["banter_frequency"]
                if "vision_enabled" in pin_p:
                    psec["vision_enabled"] = bool(pin_p["vision_enabled"])
                if "proactive_screen_enabled" in pin_p:
                    psec["proactive_screen_enabled"] = bool(pin_p["proactive_screen_enabled"])
                if "fullscreen_check_enabled" in pin_p:
                    psec["fullscreen_check_enabled"] = bool(pin_p["fullscreen_check_enabled"])
                if "llm_touch_enabled" in pin_p:
                    psec["llm_touch_enabled"] = bool(pin_p["llm_touch_enabled"])
                if isinstance(pin_p.get("focus_app_processes"), list):
                    psec["focus_app_processes"] = [
                        str(x).strip() for x in pin_p["focus_app_processes"] if str(x).strip()
                    ]
                if "focus_reminder_minutes" in pin_p:
                    psec["focus_reminder_minutes"] = max(5, min(240, int(pin_p["focus_reminder_minutes"])))

            if isinstance(body.get("affection"), dict):
                afin = body["affection"]
                afsec = cur.setdefault("affection", {})
                if afin.get("relationship_cap_mode") in ("warm_bestie", "open_romance"):
                    afsec["relationship_cap_mode"] = afin["relationship_cap_mode"]
                if "locked" in afin:
                    afsec["locked"] = bool(afin["locked"])
                    self.db.update_affection_row(locked=1 if afin["locked"] else 0)
                if "high_tier_damping_threshold" in afin:
                    afsec["high_tier_damping_threshold"] = float(afin["high_tier_damping_threshold"])
                if "eval_cooldown_seconds" in afin:
                    afsec["eval_cooldown_seconds"] = max(5, int(afin["eval_cooldown_seconds"]))

            if isinstance(body.get("embedding"), dict):
                emin = body["embedding"]
                emsec = cur.setdefault("embedding", {})
                if "enabled" in emin:
                    emsec["enabled"] = bool(emin["enabled"])
                if emin.get("provider") in ("ollama", "openai_compatible"):
                    emsec["provider"] = emin["provider"]
                if "base_url" in emin:
                    emsec["base_url"] = str(emin["base_url"] or "").strip() or "http://127.0.0.1:11434"
                if "model" in emin:
                    emsec["model"] = str(emin["model"] or "").strip() or "bge-m3"
                if "game_mode_cpu_only" in emin:
                    emsec["game_mode_cpu_only"] = bool(emin["game_mode_cpu_only"])
                for fk_num in ("bm25_weight", "vector_weight", "dedup_similarity_threshold", "offline_cooldown_sec"):
                    if fk_num in emin:
                        try:
                            emsec[fk_num] = float(emin[fk_num])
                        except (TypeError, ValueError):
                            pass
                if emin.get("clear_api_key"):
                    emsec["api_key"] = ""
                elif str(emin.get("api_key") or "").strip():
                    emsec["api_key"] = str(emin["api_key"]).strip()

            if isinstance(body.get("search"), dict):
                srin = body["search"]
                srsec = cur.setdefault("search", {})
                if "enabled" in srin:
                    srsec["enabled"] = bool(srin["enabled"])
                if srin.get("provider") in ("duckduckgo", "bocha", "tavily"):
                    srsec["provider"] = srin["provider"]
                if "proxy_url" in srin:
                    srsec["proxy_url"] = str(srin["proxy_url"] or "").strip()
                if str(srin.get("bocha_api_key") or "").strip():
                    srsec["bocha_api_key"] = str(srin["bocha_api_key"]).strip()
                if str(srin.get("tavily_api_key") or "").strip():
                    srsec["tavily_api_key"] = str(srin["tavily_api_key"]).strip()

            if isinstance(body.get("stt"), dict):
                sttin = body["stt"]
                sttsec = cur.setdefault("stt", {})
                if "enabled" in sttin:
                    sttsec["enabled"] = bool(sttin["enabled"])
                if sttin.get("mode") in ("ptt", "auto"):
                    sttsec["mode"] = sttin["mode"]
                if sttin.get("provider") in ("bailian", "soniox", "local_offline", "disabled"):
                    sttsec["provider"] = sttin["provider"]
                if "ptt_hotkey" in sttin:
                    sttsec["ptt_hotkey"] = str(sttin["ptt_hotkey"] or "Mouse4").strip()
                if "pause_in_companion_game" in sttin:
                    sttsec["pause_in_companion_game"] = bool(sttin["pause_in_companion_game"])
                if "hotwords_enabled" in sttin:
                    sttsec["hotwords_enabled"] = bool(sttin["hotwords_enabled"])
                if "proxy_url" in sttin:
                    sttsec["proxy_url"] = str(sttin["proxy_url"] or "").strip()
                for sp_name in ("bailian", "soniox"):
                    if isinstance(sttin.get(sp_name), dict):
                        spin = sttin[sp_name]
                        spsec = sttsec.setdefault(sp_name, {})
                        if "model" in spin and str(spin["model"]).strip():
                            spsec["model"] = str(spin["model"]).strip()
                        if sp_name == "bailian" and "region" in spin:
                            spsec["region"] = str(spin["region"] or "auto").strip()
                        if spin.get("clear_api_key"):
                            spsec["api_key"] = ""
                        elif str(spin.get("api_key") or "").strip():
                            spsec["api_key"] = str(spin["api_key"]).strip()
                if isinstance(sttin.get("local_offline"), dict):
                    loin = sttin["local_offline"]
                    losec = sttsec.setdefault("local_offline", {})
                    for k_str in ("base_url", "endpoint", "model"):
                        if k_str in loin and str(loin[k_str]).strip():
                            losec[k_str] = str(loin[k_str]).strip()

            if isinstance(body.get("season_weather"), dict):
                swin = body["season_weather"]
                swsec = cur.setdefault("season_weather", {})
                if "enabled" in swin:
                    swsec["enabled"] = bool(swin["enabled"])
                if "birthday_mmdd" in swin:
                    swsec["birthday_mmdd"] = str(swin["birthday_mmdd"] or "").strip()
                if "weather_enabled" in swin:
                    swsec["weather_enabled"] = bool(swin["weather_enabled"])
                if "city" in swin:
                    swsec["city"] = str(swin["city"] or "").strip()

            if isinstance(body.get("mcp"), dict):
                mcpin = body["mcp"]
                mcpsec = cur.setdefault("mcp", {})
                if "enabled" in mcpin:
                    mcpsec["enabled"] = bool(mcpin["enabled"])
                if isinstance(mcpin.get("servers"), list):
                    existing_by_id = {
                        str(s.get("id") or s.get("name") or "").strip(): dict(s)
                        for s in (mcpsec.get("servers") or [])
                        if isinstance(s, dict) and str(s.get("id") or s.get("name") or "").strip()
                    }
                    sanitized_servers: list[dict[str, Any]] = []
                    for srv_in in mcpin["servers"]:
                        if not isinstance(srv_in, dict):
                            continue
                        sid_in = str(srv_in.get("id") or srv_in.get("name") or "").strip()
                        base_srv = dict(existing_by_id.get(sid_in) or {})
                        if base_srv:
                            if "enabled" in srv_in:
                                base_srv["enabled"] = bool(srv_in["enabled"])
                            if isinstance(srv_in.get("keywords"), list):
                                base_srv["keywords"] = [str(k).strip() for k in srv_in["keywords"] if str(k).strip()]
                            if str(base_srv.get("transport") or "").lower() == "http" and "url" in srv_in:
                                base_srv["url"] = str(srv_in["url"] or "").strip()
                            sanitized_servers.append(base_srv)
                        elif str(srv_in.get("transport") or "http").lower() == "http" and srv_in.get("url") and not srv_in.get("command"):
                            sanitized_servers.append(
                                {
                                    "id": sid_in or "http_mcp",
                                    "transport": "http",
                                    "url": str(srv_in["url"]).strip(),
                                    "enabled": bool(srv_in.get("enabled", True)),
                                    "keywords": [
                                        str(k).strip() for k in (srv_in.get("keywords") or []) if str(k).strip()
                                    ],
                                }
                            )
                    mcpsec["servers"] = sanitized_servers

        masked = self.config.save_patch(_apply)
        if isinstance(body.get("embedding"), dict):
            self.orchestrator.embedder.on_config_updated()
            self.orchestrator._spawn_bg(self.orchestrator.warmup_embedding_and_backfill())
        if isinstance(body.get("stt"), dict):
            await self.orchestrator.stt.reload_from_config()
        if isinstance(body.get("mcp"), dict):
            await self.orchestrator.plugin_host.mcp_bridge.close()
            self.orchestrator.plugin_host.load_all()
            await self.orchestrator.plugin_host.mcp_bridge.sync_configured_servers()
        emb_status = self.orchestrator.get_embedding_status()
        await self.broadcast_ws({"type": "settings.updated", "ts": round(time.time(), 3), "payload": masked})
        return web.json_response(
            {
                "ok": True,
                "settings": masked,
                "affection": self._affection_snapshot(),
                "embedding_status": emb_status,
            }
        )

    async def handle_embedding_probe(self, req: web.Request) -> web.Response:
        try:
            body = await req.json()
        except Exception:
            body = {}
        res = await self.orchestrator.embedder.probe(body if isinstance(body, dict) else {})
        if res.get("ok"):
            backfilled = await self.orchestrator.backfill_missing_vectors(limit=32)
            res["backfilled"] = backfilled
            if backfilled > 0:
                res["message"] = f"{res['message']}（已自动补齐 {backfilled} 条旧手账向量）"
        emb_status = self.orchestrator.get_embedding_status()
        res["embedding_status"] = emb_status
        await self.orchestrator.broadcast_ui_event("embedding.status", emb_status)
        return web.json_response(res)

    async def handle_llm_probe(self, req: web.Request) -> web.Response:
        body = await req.json()
        res = await probe_llm_connection(self.config, body if isinstance(body, dict) else {})
        return web.json_response(res)

    async def handle_tts_probe(self, req: web.Request) -> web.Response:
        body = await req.json()
        body = body if isinstance(body, dict) else {}
        engine = str(body.get("engine") or self.tts.active_mode()).strip().lower()
        ja_line = str(
            body.get("ja")
            or "わぁっ、ちゃんと声が届いてるみたい！これからよろしくね、相棒っ！"
        ).strip()
        zh_line = str(body.get("zh") or "哇，声音顺顺利利传过来啦！今后请多指教咯，搭档！").strip()

        if engine in ("fish_audio", "gpt_sovits"):
            tres = await self.tts.synthesize_chunk(ja_line, expression="happy", override_mode=engine)
            if tres.is_voice:
                return web.json_response(
                    {
                        "ok": True,
                        "mode": "voice",
                        "provider": engine,
                        "text": zh_line,
                        "ja": ja_line,
                        "audio_b64": tres.audio_b64,
                        "audio_mime": tres.audio_mime,
                    }
                )
            return web.json_response(
                {
                    "ok": False,
                    "error": f"{engine} 合成未返回音频（原因：{tres.fallback_reason or '请检查密钥或服务'}），可使用内置离线日文语音包陪伴",
                }
            )

        # Offline pre-baked clip audition
        clip = self.catalog.pick_offline_clip(self.orchestrator.active_era_id(), "greeting", clip_id="greet_startup")
        if clip and clip.get("file"):
            return web.json_response(
                {
                    "ok": True,
                    "mode": "offline_file",
                    "provider": "offline_builtin",
                    "text": clip["zh"],
                    "ja": clip["ja"],
                    "offline_audio_url": clip["file"],
                }
            )
        wav_bytes = synthesize_demo_chime_wav()
        return web.json_response(
            {
                "ok": True,
                "mode": "voice",
                "provider": "demo_chime",
                "text": zh_line,
                "ja": ja_line,
                "audio_b64": base64.b64encode(wav_bytes).decode("ascii"),
                "audio_mime": "audio/wav",
            }
        )

    async def handle_switch_era_skin(self, req: web.Request) -> web.Response:
        body = await req.json()
        prev_era = self.orchestrator.active_era_id()
        next_era = str(body.get("era_id") or prev_era).strip()
        next_skin = str(body.get("skin_id") or self.orchestrator.active_skin_id()).strip()

        if next_era not in self.catalog.eras:
            return web.json_response({"ok": False, "error": f"未知时代人设包：{next_era}"}, status=400)
        if next_skin not in self.catalog.skins:
            next_skin = str(self.catalog.eras[next_era].get("default_skin") or "sophie_a17")

        era_changed = next_era != prev_era
        if era_changed:
            # Cross-era switch: isolate short-term tone buffer so novice/teacher tones never bleed
            self.orchestrator._short_history.clear()

        self.config.save_patch(
            lambda c: c.setdefault("app", {}).update({"active_era": next_era, "active_skin": next_skin})
        )
        era_obj = self.catalog.get_era(next_era)
        skin_obj = self.catalog.skins.get(next_skin, {})
        await self.broadcast_ws(
            {
                "type": "era_skin.switched",
                "ts": round(time.time(), 3),
                "payload": {
                    "era_changed": era_changed,
                    "active_era": era_obj,
                    "active_skin": skin_obj,
                },
            }
        )
        if era_changed:
            await self.orchestrator.play_offline_clip("greeting", clip_id="greet_startup", source="era_switch")
        return web.json_response(
            {"ok": True, "era_changed": era_changed, "active_era": era_obj, "active_skin": skin_obj}
        )

    async def handle_manual_affection(self, req: web.Request) -> web.Response:
        body = await req.json()
        aff_p = self.orchestrator.plugin_host.plugin_instances.get("affection_system")
        score = float(body["score"]) if "score" in body and body["score"] is not None else None
        locked = bool(body["locked"]) if "locked" in body and body["locked"] is not None else None
        reason = str(body.get("reason") or "设置面板手动调整")
        if aff_p and hasattr(aff_p, "set_manual_state"):
            snap = await aff_p.set_manual_state(score=score, locked=locked, reason=reason)
        else:
            if score is not None:
                self.db.update_affection_row(score=score)
            if locked is not None:
                self.db.update_affection_row(locked=1 if locked else 0)
            snap = self._affection_snapshot()
        return web.json_response({"ok": True, "affection": snap})

    async def handle_get_handbook(self, _req: web.Request) -> web.Response:
        era_id = self.orchestrator.active_era_id()
        return web.json_response(
            {
                "ok": True,
                "cognitions": self.db.list_app_cognitions(limit=50),
                "concept_cards": self.orchestrator.cognition_v2.list_concept_cards(limit=50),
                "open_threads": self.orchestrator.cognition_v2.list_open_threads(era_id=era_id, status="open", limit=30),
                "partner_letters": self.orchestrator.timeline.list_partner_letters(era_id=era_id, limit=30),
                "rhythm_spectrum": self.orchestrator.rhythm.get_spectrum_snapshot(limit=20),
                "recipes": self.db.list_recipes(),
                "entries": self.db.list_handbook_entries(limit=80),
                "affection": self._affection_snapshot(),
                "embedding_status": self.orchestrator.get_embedding_status(),
            }
        )

    async def handle_pin_handbook(self, req: web.Request) -> web.Response:
        body = await req.json()
        content = str(body.get("content") or "").strip()
        if not content:
            return web.json_response({"ok": False, "error": "手账内容不能为空"}, status=400)
        entry = self.db.add_handbook_entry(
            kind=str(body.get("kind") or "pinned_quote"),
            title=str(body.get("title") or "苏菲语录摘记"),
            content=content,
            ja_voice=str(body.get("ja") or ""),
            era_id=self.orchestrator.active_era_id(),
        )
        self.orchestrator.schedule_entry_embedding(entry["id"], entry["title"], entry["content"])
        await self.orchestrator.broadcast_ui_event("handbook.entry_added", entry)
        return web.json_response({"ok": True, "entry": entry})

    async def handle_save_app_note(self, req: web.Request) -> web.Response:
        body = await req.json()
        pkey = str(body.get("process_key") or "").strip()
        note = str(body.get("sophie_notes") or "").strip()
        if not pkey:
            return web.json_response({"ok": False, "error": "缺少应用名称"}, status=400)
        cog = self.db.save_sophie_app_note(pkey, note, era_id=self.orchestrator.active_era_id())
        if note:
            self.orchestrator.cognition_v2.reveal_app_true_name(
                pkey, player_taught_alias=str(body.get("taught_alias") or "").strip()[:48]
            )
        if cog.get("note_entry_id") and note:
            self.orchestrator.schedule_entry_embedding(
                int(cog["note_entry_id"]),
                f"异界器物观测：{cog.get('process_key') or pkey}",
                note,
            )
        if self.orchestrator.current_foreground_app.get("process_key") == cog.get("process_key"):
            self.orchestrator.current_foreground_app = cog
        recipe = None
        if body.get("unlock_recipe"):
            recipe = self.db.check_and_unlock_milestone_recipe(
                pkey, era_id=self.orchestrator.active_era_id(), force=True
            )
            if recipe:
                await self.orchestrator.broadcast_ui_event("handbook.recipe_unlocked", recipe)
        await self.orchestrator.broadcast_ui_event("handbook.cognition_updated", cog)
        return web.json_response({"ok": True, "cognition": cog, "recipe": recipe})

    async def handle_manage_concept_card(self, req: web.Request) -> web.Response:
        body = await req.json()
        action = str(body.get("action") or "update").strip().lower()
        if action == "delete":
            cid = int(body.get("id") or 0)
            ok = self.orchestrator.cognition_v2.delete_concept_card(cid)
            return web.json_response({"ok": ok, "id": cid})
        if action == "reveal_app":
            pkey = str(body.get("process_key") or "").strip()
            alias = str(body.get("player_taught_alias") or "").strip()
            lock = self.orchestrator.cognition_v2.reveal_app_true_name(pkey, player_taught_alias=alias)
            return web.json_response({"ok": bool(lock), "identity_lock": lock})
        cid = int(body.get("id") or 0)
        updated = self.orchestrator.cognition_v2.update_concept_card(
            cid,
            title=body.get("title"),
            phenomenon_pattern=body.get("phenomenon_pattern"),
            sophie_analogy=body.get("sophie_analogy"),
        )
        return web.json_response({"ok": updated is not None, "concept_card": updated})

    async def handle_resolve_open_thread(self, req: web.Request) -> web.Response:
        body = await req.json()
        tid = int(body.get("id") or 0)
        ok = self.orchestrator.cognition_v2.resolve_open_thread(tid)
        return web.json_response({"ok": ok, "id": tid})

    async def handle_mark_letter_read(self, req: web.Request) -> web.Response:
        body = await req.json()
        hid = int(body.get("history_id") or body.get("id") or 0)
        ok = self.orchestrator.timeline.mark_letter_read(hid)
        return web.json_response({"ok": ok, "history_id": hid})

    async def handle_reset_rhythm(self, req: web.Request) -> web.Response:
        try:
            body = await req.json()
        except Exception:
            body = {}
        proc = str((body or {}).get("process_key") or "").strip() or None
        cleared = self.orchestrator.rhythm.reset_spectrum(proc)
        return web.json_response(
            {
                "ok": True,
                "cleared": cleared,
                "rhythm_spectrum": self.orchestrator.rhythm.get_spectrum_snapshot(limit=20),
            }
        )

    async def handle_ws_audio(self, req: web.Request) -> web.WebSocketResponse:
        """Dedicated realtime STT `/ws/audio` endpoint (16kHz s16le PCM binary + JSON control frames)."""
        ws = web.WebSocketResponse(heartbeat=25.0, max_msg_size=4 * 1024 * 1024)
        await ws.prepare(req)
        self.orchestrator.stt.register_client(ws)
        try:
            await ws.send_json(
                {
                    "type": "stt.status",
                    **self.orchestrator.stt.health_status(),
                }
            )
            async for msg in ws:
                if msg.type == WSMsgType.BINARY:
                    await self.orchestrator.stt.handle_pcm_frame(bytes(msg.data))
                elif msg.type == WSMsgType.TEXT:
                    try:
                        data = json.loads(msg.data)
                    except Exception:
                        continue
                    if isinstance(data, dict):
                        await self.orchestrator.stt.handle_control_frame(data)
        finally:
            self.orchestrator.stt.unregister_client(ws)
        return ws

    async def handle_delete_handbook_entry(self, req: web.Request) -> web.Response:
        eid = int(req.match_info.get("entry_id") or 0)
        deleted = self.db.delete_handbook_entry(eid)
        return web.json_response({"ok": deleted, "id": eid})

    async def handle_plugin_toggle(self, req: web.Request) -> web.Response:
        body = await req.json()
        tid = str(body.get("id") or "").strip()
        checked = bool(body.get("checked", True))
        ok = await self.orchestrator.plugin_host.set_tray_toggle(tid, checked)
        return web.json_response(
            {"ok": ok, "plugin_toggles": self.orchestrator.plugin_host.list_tray_toggles()}
        )

    async def handle_ws(self, req: web.Request) -> web.WebSocketResponse:
        ws = web.WebSocketResponse(heartbeat=25.0, max_msg_size=12 * 1024 * 1024)
        await ws.prepare(req)
        self.ws_clients.add(ws)
        try:
            await ws.send_str(
                json.dumps(
                    {
                        "type": "server.hello",
                        "ts": round(time.time(), 3),
                        "payload": {
                            "llm_configured": self.config.has_llm_key(),
                            "tts_mode": self.tts.active_mode(),
                            "active_era": self.orchestrator.active_era_id(),
                            "affection": self._affection_snapshot(),
                            "embedding_status": self.orchestrator.get_embedding_status(),
                            "game_companion": self.orchestrator.get_game_companion_state(),
                        },
                    },
                    ensure_ascii=False,
                )
            )
            async for msg in ws:
                if msg.type != WSMsgType.TEXT:
                    continue
                try:
                    data = json.loads(msg.data)
                except Exception:
                    continue
                if not isinstance(data, dict):
                    continue
                await self._dispatch_ws_message(ws, data)
        finally:
            self.ws_clients.discard(ws)
        return ws

    async def _dispatch_ws_message(self, ws: web.WebSocketResponse, data: dict[str, Any]) -> None:
        mtype = str(data.get("type") or "")
        payload = data.get("payload") if isinstance(data.get("payload"), dict) else {}

        if mtype == "user.chat":
            req_id = str(payload.get("req_id") or data.get("id") or f"req-{int(time.time() * 1000)}")
            text = str(payload.get("text") or "").strip()
            atts = payload.get("attachments") if isinstance(payload.get("attachments"), list) else []
            if not text and not atts:
                await ws.send_str(
                    json.dumps(
                        {"type": "chat.error", "payload": {"req_id": req_id, "error": "消息为空", "preserve_draft": True}},
                        ensure_ascii=False,
                    )
                )
                return
            # Immediate ACK so frontend knows backend accepted the message into active execution!
            await ws.send_str(
                json.dumps(
                    {"type": "chat.ack", "ts": round(time.time(), 3), "payload": {"req_id": req_id}},
                    ensure_ascii=False,
                )
            )
            await self.orchestrator.start_user_chat(req_id=req_id, text=text, attachments=atts)

        elif mtype == "user.stop":
            await self.orchestrator.stop_generation(reason="user_button_stop")

        elif mtype == "user.touch":
            self.orchestrator.register_user_activity()
            fg_pkey = str(self.orchestrator.current_foreground_app.get("process_key") or "").strip()
            if fg_pkey:
                self.orchestrator.rhythm.record_feedback(fg_pkey, "touch_interaction")
            zone = str(payload.get("zone") or "body")
            form = str(payload.get("form") or "full")
            pose = str(payload.get("pose") or "idle")
            is_spam = bool(payload.get("is_spam", False))
            prefer_llm = bool(payload.get("prefer_llm", False))
            await self.orchestrator.plugin_host.emit_event(
                "desktop.touch", {"zone": zone, "is_spam": is_spam, "form": form}
            )
            llm_touch_on = bool((self.config.raw().get("perception") or {}).get("llm_touch_enabled", True))
            use_llm_touch = (
                prefer_llm
                and not is_spam
                and llm_touch_on
                and self.config.has_llm_key()
                and zone in MAJOR_TOUCH_ZONES
            )
            if use_llm_touch:
                # Single-route mutex: major touch goes to live Slot C without playing offline clip!
                self.orchestrator.start_llm_touch_reply(zone=zone, form=form, pose=pose)
            elif payload.get("speak_offline", True):
                # User touch/spam protest always preempts any in-flight background proactive generation!
                if is_spam:
                    await self.orchestrator.stop_generation(reason="touch_spam_interrupt")
                else:
                    self.orchestrator.cancel_proactive_if_running()
                self.orchestrator._last_touch_voice_ts = time.time()
                cat_map = {
                    "headtop": "touch_headtop",
                    "face": "touch_face",
                    "chest": "touch_chest",
                    "thighs": "touch_thighs",
                    "legs": "touch_thighs",
                    "feet": "touch_feet",
                    "boots": "touch_feet",
                    "skirt": "touch_skirt",
                    "pendant": "touch_pendant",
                    "flask": "touch_flask",
                    "flask_puff": "touch_flask_puff",
                    "staff": "touch_staff",
                    "book": "touch_book",
                    "hand": "touch_hand",
                    "morph_chibi": "morph_chibi",
                    "morph_full": "morph_full",
                    "chibi_drag": "chibi_drag",
                    "chibi_perch": "chibi_perch",
                    "chibi_side_peek": "chibi_side_peek",
                    "sleep_nap": "sleep_nap",
                    "teleport": "teleport",
                }
                cat = "touch_annoyed" if is_spam else cat_map.get(zone, "touch_body")
                await self.orchestrator.play_offline_clip(cat, is_interrupt=is_spam, source="touch")

        elif mtype == "user.replay_ja":
            ja_line = str(payload.get("ja") or "").strip()
            zh_line = str(payload.get("text") or "").strip()
            offline_url = str(payload.get("offline_audio_url") or "").strip() or None
            if offline_url or ja_line or zh_line:
                await self.orchestrator.perform_direct(
                    text=zh_line,
                    ja=ja_line,
                    exp=str(payload.get("exp") or "happy"),
                    offline_audio_url=offline_url,
                    source="replay",
                )

        elif mtype == "desktop.telemetry":
            await self.orchestrator.ingest_desktop_telemetry(payload)

        elif mtype == "desktop.visibility":
            await self.orchestrator.set_host_hidden(bool(payload.get("hidden", False)))

        elif mtype == "game.confirm_reply":
            await self.orchestrator.handle_game_confirm_reply(
                prompt_id=str(payload.get("prompt_id") or ""),
                choice=str(payload.get("choice") or "no"),
                remember_for_app=bool(payload.get("remember_for_app", False)),
                watch_screen=bool(payload.get("watch_screen", True)),
            )

        elif mtype == "game.toggle_manual":
            await self.orchestrator.toggle_manual_game_companion()

        elif mtype == "user.proactive_poke":
            self.orchestrator.register_user_activity()
            atts = payload.get("attachments") if isinstance(payload.get("attachments"), list) else []
            tkind = str(payload.get("trigger_kind") or "manual_poke")
            self.orchestrator.start_proactive_banter(trigger_kind=tkind, attachments=atts, force_allow=True)

        elif mtype == "desktop.proactive_screen":
            # Automatic screen callback must yield if user started chatting or touched Sophie during capture!
            busy = self.orchestrator._active_gen_task and not self.orchestrator._active_gen_task.done()
            recently_touched = (time.time() - self.orchestrator._last_touch_voice_ts) < 12.0
            if not busy and not recently_touched:
                atts = payload.get("attachments") if isinstance(payload.get("attachments"), list) else []
                tkind = str(payload.get("trigger_kind") or "window_dwell")
                self.orchestrator.start_proactive_banter(trigger_kind=tkind, attachments=atts, force_allow=True)

        elif mtype == "wizard.greet":
            self.orchestrator.register_user_activity()
            await self.orchestrator.play_offline_clip("greeting", clip_id="greet_startup", source="wizard")


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    parser = argparse.ArgumentParser(description="Sophie Desktop Companion · Stage 2 Core Server")
    parser.add_argument("--host", default=None, help="Bind host (default from settings.toml: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=None, help="Bind port (default from settings.toml: 18790)")
    parser.add_argument("--auth-token", default=None, help="Session auth token (defaults to SOPHIE_SESSION_TOKEN or random)")
    parser.add_argument("--no-auth-token", action="store_true", help="Disable session token check (local standalone debug only)")
    args = parser.parse_args()

    cfg = ConfigStore()
    srv_cfg = cfg.raw().get("server") or {}
    host = args.host or str(srv_cfg.get("host") or "127.0.0.1")
    port = args.port or int(srv_cfg.get("port") or 18790)

    if host not in ("127.0.0.1", "localhost", "::1"):
        raise SystemExit(f"Security guard: companion_core must bind to loopback only, got {host!r}")

    if args.no_auth_token:
        boot_token = ""
    else:
        boot_token = (args.auth_token or os.environ.get("SOPHIE_SESSION_TOKEN") or "").strip() or secrets.token_urlsafe(24)

    server = CompanionServer(config=cfg, auth_token=boot_token)
    app = server.build_app()
    print(f"[sophie-core] Listening on http://{host}:{port} (pid={os.getpid()})", flush=True)
    web.run_app(app, host=host, port=port, print=None)


if __name__ == "__main__":
    main()
