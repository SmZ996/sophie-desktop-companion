"""Offline unit tests for Stage 4 motion schema and validation pipeline."""

from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
import unittest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from tools import motion_builder as mb


def _base_clip(tracks: dict, *, duration: float = 2.0, loop: bool = False, optional_ext: list[str] | None = None) -> dict:
    return {
        "motion_id": "test_clip",
        "version": "1.0",
        "target_form": "full",
        "duration": duration,
        "loop": loop,
        "priority": "ambient",
        "blend_in": 0.2,
        "blend_out": 0.2,
        "lipsync_override_mouth": True,
        "optional_ext_channels": optional_ext or [],
        "tracks": tracks,
    }


class TestStage4MotionSchema(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.schema_path = PROJECT_ROOT / "schemas" / "sophie_rig_schema.json"
        cls.schema = mb.load_schema(cls.schema_path)

    def test_01_schema_structure_integrity(self) -> None:
        self.assertEqual(self.schema.get("schema_version"), "1.0.0")
        for key in (
            "kinematic_channels",
            "expression_channels",
            "posture_and_gesture_channels",
            "decal_channels",
            "mutex_rules",
            "modular_extension_protocol",
        ):
            self.assertIn(key, self.schema)
        self.assertIn("headYaw", self.schema["kinematic_channels"])
        self.assertIn("viewZoomMul", self.schema["kinematic_channels"])
        self.assertIn("irisScale", self.schema["expression_channels"])
        self.assertIn("mouthShape", self.schema["expression_channels"])
        self.assertIn("musicNote", self.schema["decal_channels"])
        self.assertIn("alchemyBulb", self.schema["decal_channels"])

    def test_02_cubic_bezier_solver_precision(self) -> None:
        self.assertEqual(mb.cubic_bezier_ease(0.0, 0.42, 0.0, 0.58, 1.0), 0.0)
        self.assertEqual(mb.cubic_bezier_ease(1.0, 0.42, 0.0, 0.58, 1.0), 1.0)
        self.assertAlmostEqual(mb.cubic_bezier_ease(0.37, 0.0, 0.0, 1.0, 1.0), 0.37, places=5)
        mid = mb.cubic_bezier_ease(0.5, *mb.EASING_PRESETS["easeInOut"])
        self.assertAlmostEqual(mid, 0.5, places=4)
        overshoot_vals = [
            mb.cubic_bezier_ease(i / 20.0, *mb.EASING_PRESETS["easeOutBack"])
            for i in range(1, 20)
        ]
        self.assertTrue(max(overshoot_vals) > 1.0, "easeOutBack must overshoot above 1.0")

    def test_03_builtin_presets_all_valid(self) -> None:
        presets = mb.build_builtin_motion_presets()
        self.assertEqual(
            set(presets.keys()),
            {
                "idle_book_ponder_eureka",
                "late_night_drowsy_nod",
                "cursor_curious_peek",
                "gentle_beat_sway",
            },
        )
        for name, clip in presets.items():
            with self.subTest(preset=name):
                report = mb.validate_motion_clip(clip, self.schema)
                self.assertTrue(report.ok, msg=f"{name} failed: {report.errors}")
                self.assertEqual(report.errors, [])
                self.assertGreater(report.sampled_frames, 0)

    def test_04_bezier_overshoot_bounds_violation(self) -> None:
        clip = _base_clip(
            {
                "irisScale": [
                    {"t": 0.0, "v": 0.8, "ease": "easeOutBack"},
                    {"t": 1.5, "v": 1.20, "ease": "linear"},
                ]
            },
            duration=1.5,
        )
        report = mb.validate_motion_clip(clip, self.schema)
        self.assertFalse(report.ok)
        self.assertTrue(any("bounds violation on 'irisScale'" in e for e in report.errors), report.errors)

    def test_05_velocity_limit_teleport_rejected(self) -> None:
        clip = _base_clip(
            {
                "headYaw": [
                    {"t": 0.0, "v": -1.0, "ease": "linear"},
                    {"t": 0.02, "v": 1.0, "ease": "linear"},
                    {"t": 1.0, "v": 1.0, "ease": "linear"},
                ]
            },
            duration=1.0,
        )
        report = mb.validate_motion_clip(clip, self.schema)
        self.assertFalse(report.ok)
        self.assertTrue(any("velocity violation on 'headYaw'" in e for e in report.errors), report.errors)

    def test_06_eyelid_mutex_rejected(self) -> None:
        clip = _base_clip(
            {
                "happyL": [
                    {"t": 0.0, "v": 0.9, "ease": "linear"},
                    {"t": 1.0, "v": 0.9, "ease": "linear"},
                ],
                "calmLid": [
                    {"t": 0.0, "v": 0.8, "ease": "linear"},
                    {"t": 1.0, "v": 0.8, "ease": "linear"},
                ],
            },
            duration=1.0,
        )
        report = mb.validate_motion_clip(clip, self.schema)
        self.assertFalse(report.ok)
        self.assertTrue(any("eyelid_state_mutex" in e for e in report.errors), report.errors)

    def test_07_zoom_horizontal_offset_mutex_rejected(self) -> None:
        clip = _base_clip(
            {
                "viewZoomMul": [
                    {"t": 0.0, "v": 1.24, "ease": "linear"},
                    {"t": 1.0, "v": 1.24, "ease": "linear"},
                ],
                "hipShiftX": [
                    {"t": 0.0, "v": 35.0, "ease": "linear"},
                    {"t": 1.0, "v": 35.0, "ease": "linear"},
                ],
                "viewOffsetX": [
                    {"t": 0.0, "v": 30.0, "ease": "linear"},
                    {"t": 1.0, "v": 30.0, "ease": "linear"},
                ],
            },
            duration=1.0,
        )
        report = mb.validate_motion_clip(clip, self.schema)
        self.assertFalse(report.ok)
        self.assertTrue(any("zoom_offset_bounds" in e for e in report.errors), report.errors)

    def test_08_gesture_posture_mismatch_rejected(self) -> None:
        clip = _base_clip(
            {
                "posture": [
                    {"t": 0.0, "v": "idle"},
                    {"t": 1.0, "v": "idle"},
                ],
                "transientGesture": [
                    {"t": 0.0, "v": "staff_flourish"},
                    {"t": 1.0, "v": "staff_flourish"},
                ],
            },
            duration=1.0,
        )
        report = mb.validate_motion_clip(clip, self.schema)
        self.assertFalse(report.ok)
        self.assertTrue(any("gesture_posture_dependency" in e for e in report.errors), report.errors)

    def test_09_loop_closure_mismatch_rejected(self) -> None:
        clip = _base_clip(
            {
                "hipShiftX": [
                    {"t": 0.0, "v": 0.0, "ease": "easeInOut"},
                    {"t": 2.0, "v": 18.0, "ease": "easeInOut"},
                ]
            },
            duration=2.0,
            loop=True,
        )
        report = mb.validate_motion_clip(clip, self.schema)
        self.assertFalse(report.ok)
        self.assertTrue(any("loop closure mismatch on 'hipShiftX'" in e for e in report.errors), report.errors)

    def test_10_ext_channel_protocol_and_fallback(self) -> None:
        extra = {
            "ext.part.hair_ring_right.rot": {
                "min": -0.5,
                "max": 0.5,
                "default": 0.0,
                "max_velocity": 4.0,
            }
        }
        good_clip = _base_clip(
            {
                "ext.part.hair_ring_right.rot": [
                    {"t": 0.0, "v": 0.0, "ease": "easeInOut"},
                    {"t": 1.0, "v": 0.35, "ease": "easeInOut"},
                    {"t": 2.0, "v": 0.0, "ease": "easeInOut"},
                ]
            },
            duration=2.0,
            optional_ext=["ext.part.hair_ring_right.rot"],
        )
        r_good = mb.validate_motion_clip(good_clip, self.schema, skin_extra_channels=extra)
        self.assertTrue(r_good.ok, r_good.errors)

        r_fallback = mb.validate_motion_clip(good_clip, self.schema, skin_extra_channels=None)
        self.assertTrue(r_fallback.ok, r_fallback.errors)
        self.assertTrue(any("hair_ring_right" in w for w in r_fallback.warnings), r_fallback.warnings)

        bad_clip = _base_clip(
            {
                "ext.part.hair_ring_right.rot": [
                    {"t": 0.0, "v": 0.0, "ease": "linear"},
                    {"t": 1.0, "v": 0.9, "ease": "linear"},
                ]
            },
            duration=1.0,
            optional_ext=["ext.part.hair_ring_right.rot"],
        )
        r_bad = mb.validate_motion_clip(bad_clip, self.schema, skin_extra_channels=extra)
        self.assertFalse(r_bad.ok)
        self.assertTrue(any("bounds violation on 'ext.part.hair_ring_right.rot'" in e for e in r_bad.errors), r_bad.errors)

    def test_11_cli_dump_and_validate_in_temp_dir(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "presets"
            rc_dump = mb.main(["--dump-presets", str(out_dir)])
            self.assertEqual(rc_dump, 0)
            exported = list(out_dir.glob("*.motion.json"))
            self.assertEqual(len(exported), 4)
            rc_val = mb.main(["--validate", str(out_dir)])
            self.assertEqual(rc_val, 0)


if __name__ == "__main__":
    unittest.main()
