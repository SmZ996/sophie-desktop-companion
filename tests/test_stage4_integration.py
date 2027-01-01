# -*- coding: utf-8 -*-
"""
End-to-end Stage 4 Total Integration Tests across wired `CompanionServer` & `CompanionOrchestrator`.

Verifies:
1. Stage 0 physical blind-box zero leak across BOTH `system_prompt` AND proactive user `cue` + Track 2 Concept Card resonance.
2. Cross-day Open Thread ("未完待续钩子") wakeup in `trigger_proactive_banter` & ask-once-and-resolve atomic archival.
3. Parallel Workshop Timeline & authentic A17 / A19 `workshop_events.json` loading + unread Partner Letterbox broadcast & REST API.
4. `RhythmSpectrumEngine` stop-button negative feedback & `/api/rhythm/reset` HTTP endpoint.
5. `STTManager` `/ws/audio` realtime PTT voice -> `start_user_chat` pipeline + `/api/settings` & `/api/bootstrap` 100% STT secret masking.
6. `season_weather` official plugin auto-mounted in `PluginHost` (`atelier_calendar_and_weather` tool + tray toggle).
"""

from __future__ import annotations

import tempfile
import time
import unittest
from pathlib import Path
from typing import Any

from aiohttp import web

from companion_core.config import ConfigStore, DEFAULT_EXAMPLE_TOML
from companion_core.server import CompanionServer
from companion_core.storage import CompanionDatabase
from companion_core.stt.base import STTProvider


class _MockPTTProvider(STTProvider):
    name = "mock_ptt"

    def __init__(self) -> None:
        self._active = False
        self._transcript_cbs = []
        self._status_cbs = []
        self.received_pcm_bytes = 0

    @property
    def is_active(self) -> bool:
        return self._active

    async def start_listening(self) -> None:
        self._active = True

    async def stop_listening(self) -> None:
        self._active = False

    def on_wake_word(self, callback) -> None:
        return None

    def on_transcript(self, callback) -> None:
        self._transcript_cbs.append(callback)

    def on_status(self, callback) -> None:
        self._status_cbs.append(callback)

    async def push_pcm(self, pcm_bytes: bytes) -> None:
        self.received_pcm_bytes += len(pcm_bytes)

    async def finish_utterance(self) -> None:
        for cb in self._transcript_cbs:
            res = cb("苏菲，今天基尔亨·贝尔的天气怎么样", True)
            if hasattr(res, "__await__"):
                await res


