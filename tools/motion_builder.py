"""Pure-stdlib motion curve evaluator, validator, and preset builder for Sophie 2.5D."""

from __future__ import annotations

import argparse
from dataclasses import dataclass, field
import json
import math
from pathlib import Path
import re
import sys
from typing import Any

SAMPLE_HZ = 60.0
SAMPLE_DT = 1.0 / SAMPLE_HZ
LOOP_EPSILON = 1e-3

EASING_PRESETS: dict[str, tuple[float, float, float, float]] = {
    "linear": (0.0, 0.0, 1.0, 1.0),
    "easeIn": (0.42, 0.0, 1.0, 1.0),
    "easeOut": (0.0, 0.0, 0.58, 1.0),
    "easeInOut": (0.42, 0.0, 0.58, 1.0),
    "easeOutBack": (0.34, 1.56, 0.64, 1.0),
}

REQUIRED_CLIP_FIELDS = (
    "motion_id",
    "version",
    "target_form",
    "duration",
    "loop",
    "priority",
    "tracks",
)
VALID_TARGET_FORMS = {"full", "chibi", "both"}
VALID_PRIORITIES = {"idle", "ambient", "reaction", "override"}


@dataclass
class ValidationReport:
    ok: bool
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    sampled_frames: int = 0


def load_schema(schema_path: Path | str | None = None) -> dict[str, Any]:
    if schema_path is None:
        schema_path = Path(__file__).resolve().parent.parent / "schemas" / "sophie_rig_schema.json"
    with Path(schema_path).open("r", encoding="utf-8") as f:
        return json.load(f)


def _build_channel_map(
    schema: dict[str, Any],
    skin_extra_channels: dict[str, dict[str, Any]] | None = None,
) -> dict[str, dict[str, Any]]:
    channels: dict[str, dict[str, Any]] = {}
    for section in (
        "kinematic_channels",
        "expression_channels",
        "posture_and_gesture_channels",
        "decal_channels",
    ):
        for name, spec in schema.get(section, {}).items():
            channels[name] = dict(spec)
    if skin_extra_channels:
        for name, spec in skin_extra_channels.items():
            entry = dict(spec)
            entry.setdefault("type", "float")
            channels[name] = entry
    return channels


def _cubic_bezier_coord(s: float, p1: float, p2: float) -> float:
    inv = 1.0 - s
    return 3.0 * inv * inv * s * p1 + 3.0 * inv * s * s * p2 + s * s * s


def _cubic_bezier_deriv(s: float, p1: float, p2: float) -> float:
    inv = 1.0 - s
    return 3.0 * inv * inv * p1 + 6.0 * inv * s * (p2 - p1) + 3.0 * s * s * (1.0 - p2)


def cubic_bezier_ease(u: float, x1: float, y1: float, x2: float, y2: float) -> float:
    """Evaluate a cubic bezier easing curve at normalized progress u in [0, 1]."""
    if u <= 0.0:
        return 0.0
    if u >= 1.0:
        return 1.0
    if x1 == y1 and x2 == y2:
        return u

    s = u
    for _ in range(8):
        x = _cubic_bezier_coord(s, x1, x2) - u
        if abs(x) < 1e-7:
            return _cubic_bezier_coord(s, y1, y2)
        dx = _cubic_bezier_deriv(s, x1, x2)
        if abs(dx) < 1e-7:
            break
        s -= x / dx
        if s < 0.0 or s > 1.0:
            break

    lo, hi = 0.0, 1.0
    s = max(0.0, min(1.0, u))
    for _ in range(40):
        x = _cubic_bezier_coord(s, x1, x2)
        if abs(x - u) < 1e-7:
            break
        if x < u:
            lo = s
        else:
            hi = s
        s = 0.5 * (lo + hi)
    return _cubic_bezier_coord(s, y1, y2)


def _apply_ease(u: float, ease: Any) -> float:
    if ease == "step":
        return 1.0 if u >= 1.0 else 0.0
    if isinstance(ease, str):
        p = EASING_PRESETS.get(ease, EASING_PRESETS["linear"])
        return cubic_bezier_ease(u, *p)
    if isinstance(ease, (list, tuple)) and len(ease) == 4:
        return cubic_bezier_ease(u, float(ease[0]), float(ease[1]), float(ease[2]), float(ease[3]))
    return u


