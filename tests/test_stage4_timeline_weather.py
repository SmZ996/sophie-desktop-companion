# -*- coding: utf-8 -*-
"""
Offline unit & integration tests for Stage 4 Modules 04 + 09:
- `companion_core/timeline_engine.py`
- `plugins/season_weather/plugin.py`
"""

from __future__ import annotations

from array import array
from datetime import date, datetime
import json
from pathlib import Path
import sys
import tempfile
import unittest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from companion_core.config import ConfigStore
from companion_core.plugin_host import PluginContext, PluginHost
from companion_core.storage import CompanionDatabase
from companion_core.timeline_engine import (
    WorkshopTimelineEngine,
    classify_time_slot,
    validate_workshop_events_payload,
)
from plugins.season_weather.plugin import (
    SeasonWeatherService,
    compute_solar_term,
    detect_special_occasion,
)


class _MemConfig:
    def __init__(self, data: dict | None = None) -> None:
        self._data = data or {}

    def raw(self) -> dict:
        return self._data


class _DummyRouter:
    async def complete(self, *_args, **_kwargs):
        raise RuntimeError("Router should not be called in offline tests")


class _FakeEmbedder:
    def __init__(self, vectors: dict[str, list[float]] | None = None, *, offline: bool = False) -> None:
        self.vectors = vectors or {}
        self.offline = offline
        self.calls: list[str] = []

    async def embed_or_none(self, text: str, *, bypass_cooldown: bool = False) -> tuple[array | None, str]:
        self.calls.append(text)
        if self.offline:
            return None, ""
        vec = self.vectors.get(text)
        if vec is None:
            return None, ""
        return array("f", vec), "bge-m3:test"