class TestStage4FullWiringIntegration(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        tpath = Path(self._tmpdir.name)
        self.cfg = ConfigStore(
            example_path=DEFAULT_EXAMPLE_TOML,
            user_path=tpath / "settings.toml",
        )
        self.cfg.save_patch(
            lambda c: (
                c.setdefault("models", {}).setdefault("primary", {}).update(
                    {
                        "base_url": "https://api.example.com/v1",
                        "api_key": "sk-stage4testkey9999",
                        "model": "mock-sophie-llm",
                    }
                ),
                c.setdefault("tts", {}).update({"mode": "bubble_only"}),
                c.setdefault("embedding", {}).update({"enabled": False}),
            )
        )
        self.db = CompanionDatabase(tpath / "stage4_test.db")
        self.srv_obj = CompanionServer(config=self.cfg, db=self.db)
        self.app = self.srv_obj.build_app()
        self.runner = web.AppRunner(self.app)
        await self.runner.setup()
        self.site = web.TCPSite(self.runner, "127.0.0.1", 0)
        await self.site.start()
        port = self.site._server.sockets[0].getsockname()[1]
        self.base_url = f"http://127.0.0.1:{port}"
        self.ws_url = f"ws://127.0.0.1:{port}"

    async def asyncTearDown(self) -> None:
        await self.runner.cleanup()
        self._tmpdir.cleanup()

    async def test_01_bootstrap_secret_masking_and_season_weather_mounted(self) -> None:
        import aiohttp

        async with aiohttp.ClientSession() as sess:
            # Save STT secrets via /api/settings and verify 100% masking in response & /api/bootstrap
            async with sess.post(
                f"{self.base_url}/api/settings",
                json={
                    "stt": {
                        "enabled": True,
                        "mode": "ptt",
                        "provider": "bailian",
                        "bailian": {"api_key": "sk-dashscope-supersecret-8888"},
                        "soniox": {"api_key": "soniox-topsecret-7777"},
                    },
                    "season_weather": {
                        "enabled": True,
                        "birthday_mmdd": "05-20",
                    },
                },
            ) as resp:
                self.assertEqual(resp.status, 200)
                saved = await resp.json()
                raw_dump = str(saved)
                self.assertNotIn("sk-dashscope-supersecret-8888", raw_dump)
                self.assertNotIn("soniox-topsecret-7777", raw_dump)
                self.assertTrue(saved["settings"]["stt"]["bailian"]["has_api_key"])

            async with sess.get(f"{self.base_url}/api/bootstrap") as bresp:
                self.assertEqual(bresp.status, 200)
                boot = await bresp.json()
                self.assertNotIn("sk-dashscope-supersecret-8888", str(boot))
                plugin_ids = {p["id"] for p in boot["plugins"] if p.get("status") == "active"}
                self.assertIn("season_weather", plugin_ids)
                self.assertIn("stt_status", boot)
                self.assertIn("rhythm_spectrum", boot)
                self.assertIn("partner_letters", boot["handbook"])
                self.assertIn("concept_cards", boot["handbook"])
                self.assertIn("open_threads", boot["handbook"])

    async def test_02_proactive_stage0_blind_box_and_open_thread_consume(self) -> None:
        orch = self.srv_obj.orchestrator
        # Seed a universal concept card from an old shooter game
        card_res = await orch.cognition_v2.upsert_concept_card(
            title="喷火轰鸣的长管火铳与准星对决",
            phenomenon_pattern="双手端着金属长管火器瞄准前方喷出火舌",
            sophie_analogy="像是工坊里填满炎烧火药的改良长筒火铳，正屏住呼吸瞄准远处的标的！",
            source_process_key="cs2",
        )
        self.assertTrue(card_res.get("accepted"))

        # Now encounter brand-new Stage 0 game `EscapeFromTarkov.exe`
        await orch.ingest_desktop_telemetry(
            {
                "process_name": "EscapeFromTarkov.exe",
                "window_title": "EscapeFromTarkov - Customs Raid",
                "idle_seconds": 1.0,
            }
        )
        self.db.save_web_phenomenon("escapefromtarkov", "双手端着金属长管火器瞄准前方喷出火舌")
        orch.current_foreground_app = self.db.get_app_cognition("escapefromtarkov")
        self.assertEqual(orch.current_foreground_app["stage"], 0)

        # Also add an aged Open Thread matching this app (>30 min old)
        past_ts = time.time() - 7200.0
        th = await orch.cognition_v2.add_open_thread(
            summary="搭档昨晚在大厂房里找出口没撤出来就去睡了",
            era_id="a17_novice",
            follow_up_angle="关心搭档今天顺不顺利",
            related_process_key="escapefromtarkov",
            now_ts=past_ts,
        )

        captured_msgs: list[Any] = []

        async def _fake_stream(slot, msgs, **kwargs):
            captured_msgs.append(msgs)
            yield "[exp:curious][ja:ねぇ相棒、昨日の続きうまくいった？]呐搭档，昨天没走完的那趟试炼今天顺利吗？"

        orch.router.stream_text = _fake_stream
        orch.last_proactive_ts = 0.0
        spoke = await orch.trigger_proactive_banter(trigger_kind="window_dwell", force_allow=True)
        self.assertTrue(spoke)

        full_prompt_sent = "\n".join(m.content for m in captured_msgs[-1])
        # Stage 0 Physical Blind Box: ZERO leak of `EscapeFromTarkov` or `Customs` in system prompt OR cue!
        self.assertNotIn("EscapeFromTarkov", full_prompt_sent)
        self.assertNotIn("escapefromtarkov", full_prompt_sent.lower())
        self.assertNotIn("Customs", full_prompt_sent)
        # Track 2 Concept Card & Open Thread both injected!
        self.assertIn("喷火轰鸣的长管火铳与准星对决", full_prompt_sent)
        self.assertIn("昨晚在大厂房里找出口", full_prompt_sent)
        # Track 1 Stage stayed strictly 0, and Open Thread is now atomically resolved!
        self.assertEqual(self.db.get_app_cognition("escapefromtarkov")["stage"], 0)
        open_left = orch.cognition_v2.list_open_threads(era_id="a17_novice", status="open")
        self.assertEqual(len(open_left), 0)
        self.assertIsNotNone(th)

    async def test_03_authentic_workshop_events_and_rhythm_stop_feedback(self) -> None:
        import aiohttp

        orch = self.srv_obj.orchestrator
        a17_events = orch.timeline.load_era_events("a17_novice")
        a19_events = orch.timeline.load_era_events("a19_teacher")
        self.assertGreaterEqual(len(a17_events), 10)
        self.assertGreaterEqual(len(a19_events), 10)

        # Trigger idle_chat proactive banter -> should inject an authentic A17 workshop episode/letter
        seen_cues: list[str] = []

        async def _fake_idle_stream(slot, msgs, **kwargs):
            seen_cues.append(msgs[-1].content)
            yield "[exp:happy][ja:えへへ、プラフタったらね！]诶嘿嘿，刚刚工坊里发生了一件小趣事哦！"

        orch.router.stream_text = _fake_idle_stream
        orch.current_foreground_app = {}
        orch.last_proactive_ts = 0.0
        ok = await orch.trigger_proactive_banter(trigger_kind="idle_chat", force_allow=True)
        self.assertTrue(ok)
        self.assertIn("工坊平行时间线", seen_cues[-1])

        # Verify rhythm negative feedback + HTTP /api/rhythm/reset
        orch.rhythm.record_feedback("code.exe", "user_clicked_stop")
        dec_before = orch.rhythm.evaluate_rhythm("code.exe")
        self.assertLess(dec_before.receptivity_score, 0.50)

        async with aiohttp.ClientSession() as sess:
            async with sess.post(f"{self.base_url}/api/rhythm/reset", json={}) as resp:
                self.assertEqual(resp.status, 200)
                data = await resp.json()
                self.assertTrue(data["ok"])
        dec_after = orch.rhythm.evaluate_rhythm("code.exe")
        self.assertAlmostEqual(dec_after.receptivity_score, 0.55, places=2)

    async def test_04_ws_audio_ptt_end_to_end_launches_sophie_chat(self) -> None:
        import aiohttp

        orch = self.srv_obj.orchestrator
        mock_prov = _MockPTTProvider()
        orch.stt._provider_override = mock_prov
        self.cfg.save_patch(lambda c: c.setdefault("stt", {}).update({"enabled": True, "mode": "ptt"}))
        await orch.stt.reload_from_config()

        launched_texts: list[str] = []

        async def _capture_stream(slot, msgs, **kwargs):
            launched_texts.append(msgs[-1].content)
            yield "[exp:happy][ja:今日はとってもいいお天気だよ！]今天基尔亨·贝尔阳光暖洋洋的呢！"

        orch.router.stream_text = _capture_stream

        async with aiohttp.ClientSession() as sess:
            async with sess.ws_connect(f"{self.ws_url}/ws/audio") as ws_audio:
                first_status = await ws_audio.receive_json()
                self.assertEqual(first_status["type"], "stt.status")

                await ws_audio.send_json({"type": "audio.session_start", "mode": "ptt", "sample_rate": 16000})
                await ws_audio.send_bytes(b"\x10\x00" * 1600)
                await ws_audio.send_json({"type": "audio.ptt_end"})

                # Drain until final transcript arrives
                got_final = False
                for _ in range(8):
                    msg = await ws_audio.receive_json(timeout=2.0)
                    if msg.get("type") == "stt.transcript" and msg.get("is_final"):
                        got_final = True
                        break
                self.assertTrue(got_final)

        # Wait briefly for async chat task to finish
        if orch._active_gen_task:
            await orch._active_gen_task
        self.assertEqual(mock_prov.received_pcm_bytes, 3200)
        self.assertFalse(mock_prov.is_active)
        self.assertTrue(any("基尔亨·贝尔的天气" in t for t in launched_texts))


if __name__ == "__main__":
    unittest.main()
