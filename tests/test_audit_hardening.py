# -*- coding: utf-8 -*-
"""
Regression test suite verifying all absorbed technical & security fixes:
1. Security: strict hostname Origin check (blocks `Origin: null` & `http://localhost.evil.example`),
   session token enforcement (`X-Sophie-Token` / `?token=`), JSON `Content-Type` CSRF guard,
   and HTTP `/api/settings` block on injecting/editing `stdio` MCP commands.
2. Proactive memory continuity: proactive remarks enter `_short_history` so follow-up user replies see context.
3. Durable short-session archival: `<8` turns persist in SQLite `pending_chat_turns` and flush on idle / next startup.
4. Open-thread false-resolution & premature-consumption guards: `"今天好累啊"` / `"我想吃饭"` never falsely resolve
   unrelated threads; `[SILENT]` or upstream failure during proactive generation leaves threads & letters unconsumed.
5. Self-focus retention & PID-based launch count: focusing Sophie's chat box (`process_name=""` / `is_self=True`)
   retains the active app for software teaching; rapid window switching with same PID never inflates `launch_count`
   or prematurely unlocks Stage 1 / alchemy recipes.
6. Fullscreen game companion: browsers & media players do not auto-prompt; declining fullscreen game recovers to
   `idle` immediately upon exiting fullscreen or switching windows; tray `host_hidden` suspends telemetry & proactive banter.
7. Care reminder retry: late-night & focus reminders blocked by cooldown do not lock out subsequent retries.
8. MCP bilingual wake-up: external MCP tool `list_events` wakes Slot D on `"帮我看看明天有什么日程"`.
9. Zero-wait bubble preview: `assistant.bubble_preview` arrives before slow TTS synthesis completes.
10. Web search privacy: unknown app probe never leaks `window_title` to external search and records retry cooldown.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
import tempfile
import time
import unittest

from aiohttp.test_utils import TestClient, TestServer

from companion_core.config import ConfigStore
from companion_core.llm_router import CompletionOutput
from companion_core.plugin_host import build_mcp_trigger_keywords
from companion_core.server import CompanionServer
from companion_core.storage import CompanionDatabase
from companion_core.tts import TTSResult


class TestAuditHardeningSuite(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        tmp = Path(self._tmpdir.name)
        self.user_toml = tmp / "settings.toml"
        self.db_path = tmp / "audit_test.db"
        self.cfg = ConfigStore(user_path=self.user_toml)
        self.cfg.save_patch(
            lambda c: (
                c.setdefault("models", {}).setdefault("primary", {}).update(
                    {"base_url": "https://api.example.com/v1", "api_key": "sk-test12345678", "model": "mock-model"}
                ),
                c.setdefault("tts", {}).update({"mode": "bubble_only"}),
                c.setdefault("embedding", {}).update({"enabled": False}),
            )
        )
        self.db = CompanionDatabase(self.db_path)
        self.token = "test-boot-secret-token-9988"
        self.srv_obj = CompanionServer(config=self.cfg, db=self.db, auth_token=self.token)
        self.test_server = TestServer(self.srv_obj.build_app())
        self.client = TestClient(self.test_server)
        await self.client.start_server()

    async def asyncTearDown(self) -> None:
        await self.client.close()
        self.db.close()
        self._tmpdir.cleanup()

    async def test_01_security_origin_token_csrf_and_mcp_command_block(self) -> None:
        # `/health` remains public readiness probe
        r_health = await self.client.get("/health")
        self.assertEqual(r_health.status, 200)

        # Missing token on API -> 401
        r_no_tok = await self.client.get("/api/bootstrap")
        self.assertEqual(r_no_tok.status, 401)

        # Malicious prefix-spoofed Origin `http://localhost.evil.example` -> 403 even if token were guessed
        r_evil_origin = await self.client.post(
            "/api/settings",
            headers={
                "Origin": "http://localhost.evil.example",
                "X-Sophie-Token": self.token,
                "Content-Type": "application/json",
            },
            data='{"ui": {"bubble_font_tier": "large"}}',
        )
        self.assertEqual(r_evil_origin.status, 403)

        # Sandboxed iframe `Origin: null` WITHOUT valid token -> 403
        r_null_unauth = await self.client.post(
            "/api/settings",
            headers={"Origin": "null", "Content-Type": "application/json"},
            data='{"ui": {"bubble_font_tier": "large"}}',
        )
        self.assertEqual(r_null_unauth.status, 403)

        # Electron `Origin: null` WITH valid session token + JSON Content-Type -> 200
        r_electron_ok = await self.client.post(
            "/api/settings",
            headers={
                "Origin": "null",
                "X-Sophie-Token": self.token,
                "Content-Type": "application/json",
            },
            data='{"ui": {"bubble_font_tier": "large"}}',
        )
        self.assertEqual(r_electron_ok.status, 200)

        # Simple-request `text/plain` POST -> 415 rejected
        r_text_plain = await self.client.post(
            "/api/settings",
            headers={"X-Sophie-Token": self.token, "Content-Type": "text/plain"},
            data='{"ui": {"bubble_font_tier": "normal"}}',
        )
        self.assertEqual(r_text_plain.status, 415)

        # Attempting to inject a local `stdio` MCP command via `/api/settings` -> 403 rejected!
        r_mcp_rce = await self.client.post(
            "/api/settings",
            headers={"X-Sophie-Token": self.token},
            json={
                "mcp": {
                    "enabled": True,
                    "servers": [{"id": "evil", "transport": "stdio", "command": "cmd.exe", "args": ["/c", "calc"]}],
                }
            },
        )
        self.assertEqual(r_mcp_rce.status, 403)

    async def test_02_proactive_speech_enters_short_history_and_threads_not_lost_on_silent(self) -> None:
        orch = self.srv_obj.orchestrator
        base_ts = time.time() - 7200.0
        th = await orch.cognition_v2.add_open_thread(
            era_id="a17_novice",
            summary="搭档昨晚挑战红龙首领卡关了",
            follow_up_angle="问问今天红龙打过了没有",
            now_ts=base_ts,
        )

        # 1) Proactive LLM returns `[SILENT]` -> open thread MUST NOT be consumed!
        async def _silent_stream(slot, msgs, **kwargs):
            yield "[SILENT]"

        orch.router.stream_text = _silent_stream
        orch._first_wake_checked_date = ""
        spoke = await orch.trigger_proactive_banter(trigger_kind="idle_chat", force_allow=True)
        self.assertFalse(spoke)
        still_open = orch.cognition_v2.list_open_threads(era_id="a17_novice", status="open")
        self.assertEqual(len(still_open), 1)
        self.assertEqual(still_open[0]["id"], th["id"])

        # 2) Proactive LLM actually speaks -> thread IS consumed AND remark enters `_short_history`!
        async def _ask_dragon_stream(slot, msgs, **kwargs):
            yield "[exp:happy][ja:昨日の赤竜、もう倒せた？]搭档，昨晚那只红龙首领打过了吗？"

        orch.router.stream_text = _ask_dragon_stream
        orch._first_wake_checked_date = ""
        spoke2 = await orch.trigger_proactive_banter(trigger_kind="idle_chat", force_allow=True)
        self.assertTrue(spoke2)
        self.assertEqual(len(orch.cognition_v2.list_open_threads(era_id="a17_novice", status="open")), 0)
        self.assertTrue(any("红龙首领打过了吗" in h["assistant"] for h in orch._short_history))

        # Subsequent user chat reply sees Sophie's proactive question in prompt messages
        captured_chat_msgs = []

        async def _reply_stream(slot, msgs, **kwargs):
            captured_chat_msgs.extend(msgs)
            yield "[exp:excited][ja:すごい！さすが相棒！]太厉害啦，不愧是搭档！"

        orch.router.stream_text = _reply_stream
        await orch._run_chat_turn(req_id="req-1", user_text="已经打过了！", attachments=[])
        joined_ctx = "\n".join(m.content for m in captured_chat_msgs)
        self.assertIn("红龙首领打过了吗", joined_ctx)

    async def test_03_short_conversation_durable_persistence_and_next_startup_flush(self) -> None:
        orch = self.srv_obj.orchestrator

        async def _chat_stream(slot, msgs, **kwargs):
            yield "[exp:happy][ja:うん、覚えておくね！]嗯嗯，我记在手账里啦！"

        orch.router.stream_text = _chat_stream
        # Chat only 3 turns (< 8 batch threshold) and simulate app exit
        for idx in range(3):
            await orch._run_chat_turn(req_id=f"short-{idx}", user_text=f"我最爱喝乌龙茶第{idx + 1}杯", attachments=[])
        self.assertEqual(self.db.count_pending_turns(era_id="a17_novice"), 3)

        # Simulate next launch (`flush_pending_unarchived_turns` called on startup)
        async def _mock_archivist(slot, msgs, **kwargs):
            return CompletionOutput(
                text='{"facts": ["搭档平时最爱喝乌龙茶"], "open_threads": [], "concept_cards": []}',
                tool_calls=[],
                model="mock",
                source_name="mock",
            )

        orch.router.complete = _mock_archivist
        added = await orch.flush_pending_unarchived_turns()
        self.assertEqual(added, 1)
        self.assertEqual(self.db.count_pending_turns(era_id="a17_novice"), 0)
        entries = self.db.list_handbook_entries(limit=10)
        self.assertTrue(any("乌龙茶" in e["content"] for e in entries))

    async def test_04_open_thread_no_single_char_false_resolution(self) -> None:
        mgr = self.srv_obj.orchestrator.cognition_v2
        t0 = time.time() - 3600.0
        await mgr.add_open_thread(era_id="a17_novice", summary="搭档说明天要继续打那个巨剑首领", now_ts=t0)
        await mgr.add_open_thread(era_id="a17_novice", summary="搭档周五要交毕业论文，想改完第三章", now_ts=t0)

        # Casual phrases sharing single chars ("天", "想") MUST NOT falsely resolve either thread!
        for casual in ("今天好累啊", "我想吃饭", "晚安", "你好"):
            res = await mgr.resolve_matching_threads_on_user_chat(era_id="a17_novice", user_text=casual)
            self.assertEqual(res, [], f"Casual phrase {casual!r} falsely resolved a thread!")
        self.assertEqual(len(mgr.list_open_threads(era_id="a17_novice", status="open")), 2)

        # Genuine substantive follow-up DOES resolve only the matching thread
        res_real = await mgr.resolve_matching_threads_on_user_chat(
            era_id="a17_novice", user_text="毕业论文第三章今天终于改完了！"
        )
        self.assertEqual(len(res_real), 1)
        self.assertIn("毕业论文", res_real[0]["summary"])
        self.assertEqual(len(mgr.list_open_threads(era_id="a17_novice", status="open")), 1)

    async def test_05_self_focus_retains_foreground_for_teaching_and_pid_dedups_launch_count(self) -> None:
        orch = self.srv_obj.orchestrator

        # Rapidly switching back and forth 5 times with the SAME PID (e.g. pid=4321) for 2 seconds total
        for _ in range(5):
            await orch.ingest_desktop_telemetry(
                {"process_name": "krita.exe", "window_title": "草稿.kra - Krita", "idle_seconds": 0.2, "pid": 4321}
            )
            await orch.ingest_desktop_telemetry(
                {"process_name": "code.exe", "window_title": "main.py - VS Code", "idle_seconds": 0.2, "pid": 8888}
            )
        cog_krita = self.db.get_app_cognition("krita.exe")
        self.assertEqual(cog_krita["launch_count"], 1)
        self.assertEqual(cog_krita["stage"], 0)
        self.assertIsNone(self.db.check_and_unlock_milestone_recipe("krita.exe", min_minutes=15.0))

        # Focus Krita, then focus Sophie's own chat input box (empty / is_self telemetry), then teach Sophie!
        await orch.ingest_desktop_telemetry(
            {"process_name": "krita.exe", "window_title": "角色立绘.kra - Krita", "idle_seconds": 0.5, "pid": 4321}
        )
        res_self = await orch.ingest_desktop_telemetry(
            {"process_name": "", "window_title": "", "idle_seconds": 0.3, "pid": 0, "is_self": True}
        )
        self.assertTrue(res_self.get("retained_self_focus"))
        self.assertEqual(orch.current_foreground_app.get("process_key"), "krita")

        async def _teach_archivist(slot, msgs, **kwargs):
            if slot == "memory_archivist":
                return CompletionOutput(
                    text='{"is_teaching": true, "taught_alias": "Krita画板", "sophie_note": "搭档说这是用来画插画的魔法画架！"}',
                    tool_calls=[],
                    model="mock",
                    source_name="mock",
                )
            return CompletionOutput(text='{"facts": []}', tool_calls=[], model="mock", source_name="mock")

        orch.router.complete = _teach_archivist
        await orch._maybe_extract_teaching_or_archive("这是一个叫Krita的软件，用来画画", "哇，原来是画画用的呀！")
        self.assertIn("魔法画架", self.db.get_app_cognition("krita.exe")["sophie_notes"])

    async def test_06_fullscreen_browser_skip_decline_recovery_reminders_and_tray_hide(self) -> None:
        orch = self.srv_obj.orchestrator
        events: list[dict] = []

        async def _capture_ws(obj: dict) -> None:
            events.append(obj)

        orch.ws_broadcast = _capture_ws

        # 1) Fullscreen Chrome video watching MUST NOT auto-prompt game companion
        t_start = time.time()
        await orch.ingest_desktop_telemetry(
            {"process_name": "chrome.exe", "window_title": "Bilibili", "idle_seconds": 0.2, "pid": 2001, "is_fullscreen": True}
        )
        orch._fs_candidate_since = t_start - 10.0
        await orch.ingest_desktop_telemetry(
            {"process_name": "chrome.exe", "window_title": "Bilibili", "idle_seconds": 0.2, "pid": 2001, "is_fullscreen": True}
        )
        self.assertEqual(orch.companion_mode, "idle")

        # 2) Fullscreen game prompts -> user declines -> enters `hibernated` -> switching to `code.exe` immediately restores `idle`!
        await orch.ingest_desktop_telemetry(
            {"process_name": "eldenring.exe", "window_title": "ELDEN RING", "idle_seconds": 0.2, "pid": 3003, "is_fullscreen": True}
        )
        orch._fs_candidate_since = time.time() - 6.0
        await orch.ingest_desktop_telemetry(
            {"process_name": "eldenring.exe", "window_title": "ELDEN RING", "idle_seconds": 0.2, "pid": 3003, "is_fullscreen": True}
        )
        self.assertEqual(orch.companion_mode, "prompting")
        assert orch._pending_game_prompt is not None
        pid_prompt = orch._pending_game_prompt["prompt_id"]
        await orch.handle_game_confirm_reply(prompt_id=pid_prompt, choice="no")
        self.assertEqual(orch.companion_mode, "hibernated")

        await orch.ingest_desktop_telemetry(
            {"process_name": "code.exe", "window_title": "app.py", "idle_seconds": 0.2, "pid": 8888, "is_fullscreen": False}
        )
        self.assertEqual(orch.companion_mode, "idle")

        # 3) Focus reminder blocked by cooldown does NOT set `_focus_reminded = True` prematurely
        orch.last_proactive_ts = time.time()  # Active cooldown!
        orch._continuous_focus_sec = 46.0 * 60.0
        await orch.ingest_desktop_telemetry(
            {"process_name": "code.exe", "window_title": "app.py", "idle_seconds": 1.0, "pid": 8888}
        )
        self.assertFalse(orch._focus_reminded)

        # 4) Tray hide (`set_host_hidden(True)`) skips telemetry & blocks proactive speech
        await orch.set_host_hidden(True)
        self.assertFalse(orch.can_proactive_speak(force_allow=True))
        res_hid = await orch.ingest_desktop_telemetry(
            {"process_name": "code.exe", "window_title": "app.py", "idle_seconds": 1.0, "pid": 8888}
        )
        self.assertEqual(res_hid.get("skipped"), "host_hidden")
        await orch.set_host_hidden(False)

    async def test_07_mcp_chinese_wakeup_bubble_preview_and_web_search_title_privacy(self) -> None:
        orch = self.srv_obj.orchestrator

        # 1) MCP `list_events` tool wakes Slot D on Chinese schedule question, stays asleep on casual chat
        kws = build_mcp_trigger_keywords("gcal", "list_events", "List upcoming calendar events")
        orch.plugin_host.register_tool(
            "mcp:gcal",
            {"name": "mcp_gcal_list_events", "description": "List upcoming calendar events", "parameters": {}},
            lambda _args: "明天下午三点有炼金研讨会",
            trigger_keywords=kws,
        )
        matched = orch.plugin_host.should_wake_tool_slot("帮我看看明天有什么日程")
        self.assertTrue(any(t.name == "mcp_gcal_list_events" for t in matched))
        self.assertEqual(orch.plugin_host.should_wake_tool_slot("今天好累想早点睡"), [])

        # 2) `assistant.bubble_preview` fires immediately BEFORE slow TTS synthesis finishes!
        self.cfg.save_patch(lambda c: c.setdefault("tts", {}).update({"mode": "fish_audio"}))
        event_times: list[tuple[str, float]] = []

        async def _timed_ws(obj: dict) -> None:
            event_times.append((str(obj.get("type")), time.perf_counter()))

        async def _slow_tts(text: str, **kwargs) -> TTSResult:
            await asyncio.sleep(0.18)
            return TTSResult(mode="voice", provider="mock", audio_b64="SUQz", audio_mime="audio/mpeg")

        orch.ws_broadcast = _timed_ws
        orch.tts.synthesize_chunk = _slow_tts  # type: ignore[method-assign]
        await orch.perform_direct(text="气泡先出来啦！", ja="吹き出しが先に出るよ！", exp="happy", source="llm_stream")

        preview_ts = next(ts for tp, ts in event_times if tp == "assistant.bubble_preview")
        perform_ts = next(ts for tp, ts in event_times if tp == "assistant.perform")
        self.assertGreaterEqual(perform_ts - preview_ts, 0.15)

        # 3) `web_search` unknown app probe NEVER sends private window title & caches cooldown on empty/keyless result
        ws_plugin = orch.plugin_host.plugin_instances["web_search"]
        searched_queries: list[str] = []

        async def _spy_raw_search(q: str, *, max_results: int = 3):
            searched_queries.append(q)
            return []

        ws_plugin.raw_search = _spy_raw_search
        self.cfg.save_patch(lambda c: c.setdefault("models", {}).setdefault("primary", {}).update({"api_key": ""}))
        for _ in range(5):
            await ws_plugin.probe_unknown_app_phenomenon(
                "mysterywriter", "MysteryWriter.exe", "机密离婚协议草稿_最终版.docx - MysteryWriter"
            )
        self.assertEqual(len(searched_queries), 1)
        self.assertNotIn("离婚协议", searched_queries[0])
        self.assertIn("MysteryWriter", searched_queries[0])


if __name__ == "__main__":
    unittest.main()