class TestTimelineAndSeasonWeather(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self._tmp.name)
        self.db = CompanionDatabase(self.tmp_path / "test_companion.db")
        self.db.ensure_open()
        self.config = ConfigStore()

    def tearDown(self) -> None:
        self.db.close()
        self._tmp.cleanup()

    def test_01_json_validator_and_missing_file(self) -> None:
        payload = [
            {
                "event_id": "ep_01",
                "era_id": "a17_novice",
                "kind": "daily_episode",
                "time_slots": ["morning", "afternoon"],
                "resonance_tags": ["调合", "清晨"],
                "resonance_query": "清晨在工坊整理调合釜",
                "title": "晨间整理",
                "prompt_fact": "苏菲清晨把炼金釜擦拭干净。",
            },
            {
                "event_id": "lt_01",
                "era_id": "a17_novice",
                "kind": "partner_letter",
                "sender": "Plachta",
                "time_slots": ["any"],
                "title": "书页批注",
                "prompt_fact": "普拉芙妲留了一张配方批注。",
                "letter_excerpt": "关于昨晚的中和剂配比，我补充了两行注记。",
            },
            {
                "event_id": "lt_01",
                "era_id": "a17_novice",
                "kind": "partner_letter",
                "time_slots": ["any"],
                "title": "重复ID",
                "prompt_fact": "应被拦截。",
            },
            {
                "event_id": "bad_slot",
                "era_id": "a17_novice",
                "kind": "daily_episode",
                "time_slots": ["midnight_snack"],
                "title": "非法时段",
                "prompt_fact": "应被拦截。",
            },
        ]
        valid, errors = validate_workshop_events_payload(payload)
        self.assertEqual(len(valid), 2)
        self.assertEqual(len(errors), 2)
        self.assertIn("duplicate event_id", errors[0])
        self.assertIn("invalid time_slot", errors[1])

        engine = WorkshopTimelineEngine(self.db, eras_dir=self.tmp_path / "eras")
        self.assertEqual(engine.load_era_events("nonexistent_era"), [])

    def test_02_classify_time_slot(self) -> None:
        self.assertEqual(classify_time_slot(datetime(2027, 1, 1, 5, 0)), "morning")
        self.assertEqual(classify_time_slot(datetime(2027, 1, 1, 11, 0)), "afternoon")
        self.assertEqual(classify_time_slot(datetime(2027, 1, 1, 17, 0)), "evening")
        self.assertEqual(classify_time_slot(datetime(2027, 1, 1, 23, 30)), "late_night")
        self.assertEqual(classify_time_slot(datetime(2027, 1, 1, 3, 15)), "late_night")

    async def test_03_affection_and_cooldown_filtering(self) -> None:
        engine = WorkshopTimelineEngine(self.db)
        engine.register_events_in_memory(
            "a17_novice",
            [
                {
                    "event_id": "high_aff",
                    "kind": "daily_episode",
                    "time_slots": ["evening"],
                    "min_affection": 50.0,
                    "cooldown_days": 7.0,
                    "title": "高好感插曲",
                    "prompt_fact": "高好感事件。",
                },
                {
                    "event_id": "low_aff",
                    "kind": "daily_episode",
                    "time_slots": ["evening"],
                    "min_affection": 5.0,
                    "cooldown_days": 7.0,
                    "title": "低好感插曲",
                    "prompt_fact": "低好感事件。",
                },
            ],
        )
        dt = datetime(2027, 3, 10, 20, 0)
        picked = await engine.select_and_consume_event(
            era_id="a17_novice",
            affection_score=10.0,
            local_dt=dt,
            now_ts=1_000_000.0,
        )
        self.assertIsNotNone(picked)
        assert picked is not None
        self.assertEqual(picked["event_id"], "low_aff")

        # Within 7-day cooldown -> no eligible events left
        picked_again = await engine.select_and_consume_event(
            era_id="a17_novice",
            affection_score=10.0,
            local_dt=dt,
            now_ts=1_000_000.0 + 3 * 86400.0,
        )
        self.assertIsNone(picked_again)

        # After 7-day cooldown -> eligible again
        picked_after = await engine.select_and_consume_event(
            era_id="a17_novice",
            affection_score=10.0,
            local_dt=dt,
            now_ts=1_000_000.0 + 8 * 86400.0,
        )
        self.assertIsNotNone(picked_after)

    async def test_04_vector_online_vs_offline_tag_fallback(self) -> None:
        events = [
            {
                "event_id": "ev_rain",
                "kind": "daily_episode",
                "time_slots": ["any"],
                "resonance_tags": ["下雨", "听雨"],
                "resonance_query": "工坊窗外下着雨",
                "title": "雨声",
                "prompt_fact": "窗外下雨了。",
            },
            {
                "event_id": "ev_late",
                "kind": "daily_episode",
                "time_slots": ["any"],
                "resonance_tags": ["熬夜", "赶工"],
                "resonance_query": "深夜点着灯赶工",
                "title": "夜灯",
                "prompt_fact": "深夜还在点灯。",
            },
        ]

        # Online vector mode
        online_embedder = _FakeEmbedder(
            vectors={
                "好困还在写代码": [0.0, 1.0],
                "工坊窗外下着雨": [1.0, 0.0],
                "深夜点着灯赶工": [0.0, 1.0],
            }
        )
        eng_online = WorkshopTimelineEngine(self.db, embedder=online_embedder)  # type: ignore[arg-type]
        eng_online.register_events_in_memory("a17_novice", events)
        res_online = await eng_online.select_and_consume_event(
            era_id="a17_novice",
            user_state_text="好困还在写代码",
            now_ts=2_000_000.0,
        )
        self.assertIsNotNone(res_online)
        assert res_online is not None
        self.assertEqual(res_online["event_id"], "ev_late")
        self.assertGreater(res_online["vec_score"], 0.9)

        # Offline fallback mode (0ms tag matching)
        offline_embedder = _FakeEmbedder(offline=True)
        eng_offline = WorkshopTimelineEngine(self.db, embedder=offline_embedder)  # type: ignore[arg-type]
        eng_offline.register_events_in_memory("a17_novice", events)
        res_offline = await eng_offline.select_and_consume_event(
            era_id="a17_novice",
            user_state_text="今天外面下雨了",
            now_ts=3_000_000.0,
        )
        self.assertIsNotNone(res_offline)
        assert res_offline is not None
        self.assertEqual(res_offline["event_id"], "ev_rain")
        self.assertEqual(res_offline["vec_score"], 0.0)
        self.assertGreater(res_offline["tag_score"], 0.0)

    async def test_05_partner_letterbox_unread_and_mark_read(self) -> None:
        engine = WorkshopTimelineEngine(self.db)
        engine.register_events_in_memory(
            "a17_novice",
            [
                {
                    "event_id": "letter_monika",
                    "kind": "partner_letter",
                    "sender": "Monika",
                    "time_slots": ["any"],
                    "title": "教堂唱诗班的便条",
                    "prompt_fact": "莫妮卡寄来一张便条。",
                    "letter_excerpt": "周末练习结束后一起去甜品店吧。",
                }
            ],
        )
        consumed = await engine.select_and_consume_event(era_id="a17_novice", now_ts=100.0)
        self.assertIsNotNone(consumed)
        unread = engine.list_partner_letters(era_id="a17_novice", unread_only=True)
        self.assertEqual(len(unread), 1)
        self.assertEqual(unread[0]["sender"], "Monika")
        self.assertFalse(unread[0]["is_read"])

        ok = engine.mark_letter_read(unread[0]["history_id"])
        self.assertTrue(ok)
        self.assertEqual(engine.list_partner_letters(era_id="a17_novice", unread_only=True), [])
        all_letters = engine.list_partner_letters(era_id="a17_novice", unread_only=False)
        self.assertEqual(len(all_letters), 1)
        self.assertTrue(all_letters[0]["is_read"])

    def test_06_solar_terms_and_occasion_particles(self) -> None:
        self.assertEqual(compute_solar_term(date(2027, 1, 5)), "小寒")
        self.assertEqual(compute_solar_term(date(2027, 2, 4)), "立春")
        self.assertEqual(compute_solar_term(date(2027, 6, 21)), "夏至")
        self.assertEqual(compute_solar_term(date(2027, 12, 22)), "冬至")

        ny = detect_special_occasion(date(2027, 1, 1))
        self.assertIsNotNone(ny)
        assert ny is not None
        self.assertEqual(ny["particle_effect"], "starlight_fireworks")

        bday = detect_special_occasion(date(2027, 5, 20), user_birthday_mmdd="5/20")
        self.assertIsNotNone(bday)
        assert bday is not None
        self.assertEqual(bday["category"], "birthday")
        self.assertEqual(bday["particle_effect"], "starlight_fireworks")

        spring = detect_special_occasion(date(2027, 2, 4))
        self.assertIsNotNone(spring)
        assert spring is not None
        self.assertEqual(spring["particle_effect"], "spring_petals")

    def test_07_daily_first_occasion_dedup_lock(self) -> None:
        svc = SeasonWeatherService(self.db, self.config)
        d1 = date(2027, 2, 4)
        d2 = date(2027, 2, 5)
        self.assertTrue(svc.claim_daily_first_occasion(d1, "solar_term:立春", now_ts=100.0))
        self.assertFalse(svc.claim_daily_first_occasion(d1, "solar_term:立春", now_ts=200.0))
        self.assertTrue(svc.claim_daily_first_occasion(d2, "solar_term:立春", now_ts=300.0))

    async def test_08_weather_45min_cache_hit(self) -> None:
        cfg = _MemConfig({"season_weather": {"enabled": True, "weather_enabled": True, "city": "Tokyo"}})
        calls = 0

        async def _fake_fetcher(city: str) -> dict:
            nonlocal calls
            calls += 1
            return {"city": city, "temp_c": 14.0, "description": "Light Rain"}

        svc = SeasonWeatherService(self.db, cfg, weather_fetcher=_fake_fetcher)
        w1 = await svc.get_weather(now_ts=1000.0)
        w2 = await svc.get_weather(now_ts=2000.0)  # within 45 min (2700s)
        self.assertIsNotNone(w1)
        assert w1 is not None
        self.assertEqual(w1["weather_kind"], "rain")
        self.assertEqual(w1["particle_effect"], "raindrops")
        self.assertEqual(w1, w2)
        self.assertEqual(calls, 1)

    async def test_09_weather_15min_silent_circuit_breaker(self) -> None:
        cfg = _MemConfig({"season_weather": {"enabled": True, "weather_enabled": True, "city": "Osaka"}})
        calls = 0

        async def _failing_fetcher(_city: str) -> dict:
            nonlocal calls
            calls += 1
            raise TimeoutError("simulated timeout")

        svc = SeasonWeatherService(self.db, cfg, weather_fetcher=_failing_fetcher)
        w1 = await svc.get_weather(now_ts=1000.0)
        self.assertIsNone(w1)
        self.assertEqual(calls, 1)

        # Within 15 min (900s) breaker -> 0ms silent return, no retry
        w2 = await svc.get_weather(now_ts=1500.0)
        self.assertIsNone(w2)
        self.assertEqual(calls, 1)

    async def test_10_ordinary_clear_day_zero_token_and_plugin_host_mount(self) -> None:
        # Ordinary clear day (2027-03-10 has no solar term/holiday) -> ""
        svc = SeasonWeatherService(self.db, self.config)
        block = await svc.build_prompt_block({}, target_date=date(2027, 3, 10), now_ts=1000.0)
        self.assertEqual(block, "")

        # PluginHost real mount smoke test
        host = PluginHost(
            config=self.config,
            db=self.db,
            router=_DummyRouter(),  # type: ignore[arg-type]
            perform_callback=lambda **_kw: None,  # type: ignore[arg-type]
            ui_broadcast_callback=lambda *_a, **_kw: None,  # type: ignore[arg-type]
        )
        plugin_file = REPO_ROOT / "plugins" / "season_weather" / "plugin.py"
        self.assertTrue(plugin_file.is_file())
        from plugins.season_weather.plugin import PLUGIN_META, setup as sw_setup

        self.assertIn("name", PLUGIN_META)
        ctx = PluginContext("season_weather", host)
        sw_setup(ctx)
        tool_names = [t.name for t in host.registered_tools()]
        self.assertIn("atelier_calendar_and_weather", tool_names)
        toggle_ids = [str(t.get("id") or t.get("toggle_id") or "") for t in host.list_tray_toggles()]
        self.assertTrue(any(tid.endswith("season_weather_toggle") for tid in toggle_ids))


if __name__ == "__main__":
    unittest.main()
