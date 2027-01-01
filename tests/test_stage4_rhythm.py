# -*- coding: utf-8 -*-
"""Offline deterministic tests for Stage 4 implicit rhythm spectrum engine."""

from __future__ import annotations

from array import array
import math
from pathlib import Path
import sys
import tempfile
import unittest

_PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from companion_core.rhythm_spectrum import RhythmDecision, RhythmSpectrumEngine
from companion_core.storage import CompanionDatabase


class TestStage4RhythmSpectrum(unittest.TestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmpdir.name) / "rhythm_test.db"
        self.db = CompanionDatabase(self.db_path)
        self.engine = RhythmSpectrumEngine(self.db)
        self._ts = 1000.0

    def tearDown(self) -> None:
        self.db.close()
        self._tmpdir.cleanup()

    def _ingest_code_flow(self, *, count: int = 31, step: float = 2.0) -> float:
        t = self._ts
        for index in range(count):
            self.engine.ingest_telemetry(
                process_name="Code.exe",
                window_title="main.py",
                idle_seconds=0.4,
                now_ts=t + index * step,
            )
        return t + (count - 1) * step

    def test_01_deep_focus_flow_and_typing_guard_auto_release(self) -> None:
        end = self._ingest_code_flow()
        decision = self.engine.evaluate_rhythm("code.exe", now_ts=end)

        self.assertIsInstance(decision, RhythmDecision)
        self.assertEqual(decision.process_key, "code")
        self.assertEqual(decision.domain_bucket, "deep_work")
        self.assertEqual(decision.focus_band, "deep_focus")
        self.assertEqual(decision.recommended_posture, "book")
        self.assertGreater(decision.cooldown_multiplier, 1.5)
        self.assertTrue(decision.suppress_proactive)
        self.assertGreater(decision.confidence, 0.9)

        self.engine.ingest_telemetry(
            process_name="code.exe",
            window_title="main.py",
            idle_seconds=4.0,
            now_ts=end + 2.0,
        )
        released = self.engine.evaluate_rhythm("code.exe", now_ts=end + 2.0)
        self.assertFalse(released.suppress_proactive)
        self.assertEqual(released.focus_band, "deep_focus")
        self.assertEqual(released.recommended_posture, "book")
        self.assertEqual(released.effective_cooldown_sec, 180.0 * released.cooldown_multiplier)

    def test_02_casual_browsing_uses_behind_posture_and_short_multiplier(self) -> None:
        t = self._ts
        for index in range(30):
            self.engine.ingest_telemetry(
                process_name="chrome.exe",
                window_title="Documentation",
                idle_seconds=7.0,
                now_ts=t + index * 2.0,
            )
        decision = self.engine.evaluate_rhythm(
            "chrome.exe", base_cooldown_sec=180.0, now_ts=t + 58.0
        )

        self.assertEqual(decision.domain_bucket, "browsing")
        self.assertEqual(decision.focus_band, "casual_browse")
        self.assertEqual(decision.recommended_posture, "behind")
        self.assertLess(decision.cooldown_multiplier, 1.1)
        self.assertFalse(decision.suppress_proactive)
        self.assertAlmostEqual(decision.receptivity_score, 0.55, places=9)

    def test_03_stop_feedback_rapidly_lowers_receptivity_and_extends_cooldown(self) -> None:
        end = self._ingest_code_flow()
        baseline = self.engine.evaluate_rhythm("code.exe", now_ts=end)
        self.assertAlmostEqual(baseline.receptivity_score, 0.55, places=9)

        first = self.engine.record_feedback(
            "code.exe", "user_clicked_stop", now_ts=end + 0.1
        )
        second = self.engine.record_feedback(
            "code.exe", "user_clicked_stop", now_ts=end + 0.2
        )
        after = self.engine.evaluate_rhythm("code.exe", now_ts=end + 0.2)

        self.assertLess(first["receptivity_ewma"], 0.36)
        self.assertLess(second["receptivity_ewma"], 0.24)
        self.assertEqual(second["negative_count"], 2)
        self.assertEqual(second["positive_count"], 0)
        self.assertLess(after.receptivity_score, 0.40)
        self.assertGreater(after.cooldown_multiplier, baseline.cooldown_multiplier + 0.2)
        self.assertLessEqual(after.cooldown_multiplier, 3.0)

    def test_04_positive_feedback_shortens_cooldown_with_hard_floor(self) -> None:
        end = self._ingest_code_flow()
        baseline = self.engine.evaluate_rhythm("code.exe", now_ts=end)

        now = end + 0.1
        for _ in range(10):
            result = self.engine.record_feedback(
                "code.exe", "user_replied", now_ts=now
            )
            now += 0.01
        for _ in range(5):
            result = self.engine.record_feedback(
                "code.exe", "user_initiated_chat", now_ts=now
            )
            now += 0.01
        after = self.engine.evaluate_rhythm("code.exe", now_ts=now)

        self.assertGreater(result["receptivity_ewma"], 0.9)
        self.assertGreater(after.receptivity_score, 0.75)
        self.assertLess(after.cooldown_multiplier, baseline.cooldown_multiplier)
        self.assertGreaterEqual(after.cooldown_multiplier, 0.65)
        self.assertEqual(result["positive_count"], 15)
        self.assertEqual(result["negative_count"], 0)

    def test_05_muted_and_off_tiers_override_history(self) -> None:
        end = self._ingest_code_flow()
        now = end + 0.1
        for _ in range(12):
            self.engine.record_feedback("code.exe", "user_replied", now_ts=now)
            now += 0.01

        for tier in ("muted", "off", "MUTED"):
            decision = self.engine.evaluate_rhythm(
                "code.exe", user_frequency_tier=tier, now_ts=now
            )
            self.assertTrue(decision.suppress_proactive)
            self.assertTrue(math.isinf(decision.effective_cooldown_sec))
            self.assertGreaterEqual(decision.cooldown_multiplier, 0.65)
            self.assertLessEqual(decision.cooldown_multiplier, 3.0)
            self.assertIn(decision.recommended_posture, {"book", "flask", "behind", "idle"})

    def test_06_domain_prior_and_vector_neighbour_transfer_to_new_apps(self) -> None:
        t = self._ts
        self.engine.ingest_telemetry(
            process_name="pycharm.exe",
            window_title="project",
            idle_seconds=0.4,
            scene_vector=array("f", [1.0, 0.0, 0.0]),
            vector_namespace="bge-m3:test",
            now_ts=t,
        )
        for offset in range(3):
            self.engine.record_feedback(
                "pycharm.exe", "user_clicked_stop", now_ts=t + 1.0 + offset
            )

        self.engine.ingest_telemetry(
            process_name="cursor.exe",
            window_title="main.py",
            idle_seconds=4.0,
            now_ts=t + 10.0,
        )
        same_domain = self.engine.evaluate_rhythm("cursor.exe", now_ts=t + 10.0)
        self.assertEqual(same_domain.domain_bucket, "deep_work")
        self.assertLess(same_domain.receptivity_score, 0.55)
        self.assertGreater(same_domain.cooldown_multiplier, 0.88)

        vector_result = self.engine.ingest_telemetry(
            process_name="my_custom_editor.exe",
            window_title="notes",
            idle_seconds=4.0,
            scene_vector=array("f", [1.0, 0.0, 0.0]),
            vector_namespace="bge-m3:test",
            now_ts=t + 20.0,
        )
        self.assertEqual(vector_result["domain_bucket"], "deep_work")
        self.assertEqual(vector_result["inherited_from"], "pycharm")
        self.assertEqual(vector_result["vector_namespace"], "bge-m3:test")
        self.assertTrue(vector_result["has_vector"])
        self.assertGreaterEqual(vector_result["vector_similarity"], 0.999)

        vector_decision = self.engine.evaluate_rhythm(
            "my_custom_editor.exe", now_ts=t + 20.0
        )
        self.assertEqual(vector_decision.domain_bucket, "deep_work")
        self.assertLess(vector_decision.receptivity_score, 0.55)

        # Namespace mismatch must not borrow the pycharm profile.
        mismatch = self.engine.ingest_telemetry(
            process_name="another_unknown.exe",
            idle_seconds=4.0,
            scene_vector=array("f", [1.0, 0.0, 0.0]),
            vector_namespace="other-namespace",
            now_ts=t + 30.0,
        )
        self.assertEqual(mismatch["domain_bucket"], "general")
        self.assertEqual(mismatch["inherited_from"], "")

        # No vector at all remains a normal, zero-network path.
        no_vector = self.engine.evaluate_rhythm("plain_unknown.exe", now_ts=t + 30.0)
        self.assertEqual(no_vector.domain_bucket, "general")
        self.assertEqual(no_vector.receptivity_score, 0.55)

    def test_07_sqlite_persistence_restart_and_resets(self) -> None:
        t = self._ts
        self.engine.ingest_telemetry(
            process_name="Code.exe",
            window_title="persist.py",
            idle_seconds=0.4,
            now_ts=t,
        )
        for offset in range(3):
            self.engine.record_feedback(
                "code.exe", "user_clicked_stop", now_ts=t + 1.0 + offset
            )
        before = self.engine.get_spectrum_snapshot()
        stored_value = before["top_app_profiles"][0]["receptivity_ewma"]
        self.assertLess(stored_value, 0.2)

        self.db.close()
        self.db = CompanionDatabase(self.db_path)
        self.engine = RhythmSpectrumEngine(self.db)
        after_restart = self.engine.get_spectrum_snapshot()
        self.assertEqual(len(after_restart["top_app_profiles"]), 1)
        self.assertEqual(
            after_restart["top_app_profiles"][0]["process_key"], "code"
        )
        self.assertAlmostEqual(
            after_restart["top_app_profiles"][0]["receptivity_ewma"],
            stored_value,
            places=12,
        )
        self.assertAlmostEqual(
            after_restart["domain_priors"][0]["receptivity_ewma"],
            stored_value,
            places=12,
        )

        removed_one = self.engine.reset_spectrum("Code.exe")
        self.assertEqual(removed_one, 1)
        reset_one = self.engine.evaluate_rhythm("code.exe", now_ts=t + 10.0)
        self.assertAlmostEqual(reset_one.receptivity_score, 0.55, places=12)
        self.assertEqual(reset_one.confidence, 0.0)
        self.assertEqual(self.engine.get_spectrum_snapshot()["app_profiles"], [])
        self.assertEqual(self.engine.get_spectrum_snapshot()["domain_priors"], [])

        self.engine.ingest_telemetry(
            process_name="pycharm.exe", idle_seconds=0.4, now_ts=t + 20.0
        )
        self.engine.ingest_telemetry(
            process_name="chrome.exe", idle_seconds=4.0, now_ts=t + 22.0
        )
        self.engine.record_feedback("pycharm.exe", "user_replied", now_ts=t + 23.0)
        self.engine.record_feedback("chrome.exe", "user_clicked_stop", now_ts=t + 24.0)
        self.assertEqual(self.engine.get_spectrum_snapshot()["telemetry_window_seconds"], 120.0)

        removed_all = self.engine.reset_spectrum()
        self.assertEqual(removed_all, 2)
        neutral_a = self.engine.evaluate_rhythm("pycharm.exe", now_ts=t + 25.0)
        neutral_b = self.engine.evaluate_rhythm("chrome.exe", now_ts=t + 25.0)
        self.assertAlmostEqual(neutral_a.receptivity_score, 0.55, places=12)
        self.assertAlmostEqual(neutral_b.receptivity_score, 0.55, places=12)
        final_snapshot = self.engine.get_spectrum_snapshot()
        self.assertEqual(final_snapshot["top_app_profiles"], [])
        self.assertEqual(final_snapshot["domain_priors"], [])
        self.assertEqual(final_snapshot["active_window"]["process_key"], "")

    def test_08_invalid_feedback_kind_raises_value_error(self) -> None:
        with self.assertRaises(ValueError):
            self.engine.record_feedback("code.exe", "not_a_feedback_kind")
        snapshot = self.engine.get_spectrum_snapshot()
        self.assertEqual(snapshot["top_app_profiles"], [])

    def test_09_light_focus_passive_media_and_away_idle_bands(self) -> None:
        t = self._ts
        work_ticks = [1.0, 0.35] * 10
        for index, idle in enumerate([0.4, 7.0] * 10):
            self.engine.ingest_telemetry(
                process_name="windsurf.exe",
                idle_seconds=idle,
                now_ts=t + index * 2.0,
            )
        light = self.engine.evaluate_rhythm("windsurf.exe", now_ts=t + 38.0)
        self.assertEqual(light.focus_band, "light_work")
        self.assertEqual(light.recommended_posture, "flask")
        self.assertGreaterEqual(light.receptivity_score, 0.0)
        self.assertLessEqual(light.receptivity_score, 1.0)

        self.engine.ingest_telemetry(
            process_name="vlc.exe",
            window_title="video",
            idle_seconds=12.0,
            now_ts=t + 50.0,
        )
        passive = self.engine.evaluate_rhythm("vlc.exe", now_ts=t + 50.0)
        self.assertEqual(passive.domain_bucket, "media")
        self.assertEqual(passive.focus_band, "passive_media")
        self.assertEqual(passive.recommended_posture, "idle")

        self.engine.ingest_telemetry(
            process_name="notepad.exe",
            idle_seconds=0.4,
            now_ts=t + 100.0,
        )
        away = self.engine.evaluate_rhythm("notepad.exe", now_ts=t + 401.0)
        self.assertEqual(away.focus_band, "away_idle")
        self.assertEqual(away.recommended_posture, "idle")
        self.assertFalse(away.suppress_proactive)
        self.assertGreater(away.recommended_posture in {"book", "flask", "behind", "idle"}, 0)

    def test_10_typing_burst_key_rate_and_deterministic_classifier(self) -> None:
        t = self._ts
        burst = self.engine.ingest_telemetry(
            process_name="Code.exe",
            idle_seconds=0.4,
            key_events_delta=8,
            now_ts=t,
        )
        self.assertTrue(burst["typing_burst"])
        self.assertEqual(burst["domain_bucket"], "deep_work")

        not_burst = self.engine.ingest_telemetry(
            process_name="Code.exe",
            idle_seconds=0.4,
            key_events_delta=2,
            now_ts=t + 2.0,
        )
        self.assertFalse(not_burst["typing_burst"])

        self.assertEqual(
            self.engine.classify_domain_bucket("Photoshop.exe", "", True),
            "deep_work",
        )
        self.assertEqual(
            self.engine.classify_domain_bucket("WINWORD.EXE", "chapter.docx", True),
            "writing",
        )
        self.assertEqual(
            self.engine.classify_domain_bucket(
                "chrome.exe", "YouTube - video", False, activity_density=0.05
            ),
            "media",
        )
        self.assertEqual(
            self.engine.classify_domain_bucket("chrome.exe", "YouTube - video", False, activity_density=0.5),
            "browsing",
        )
        self.assertEqual(
            self.engine.classify_domain_bucket("unknown_game.exe", "", True),
            "gaming",
        )

    def test_11_snapshot_contains_window_domains_top_profiles_and_honours_limit(self) -> None:
        t = self._ts
        end = self._ingest_code_flow()
        self.engine.record_feedback("code.exe", "user_replied", now_ts=end + 1.0)
        self.engine.ingest_telemetry(
            process_name="chrome.exe",
            idle_seconds=4.0,
            now_ts=end + 2.0,
        )
        self.engine.record_feedback("chrome.exe", "proactive_ignored", now_ts=end + 3.0)

        snapshot = self.engine.get_spectrum_snapshot(limit=1)
        self.assertEqual(set(snapshot["active_window"]), set(snapshot["window"]))
        self.assertEqual(snapshot["active_window"]["process_key"], "chrome")
        self.assertIn("recent_density", snapshot["active_window"])
        self.assertEqual(len(snapshot["top_app_profiles"]), 1)
        self.assertEqual(len(snapshot["app_profiles"]), 1)
        self.assertGreaterEqual(len(snapshot["domain_priors"]), 1)
        self.assertEqual(snapshot["telemetry_window_seconds"], 120.0)
        self.assertEqual(snapshot["density_window_seconds"], 60.0)

        full = self.engine.get_spectrum_snapshot(limit=30)
        self.assertEqual(len(full["top_app_profiles"]), 2)
        keys = {item["process_key"] for item in full["top_app_profiles"]}
        self.assertEqual(keys, {"code", "chrome"})
        for profile in full["top_app_profiles"]:
            self.assertNotIn("centroid_blob", profile)
            self.assertIn("has_vector", profile)

    def test_12_schema_tables_and_confidence_follow_sample_count(self) -> None:
        with self.db._lock:
            conn = self.db.ensure_open()
            app_columns = {
                row["name"]
                for row in conn.execute("PRAGMA table_info(rhythm_app_profiles)").fetchall()
            }
            domain_columns = {
                row["name"]
                for row in conn.execute("PRAGMA table_info(rhythm_domain_priors)").fetchall()
            }
        self.assertEqual(
            app_columns,
            {
                "process_key",
                "domain_bucket",
                "ewma_activity_density",
                "receptivity_ewma",
                "sample_count",
                "feedback_count",
                "positive_count",
                "negative_count",
                "vector_namespace",
                "centroid_blob",
                "updated_ts",
            },
        )
        self.assertEqual(
            domain_columns,
            {"domain_bucket", "receptivity_ewma", "feedback_count", "updated_ts"},
        )

        t = self._ts
        self.engine.ingest_telemetry(
            process_name="cursor.exe", idle_seconds=0.4, now_ts=t
        )
        one = self.engine.evaluate_rhythm("cursor.exe", now_ts=t)
        self.assertAlmostEqual(one.confidence, 1.0 - math.exp(-1.0 / 8.0), places=12)
        for index in range(1, 15):
            self.engine.ingest_telemetry(
                process_name="cursor.exe",
                idle_seconds=0.4,
                now_ts=t + index * 2.0,
            )
        fifteen = self.engine.evaluate_rhythm("cursor.exe", now_ts=t + 28.0)
        self.assertGreater(fifteen.confidence, one.confidence)
        self.assertLess(fifteen.confidence, 1.0)


if __name__ == "__main__":
    unittest.main()
