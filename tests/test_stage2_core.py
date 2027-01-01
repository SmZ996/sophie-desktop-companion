# -*- coding: utf-8 -*-
"""Comprehensive automated unit & integration tests for Stage 2 `companion_core` & 5-socket plugins."""

from __future__ import annotations

import asyncio
from pathlib import Path
import tempfile
import unittest

from aiohttp.test_utils import TestClient, TestServer

from companion_core.config import ConfigStore, EraSkinCatalog
from companion_core.server import CompanionServer
from companion_core.storage import CompanionDatabase, build_world_cognition_prompt_block, compute_cognition_stage
from companion_core.tag_parser import (
    StreamingBubbleChunker,
    clean_spoken_text,
    is_valid_japanese_voice_line,
)


class TestTagParserAndKanaGate(unittest.TestCase):
    def test_streaming_tag_zero_leak_across_arbitrary_splits(self) -> None:
        raw_stream = [
            "[e",
            "xp:exci",
            "ted][pos",
            "ture:bo",
            "ok][mot",
            "ion:curious_le",
            "an][j",
            "a:わぁっ、ガラス板が光ってるよ！これ、新しい調合のヒントかも！]",
            "哇，玻璃板在发光耶（眼睛发亮）！说不定是新调合配方的灵感！",
            "[exp:so",
            "ft][ja:無理しないでね。]别太累了哦。",
        ]
        chunker = StreamingBubbleChunker(soft_max_chars=88)
        emitted = []
        for piece in raw_stream:
            emitted.extend(chunker.feed(piece))
        emitted.extend(chunker.finish())

        full_zh = "".join(c.text for c in emitted)
        self.assertNotIn("[exp", full_zh)
        self.assertNotIn("[ja", full_zh)
        self.assertNotIn("[posture", full_zh)
        self.assertIn("哇，玻璃板在发光耶（眼睛发亮）！", full_zh)
        self.assertEqual(emitted[0].expression, "excited")
        self.assertEqual(emitted[0].posture, "book")
        self.assertEqual(emitted[0].motion, "curious_lean")
        self.assertTrue(is_valid_japanese_voice_line(emitted[0].spoken_text or ""))
        # Stage direction parenthetical is preserved in bubble but stripped for TTS!
        self.assertNotIn("眼睛发亮", clean_spoken_text(emitted[0].text))

    def test_japanese_kana_hard_gatekeeper(self) -> None:
        self.assertFalse(is_valid_japanese_voice_line("哇，今天的炼金调合大成功！"))
        self.assertFalse(is_valid_japanese_voice_line("苏菲・诺伊恩缪勒"))  # U+30FB dot alone must NOT pass as kana
        self.assertTrue(is_valid_japanese_voice_line("やったぁ、調合大成功だよ！"))