def _evaluate_track_at(
    keyframes: list[dict[str, Any]],
    t: float,
    spec: dict[str, Any],
) -> Any:
    if not keyframes:
        return spec.get("default")
    ch_type = spec.get("type", "float")
    if t <= float(keyframes[0]["t"]):
        return keyframes[0]["v"]
    if t >= float(keyframes[-1]["t"]):
        return keyframes[-1]["v"]

    for i in range(len(keyframes) - 1):
        k0 = keyframes[i]
        k1 = keyframes[i + 1]
        t0 = float(k0["t"])
        t1 = float(k1["t"])
        if t0 <= t <= t1:
            if ch_type == "enum":
                return k1["v"] if t >= t1 else k0["v"]
            span = t1 - t0
            if span <= 0.0:
                return k1["v"]
            u = (t - t0) / span
            eased = _apply_ease(u, k0.get("ease", "linear"))
            v0 = float(k0["v"])
            v1 = float(k1["v"])
            return v0 + (v1 - v0) * eased
    return keyframes[-1]["v"]


def _is_step_segment(keyframes: list[dict[str, Any]], t: float) -> bool:
    for i in range(len(keyframes) - 1):
        t0 = float(keyframes[i]["t"])
        t1 = float(keyframes[i + 1]["t"])
        if t0 <= t <= t1:
            return keyframes[i].get("ease") == "step"
    return False


