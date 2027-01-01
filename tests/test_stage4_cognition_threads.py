# -*- coding: utf-8 -*-
"""
Offline unit tests for Stage 4 Module 01 + 02 (`companion_core/cognition_v2.py`).
Covers:
1. Stage 0 physical blind box & true-name reveal.
2. Dual-track orthogonal concept resonance without mutating Track-1 app stage.
3. Deterministic concept-card sanitizer guard & semantic dedup merge.
4. 0ms graceful fallback to SQLite FTS5 BM25 when local embedder is offline.
5. Cross-day open threads: anti-premature-ask, atomic single-use consume,
   daily quota, TTL expiration, era isolation, user-chat resolution, and CRUD.
"""

from __future__ import annotations

from array import array
import time
import unittest

from companion_core.cognition_v2 import (
    CognitionV2Manager,
    parse_slot_e_archival_payload,
    sanitize_and_validate_concept_card,
)
from companion_core.embeddings import normalize_l2_vector
from companion_core.storage import CompanionDatabase


class DeterministicMockEmbedder:
    """
    Deterministic offline mock of `LocalEmbeddingService` supporting online vector mode
    and offline circuit-breaker mode (`online=False` -> returns `(None, "")` in 0ms).
    """

    def __init__(self, *, online: bool = True, namespace: str = "mock:bge-m3:4") -> None:
        self.online = online
        self.namespace = namespace

    async def embed_or_none(self, text: str) -> tuple[array | None, str]:
        if not self.online:
            return None, ""
        t = (text or "").lower()
        # 4-dim semantic toy space:
        # dim 0: firearm / aiming / recoil
        # dim 1: greatsword / boss / combat
        # dim 2: rune / dark slate / writing / chapter
        # dim 3: fallback / general
        v = [0.05, 0.05, 0.05, 0.05]
        if any(k in t for k in ("火铳", "火器", "长管", "准星", "瞄准", "喷火", "枪")):
            v[0] += 1.0
        if any(k in t for k in ("巨剑", "大剑", "强敌", "卡关", "挥砍", "重甲")):
            v[1] += 1.0
        if any(k in t for k in ("符文", "石板", "第三章", "写完", "文稿", "手稿")):
            v[2] += 1.0
        return normalize_l2_vector(v), self.namespace