class TestDualAxisStorageAndPlugins(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        tmp = Path(self._tmpdir.name)
        self.user_toml = tmp / "settings.toml"
        self.db_path = tmp / "test_companion.db"
        self.cfg = ConfigStore(user_path=self.user_toml)
        # Ensure clean offline test baseline without touching real user settings.toml
        self.cfg.save_patch(
            lambda c: (
                c.setdefault("models", {}).setdefault("primary", {}).update(
                    {"base_url": "", "api_key": "", "model": ""}
                ),
                c.setdefault("tts", {}).update({"mode": "bubble_only"}),
                c.setdefault("embedding", {}).update(
                    {"enabled": False, "base_url": "http://127.0.0.1:9", "offline_cooldown_sec": 30.0}
                ),
            )
        )
        self.db = CompanionDatabase(self.db_path)
        self.srv_obj = CompanionServer(config=self.cfg, db=self.db)
        self.test_server = TestServer(self.srv_obj.build_app())
        self.client = TestClient(self.test_server)
        await self.client.start_server()

    async def asyncTearDown(self) -> None:
        await self.client.close()
        self.db.close()
        self._tmpdir.cleanup()

    async def test_offline_voice_catalog_has_30_plus_real_baked_mp3s(self) -> None:
        cat = EraSkinCatalog()
        clips = cat.builtin_clips.get("a17_novice") or []
        self.assertGreaterEqual(len(clips), 44)
        for c in clips:
            rel = c.get("file")
            self.assertTrue(rel, f"Clip {c.get('id')} missing baked file field")
            full_p = Path(__file__).resolve().parents[1] / "web_25d" / rel
            self.assertTrue(full_p.is_file(), f"Baked MP3 missing on disk: {full_p}")
            self.assertGreater(full_p.stat().st_size, 1024)

        # Verify 3-tier affection differential voice selection for chest, thighs, and feet
        for zone_cat, prefix in (
            ("touch_chest", "touch_chest"),
            ("touch_thighs", "touch_thighs"),
            ("touch_feet", "touch_feet"),
        ):
            c_low = cat.pick_offline_clip("a17_novice", zone_cat, affection_score=10.0)
            c_mid = cat.pick_offline_clip("a17_novice", zone_cat, affection_score=30.0)
            c_high = cat.pick_offline_clip("a17_novice", zone_cat, affection_score=60.0)
            self.assertEqual(c_low["id"], f"{prefix}_low")
            self.assertEqual(c_mid["id"], f"{prefix}_mid")
            self.assertEqual(c_high["id"], f"{prefix}_high")

    async def test_five_slot_independent_endpoint_key_masking_and_vision_switch(self) -> None:
        from companion_core.llm_router import FiveSlotRouter

        resp = await self.client.post(
            "/api/settings",
            json={
                "ui": {"auto_roam_interval_minutes": 10},
                "perception": {"vision_enabled": False, "proactive_screen_enabled": False},
                "models": {
                    "primary": {
                        "kind": "openai_compatible",
                        "base_url": "https://api.deepseek.com/v1",
                        "api_key": "sk-prim11112222",
                        "model": "deepseek-chat",
                    },
                    "slot_overrides": {
                        "visual_mind": {
                            "enabled": True,
                            "kind": "openai_compatible",
                            "base_url": "https://api.siliconflow.cn/v1",
                            "api_key": "sk-visu88889999",
                            "model": "Qwen/Qwen2.5-VL-72B-Instruct",
                        }
                    },
                },
            },
        )
        data = await resp.json()
        self.assertTrue(data["ok"])
        s = data["settings"]
        self.assertFalse(s["perception"]["vision_enabled"])
        self.assertEqual(s["ui"]["auto_roam_interval_minutes"], 10)
        vm = s["models"]["slot_overrides"]["visual_mind"]
        self.assertTrue(vm["enabled"])
        self.assertEqual(vm["base_url"], "https://api.siliconflow.cn/v1")
        self.assertEqual(vm["model"], "Qwen/Qwen2.5-VL-72B-Instruct")
        self.assertTrue(vm["has_api_key"])
        self.assertEqual(vm["api_key_masked"], "sk-v••••9999")
        self.assertNotIn("sk-visu88889999", str(s))

        router = FiveSlotRouter(self.cfg)
        targets = router.resolve_targets("visual_mind")
        self.assertEqual(len(targets), 2)
        self.assertEqual(targets[0].source_name, "slot_visual_mind")
        self.assertEqual(targets[0].base_url, "https://api.siliconflow.cn/v1")
        self.assertEqual(targets[0].api_key, "sk-visu88889999")
        self.assertEqual(targets[0].model, "Qwen/Qwen2.5-VL-72B-Instruct")
        # Primary automatically acts as fallback #2!
        self.assertEqual(targets[1].source_name, "primary")
        self.assertEqual(targets[1].model, "deepseek-chat")

    async def test_four_stage_world_cognition_and_recipe_unlock(self) -> None:
        s0, _ = compute_cognition_stage(1, 5.0, False)
        s1_taught, _ = compute_cognition_stage(1, 5.0, True)
        s1_time, _ = compute_cognition_stage(2, 45.0, False)
        s2, _ = compute_cognition_stage(10, 360.0, False)
        s3, _ = compute_cognition_stage(50, 1900.0, False)
        self.assertEqual((s0, s1_taught, s1_time, s2, s3), (0, 1, 1, 2, 3))

        # Privacy blacklist must block password managers from entering DB
        res_priv = await self.srv_obj.orchestrator.ingest_desktop_telemetry(
            {"process_name": "Bitwarden.exe", "window_title": "Vault Password", "idle_seconds": 1.0}
        )
        self.assertEqual(res_priv.get("skipped"), "privacy_blacklist")
        self.assertEqual(self.db.get_app_cognition("Bitwarden.exe"), {})

        # Normal game telemetry records launch, probes phenomenon, and enforces Stage 0 prompt ban
        await self.srv_obj.orchestrator.ingest_desktop_telemetry(
            {"process_name": "cs2.exe", "window_title": "Counter-Strike 2", "idle_seconds": 0.5}
        )
        await asyncio.sleep(0.05)
        cog = self.db.get_app_cognition("cs2.exe")
        self.assertEqual(cog["stage"], 0)
        self.assertIn("喷火", cog["web_phenomenon"])
        prompt_blk = build_world_cognition_prompt_block(cog)
        self.assertIn("Stage 0 · 初见未知硬禁令", prompt_blk)

        # Accumulate 16 minutes -> unlocks Atelier Sophie milestone recipe!
        self.db.record_foreground_sample("cs2.exe", "Counter-Strike 2", 16.0 * 60.0)
        recipe = self.db.check_and_unlock_milestone_recipe("cs2.exe", min_minutes=15.0)
        self.assertIsNotNone(recipe)
        assert recipe is not None
        self.assertIn("海胆", recipe["title"])

    async def test_maibot_affection_tiers_touch_damping_and_lock(self) -> None:
        aff = self.srv_obj.orchestrator.plugin_host.plugin_instances["affection_system"]
        snap0 = aff.get_snapshot()
        self.assertGreaterEqual(snap0["score"], 10.0)  # Initial 10.0 (+0.5 startup daily greet)

        # Gentle headpat increases affection
        before = aff.get_snapshot()["score"]
        await self.srv_obj.orchestrator.plugin_host.emit_event("desktop.touch", {"zone": "headtop"})
        after_pat = aff.get_snapshot()["score"]
        self.assertGreater(after_pat, before)

        # High-tier (>40) negative spam touch gets damped by 0.5x (-0.3 * 0.5 = -0.15)
        await aff.set_manual_state(score=50.0, locked=False)
        await self.srv_obj.orchestrator.plugin_host.emit_event("desktop.touch", {"zone": "face", "is_spam": True})
        self.assertAlmostEqual(aff.get_snapshot()["score"], 49.85, places=2)

        # Lock freezes score against any touch/spam changes
        await aff.set_manual_state(locked=True)
        await self.srv_obj.orchestrator.plugin_host.emit_event("desktop.touch", {"zone": "headtop"})
        await self.srv_obj.orchestrator.plugin_host.emit_event("desktop.touch", {"zone": "face", "is_spam": True})
        self.assertAlmostEqual(aff.get_snapshot()["score"], 49.85, places=2)

    async def test_ws_offline_chat_ack_and_plugin_tool_execution(self) -> None:
        # 5-socket plugin tool check: daily chat does NOT wake Slot D; media phrase DOES match tool!
        ph = self.srv_obj.orchestrator.plugin_host
        self.assertEqual(ph.should_wake_tool_slot("苏菲今天在工坊调合了什么点心呀？"), [])
        matched = ph.should_wake_tool_slot("现在几点啦？顺便帮我切歌下一首")
        self.assertTrue(any(t.name == "atelier_media_and_clock" for t in matched))
        clock_res = await ph.execute_tool("atelier_media_and_clock", {"action": "clock"})
        self.assertIn("local_time", clock_res)

        # WebSocket end-to-end: `user.chat` emits `chat.ack` + pre-baked offline missing-key clip
        ws = await self.client.ws_connect("/ws")
        hello = await ws.receive_json()
        self.assertEqual(hello["type"], "server.hello")

        await ws.send_json({"type": "user.chat", "payload": {"req_id": "t-1", "text": "你好呀苏菲！"}})
        seen_types = []
        perform_payload = None
        for _ in range(5):
            msg = await ws.receive_json(timeout=4.0)
            seen_types.append(msg["type"])
            if msg["type"] == "assistant.perform":
                perform_payload = msg["payload"]
            if msg["type"] == "assistant.turn_done":
                break
        self.assertIn("chat.ack", seen_types)
        self.assertIsNotNone(perform_payload)
        assert perform_payload is not None
        self.assertIn("魔力密钥", perform_payload["text"])
        await ws.close()

    async def test_module1_proactive_no_20min_silence_partial_error_dedup_and_explorer(self) -> None:
        orch = self.srv_obj.orchestrator
        # Configure dummy LLM key so proactive LLM paths are active
        self.cfg.save_patch(
            lambda c: c.setdefault("models", {}).setdefault("primary", {}).update(
                {"base_url": "https://api.example.com/v1", "api_key": "sk-test12345678", "model": "mock-model"}
            )
        )
        events: list[dict] = []
        orig_ws_broadcast = orch.ws_broadcast

        async def _capture_ws(obj: dict) -> None:
            events.append(obj)
            await orig_ws_broadcast(obj)

        orch.ws_broadcast = _capture_ws

        # 1) 2 unanswered proactive calls MUST NOT engage 20-minute silence
        orch._mark_proactive_emitted()
        orch._mark_proactive_emitted()
        self.assertEqual(orch.proactive_silence_until, 0.0)
        orch.last_proactive_ts = 0.0
        self.assertTrue(orch.can_proactive_speak())

        # 2) Mid-stream error AFTER emitting chunk 1 must NOT append offline clip fallback
        offline_calls: list[str] = []
        orig_offline = orch.play_offline_clip

        async def _spy_offline(cat: str, **kwargs):
            offline_calls.append(cat)
            return await orig_offline(cat, **kwargs)

        orch.play_offline_clip = _spy_offline

        async def _partial_fail_stream(slot, msgs, **kwargs):
            yield "[exp:happy]第一句已经吐出来啦！"
            raise RuntimeError("simulated mid-stream disconnect")

        orch.router.stream_text = _partial_fail_stream
        orch.last_proactive_ts = 0.0
        ok = await orch.trigger_proactive_banter(trigger_kind="idle_chat", force_allow=True)
        self.assertTrue(ok)
        self.assertEqual(offline_calls, [])

        # 3) Same window within 3 turns must NOT repeat window_dwell, switching to idle_chat (no foreground cognition)
        seen_sys_prompts: list[str] = []
        seen_user_cues: list[str] = []

        async def _ok_stream(slot, msgs, **kwargs):
            seen_sys_prompts.append(msgs[0].content)
            seen_user_cues.append(msgs[-1].content)
            yield "[exp:soft]工坊今天微风好舒服呀。"

        orch.router.stream_text = _ok_stream
        await orch.ingest_desktop_telemetry(
            {"process_name": "Code.exe", "window_title": "main.py - VSCode", "idle_seconds": 1.0}
        )
        orch.last_proactive_ts = 0.0
        await orch.trigger_proactive_banter(trigger_kind="window_dwell", force_allow=True)
        # Stage 4 upgrade: Stage 0 unrevealed app uses physical blind-box placeholder in window_dwell cue
        self.assertIn("正在使用『一面尚未得知真名的奇妙景象』", seen_user_cues[-1])
        self.assertNotIn("Code.exe", seen_user_cues[-1])

        # Second time on the same window -> must switch to idle_chat without foreground cognition!
        orch.last_proactive_ts = 0.0
        await orch.trigger_proactive_banter(trigger_kind="window_dwell", force_allow=True)
        self.assertIn("纯闲聊", seen_user_cues[-1])
        self.assertNotIn("Code.exe", seen_user_cues[-1])
        self.assertNotIn("四阶段世界认知锁", seen_sys_prompts[-1])

        # 4) Switching to explorer.exe resets current_foreground_app to {} and triggers idle_chat when dwell >= 10s
        orch._idle_desktop_dwell_sec = 10.0
        orch.last_proactive_ts = 0.0
        await orch.ingest_desktop_telemetry(
            {"process_name": "explorer.exe", "window_title": "Program Manager", "idle_seconds": 2.0}
        )
        self.assertEqual(orch.current_foreground_app, {})
        if orch._active_gen_task:
            await orch._active_gen_task
        self.assertIn("纯闲聊", seen_user_cues[-1])

    async def test_module2_game_companion_force_screen_silent_guard_and_exit_recovery(self) -> None:
        orch = self.srv_obj.orchestrator
        self.cfg.save_patch(
            lambda c: (
                c.setdefault("models", {}).setdefault("primary", {}).update(
                    {"base_url": "https://api.example.com/v1", "api_key": "sk-test12345678", "model": "mock-model"}
                ),
                c.setdefault("perception", {}).update(
                    {"vision_enabled": True, "proactive_screen_enabled": False}
                ),
            )
        )
        events: list[dict] = []

        async def _capture_ws(obj: dict) -> None:
            events.append(obj)

        orch.ws_broadcast = _capture_ws
        alive_flag = [True]
        orch._is_process_alive = lambda pid: alive_flag[0]

        await orch.enter_companion_game(app_name="Elden Ring", process_key="eldenring", pid=4242)
        self.assertEqual(orch.companion_mode, "companion_game")

        # Even with proactive_screen_enabled=False, companion_game MUST force screen capture request!
        events.clear()
        orch.last_proactive_ts = 0.0
        await orch.ingest_desktop_telemetry(
            {
                "process_name": "eldenring.exe",
                "window_title": "ELDEN RING",
                "idle_seconds": 1.0,
                "pid": 4242,
                "is_fullscreen": True,
            }
        )
        req_screen_ev = [e for e in events if e.get("type") == "proactive.request_screen"]
        self.assertEqual(len(req_screen_ev), 1)
        self.assertTrue(req_screen_ev[0]["payload"].get("force_screen"))
        self.assertEqual(req_screen_ev[0]["payload"].get("trigger_kind"), "game_watch")

        # When model outputs [SILENT], zero assistant.perform bubble should be emitted!
        async def _silent_stream(slot, msgs, **kwargs):
            yield "[SIL"
            yield "ENT]"

        orch.router.stream_text = _silent_stream
        events.clear()
        spoke = await orch.trigger_proactive_banter(trigger_kind="game_watch", force_allow=True)
        self.assertFalse(spoke)
        self.assertEqual([e for e in events if e.get("type") == "assistant.perform"], [])

        # When tracked game process exits, automatically exit companion_game & welcome back!
        events.clear()
        alive_flag[0] = False
        await orch.ingest_desktop_telemetry(
            {"process_name": "explorer.exe", "window_title": "", "idle_seconds": 1.0, "pid": 0, "is_fullscreen": False}
        )
        self.assertEqual(orch.companion_mode, "idle")
        game_states = [e for e in events if e.get("type") == "game.state"]
        self.assertTrue(any(e["payload"].get("mode") == "idle" for e in game_states))
        performs = [e for e in events if e.get("type") == "assistant.perform"]
        self.assertTrue(any("欢迎回来" in e["payload"].get("text", "") for e in performs))

    async def test_module3_major_touch_llm_mutex_and_pre_chunk_fallback(self) -> None:
        orch = self.srv_obj.orchestrator
        self.cfg.save_patch(
            lambda c: (
                c.setdefault("models", {}).setdefault("primary", {}).update(
                    {"base_url": "https://api.example.com/v1", "api_key": "sk-test12345678", "model": "mock-model"}
                ),
                c.setdefault("perception", {}).update({"llm_touch_enabled": True}),
            )
        )
        events: list[dict] = []

        async def _capture_ws(obj: dict) -> None:
            events.append(obj)

        orch.ws_broadcast = _capture_ws

        offline_calls: list[str] = []
        orig_offline = orch.play_offline_clip

        async def _spy_offline(cat: str, **kwargs):
            offline_calls.append(cat)
            return await orig_offline(cat, **kwargs)

        orch.play_offline_clip = _spy_offline

        captured_cues: list[str] = []

        async def _touch_stream(slot, msgs, **kwargs):
            captured_cues.append(msgs[-1].content)
            yield "[exp:shy][motion:startle]呀啊！突然碰胸口会吓一跳的啦！"

        orch.router.stream_text = _touch_stream
        ok = await orch.trigger_llm_touch_reply(zone="chest", form="full", pose="idle")
        self.assertTrue(ok)
        self.assertEqual(offline_calls, [])
        self.assertIn("胸口", captured_cues[-1])
        self.assertIn("维度1", captured_cues[-1])
        self.assertIn("维度3", captured_cues[-1])
        self.assertTrue(
            any(e.get("type") == "assistant.perform" and e["payload"].get("source") == "touch_llm" for e in events)
        )

        # Pre-chunk failure MUST fall back cleanly to offline clip
        async def _pre_chunk_fail(slot, msgs, **kwargs):
            if False:
                yield ""
            raise RuntimeError("upstream timeout before chunk 1")

        orch.router.stream_text = _pre_chunk_fail
        ok_fb = await orch.trigger_llm_touch_reply(zone="chest", form="full", pose="idle")
        self.assertTrue(ok_fb)
        self.assertEqual(offline_calls, ["touch_chest"])

    async def test_startup_grace_single_utterance_coalesce_and_touch_preempts_proactive(self) -> None:
        orch = self.srv_obj.orchestrator
        self.cfg.save_patch(
            lambda c: c.setdefault("models", {}).setdefault("primary", {}).update(
                {"base_url": "https://api.example.com/v1", "api_key": "sk-test12345678", "model": "mock-model"}
            )
        )
        # 1) Right after startup, last_proactive_ts == _started_at -> can_proactive_speak() MUST be False (no 10s ambush!)
        self.assertFalse(orch.can_proactive_speak())

        events: list[dict] = []

        async def _capture_ws(obj: dict) -> None:
            events.append(obj)

        orch.ws_broadcast = _capture_ws

        # 2) Multi-exclamation lively reply + verbose rambling tail MUST coalesce into ONE single assistant.perform!
        async def _multi_excl_stream(slot, msgs, **kwargs):
            yield "[exp:shy][motion:startle][ja:ひゃあっ！？きゅ、急にそんなところ触らないでよぉ……！もう、びっくりしたじゃない！]"
            yield "咿呀？！突、突然碰哪里呀……！真是的，吓我一跳！"
            yield "而且我刚才还在认真看调合配方的材料表呢，要是把噗尼汁洒出来可就糟啦，下次不许这么突然吓唬我咯！"

        orch.router.stream_text = _multi_excl_stream
        ok = await orch.trigger_llm_touch_reply(zone="chest", form="chibi", pose="idle")
        self.assertTrue(ok)
        performs = [e for e in events if e.get("type") == "assistant.perform"]
        self.assertEqual(len(performs), 1)
        self.assertEqual(performs[0]["payload"]["source"], "touch_llm")
        self.assertIn("咿呀？！", performs[0]["payload"]["text"])
        self.assertNotIn("噗尼汁洒出来", performs[0]["payload"]["text"])

        # 3) Touching Sophie while a slow background proactive task is generating MUST cancel the proactive task!
        gate = asyncio.Event()

        async def _slow_proactive_stream(slot, msgs, **kwargs):
            await gate.wait()
            yield "[exp:happy]这句后台主动搭话绝对不该在触摸后冒出来！"

        async def _fast_touch_stream(slot, msgs, **kwargs):
            yield "[exp:happy][ja:えへへ、頭なでなで大好き！]诶嘿嘿，最喜欢搭档摸摸头啦！"

        events.clear()
        orch.router.stream_text = _slow_proactive_stream
        orch.last_proactive_ts = 0.0
        orch._last_touch_voice_ts = 0.0
        pro_task = orch.start_proactive_banter(trigger_kind="idle_chat")
        self.assertIsNotNone(pro_task)
        await asyncio.sleep(0.02)

        # Now user touches headtop -> cancels slow proactive and speaks ONLY the touch reply!
        orch.router.stream_text = _fast_touch_stream
        t_task = orch.start_llm_touch_reply(zone="headtop", form="full", pose="idle")
        self.assertIsNotNone(t_task)
        assert t_task is not None
        await t_task
        if pro_task:
            await pro_task

        final_performs = [e for e in events if e.get("type") == "assistant.perform"]
        self.assertEqual(len(final_performs), 1)
        self.assertIn("摸摸头", final_performs[0]["payload"]["text"])

    async def test_fish_audio_persistent_pool_reuse_and_transient_connector_retry(self) -> None:
        import aiohttp

        tts = self.srv_obj.tts
        self.cfg.save_patch(
            lambda c: c.setdefault("tts", {}).update(
                {
                    "mode": "fish_audio",
                    "fish_audio": {
                        "base_url": "https://api.fish.audio/v1/tts",
                        "api_key": "sk-fish-dummy-key",
                        "reference_id": "4b0ce1a9f71f4551a8923b69a112705a",
                        "proxy_url": "http://127.0.0.1:7897",
                    },
                }
            )
        )
        # 1) Verify pooled session is reused across calls when config key matches
        s1 = await tts._get_or_create_fish_session("http://127.0.0.1:7897", False)
        s2 = await tts._get_or_create_fish_session("http://127.0.0.1:7897", False)
        self.assertIs(s1, s2)
        await tts.close()

        # 2) Verify transient cold-handshake ClientConnectorError on attempt 1 automatically retries once and succeeds!
        attempts = [0]

        class _FakeResp:
            status = 200
            headers = {"Content-Type": "audio/mpeg"}

            async def read(self) -> bytes:
                return b"ID3-FAKE-MP3-AUDIO-PAYLOAD"

            async def __aenter__(self):
                return self

            async def __aexit__(self, exc_type, exc, tb):
                return False

        class _FakeSession:
            closed = False

            def post(self, *args, **kwargs):
                attempts[0] += 1
                if attempts[0] == 1:
                    raise aiohttp.ClientOSError("simulated cold proxy TLS reset")
                return _FakeResp()

            async def close(self):
                self.closed = True

        created_sessions: list[_FakeSession] = []

        async def _fake_get_pool(proxy_url, loopback):
            if not created_sessions or created_sessions[-1].closed:
                created_sessions.append(_FakeSession())
            return created_sessions[-1]

        async def _fake_reset():
            if created_sessions:
                created_sessions[-1].closed = True

        tts._get_or_create_fish_session = _fake_get_pool  # type: ignore[method-assign]
        tts._reset_fish_session = _fake_reset  # type: ignore[method-assign]

        res = await tts.synthesize_chunk("こんにちは、相棒！")
        self.assertTrue(res.is_voice)
        self.assertEqual(attempts[0], 2)
        self.assertEqual(len(created_sessions), 2)

    async def test_proactive_live_screen_never_downgrades_to_blind_idle_and_hides_stale_phenomenon(self) -> None:
        orch = self.srv_obj.orchestrator
        self.cfg.save_patch(
            lambda c: (
                c.setdefault("models", {}).setdefault("primary", {}).update(
                    {"base_url": "https://api.example.com/v1", "api_key": "sk-test12345678", "model": "mock-vlm"}
                ),
                c.setdefault("perception", {}).update(
                    {"vision_enabled": True, "proactive_screen_enabled": True}
                ),
            )
        )
        # Seed foreground app with a stale cached web_phenomenon AND mark it as already visited in _recent_proactive_topics
        await orch.ingest_desktop_telemetry(
            {"process_name": "msedge.exe", "window_title": "奇妙炼金论文 - Edge", "idle_seconds": 1.0}
        )
        self.db.save_web_phenomenon("msedge", "可以翻阅远方画卷的水晶视窗（旧缓存文字）")
        orch.current_foreground_app = self.db.get_app_cognition("msedge")
        orch._recent_proactive_topics.append("msedge:奇妙炼金论文 - Edge")

        seen_slots: list[str] = []
        seen_sys: list[str] = []
        seen_cues: list[str] = []
        seen_img_counts: list[int] = []

        async def _vlm_stream(slot, msgs, **kwargs):
            seen_slots.append(slot)
            seen_sys.append(msgs[0].content)
            seen_cues.append(msgs[-1].content)
            seen_img_counts.append(len(msgs[-1].images))
            yield "[exp:excited][ja:わぁ、真ん中の図解すごく面白そう！]哇，画面中间这张图解看起来好有意思呀！"

        orch.router.stream_text = _vlm_stream
        fake_jpeg_data_uri = "data:image/jpeg;base64,/9j/4AAQSkZJRgABAQEASABIAAD/"
        ok = await orch.trigger_proactive_banter(
            trigger_kind="window_dwell",
            attachments=[{"type": "image", "mime_type": "image/jpeg", "data": fake_jpeg_data_uri}],
            force_allow=True,
        )
        self.assertTrue(ok)
        # Must route to visual_mind WITH the screenshot intact (NOT wiped by idle_chat dedup!)
        self.assertEqual(seen_slots[-1], "visual_mind")
        self.assertEqual(seen_img_counts[-1], 1)
        self.assertIn("实时看图聚焦铁律", seen_cues[-1])
        # Stale web_phenomenon text MUST be suppressed when a live screenshot is attached!
        self.assertNotIn("旧缓存文字", seen_sys[-1])
        self.assertIn("实时画面最高优先级", seen_sys[-1])

    async def test_local_ollama_embedding_hybrid_recall_backfill_dedup_and_game_cpu_switch(self) -> None:
        import types
        from aiohttp import web

        orch = self.srv_obj.orchestrator

        # 1. Write two memories WHILE local embedding is DISABLED/OFFLINE (simulating normal FTS5 mode first)
        e_coffee = self.db.add_handbook_entry(
            kind="memory_fact",
            title="陪伴记忆碎片",
            content="搭档半夜写代码最爱点一杯冰美式",
            era_id="a17_novice",
        )
        self.db.add_handbook_entry(
            kind="memory_fact",
            title="陪伴记忆碎片",
            content="苏菲喜欢去基尔亨贝尔森林里采金色海胆",
            era_id="a17_novice",
        )
        self.assertEqual(self.db.count_vector_entries(), 0)

        # Without embeddings, a zero-keyword-overlap semantic query ("今天好困想找点提神饮料") cannot match BM25
        fts_only = self.db.search_memories("今天好困想找点提神饮料", era_id="a17_novice", limit=2)
        self.assertTrue(all(r.get("recall_mode") != "hybrid_vector_fts5" for r in fts_only))

        # 2. Spin up a local mock Ollama server serving `bge-m3:567m` (8-dim deterministic semantic vectors)
        embed_calls: list[dict] = []

        def _semantic_vec(txt: str) -> list[float]:
            # Topic 0: coffee / sleepy / refreshing drink ("冰美式", "提神", "好困", "咖啡")
            if any(k in txt for k in ("冰美式", "提神", "好困", "咖啡")):
                return [0.96, 0.22, 0.05, 0.0, 0.0, 0.0, 0.0, 0.0]
            # Topic 1: forest / uni / alchemy ("海胆", "森林")
            if any(k in txt for k in ("海胆", "森林")):
                return [0.02, 0.05, 0.97, 0.18, 0.0, 0.0, 0.0, 0.0]
            return [0.1, 0.1, 0.1, 0.1, 0.92, 0.1, 0.1, 0.1]

        async def _mock_tags(_req: web.Request) -> web.Response:
            return web.json_response({"models": [{"name": "bge-m3:567m"}]})

        async def _mock_embed(req: web.Request) -> web.Response:
            payload = await req.json()
            embed_calls.append(payload)
            inp = str(payload.get("input") or "")
            return web.json_response({"model": payload.get("model"), "embeddings": [_semantic_vec(inp)]})

        ollama_app = web.Application()
        ollama_app.router.add_get("/api/tags", _mock_tags)
        ollama_app.router.add_post("/api/embed", _mock_embed)
        ollama_srv = TestServer(ollama_app)
        await ollama_srv.start_server()
        ollama_url = f"http://127.0.0.1:{ollama_srv.port}"

        try:
            # 3. Enable local embedding (`model = "bge-m3"`, should auto-discover `bge-m3:567m`!)
            save_resp = await self.client.post(
                "/api/settings",
                json={
                    "models": {
                        "primary": {
                            "base_url": "https://api.example.com/v1",
                            "api_key": "sk-test12345678",
                            "model": "mock-llm",
                        }
                    },
                    "embedding": {
                        "enabled": True,
                        "provider": "ollama",
                        "base_url": ollama_url,
                        "model": "bge-m3",
                        "game_mode_cpu_only": True,
                        "offline_cooldown_sec": 15.0,
                    },
                },
            )
            self.assertTrue((await save_resp.json())["ok"])

            probe_resp = await self.client.post("/api/embedding/probe", json={})
            probe_data = await probe_resp.json()
            self.assertTrue(probe_data["ok"])
            self.assertEqual(probe_data["resolved_model"], "bge-m3:567m")
            self.assertEqual(probe_data["dimension"], 8)
            self.assertEqual(probe_data["mode"], "hybrid_vector_fts5")
            # Offline-written memories MUST be automatically backfilled on probe!
            self.assertGreaterEqual(self.db.count_vector_entries(probe_data["namespace"]), 2)

            # 4. Zero-keyword-overlap semantic query now recalls `冰美式` #1 via Hybrid Vector + FTS5!
            q_vec, ns = await orch.embedder.embed_or_none("今天好困想找点提神饮料")
            self.assertIsNotNone(q_vec)
            hits = self.db.search_memories(
                "今天好困想找点提神饮料",
                era_id="a17_novice",
                limit=2,
                query_vector=q_vec,
                namespace=ns,
            )
            self.assertGreaterEqual(len(hits), 1)
            self.assertEqual(hits[0]["id"], e_coffee["id"])
            self.assertEqual(hits[0]["recall_mode"], "hybrid_vector_fts5")
            self.assertIn("冰美式", hits[0]["content"])

            # 5. Semantic deduplication in Slot E (`archive_turns_batch` skips >=0.90 near-duplicate coffee fact)
            async def _fake_archivist_complete(slot, msgs, **kwargs):
                return types.SimpleNamespace(
                    text='{"facts": ["搭档熬夜困了喜欢喝冰美式咖啡提神"]}',
                )

            orch.router.complete = _fake_archivist_complete  # type: ignore[method-assign]
            added = await orch.archive_turns_batch(
                [{"user": "困死了", "assistant": "喝杯咖啡吧"}],
                era_id="a17_novice",
            )
            self.assertEqual(added, 0)  # Near-duplicate skipped cleanly!

            # 6. Game companion mode switches Ollama requests to CPU (`options: {"num_gpu": 0}`)
            await orch.enter_companion_game(app_name="Elden Ring", process_key="eldenring", pid=0, manual=True)
            await orch.embedder.embed_or_none("全新的不走缓存测试句子_游戏陪玩零显存模式")
            self.assertEqual(embed_calls[-1].get("options"), {"num_gpu": 0})
            await orch.exit_companion_game(reason="manual")
        finally:
            await ollama_srv.close()

        # 7. Graceful Degradation: local Ollama is now CLOSED mid-session!
        # Uncached query must NOT raise; must flip to `fts5_fallback` and reuse FTS5 BM25 recall seamlessly!
        q_dead, ns_dead = await orch.embedder.embed_or_none("服务关闭后的未缓存新问题_测试优雅降级")
        self.assertIsNone(q_dead)
        self.assertEqual(ns_dead, "")
        st_after = orch.get_embedding_status()
        self.assertFalse(st_after["available"])
        self.assertEqual(st_after["mode"], "fts5_fallback")

        # Subsequent turn during circuit-breaker cooldown takes ~0ms (zero repeated socket wait)
        import time as _time

        t0 = _time.perf_counter()
        q_cool, _ = await orch.embedder.embed_or_none("冷却期内的第二次提问")
        dt_cool_ms = (_time.perf_counter() - t0) * 1000.0
        self.assertIsNone(q_cool)
        self.assertLess(dt_cool_ms, 15.0)

        # And existing FTS5 literal memory search continues working 100%!
        fallback_hits = self.db.search_memories("冰美式", era_id="a17_novice", limit=2, query_vector=q_cool, namespace="")
        self.assertGreaterEqual(len(fallback_hits), 1)
        self.assertEqual(fallback_hits[0]["id"], e_coffee["id"])
        self.assertEqual(fallback_hits[0]["recall_mode"], "fts5_bm25")


if __name__ == "__main__":
    unittest.main()