def evaluate_motion_at(
    clip: dict[str, Any],
    t: float,
    schema: dict[str, Any],
    *,
    skin_extra_channels: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Return interpolated snapshot of all defined channels at time t."""
    channels = _build_channel_map(schema, skin_extra_channels)
    tracks = clip.get("tracks", {})
    duration = float(clip.get("duration", 0.0))
    clamped_t = max(0.0, min(duration, float(t))) if duration > 0.0 else 0.0

    snapshot: dict[str, Any] = {}
    for ch_name, spec in channels.items():
        if ch_name in tracks and tracks[ch_name]:
            snapshot[ch_name] = _evaluate_track_at(tracks[ch_name], clamped_t, spec)
        else:
            snapshot[ch_name] = spec.get("default")
    return snapshot


def _compile_ext_patterns(schema: dict[str, Any]) -> list[re.Pattern[str]]:
    ext_cfg = schema.get("modular_extension_protocol", {})
    return [re.compile(p) for p in ext_cfg.get("patterns", [])]


def validate_motion_clip(
    clip: dict[str, Any],
    schema: dict[str, Any],
    *,
    skin_extra_channels: dict[str, dict[str, Any]] | None = None,
) -> ValidationReport:
    """Validate a motion clip against the Sophie rig schema with 6 strict checks."""
    errors: list[str] = []
    warnings: list[str] = []

    if not isinstance(clip, dict):
        return ValidationReport(ok=False, errors=["clip must be a dict"], warnings=[], sampled_frames=0)

    # 1. Structure & metadata
    for field_name in REQUIRED_CLIP_FIELDS:
        if field_name not in clip:
            errors.append(f"missing required field: {field_name}")
    if errors:
        return ValidationReport(ok=False, errors=errors, warnings=warnings, sampled_frames=0)

    duration = clip.get("duration")
    if not isinstance(duration, (int, float)) or duration <= 0.0 or duration > 60.0:
        errors.append(f"invalid duration: {duration} (must be in (0, 60])")
        return ValidationReport(ok=False, errors=errors, warnings=warnings, sampled_frames=0)
    duration = float(duration)

    if clip.get("target_form") not in VALID_TARGET_FORMS:
        errors.append(f"invalid target_form: {clip.get('target_form')}")
    if clip.get("priority") not in VALID_PRIORITIES:
        errors.append(f"invalid priority: {clip.get('priority')}")
    if not isinstance(clip.get("loop"), bool):
        errors.append("field 'loop' must be a bool")

    tracks = clip.get("tracks")
    if not isinstance(tracks, dict):
        errors.append("field 'tracks' must be a dict")
        return ValidationReport(ok=False, errors=errors, warnings=warnings, sampled_frames=0)

    channels = _build_channel_map(schema, skin_extra_channels)
    ext_patterns = _compile_ext_patterns(schema)
    optional_ext = set(clip.get("optional_ext_channels", []) or [])
    ext_prefix = schema.get("modular_extension_protocol", {}).get("prefix", "ext.")

    # 2. Channel validity & ext.* protocol + keyframe monotonicity
    active_tracks: dict[str, list[dict[str, Any]]] = {}
    for ch_name, kfs in tracks.items():
        if ch_name not in channels:
            if ch_name.startswith(ext_prefix):
                if not any(p.match(ch_name) for p in ext_patterns):
                    errors.append(f"invalid ext channel name: {ch_name}")
                    continue
                if ch_name in optional_ext:
                    warnings.append(f"optional ext channel ignored on current skin: {ch_name}")
                    continue
                errors.append(f"undeclared ext channel not in skin_extra_channels or optional_ext_channels: {ch_name}")
                continue
            errors.append(f"unknown channel: {ch_name}")
            continue

        if not isinstance(kfs, list) or not kfs:
            errors.append(f"track '{ch_name}' must be a non-empty list of keyframes")
            continue

        spec = channels[ch_name]
        ch_type = spec.get("type", "float")
        prev_t = -math.inf
        valid_track = True
        for idx, kf in enumerate(kfs):
            if not isinstance(kf, dict) or "t" not in kf or "v" not in kf:
                errors.append(f"track '{ch_name}' keyframe[{idx}] missing 't' or 'v'")
                valid_track = False
                break
            kt = kf["t"]
            if not isinstance(kt, (int, float)) or not math.isfinite(kt):
                errors.append(f"track '{ch_name}' keyframe[{idx}] invalid timestamp: {kt}")
                valid_track = False
                break
            kt = float(kt)
            if kt < 0.0 or kt > duration + 1e-9:
                errors.append(f"track '{ch_name}' keyframe[{idx}] t={kt:.3f} out of [0, {duration:.3f}]")
                valid_track = False
                break
            if kt <= prev_t:
                errors.append(f"track '{ch_name}' keyframe[{idx}] t={kt:.3f} is not strictly increasing (prev={prev_t:.3f})")
                valid_track = False
                break
            prev_t = kt

            kv = kf["v"]
            if ch_type == "enum":
                allowed = spec.get("enum", [])
                if kv not in allowed:
                    errors.append(f"track '{ch_name}' keyframe[{idx}] invalid enum value: {kv!r}")
                    valid_track = False
                    break
            else:
                if not isinstance(kv, (int, float)) or not math.isfinite(kv):
                    errors.append(f"track '{ch_name}' keyframe[{idx}] invalid float value: {kv!r}")
                    valid_track = False
                    break
                ease = kf.get("ease", "linear")
                if isinstance(ease, str):
                    if ease != "step" and ease not in EASING_PRESETS:
                        errors.append(f"track '{ch_name}' keyframe[{idx}] unknown ease: {ease!r}")
                        valid_track = False
                        break
                elif isinstance(ease, (list, tuple)):
                    if len(ease) != 4 or not all(isinstance(x, (int, float)) for x in ease):
                        errors.append(f"track '{ch_name}' keyframe[{idx}] invalid cubic-bezier ease: {ease!r}")
                        valid_track = False
                        break
                else:
                    errors.append(f"track '{ch_name}' keyframe[{idx}] invalid ease type: {type(ease).__name__}")
                    valid_track = False
                    break

        if valid_track:
            active_tracks[ch_name] = kfs

    # Check posture min_hold_sec
    posture_spec = channels.get("posture", {})
    min_hold = float(posture_spec.get("min_hold_sec", 0.0))
    if "posture" in active_tracks and min_hold > 0.0:
        pkfs = active_tracks["posture"]
        for i in range(len(pkfs) - 1):
            if pkfs[i]["v"] != pkfs[i + 1]["v"]:
                hold = float(pkfs[i + 1]["t"]) - float(pkfs[i]["t"])
                if hold + 1e-6 < min_hold:
                    errors.append(
                        f"posture switch too fast at t={float(pkfs[i + 1]['t']):.3f}s: "
                        f"hold={hold:.3f}s < min_hold_sec={min_hold:.3f}s"
                    )

    # 3, 4, 5. 60Hz dense sampling: bounds, velocity, mutex rules
    num_steps = max(1, int(math.ceil(duration * SAMPLE_HZ)))
    sample_times = [min(duration, i * SAMPLE_DT) for i in range(num_steps + 1)]
    if sample_times[-1] < duration:
        sample_times.append(duration)

    mutex_rules = schema.get("mutex_rules", [])
    prev_snapshot: dict[str, Any] | None = None
    prev_time = 0.0

    reported_bounds: set[str] = set()
    reported_vel: set[str] = set()
    reported_mutex: set[str] = set()

    for t in sample_times:
        snap = evaluate_motion_at(
            {"duration": duration, "tracks": active_tracks},
            t,
            schema,
            skin_extra_channels=skin_extra_channels,
        )

        # Check 3: bounds
        for ch_name, kfs in active_tracks.items():
            spec = channels[ch_name]
            if spec.get("type", "float") == "enum":
                continue
            val = float(snap[ch_name])
            lo = spec.get("min")
            hi = spec.get("max")
            if (lo is not None and val < float(lo) - 1e-6) or (hi is not None and val > float(hi) + 1e-6):
                if ch_name not in reported_bounds:
                    errors.append(
                        f"bounds violation on '{ch_name}' at t={t:.3f}s: value={val:.4f} not in [{lo}, {hi}]"
                    )
                    reported_bounds.add(ch_name)

        # Check 4: velocity
        if prev_snapshot is not None:
            dt = t - prev_time
            if dt > 1e-6:
                for ch_name, kfs in active_tracks.items():
                    spec = channels[ch_name]
                    if spec.get("type", "float") == "enum":
                        continue
                    max_vel = spec.get("max_velocity")
                    if max_vel is None:
                        continue
                    if _is_step_segment(kfs, prev_time) or _is_step_segment(kfs, t):
                        continue
                    vel = abs(float(snap[ch_name]) - float(prev_snapshot[ch_name])) / dt
                    if vel > float(max_vel) + 1e-3:
                        if ch_name not in reported_vel:
                            errors.append(
                                f"velocity violation on '{ch_name}' at t={t:.3f}s: "
                                f"vel={vel:.3f} > max_velocity={float(max_vel):.3f}"
                            )
                            reported_vel.add(ch_name)

        # Check 5: mutex rules
        for rule in mutex_rules:
            rtype = rule.get("type")
            rid = rule.get("id", rtype or "mutex")
            if rid in reported_mutex:
                continue
            if rtype == "eyelid_mutex":
                thr = float(rule.get("state_threshold", 0.5))
                half_thr = float(rule.get("half_lid_high_threshold", 0.75))
                half_on = float(snap.get("halfLid", 0.0)) > half_thr
                calm_on = float(snap.get("calmLid", 0.0)) > thr
                blink_on = float(snap.get("blinkOverride", 0.0)) > thr
                for side, hkey in (("L", "happyL"), ("R", "happyR")):
                    happy_on = float(snap.get(hkey, 0.0)) > thr
                    active_states = []
                    if happy_on:
                        active_states.append(hkey)
                    if calm_on:
                        active_states.append("calmLid")
                    if blink_on:
                        active_states.append("blinkOverride")
                    if half_on:
                        active_states.append("halfLid")
                    if len(active_states) >= 2:
                        errors.append(
                            f"mutex violation '{rid}' ({side} eye) at t={t:.3f}s: concurrent states {active_states}"
                        )
                        reported_mutex.add(rid)
                        break
            elif rtype == "zoom_horizontal_clamp":
                z_thr = float(rule.get("zoom_threshold", 1.15))
                max_sum = float(rule.get("max_abs_sum_px", 45.0))
                zoom = float(snap.get("viewZoomMul", 1.0))
                if zoom > z_thr:
                    total_shift = abs(float(snap.get("hipShiftX", 0.0))) + abs(float(snap.get("viewOffsetX", 0.0)))
                    if total_shift > max_sum + 1e-6:
                        errors.append(
                            f"mutex violation '{rid}' at t={t:.3f}s: viewZoomMul={zoom:.3f} > {z_thr} "
                            f"and |hipShiftX|+|viewOffsetX|={total_shift:.2f} > {max_sum}"
                        )
                        reported_mutex.add(rid)
            elif rtype == "gesture_requires_posture":
                reqs = rule.get("requirements", {})
                gesture = snap.get("transientGesture", "none")
                posture = snap.get("posture", "idle")
                needed = reqs.get(gesture)
                if needed is not None and posture != needed:
                    errors.append(
                        f"mutex violation '{rid}' at t={t:.3f}s: transientGesture='{gesture}' "
                        f"requires posture='{needed}', got '{posture}'"
                    )
                    reported_mutex.add(rid)

        prev_snapshot = snap
        prev_time = t

    # 6. Loop closure check
    if clip.get("loop") is True and active_tracks:
        s0 = evaluate_motion_at({"duration": duration, "tracks": active_tracks}, 0.0, schema, skin_extra_channels=skin_extra_channels)
        s1 = evaluate_motion_at({"duration": duration, "tracks": active_tracks}, duration, schema, skin_extra_channels=skin_extra_channels)
        for ch_name in active_tracks:
            spec = channels[ch_name]
            if spec.get("type", "float") == "enum":
                if s0[ch_name] != s1[ch_name]:
                    errors.append(
                        f"loop closure mismatch on '{ch_name}': t=0 is {s0[ch_name]!r}, t={duration:.3f} is {s1[ch_name]!r}"
                    )
            else:
                diff = abs(float(s0[ch_name]) - float(s1[ch_name]))
                if diff > LOOP_EPSILON:
                    errors.append(
                        f"loop closure mismatch on '{ch_name}': |{float(s0[ch_name]):.4f} - {float(s1[ch_name]):.4f}| = {diff:.4f} > {LOOP_EPSILON}"
                    )

    return ValidationReport(
        ok=len(errors) == 0,
        errors=errors,
        warnings=warnings,
        sampled_frames=len(sample_times),
    )


def build_builtin_motion_presets() -> dict[str, dict[str, Any]]:
    """Build 4 deterministic, schema-compliant motion presets."""
    return {
        "idle_book_ponder_eureka": {
            "motion_id": "idle_book_ponder_eureka",
            "version": "1.0",
            "target_form": "full",
            "duration": 5.0,
            "loop": False,
            "priority": "ambient",
            "blend_in": 0.35,
            "blend_out": 0.45,
            "lipsync_override_mouth": True,
            "optional_ext_channels": [],
            "tracks": {
                "posture": [
                    {"t": 0.0, "v": "book"},
                    {"t": 5.0, "v": "book"},
                ],
                "headPitch": [
                    {"t": 0.0, "v": 0.0, "ease": "easeInOut"},
                    {"t": 1.8, "v": 0.45, "ease": "easeInOut"},
                    {"t": 2.9, "v": 0.42, "ease": "easeOut"},
                    {"t": 3.4, "v": -0.22, "ease": "easeInOut"},
                    {"t": 5.0, "v": 0.0, "ease": "easeInOut"},
                ],
                "headRoll": [
                    {"t": 0.0, "v": 0.0, "ease": "easeInOut"},
                    {"t": 1.8, "v": 0.14, "ease": "easeInOut"},
                    {"t": 3.2, "v": -0.08, "ease": "easeInOut"},
                    {"t": 5.0, "v": 0.0, "ease": "easeInOut"},
                ],
                "irisScale": [
                    {"t": 0.0, "v": 1.0, "ease": "easeInOut"},
                    {"t": 2.8, "v": 0.96, "ease": "easeOut"},
                    {"t": 3.3, "v": 1.15, "ease": "easeInOut"},
                    {"t": 5.0, "v": 1.0, "ease": "easeInOut"},
                ],
                "alchemyBulb": [
                    {"t": 0.0, "v": 0.0, "ease": "linear"},
                    {"t": 2.9, "v": 0.0, "ease": "easeOut"},
                    {"t": 3.25, "v": 1.0, "ease": "easeInOut"},
                    {"t": 4.2, "v": 0.9, "ease": "easeInOut"},
                    {"t": 5.0, "v": 0.0, "ease": "easeOut"},
                ],
                "smileCurve": [
                    {"t": 0.0, "v": 0.3, "ease": "easeInOut"},
                    {"t": 2.2, "v": -0.2, "ease": "easeInOut"},
                    {"t": 3.4, "v": 2.1, "ease": "easeInOut"},
                    {"t": 5.0, "v": 0.3, "ease": "easeInOut"},
                ],
            },
        },
        "late_night_drowsy_nod": {
            "motion_id": "late_night_drowsy_nod",
            "version": "1.0",
            "target_form": "both",
            "duration": 6.0,
            "loop": False,
            "priority": "idle",
            "blend_in": 0.4,
            "blend_out": 0.4,
            "lipsync_override_mouth": True,
            "optional_ext_channels": [],
            "tracks": {
                "posture": [
                    {"t": 0.0, "v": "idle"},
                    {"t": 6.0, "v": "idle"},
                ],
                "headPitch": [
                    {"t": 0.0, "v": 0.0, "ease": "easeInOut"},
                    {"t": 2.0, "v": 0.55, "ease": "easeInOut"},
                    {"t": 3.2, "v": 0.72, "ease": "easeIn"},
                    {"t": 3.65, "v": -0.15, "ease": "easeOut"},
                    {"t": 4.6, "v": 0.05, "ease": "easeInOut"},
                    {"t": 6.0, "v": 0.0, "ease": "easeInOut"},
                ],
                "halfLid": [
                    {"t": 0.0, "v": 0.0, "ease": "easeInOut"},
                    {"t": 1.8, "v": 0.65, "ease": "easeInOut"},
                    {"t": 3.1, "v": 0.7, "ease": "easeInOut"},
                    {"t": 3.45, "v": 0.0, "ease": "easeOut"},
                    {"t": 6.0, "v": 0.0, "ease": "linear"},
                ],
                "sleepZzz": [
                    {"t": 0.0, "v": 0.0, "ease": "linear"},
                    {"t": 1.5, "v": 0.0, "ease": "easeInOut"},
                    {"t": 2.4, "v": 0.9, "ease": "easeInOut"},
                    {"t": 3.2, "v": 0.95, "ease": "linear"},
                    {"t": 3.7, "v": 0.0, "ease": "linear"},
                    {"t": 6.0, "v": 0.0, "ease": "linear"},
                ],
                "exclaimMark": [
                    {"t": 0.0, "v": 0.0, "ease": "linear"},
                    {"t": 3.3, "v": 0.0, "ease": "easeOut"},
                    {"t": 3.55, "v": 0.9, "ease": "easeInOut"},
                    {"t": 4.2, "v": 0.0, "ease": "easeOut"},
                    {"t": 6.0, "v": 0.0, "ease": "linear"},
                ],
                "bodyLiftY": [
                    {"t": 0.0, "v": 0.0, "ease": "easeInOut"},
                    {"t": 3.2, "v": 10.0, "ease": "easeInOut"},
                    {"t": 3.65, "v": -6.0, "ease": "easeOut"},
                    {"t": 6.0, "v": 0.0, "ease": "easeInOut"},
                ],
            },
        },
        "cursor_curious_peek": {
            "motion_id": "cursor_curious_peek",
            "version": "1.0",
            "target_form": "full",
            "duration": 4.0,
            "loop": False,
            "priority": "reaction",
            "blend_in": 0.25,
            "blend_out": 0.35,
            "lipsync_override_mouth": True,
            "optional_ext_channels": [],
            "tracks": {
                "viewZoomMul": [
                    {"t": 0.0, "v": 1.0, "ease": "easeInOut"},
                    {"t": 1.2, "v": 1.18, "ease": "easeInOut"},
                    {"t": 2.8, "v": 1.18, "ease": "easeInOut"},
                    {"t": 4.0, "v": 1.0, "ease": "easeInOut"},
                ],
                "hipShiftX": [
                    {"t": 0.0, "v": 0.0, "ease": "easeInOut"},
                    {"t": 1.2, "v": 12.0, "ease": "easeInOut"},
                    {"t": 2.8, "v": 12.0, "ease": "easeInOut"},
                    {"t": 4.0, "v": 0.0, "ease": "easeInOut"},
                ],
                "viewOffsetX": [
                    {"t": 0.0, "v": 0.0, "ease": "easeInOut"},
                    {"t": 1.2, "v": 10.0, "ease": "easeInOut"},
                    {"t": 2.8, "v": 10.0, "ease": "easeInOut"},
                    {"t": 4.0, "v": 0.0, "ease": "easeInOut"},
                ],
                "headRoll": [
                    {"t": 0.0, "v": 0.0, "ease": "easeInOut"},
                    {"t": 1.2, "v": 0.18, "ease": "easeInOut"},
                    {"t": 2.8, "v": 0.16, "ease": "easeInOut"},
                    {"t": 4.0, "v": 0.0, "ease": "easeInOut"},
                ],
                "gazeX": [
                    {"t": 0.0, "v": 0.0, "ease": "easeInOut"},
                    {"t": 1.0, "v": 0.35, "ease": "easeInOut"},
                    {"t": 2.8, "v": 0.25, "ease": "easeInOut"},
                    {"t": 4.0, "v": 0.0, "ease": "easeInOut"},
                ],
                "mouthShape": [
                    {"t": 0.0, "v": "closed"},
                    {"t": 1.0, "v": "cat"},
                    {"t": 3.0, "v": "closed"},
                ],
            },
        },
        "gentle_beat_sway": {
            "motion_id": "gentle_beat_sway",
            "version": "1.0",
            "target_form": "both",
            "duration": 2.0,
            "loop": True,
            "priority": "ambient",
            "blend_in": 0.3,
            "blend_out": 0.3,
            "lipsync_override_mouth": True,
            "optional_ext_channels": [],
            "tracks": {
                "hipShiftX": [
                    {"t": 0.0, "v": 0.0, "ease": "easeInOut"},
                    {"t": 0.5, "v": 14.0, "ease": "easeInOut"},
                    {"t": 1.0, "v": 0.0, "ease": "easeInOut"},
                    {"t": 1.5, "v": -14.0, "ease": "easeInOut"},
                    {"t": 2.0, "v": 0.0, "ease": "easeInOut"},
                ],
                "headRoll": [
                    {"t": 0.0, "v": 0.0, "ease": "easeInOut"},
                    {"t": 0.5, "v": 0.12, "ease": "easeInOut"},
                    {"t": 1.0, "v": 0.0, "ease": "easeInOut"},
                    {"t": 1.5, "v": -0.12, "ease": "easeInOut"},
                    {"t": 2.0, "v": 0.0, "ease": "easeInOut"},
                ],
                "headPitch": [
                    {"t": 0.0, "v": 0.0, "ease": "easeInOut"},
                    {"t": 0.25, "v": 0.18, "ease": "easeInOut"},
                    {"t": 0.5, "v": 0.0, "ease": "easeInOut"},
                    {"t": 0.75, "v": 0.18, "ease": "easeInOut"},
                    {"t": 1.0, "v": 0.0, "ease": "easeInOut"},
                    {"t": 1.25, "v": 0.18, "ease": "easeInOut"},
                    {"t": 1.5, "v": 0.0, "ease": "easeInOut"},
                    {"t": 1.75, "v": 0.18, "ease": "easeInOut"},
                    {"t": 2.0, "v": 0.0, "ease": "easeInOut"},
                ],
                "musicNote": [
                    {"t": 0.0, "v": 0.7, "ease": "easeInOut"},
                    {"t": 1.0, "v": 1.0, "ease": "easeInOut"},
                    {"t": 2.0, "v": 0.7, "ease": "easeInOut"},
                ],
            },
        },
    }


def _cmd_validate(target: Path, schema: dict[str, Any]) -> int:
    files = sorted(target.glob("*.motion.json")) if target.is_dir() else [target]
    if not files:
        print(f"No .motion.json files found in {target}", file=sys.stderr)
        return 1
    failed = 0
    for fpath in files:
        with fpath.open("r", encoding="utf-8") as f:
            clip = json.load(f)
        report = validate_motion_clip(clip, schema)
        status = "OK" if report.ok else "FAIL"
        print(f"[{status}] {fpath} (frames={report.sampled_frames}, errors={len(report.errors)}, warnings={len(report.warnings)})")
        for err in report.errors:
            print(f"  ERROR: {err}")
        for warn in report.warnings:
            print(f"  WARN: {warn}")
        if not report.ok:
            failed += 1
    return 1 if failed else 0


def _cmd_dump_presets(out_dir: Path, schema: dict[str, Any]) -> int:
    out_dir.mkdir(parents=True, exist_ok=True)
    presets = build_builtin_motion_presets()
    for motion_id, clip in presets.items():
        report = validate_motion_clip(clip, schema)
        if not report.ok:
            print(f"[FAIL] builtin preset {motion_id}: {report.errors}", file=sys.stderr)
            return 1
        dest = out_dir / f"{motion_id}.motion.json"
        with dest.open("w", encoding="utf-8") as f:
            json.dump(clip, f, ensure_ascii=False, indent=2)
        print(f"Wrote {dest}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Sophie 2.5D motion schema validator & preset builder")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--validate", type=Path, help="Validate a .motion.json file or directory")
    group.add_argument("--dump-presets", type=Path, help="Export builtin .motion.json presets to directory")
    parser.add_argument("--schema", type=Path, default=None, help="Path to sophie_rig_schema.json")
    args = parser.parse_args(argv)

    schema = load_schema(args.schema)
    if args.validate is not None:
        return _cmd_validate(args.validate, schema)
    return _cmd_dump_presets(args.dump_presets, schema)


if __name__ == "__main__":
    raise SystemExit(main())