class TestStage4CognitionThreads(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.db = CompanionDatabase(":memory:")
        self.embedder = DeterministicMockEmbedder(online=True)
        self.mgr = CognitionV2Manager(self.db, embedder=self.embedder)

    def tearDown(self) -> None:
        self.db.close()

    async def test_01_stage0_physical_blind_box_no_leak_and_reveal(self) -> None:
        cog = self.db.record_foreground_sample(
            "EscapeFromTarkov.exe",
            "EscapeFromTarkov - Woods",
            delta_seconds=30.0,
            is_new_switch=True,
        )
        self.db.save_web_phenomenon(
            "escapefromtarkov",
            "在 EscapeFromTarkov 的 Woods 树林里端着长管火器警戒移动",
        )
        cog = self.db.get_app_cognition("escapefromtarkov")
        self.assertEqual(cog["stage"], 0)

        prompt_blind = await self.mgr.build_dual_track_cognition_prompt(
            cog,
            has_live_image=False,
            live_scene_hint="EscapeFromTarkov Woods 森林画面",
        )
        low_blind = prompt_blind.lower()
        self.assertEqual(low_blind.count("escapefromtarkov"), 0)
        self.assertEqual(low_blind.count("woods"), 0)
        self.assertIn("一面尚未得知真名的奇妙景象", prompt_blind)

        # Once the player teaches Sophie the name, the alias is allowed in prompt.
        lock = self.mgr.reveal_app_true_name("escapefromtarkov", "塔科夫")
        self.assertTrue(lock["true_name_revealed"])
        self.assertEqual(lock["player_taught_alias"], "塔科夫")

        prompt_revealed = await self.mgr.build_dual_track_cognition_prompt(cog)
        self.assertIn("塔科夫", prompt_revealed)

    async def test_02_dual_track_orthogonal_no_stage_jump(self) -> None:
        # 1. Establish cs2.exe at Stage 2 (300+ minutes) and distill a clean concept card.
        self.db.record_foreground_sample("cs2.exe", "Counter-Strike 2", delta_seconds=20000.0)
        cs2_cog = self.db.get_app_cognition("cs2")
        self.assertGreaterEqual(cs2_cog["stage"], 2)

        res = await self.mgr.upsert_concept_card(
            title="喷火长管火铳与准星对决",
            phenomenon_pattern="画面中央出现十字准星，人物端着长管火器瞄准并喷火轰鸣",
            sophie_analogy="就像把炎烧火药塞进长铁管里瞄准发射一样，响声又大又紧张！",
            source_process_key="cs2.exe",
            source_display_name="Counter-Strike 2",
        )
        self.assertTrue(res["accepted"])

        # 2. First time opening EscapeFromTarkov.exe (Stage 0) with similar visual phenomenon.
        self.db.record_foreground_sample(
            "EscapeFromTarkov.exe",
            "EscapeFromTarkov - Customs",
            delta_seconds=15.0,
            is_new_switch=True,
        )
        self.db.save_web_phenomenon(
            "escapefromtarkov",
            "画面里端着长管火器瞄准喷火，周围是昏暗的废墟建筑",
        )
        eft_cog = self.db.get_app_cognition("escapefromtarkov")
        self.assertEqual(eft_cog["stage"], 0)

        prompt = await self.mgr.build_dual_track_cognition_prompt(eft_cog)
        self.assertIn("【异界通用见闻共鸣 · 认出熟物件但好奇新差异】", prompt)
        self.assertIn("喷火长管火铳与准星对决", prompt)
        # Source app and current unrevealed app must never leak into Slot C prompt.
        self.assertNotIn("cs2", prompt.lower())
        self.assertNotIn("escapefromtarkov", prompt.lower())
        self.assertNotIn("customs", prompt.lower())

        # Track-1 stage MUST remain strictly 0 (no stage jump!).
        eft_after = self.db.get_app_cognition("escapefromtarkov")
        self.assertEqual(eft_after["stage"], 0)

    async def test_03_concept_card_sanitizer_blocks_dirty_cards(self) -> None:
        dirty_cases = [
            (
                "cs2 里的长管火器",
                "端着长管火器瞄准喷火",
                "像炎烧一样",
                "cs2.exe",
                "cs2.exe",
            ),
            (
                "经典 FPS 射击画面",
                "第一人称瞄准射击",
                "像火铳对决",
                "valorant.exe",
                "Valorant",
            ),
            (
                "黑底五彩符文石板",
                "在 IDE 编辑器里敲字",
                "像刻画炼金阵",
                "code.exe",
                "Visual Studio Code",
            ),
            (
                "发光玻璃板按钮",
                "界面 UI 很复杂，通过 Steam 启动",
                "像好多小机关",
                "app.exe",
                "MyApp",
            ),
            (
                "高速刷新画卷",
                "编译器报错提示红字",
                "像调合失败冒黑烟",
                "clion.exe",
                "CLion",
            ),
        ]
        for title, phenom, analogy, pkey, disp in dirty_cases:
            ok, reason = sanitize_and_validate_concept_card(
                title,
                phenom,
                analogy,
                source_process_key=pkey,
                source_display_name=disp,
            )
            self.assertFalse(ok, f"Expected rejection for dirty card: {title} / {phenom}")
            self.assertTrue(reason)

            upsert_res = await self.mgr.upsert_concept_card(
                title=title,
                phenomenon_pattern=phenom,
                sophie_analogy=analogy,
                source_process_key=pkey,
                source_display_name=disp,
            )
            self.assertFalse(upsert_res["accepted"])

        self.assertEqual(len(self.mgr.list_concept_cards()), 0)

    async def test_04_concept_card_semantic_dedup_merges_source_apps(self) -> None:
        r1 = await self.mgr.upsert_concept_card(
            title="喷火长管火铳与准星对决",
            phenomenon_pattern="端着长管火器瞄准喷火",
            sophie_analogy="像炎烧火药管子一样轰鸣",
            source_process_key="cs2.exe",
        )
        self.assertTrue(r1["accepted"])
        self.assertFalse(r1["merged"])

        # Semantically identical vector (cosine == 1.0 >= 0.88) from another app merges idempotently.
        r2 = await self.mgr.upsert_concept_card(
            title="长管火器瞄准喷火场景",
            phenomenon_pattern="拿着长管火铳对着准星喷火",
            sophie_analogy="和之前见过的长铁管火器很像呢",
            source_process_key="valorant.exe",
        )
        self.assertTrue(r2["accepted"])
        self.assertTrue(r2["merged"])
        self.assertEqual(r2["card"]["id"], r1["card"]["id"])
        self.assertEqual(r2["card"]["source_apps"], ["cs2", "valorant"])
        self.assertEqual(len(self.mgr.list_concept_cards()), 1)

    async def test_05_offline_embedder_0ms_fallback_to_fts5(self) -> None:
        # Insert card & open thread while embedder is offline (returns (None, "")).
        self.embedder.online = False

        card_res = await self.mgr.upsert_concept_card(
            title="黑石板五彩符文阵",
            phenomenon_pattern="漆黑石板上排列着密密麻麻的五彩符文与线条",
            sophie_analogy="好像在抄写复杂的炼金配方阵法呢",
            source_process_key="code.exe",
        )
        self.assertTrue(card_res["accepted"])

        matched_cards = await self.mgr.match_concept_cards(
            "漆黑石板上有很多五彩符文",
            current_process_key="pycharm.exe",
        )
        self.assertEqual(len(matched_cards), 1)
        self.assertEqual(matched_cards[0]["title"], "黑石板五彩符文阵")
        self.assertEqual(matched_cards[0]["cosine_score"], 0.0)
        self.assertGreater(matched_cards[0]["bm25_score"], 0.0)

        base_ts = 1_750_000_000.0
        await self.mgr.add_open_thread(
            era_id="a17_novice",
            summary="搭档昨晚挑战持巨剑的强敌卡关去休息了",
            follow_up_angle="问问今天有没有找到破绽打赢巨剑强敌",
            context_pattern="持巨剑的强敌 重甲骑士 挥砍",
            now_ts=base_ts,
        )
        woken = await self.mgr.poll_and_consume_open_thread(
            era_id="a17_novice",
            current_phenomenon="画面里又出现了持巨剑的强敌在挥砍",
            now_ts=base_ts + 7200.0,
        )
        self.assertIsNotNone(woken)
        assert woken is not None
        self.assertEqual(woken["status"], "resolved")
        self.assertIn("巨剑", woken["summary"])

    async def test_06_open_thread_anti_premature_ask(self) -> None:
        base_ts = 1_750_000_000.0
        await self.mgr.add_open_thread(
            era_id="a17_novice",
            summary="搭档昨晚被持巨剑的强敌卡关先去睡了",
            context_pattern="持巨剑的强敌",
            related_process_key="eldenring.exe",
            now_ts=base_ts,
        )
        # Only 5 minutes (300s) later -> must NOT trigger (min_age_seconds=1800).
        premature = await self.mgr.poll_and_consume_open_thread(
            era_id="a17_novice",
            current_process_key="eldenring.exe",
            current_phenomenon="持巨剑的强敌",
            is_first_wake_of_day=True,
            min_age_seconds=1800.0,
            now_ts=base_ts + 300.0,
        )
        self.assertIsNone(premature)
        self.assertEqual(len(self.mgr.list_open_threads(era_id="a17_novice", status="open")), 1)

    async def test_07_open_thread_atomic_consume_and_no_repeat(self) -> None:
        base_ts = 1_750_000_000.0
        await self.mgr.add_open_thread(
            era_id="a17_novice",
            summary="搭档昨晚被持巨剑的强敌卡关先去睡了",
            follow_up_angle="顺口问问今天有没有打过那个大剑强敌",
            context_pattern="持巨剑的强敌 挥砍",
            related_process_key="eldenring.exe",
            now_ts=base_ts,
        )

        # Next day (12 hours later): switches back to eldenring -> wakes once and resolves.
        next_day = base_ts + 12 * 3600.0
        woken = await self.mgr.poll_and_consume_open_thread(
            era_id="a17_novice",
            current_process_key="eldenring.exe",
            now_ts=next_day,
        )
        self.assertIsNotNone(woken)
        assert woken is not None
        self.assertEqual(woken["status"], "resolved")
        self.assertGreater(woken["resolved_ts"], 0.0)

        injection = self.mgr.build_open_thread_prompt_injection(woken)
        self.assertIn("跨天挂念钩子", injection)
        self.assertIn("持巨剑的强敌", injection)

        # Second switch to the same window must NEVER repeat the same thread.
        second = await self.mgr.poll_and_consume_open_thread(
            era_id="a17_novice",
            current_process_key="eldenring.exe",
            is_first_wake_of_day=True,
            now_ts=next_day + 60.0,
        )
        self.assertIsNone(second)

    async def test_08_open_thread_daily_quota_and_ttl_expiry(self) -> None:
        base_ts = 1_750_000_000.0
        await self.mgr.add_open_thread(
            era_id="a17_novice",
            summary="搭档说要把第三章文稿写完",
            related_process_key="word.exe",
            ttl_days=4.0,
            now_ts=base_ts,
        )
        await self.mgr.add_open_thread(
            era_id="a17_novice",
            summary="搭档昨晚挑战持巨剑的强敌卡关了",
            related_process_key="eldenring.exe",
            ttl_days=4.0,
            now_ts=base_ts,
        )
        await self.mgr.add_open_thread(
            era_id="a17_novice",
            summary="搭档说要练练长管火铳的准星",
            related_process_key="cs2.exe",
            ttl_days=4.0,
            now_ts=base_ts,
        )

        # Same day, max_daily_asks=2: first two succeed, third is blocked by daily quota.
        day1 = base_ts + 3600.0
        t1 = await self.mgr.poll_and_consume_open_thread(
            era_id="a17_novice",
            current_process_key="word.exe",
            max_daily_asks=2,
            now_ts=day1,
        )
        t2 = await self.mgr.poll_and_consume_open_thread(
            era_id="a17_novice",
            current_process_key="eldenring.exe",
            max_daily_asks=2,
            now_ts=day1 + 10.0,
        )
        t3 = await self.mgr.poll_and_consume_open_thread(
            era_id="a17_novice",
            current_process_key="cs2.exe",
            max_daily_asks=2,
            now_ts=day1 + 20.0,
        )
        self.assertIsNotNone(t1)
        self.assertIsNotNone(t2)
        self.assertIsNone(t3)

        # Fast-forward past ttl_days (5 days later): remaining thread expires automatically.
        day6 = base_ts + 5 * 86400.0
        t3_expired = await self.mgr.poll_and_consume_open_thread(
            era_id="a17_novice",
            current_process_key="cs2.exe",
            is_first_wake_of_day=True,
            max_daily_asks=2,
            now_ts=day6,
        )
        self.assertIsNone(t3_expired)
        expired_list = self.mgr.list_open_threads(era_id="a17_novice", status="expired")
        self.assertEqual(len(expired_list), 1)
        self.assertIn("火铳", expired_list[0]["summary"])

    async def test_09_open_thread_era_isolation(self) -> None:
        base_ts = 1_750_000_000.0
        await self.mgr.add_open_thread(
            era_id="a17_novice",
            summary="A17 时期搭档说要去采集噗尼珠",
            related_process_key="atelier.exe",
            now_ts=base_ts,
        )
        # Polling under a19_teacher must never see a17_novice threads.
        wrong_era = await self.mgr.poll_and_consume_open_thread(
            era_id="a19_teacher",
            current_process_key="atelier.exe",
            is_first_wake_of_day=True,
            now_ts=base_ts + 7200.0,
        )
        self.assertIsNone(wrong_era)

        # Polling under a17_novice wakes it normally.
        right_era = await self.mgr.poll_and_consume_open_thread(
            era_id="a17_novice",
            is_first_wake_of_day=True,
            now_ts=base_ts + 7200.0,
        )
        self.assertIsNotNone(right_era)
        assert right_era is not None
        self.assertEqual(right_era["era_id"], "a17_novice")

    async def test_10_slot_e_parser_fault_tolerance_and_crud(self) -> None:
        raw_payload = """
        Here is the archival summary:
        ```json
        {
          "concept_cards": [
            {
              "title": "发光符文石板",
              "phenomenon_pattern": "黑底上跳动着五彩符文",
              "sophie_analogy": "像在黑石板上刻画炼金阵法"
            },
            "malformed_entry_ignored",
            {"title": "缺少字段会被忽略"}
          ],
          "open_threads": [
            {
              "summary": "搭档明天要把第三章写完",
              "follow_up_angle": "问问第三章写得顺不顺利",
              "ttl_days": "3"
            },
            {"follow_up_angle": "没有summary会被忽略"}
          ]
        }
        ```
        """
        parsed = parse_slot_e_archival_payload(raw_payload)
        self.assertEqual(len(parsed["concept_cards"]), 1)
        self.assertEqual(len(parsed["open_threads"]), 1)
        self.assertEqual(parsed["open_threads"][0]["ttl_days"], 3.0)

        # Broken JSON never raises.
        broken = parse_slot_e_archival_payload("{not valid json")
        self.assertEqual(broken, {"concept_cards": [], "open_threads": []})

        # Concept card CRUD
        created = await self.mgr.upsert_concept_card(**parsed["concept_cards"][0])
        card_id = created["card"]["id"]
        updated = self.mgr.update_concept_card(card_id, title="五彩发光符文石板")
        self.assertIsNotNone(updated)
        assert updated is not None
        self.assertEqual(updated["title"], "五彩发光符文石板")
        self.assertTrue(self.mgr.delete_concept_card(card_id))
        self.assertEqual(len(self.mgr.list_concept_cards()), 0)

        # Open thread manual resolve
        th = await self.mgr.add_open_thread(era_id="a17_novice", **parsed["open_threads"][0])
        self.assertTrue(self.mgr.resolve_open_thread(th["id"]))
        self.assertEqual(len(self.mgr.list_open_threads(era_id="a17_novice", status="open")), 0)

    async def test_11_resolve_matching_threads_on_user_chat(self) -> None:
        base_ts = 1_750_000_000.0
        await self.mgr.add_open_thread(
            era_id="a17_novice",
            summary="搭档昨晚挑战持巨剑的强敌卡关了",
            context_pattern="持巨剑的强敌 挥砍",
            now_ts=base_ts,
        )
        resolved = await self.mgr.resolve_matching_threads_on_user_chat(
            era_id="a17_novice",
            user_text="苏菲！我刚刚终于把那个持巨剑的强敌打过了！",
            now_ts=base_ts + 3600.0,
        )
        self.assertEqual(len(resolved), 1)
        self.assertEqual(resolved[0]["status"], "resolved")
        self.assertEqual(len(self.mgr.list_open_threads(era_id="a17_novice", status="open")), 0)


if __name__ == "__main__":
    unittest.main()
