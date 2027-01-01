# -*- coding: utf-8 -*-
"""
Scene-aware implicit rhythm engine for Sophie Desktop Companion.

The engine learns only from coarse activity telemetry, foreground application
identity, and explicit interaction feedback.  It stores no keystrokes, window
contents, or screen pixels.  All vector math uses ``array('f')`` and
``math.sumprod`` through :mod:`companion_core.embeddings`.
"""

from __future__ import annotations

from array import array
from collections import deque
from dataclasses import dataclass
import math
import threading
import time
from typing import Any, Sequence

from companion_core.embeddings import (
    cosine_similarity,
    normalize_l2_vector,
    pack_vector_blob,
    unpack_vector_blob,
)
from companion_core.storage import CompanionDatabase


DEFAULT_RECEPTIVITY = 0.55
DEFAULT_ACTIVITY_DENSITY = 0.30
TELEMETRY_WINDOW_SEC = 120.0
DENSITY_WINDOW_SEC = 60.0
VECTOR_MATCH_THRESHOLD = 0.78

VALID_DOMAIN_BUCKETS = frozenset(
    {"deep_work", "writing", "browsing", "media", "gaming", "general"}
)
VALID_POSTURES = frozenset({"book", "flask", "behind", "idle"})
VALID_FREQUENCY_TIERS = frozenset({"lively", "normal", "quiet", "muted", "off"})

_FOCUS_FACTORS = {
    "deep_focus": 1.85,
    "light_work": 1.20,
    "passive_media": 1.35,
    "casual_browse": 0.88,
    "away_idle": 2.40,
}
_POSTURES = {
    "deep_focus": "book",
    "light_work": "flask",
    "casual_browse": "behind",
    "passive_media": "idle",
    "away_idle": "idle",
}

# (kind, target, alpha, is_positive, is_negative)
_FEEDBACK_RULES: dict[str, tuple[float, float, bool, bool]] = {
    "user_replied": (1.0, 0.18, True, False),
    "user_initiated_chat": (0.95, 0.15, True, False),
    "touch_interaction": (0.85, 0.10, True, False),
    "proactive_ignored": (0.25, 0.12, False, True),
    "user_clicked_stop": (0.0, 0.35, False, True),
}

_DEEP_WORK_ROOTS = (
    "code",
    "pycharm",
    "idea",
    "devenv",
    "cursor",
    "windsurf",
    "wezterm",
    "windowsterminal",
    "powershell",
    "cmd",
    "blender",
    "photoshop",
    "unity",
    "unreal",
)
_WRITING_ROOTS = (
    "obsidian",
    "notion",
    "typora",
    "winword",
    "wps",
    "scrivener",
    "notepad",
)
_MEDIA_ROOTS = (
    "potplayer",
    "vlc",
    "mpv",
    "cloudmusic",
    "qqmusic",
    "spotify",
    "foobar2000",
)
_BROWSER_ROOTS = ("chrome", "msedge", "firefox", "brave", "arc")
_GAME_ROOTS = (
    "eldenring",
    "genshin",
    "starrail",
    "wuwa",
    "atelier",
    "monsterhunter",
    "cyberpunk",
    "bg3",
    "valorant",
    "cs2",
    "dota2",
    "league",
    "minecraft",
    "overwatch",
    "apex",
    "pubg",
    "helldivers",
    "tarkov",
)
_MEDIA_TITLE_MARKERS = ("bilibili", "youtube")


@dataclass(frozen=True)
class RhythmDecision:
    process_key: str
    domain_bucket: str
    focus_band: str
    cooldown_multiplier: float
    effective_cooldown_sec: float
    recommended_posture: str
    receptivity_score: float
    confidence: float
    suppress_proactive: bool


@dataclass(frozen=True)
class _TelemetrySample:
    ts: float
    process_key: str
    window_title: str
    idle_seconds: float
    activity_tick: float
    is_fullscreen: bool
    typing_burst: bool
    domain_bucket: str
    continuous_active_streak_sec: float
    key_events_delta: int | None
    mouse_events_delta: int | None


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, float(value)))


def _finite_float(value: Any, fallback: float = 0.0) -> float:
    try:
        out = float(value)
    except (TypeError, ValueError):
        return fallback
    return out if math.isfinite(out) else fallback


class RhythmSpectrumEngine:
    """Implicit rhythm statistics, feedback EWMA learning, and SQLite storage."""

    def __init__(self, db: CompanionDatabase) -> None:
        self.db = db
        self._lock = threading.RLock()
        self._samples: deque[_TelemetrySample] = deque()
        self._latest: dict[str, _TelemetrySample] = {}
        self._last_ingest_ts: float | None = None
        self.ensure_schema()

    # ========================================================================
    # Schema and small helpers
    # ========================================================================
    def ensure_schema(self) -> None:
        """Create the two rhythm tables idempotently inside the shared DB lock."""
        with self.db._lock:
            conn = self.db.ensure_open()
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS rhythm_app_profiles (
                    process_key TEXT PRIMARY KEY,
                    domain_bucket TEXT NOT NULL DEFAULT 'general',
                    ewma_activity_density REAL NOT NULL DEFAULT 0.3,
                    receptivity_ewma REAL NOT NULL DEFAULT 0.55,
                    sample_count INTEGER NOT NULL DEFAULT 0,
                    feedback_count INTEGER NOT NULL DEFAULT 0,
                    positive_count INTEGER NOT NULL DEFAULT 0,
                    negative_count INTEGER NOT NULL DEFAULT 0,
                    vector_namespace TEXT NOT NULL DEFAULT '',
                    centroid_blob BLOB,
                    updated_ts REAL NOT NULL
                );
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS rhythm_domain_priors (
                    domain_bucket TEXT PRIMARY KEY,
                    receptivity_ewma REAL NOT NULL DEFAULT 0.55,
                    feedback_count INTEGER NOT NULL DEFAULT 0,
                    updated_ts REAL NOT NULL
                );
                """
            )
            conn.commit()

    def _normalize_process_key(self, process_name: str) -> str:
        return self.db.normalize_process_key(process_name or "")

    @staticmethod
    def _now(now_ts: float | None) -> float:
        if now_ts is None:
            return time.time()
        return _finite_float(now_ts, time.time())

    @staticmethod
    def _basename(process_key: str) -> str:
        clean = (process_key or "").replace("\\", "/").rsplit("/", 1)[-1].lower()
        return clean[:-4] if clean.endswith(".exe") else clean

    @staticmethod
    def _matches_any(name: str, roots: Sequence[str]) -> bool:
        return any(root in name for root in roots)

    @staticmethod
    def _safe_normalize_vector(scene_vector: Sequence[float] | None) -> array | None:
        if scene_vector is None:
            return None
        try:
            return normalize_l2_vector(scene_vector)
        except (TypeError, ValueError, OverflowError):
            return None

    def _recent_density_with_extra(
        self, process_key: str, now: float, extra_tick: float | None = None
    ) -> float:
        lower = now - DENSITY_WINDOW_SEC
        ticks = [
            sample.activity_tick
            for sample in self._samples
            if sample.process_key == process_key
            and lower <= sample.ts <= now
        ]
        if extra_tick is not None:
            ticks.append(extra_tick)
        if not ticks:
            return 0.0
        return _clamp(sum(ticks) / float(len(ticks)), 0.0, 1.0)

    def _recent_density_at(self, process_key: str, now: float) -> float:
        return self._recent_density_with_extra(process_key, now, None)

    def _remember_sample(self, sample: _TelemetrySample) -> None:
        cutoff = sample.ts - TELEMETRY_WINDOW_SEC
        # Rebuild the small deque so clock jumps and interleaved process samples
        # cannot leave stale points in the window.
        self._samples = deque(s for s in self._samples if s.ts >= cutoff)
        self._samples.append(sample)
        self._latest[sample.process_key] = sample
        self._last_ingest_ts = sample.ts

    def _clear_memory(self, process_key: str | None = None) -> None:
        if process_key is None:
            self._samples.clear()
            self._latest.clear()
            self._last_ingest_ts = None
            return
        self._samples = deque(s for s in self._samples if s.process_key != process_key)
        self._latest.pop(process_key, None)
        if self._samples:
            self._last_ingest_ts = max(s.ts for s in self._samples)
        else:
            self._last_ingest_ts = None

    # ========================================================================
    # Deterministic domain classifier + optional vector transfer
    # ========================================================================
    @staticmethod
    def _classify_deterministic(
        process_key: str,
        window_title: str,
        is_fullscreen: bool,
        activity_density: float,
    ) -> str:
        name = RhythmSpectrumEngine._basename(process_key)
        title = (window_title or "").strip().lower()

        if RhythmSpectrumEngine._matches_any(name, _DEEP_WORK_ROOTS):
            return "deep_work"
        if RhythmSpectrumEngine._matches_any(name, _WRITING_ROOTS):
            return "writing"
        if RhythmSpectrumEngine._matches_any(name, _MEDIA_ROOTS):
            return "media"
        if (
            any(marker in title for marker in _MEDIA_TITLE_MARKERS)
            and activity_density < 0.38
        ):
            return "media"
        if RhythmSpectrumEngine._matches_any(name, _GAME_ROOTS):
            return "gaming"
        if is_fullscreen:
            return "gaming"
        if RhythmSpectrumEngine._matches_any(name, _BROWSER_ROOTS):
            return "browsing"
        return "general"

    def _find_vector_neighbor(
        self,
        vector: array | None,
        vector_namespace: str,
        *,
        exclude_process_key: str = "",
    ) -> dict[str, Any] | None:
        """Return the closest same-namespace profile at/above 0.78 cosine, if any."""
        if vector is None:
            return None
        namespace = (vector_namespace or "").strip()
        with self.db._lock:
            conn = self.db.ensure_open()
            rows = conn.execute(
                """
                SELECT process_key, domain_bucket, receptivity_ewma, centroid_blob,
                       sample_count, feedback_count
                FROM rhythm_app_profiles
                WHERE centroid_blob IS NOT NULL AND vector_namespace = ?
                ORDER BY process_key ASC
                """,
                (namespace,),
            ).fetchall()

        best: dict[str, Any] | None = None
        for row in rows:
            other_key = str(row["process_key"])
            if exclude_process_key and other_key == exclude_process_key:
                continue
            blob = row["centroid_blob"]
            if not blob:
                continue
            try:
                other_vec = unpack_vector_blob(bytes(blob), expected_dim=len(vector))
            except (TypeError, ValueError, OverflowError):
                continue
            similarity = float(cosine_similarity(vector, other_vec))
            if not math.isfinite(similarity):
                continue
            candidate = {
                "process_key": other_key,
                "domain_bucket": str(row["domain_bucket"]),
                "receptivity_ewma": _clamp(
                    _finite_float(row["receptivity_ewma"], DEFAULT_RECEPTIVITY),
                    0.0,
                    1.0,
                ),
                "similarity": similarity,
            }
            if best is None or similarity > best["similarity"]:
                best = candidate

        if best is not None and best["similarity"] >= VECTOR_MATCH_THRESHOLD:
            return best
        return None

    def classify_domain_bucket(
        self,
        process_key: str,
        window_title: str = "",
        is_fullscreen: bool = False,
        *,
        activity_density: float | None = None,
        scene_vector: Sequence[float] | None = None,
        vector_namespace: str = "",
    ) -> str:
        """
        Classify an application using deterministic roots and, only for an
        otherwise-unknown app, an optional same-namespace vector neighbour.
        """
        pkey = self._normalize_process_key(process_key)
        with self._lock:
            if activity_density is None:
                latest = self._latest.get(pkey)
                if latest is not None:
                    density = self._recent_density_at(pkey, latest.ts)
                else:
                    now = time.time()
                    density = self._recent_density_at(pkey, now)
            else:
                density = _clamp(_finite_float(activity_density, 0.0), 0.0, 1.0)

            bucket = self._classify_deterministic(
                pkey, window_title, bool(is_fullscreen), density
            )
            if bucket == "general" and scene_vector is not None:
                vector = self._safe_normalize_vector(scene_vector)
                neighbor = self._find_vector_neighbor(
                    vector, vector_namespace, exclude_process_key=pkey
                )
                if neighbor is not None:
                    bucket = neighbor["domain_bucket"]
            return bucket if bucket in VALID_DOMAIN_BUCKETS else "general"

    # ========================================================================
    # Telemetry ingestion
    # ========================================================================
    def ingest_telemetry(
        self,
        *,
        process_name: str,
        window_title: str = "",
        idle_seconds: float = 0.0,
        is_fullscreen: bool = False,
        key_events_delta: int | None = None,
        mouse_events_delta: int | None = None,
        scene_vector: array | None = None,
        vector_namespace: str = "",
        now_ts: float | None = None,
    ) -> dict[str, Any]:
        """
        Ingest one coarse telemetry point, update the 60s activity window and
        the app profile, and return a JSON-friendly profile digest.
        """
        pkey = self._normalize_process_key(process_name)
        if not pkey:
            raise ValueError("process_name must not be empty")

        now = self._now(now_ts)
        idle = max(0.0, _finite_float(idle_seconds, 0.0))
        title = (window_title or "").strip()[:240]
        fullscreen = bool(is_fullscreen)
        key_delta = self._coerce_event_delta(key_events_delta)
        mouse_delta = self._coerce_event_delta(mouse_events_delta)

        if idle < 1.8:
            activity_tick = 1.0
        elif idle < 8.0:
            activity_tick = 0.35
        else:
            activity_tick = 0.0

        with self._lock:
            previous = self._latest.get(pkey)
            if self._last_ingest_ts is not None and now > self._last_ingest_ts:
                interval = now - self._last_ingest_ts
            else:
                interval = 2.0
            interval = max(0.05, interval)

            typing_burst = bool(
                key_delta is not None and (float(key_delta) / interval) >= 3.5
            )

            if activity_tick >= 1.0:
                if (
                    previous is not None
                    and previous.activity_tick >= 1.0
                    and 0.0 < (now - previous.ts) <= 8.0
                ):
                    streak = previous.continuous_active_streak_sec + (now - previous.ts)
                else:
                    streak = interval
            else:
                streak = 0.0

            density = self._recent_density_with_extra(pkey, now, activity_tick)
            normalized_vector = self._safe_normalize_vector(scene_vector)
            namespace = (vector_namespace or "").strip()

            with self.db._lock:
                conn = self.db.ensure_open()
                existing = conn.execute(
                    "SELECT * FROM rhythm_app_profiles WHERE process_key = ?",
                    (pkey,),
                ).fetchone()

                deterministic = self._classify_deterministic(
                    pkey, title, fullscreen, density
                )
                neighbor: dict[str, Any] | None = None
                if deterministic == "general" and normalized_vector is not None:
                    neighbor = self._find_vector_neighbor(
                        normalized_vector, namespace, exclude_process_key=pkey
                    )

                if deterministic != "general":
                    domain_bucket = deterministic
                elif neighbor is not None:
                    domain_bucket = neighbor["domain_bucket"]
                elif existing is not None and str(existing["domain_bucket"]) != "general":
                    # Once a custom app was classified by vector, later points
                    # without vectors must not erase its learned domain.
                    domain_bucket = str(existing["domain_bucket"])
                else:
                    domain_bucket = "general"
                if domain_bucket not in VALID_DOMAIN_BUCKETS:
                    domain_bucket = "general"

                prior_row = conn.execute(
                    "SELECT * FROM rhythm_domain_priors WHERE domain_bucket = ?",
                    (domain_bucket,),
                ).fetchone()

                if existing is None:
                    seed = DEFAULT_RECEPTIVITY
                    if neighbor is not None:
                        seed = float(neighbor["receptivity_ewma"])
                    elif prior_row is not None:
                        seed = _finite_float(
                            prior_row["receptivity_ewma"], DEFAULT_RECEPTIVITY
                        )
                    seed = _clamp(seed, 0.0, 1.0)
                    new_density = activity_tick
                    sample_count = 1
                    feedback_count = 0
                    positive_count = 0
                    negative_count = 0
                    profile_receptivity = seed
                    stored_namespace = namespace if normalized_vector is not None else ""
                    stored_blob = (
                        pack_vector_blob(normalized_vector)
                        if normalized_vector is not None
                        else None
                    )
                else:
                    sample_count = int(existing["sample_count"])
                    ewma = _finite_float(
                        existing["ewma_activity_density"], DEFAULT_ACTIVITY_DENSITY
                    )
                    if sample_count <= 0:
                        new_density = activity_tick
                    else:
                        new_density = (0.90 * ewma) + (0.10 * activity_tick)
                    sample_count += 1
                    feedback_count = int(existing["feedback_count"])
                    positive_count = int(existing["positive_count"])
                    negative_count = int(existing["negative_count"])
                    profile_receptivity = _clamp(
                        _finite_float(
                            existing["receptivity_ewma"], DEFAULT_RECEPTIVITY
                        ),
                        0.0,
                        1.0,
                    )
                    stored_namespace = str(existing["vector_namespace"] or "")
                    stored_blob = existing["centroid_blob"]
                    if normalized_vector is not None:
                        stored_namespace = namespace
                        stored_blob = pack_vector_blob(normalized_vector)

                new_density = _clamp(new_density, 0.0, 1.0)
                if existing is None:
                    conn.execute(
                        """
                        INSERT INTO rhythm_app_profiles (
                            process_key, domain_bucket, ewma_activity_density,
                            receptivity_ewma, sample_count, feedback_count,
                            positive_count, negative_count, vector_namespace,
                            centroid_blob, updated_ts
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            pkey,
                            domain_bucket,
                            new_density,
                            profile_receptivity,
                            sample_count,
                            feedback_count,
                            positive_count,
                            negative_count,
                            stored_namespace,
                            stored_blob,
                            now,
                        ),
                    )
                else:
                    conn.execute(
                        """
                        UPDATE rhythm_app_profiles
                        SET domain_bucket = ?, ewma_activity_density = ?,
                            sample_count = ?, vector_namespace = ?,
                            centroid_blob = ?, updated_ts = ?
                        WHERE process_key = ?
                        """,
                        (
                            domain_bucket,
                            new_density,
                            sample_count,
                            stored_namespace,
                            stored_blob,
                            now,
                            pkey,
                        ),
                    )
                conn.commit()

            sample = _TelemetrySample(
                ts=now,
                process_key=pkey,
                window_title=title,
                idle_seconds=idle,
                activity_tick=activity_tick,
                is_fullscreen=fullscreen,
                typing_burst=typing_burst,
                domain_bucket=domain_bucket,
                continuous_active_streak_sec=streak,
                key_events_delta=key_delta,
                mouse_events_delta=mouse_delta,
            )
            self._remember_sample(sample)

            return {
                "process_key": pkey,
                "domain_bucket": domain_bucket,
                "ewma_activity_density": new_density,
                "receptivity_ewma": profile_receptivity,
                "sample_count": sample_count,
                "feedback_count": feedback_count,
                "positive_count": positive_count,
                "negative_count": negative_count,
                "vector_namespace": stored_namespace,
                "has_vector": stored_blob is not None,
                "updated_ts": now,
                "recent_density": density,
                "recent_activity_density": density,
                "active_tick": activity_tick,
                "typing_burst": typing_burst,
                "continuous_active_streak_sec": streak,
                "idle_seconds": idle,
                "window_title": title,
                "is_fullscreen": fullscreen,
                "inherited_from": (
                    neighbor["process_key"] if neighbor is not None else ""
                ),
                "vector_similarity": (
                    float(neighbor["similarity"]) if neighbor is not None else 0.0
                ),
            }

    @staticmethod
    def _coerce_event_delta(value: Any) -> int | None:
        if value is None:
            return None
        try:
            out = int(value)
        except (TypeError, ValueError):
            return 0
        return max(0, out)

    # ========================================================================
    # Feedback learning
    # ========================================================================
    def record_feedback(
        self,
        process_name: str,
        feedback_kind: str,
        *,
        now_ts: float | None = None,
    ) -> dict[str, Any]:
        """Apply an asymmetric EWMA update to the app profile and domain prior."""
        if feedback_kind not in _FEEDBACK_RULES:
            raise ValueError(f"Unsupported feedback_kind: {feedback_kind!r}")
        pkey = self._normalize_process_key(process_name)
        if not pkey:
            raise ValueError("process_name must not be empty")

        target, alpha, is_positive, is_negative = _FEEDBACK_RULES[feedback_kind]
        now = self._now(now_ts)
        old_process = DEFAULT_RECEPTIVITY
        old_domain = DEFAULT_RECEPTIVITY

        with self._lock:
            with self.db._lock:
                conn = self.db.ensure_open()
                existing = conn.execute(
                    "SELECT * FROM rhythm_app_profiles WHERE process_key = ?",
                    (pkey,),
                ).fetchone()

                if existing is None:
                    domain_bucket = self._classify_deterministic(
                        pkey, "", False, 0.0
                    )
                    if domain_bucket not in VALID_DOMAIN_BUCKETS:
                        domain_bucket = "general"
                    prior_row = conn.execute(
                        "SELECT * FROM rhythm_domain_priors WHERE domain_bucket = ?",
                        (domain_bucket,),
                    ).fetchone()
                    seed = (
                        _finite_float(
                            prior_row["receptivity_ewma"], DEFAULT_RECEPTIVITY
                        )
                        if prior_row is not None
                        else DEFAULT_RECEPTIVITY
                    )
                    seed = _clamp(seed, 0.0, 1.0)
                    old_process = seed
                    conn.execute(
                        """
                        INSERT INTO rhythm_app_profiles (
                            process_key, domain_bucket, ewma_activity_density,
                            receptivity_ewma, sample_count, feedback_count,
                            positive_count, negative_count, vector_namespace,
                            centroid_blob, updated_ts
                        ) VALUES (?, ?, ?, ?, 0, 0, 0, 0, '', NULL, ?)
                        """,
                        (
                            pkey,
                            domain_bucket,
                            DEFAULT_ACTIVITY_DENSITY,
                            seed,
                            now,
                        ),
                    )
                    feedback_count = 0
                    positive_count = 0
                    negative_count = 0
                else:
                    domain_bucket = str(existing["domain_bucket"])
                    if domain_bucket not in VALID_DOMAIN_BUCKETS:
                        domain_bucket = "general"
                    old_process = _clamp(
                        _finite_float(
                            existing["receptivity_ewma"], DEFAULT_RECEPTIVITY
                        ),
                        0.0,
                        1.0,
                    )
                    feedback_count = int(existing["feedback_count"])
                    positive_count = int(existing["positive_count"])
                    negative_count = int(existing["negative_count"])

                prior_row = conn.execute(
                    "SELECT * FROM rhythm_domain_priors WHERE domain_bucket = ?",
                    (domain_bucket,),
                ).fetchone()
                if prior_row is None:
                    old_domain = DEFAULT_RECEPTIVITY
                    domain_feedback_count = 0
                else:
                    old_domain = _clamp(
                        _finite_float(
                            prior_row["receptivity_ewma"], DEFAULT_RECEPTIVITY
                        ),
                        0.0,
                        1.0,
                    )
                    domain_feedback_count = int(prior_row["feedback_count"])

                new_process = _clamp(
                    (1.0 - alpha) * old_process + alpha * target, 0.0, 1.0
                )
                new_domain = _clamp(
                    (1.0 - alpha) * old_domain + alpha * target, 0.0, 1.0
                )
                feedback_count += 1
                domain_feedback_count += 1
                if is_positive:
                    positive_count += 1
                elif is_negative:
                    negative_count += 1

                conn.execute(
                    """
                    UPDATE rhythm_app_profiles
                    SET receptivity_ewma = ?, feedback_count = ?,
                        positive_count = ?, negative_count = ?, updated_ts = ?
                    WHERE process_key = ?
                    """,
                    (
                        new_process,
                        feedback_count,
                        positive_count,
                        negative_count,
                        now,
                        pkey,
                    ),
                )
                if prior_row is None:
                    conn.execute(
                        """
                        INSERT INTO rhythm_domain_priors (
                            domain_bucket, receptivity_ewma, feedback_count, updated_ts
                        ) VALUES (?, ?, ?, ?)
                        """,
                        (domain_bucket, new_domain, domain_feedback_count, now),
                    )
                else:
                    conn.execute(
                        """
                        UPDATE rhythm_domain_priors
                        SET receptivity_ewma = ?, feedback_count = ?, updated_ts = ?
                        WHERE domain_bucket = ?
                        """,
                        (new_domain, domain_feedback_count, now, domain_bucket),
                    )
                conn.commit()

        return {
            "process_key": pkey,
            "domain_bucket": domain_bucket,
            "feedback_kind": feedback_kind,
            "target": target,
            "alpha": alpha,
            "old_receptivity_ewma": old_process,
            "new_receptivity_ewma": new_process,
            "receptivity_ewma": new_process,
            "profile_receptivity": new_process,
            "domain_old_receptivity_ewma": old_domain,
            "domain_new_receptivity_ewma": new_domain,
            "domain_receptivity_ewma": new_domain,
            "feedback_count": feedback_count,
            "domain_feedback_count": domain_feedback_count,
            "positive_count": positive_count,
            "negative_count": negative_count,
            "updated_ts": now,
        }

    # ========================================================================
    # Evaluation
    # ========================================================================
    @staticmethod
    def _blend_receptivity(
        app_value: float,
        app_feedback_count: int,
        domain_value: float,
        domain_feedback_count: int,
    ) -> float:
        app_conf = 1.0 - math.exp(-max(0, app_feedback_count) / 6.0)
        domain_conf = 1.0 - math.exp(-max(0, domain_feedback_count) / 6.0)
        domain_neutral_blend = (
            (1.0 - domain_conf) * DEFAULT_RECEPTIVITY
            + domain_conf * _clamp(domain_value, 0.0, 1.0)
        )
        blended = (
            (1.0 - app_conf) * domain_neutral_blend
            + app_conf * _clamp(app_value, 0.0, 1.0)
        )
        return _clamp(blended, 0.0, 1.0)

    def evaluate_rhythm(
        self,
        process_name: str = "",
        *,
        base_cooldown_sec: float = 180.0,
        user_frequency_tier: str = "normal",
        now_ts: float | None = None,
    ) -> RhythmDecision:
        """Compute the current focus band, cooldown multiplier, and posture."""
        now = self._now(now_ts)
        pkey = self._normalize_process_key(process_name)
        tier = (user_frequency_tier or "normal").strip().lower()
        if tier not in VALID_FREQUENCY_TIERS:
            tier = "normal"
        muted = tier in ("muted", "off")

        with self._lock:
            with self.db._lock:
                conn = self.db.ensure_open()
                if not pkey and self._latest:
                    pkey = max(self._latest.values(), key=lambda s: s.ts).process_key

                latest = self._latest.get(pkey) if pkey else None
                if latest is not None:
                    elapsed = max(0.0, now - latest.ts)
                    current_idle = latest.idle_seconds + elapsed
                    density = self._recent_density_at(pkey, now)
                    fullscreen = latest.is_fullscreen
                    typing_burst = latest.typing_burst
                    streak = latest.continuous_active_streak_sec
                    if latest.activity_tick >= 1.0 and current_idle < 1.8:
                        streak += elapsed
                    else:
                        streak = 0.0
                else:
                    current_idle = 0.0
                    density = 0.0
                    fullscreen = False
                    typing_burst = False
                    streak = 0.0

                profile = (
                    conn.execute(
                        "SELECT * FROM rhythm_app_profiles WHERE process_key = ?",
                        (pkey,),
                    ).fetchone()
                    if pkey
                    else None
                )
                if not pkey:
                    domain_bucket = "general"
                elif profile is not None:
                    domain_bucket = str(profile["domain_bucket"])
                elif latest is not None:
                    domain_bucket = latest.domain_bucket
                else:
                    domain_bucket = self._classify_deterministic(
                        pkey, "", fullscreen, density
                    )
                if domain_bucket not in VALID_DOMAIN_BUCKETS:
                    domain_bucket = "general"

                prior = conn.execute(
                    "SELECT * FROM rhythm_domain_priors WHERE domain_bucket = ?",
                    (domain_bucket,),
                ).fetchone()

                if profile is not None:
                    app_value = _finite_float(
                        profile["receptivity_ewma"], DEFAULT_RECEPTIVITY
                    )
                    app_count = int(profile["feedback_count"])
                    sample_count = int(profile["sample_count"])
                else:
                    app_value = (
                        _finite_float(prior["receptivity_ewma"], DEFAULT_RECEPTIVITY)
                        if prior is not None
                        else DEFAULT_RECEPTIVITY
                    )
                    app_count = 0
                    sample_count = 0
                domain_value = (
                    _finite_float(prior["receptivity_ewma"], DEFAULT_RECEPTIVITY)
                    if prior is not None
                    else DEFAULT_RECEPTIVITY
                )
                domain_count = (
                    int(prior["feedback_count"]) if prior is not None else 0
                )

            receptivity = self._blend_receptivity(
                app_value, app_count, domain_value, domain_count
            )

            if current_idle >= 300.0:
                focus_band = "away_idle"
            elif density >= 0.72 or (
                typing_burst and domain_bucket in ("deep_work", "writing")
            ):
                focus_band = "deep_focus"
            elif 0.38 <= density < 0.72:
                focus_band = "light_work"
            elif density < 0.15 and (domain_bucket == "media" or fullscreen):
                focus_band = "passive_media"
            else:
                focus_band = "casual_browse"

            focus_factor = _FOCUS_FACTORS[focus_band]
            receptivity_factor = 1.55 - receptivity
            multiplier = _clamp(
                focus_factor * receptivity_factor, 0.65, 3.00
            )
            base = max(0.0, _finite_float(base_cooldown_sec, 180.0))
            suppress = bool(
                muted
                or (streak >= 45.0 and current_idle < 1.2)
            )
            effective = math.inf if muted else base * multiplier
            confidence = _clamp(
                1.0 - math.exp(-max(0, sample_count) / 8.0), 0.0, 1.0
            )

            return RhythmDecision(
                process_key=pkey,
                domain_bucket=domain_bucket,
                focus_band=focus_band,
                cooldown_multiplier=multiplier,
                effective_cooldown_sec=effective,
                recommended_posture=_POSTURES[focus_band],
                receptivity_score=receptivity,
                confidence=confidence,
                suppress_proactive=suppress,
            )

    # ========================================================================
    # Reset and read-only snapshot
    # ========================================================================
    def reset_spectrum(self, process_name: str | None = None) -> int:
        """
        Reset all learned rhythm state (process_name=None) or only one app.

        A single-app reset removes that app's profile and telemetry.  If the
        matching domain prior's entire evidence came from this app, that prior
        is removed too, so the app genuinely returns to 0.55 neutral.
        """
        with self._lock:
            with self.db._lock:
                conn = self.db.ensure_open()
                if process_name is None:
                    removed = int(
                        conn.execute("SELECT COUNT(*) FROM rhythm_app_profiles").fetchone()[0]
                    )
                    conn.execute("DELETE FROM rhythm_app_profiles")
                    conn.execute("DELETE FROM rhythm_domain_priors")
                    conn.commit()
                    self._clear_memory()
                    return removed

                pkey = self._normalize_process_key(process_name)
                if not pkey:
                    return 0
                row = conn.execute(
                    "SELECT domain_bucket, feedback_count FROM rhythm_app_profiles WHERE process_key = ?",
                    (pkey,),
                ).fetchone()
                if row is None:
                    self._clear_memory(pkey)
                    return 0

                domain_bucket = str(row["domain_bucket"])
                conn.execute(
                    "DELETE FROM rhythm_app_profiles WHERE process_key = ?", (pkey,)
                )
                # Preserve a shared prior whenever another app in this domain
                # still relies on it.  If this was the last app in the domain,
                # dropping the orphaned prior lets the app return to 0.55.
                remaining_in_domain = int(
                    conn.execute(
                        "SELECT COUNT(*) FROM rhythm_app_profiles WHERE domain_bucket = ?",
                        (domain_bucket,),
                    ).fetchone()[0]
                )
                if remaining_in_domain == 0:
                    conn.execute(
                        "DELETE FROM rhythm_domain_priors WHERE domain_bucket = ?",
                        (domain_bucket,),
                    )
                conn.commit()
                self._clear_memory(pkey)
                return 1

    def get_spectrum_snapshot(self, limit: int = 30) -> dict[str, Any]:
        """Return a JSON-friendly window snapshot, domain priors, and top profiles."""
        try:
            clean_limit = max(0, int(limit))
        except (TypeError, ValueError):
            clean_limit = 30

        with self._lock:
            with self.db._lock:
                conn = self.db.ensure_open()
                if self._latest:
                    latest = max(self._latest.values(), key=lambda s: s.ts)
                else:
                    latest = None

                if latest is not None:
                    current_density = self._recent_density_at(
                        latest.process_key, latest.ts
                    )
                    sample_count_60s = sum(
                        1
                        for sample in self._samples
                        if sample.process_key == latest.process_key
                        and latest.ts - DENSITY_WINDOW_SEC
                        <= sample.ts
                        <= latest.ts
                    )
                    active_window: dict[str, Any] = {
                        "process_key": latest.process_key,
                        "domain_bucket": latest.domain_bucket,
                        "window_title": latest.window_title,
                        "idle_seconds": latest.idle_seconds,
                        "is_fullscreen": latest.is_fullscreen,
                        "typing_burst": latest.typing_burst,
                        "recent_density": current_density,
                        "recent_activity_density": current_density,
                        "continuous_active_streak_sec": latest.continuous_active_streak_sec,
                        "samples_in_60s": sample_count_60s,
                        "window_title_fragment": latest.window_title[:80],
                        "ts": latest.ts,
                    }
                else:
                    active_window = {
                        "process_key": "",
                        "domain_bucket": "general",
                        "window_title": "",
                        "idle_seconds": 0.0,
                        "is_fullscreen": False,
                        "typing_burst": False,
                        "recent_density": 0.0,
                        "recent_activity_density": 0.0,
                        "continuous_active_streak_sec": 0.0,
                        "samples_in_60s": 0,
                        "window_title_fragment": "",
                        "ts": 0.0,
                    }

                domain_rows = conn.execute(
                    """
                    SELECT domain_bucket, receptivity_ewma, feedback_count, updated_ts
                    FROM rhythm_domain_priors
                    ORDER BY feedback_count DESC, domain_bucket ASC
                    """
                ).fetchall()
                domain_priors = [
                    {
                        "domain_bucket": str(row["domain_bucket"]),
                        "receptivity_ewma": _finite_float(
                            row["receptivity_ewma"], DEFAULT_RECEPTIVITY
                        ),
                        "feedback_count": int(row["feedback_count"]),
                        "updated_ts": _finite_float(row["updated_ts"], 0.0),
                    }
                    for row in domain_rows
                ]

                profile_rows = conn.execute(
                    """
                    SELECT process_key, domain_bucket, ewma_activity_density,
                           receptivity_ewma, sample_count, feedback_count,
                           positive_count, negative_count, vector_namespace,
                           centroid_blob IS NOT NULL AS has_vector, updated_ts
                    FROM rhythm_app_profiles
                    ORDER BY (sample_count + feedback_count) DESC,
                             updated_ts DESC, process_key ASC
                    LIMIT ?
                    """,
                    (clean_limit,),
                ).fetchall()
                app_profiles = [
                    {
                        "process_key": str(row["process_key"]),
                        "domain_bucket": str(row["domain_bucket"]),
                        "ewma_activity_density": _finite_float(
                            row["ewma_activity_density"], DEFAULT_ACTIVITY_DENSITY
                        ),
                        "receptivity_ewma": _finite_float(
                            row["receptivity_ewma"], DEFAULT_RECEPTIVITY
                        ),
                        "sample_count": int(row["sample_count"]),
                        "feedback_count": int(row["feedback_count"]),
                        "positive_count": int(row["positive_count"]),
                        "negative_count": int(row["negative_count"]),
                        "vector_namespace": str(row["vector_namespace"] or ""),
                        "has_vector": bool(row["has_vector"]),
                        "updated_ts": _finite_float(row["updated_ts"], 0.0),
                    }
                    for row in profile_rows
                ]

        return {
            "active_window": active_window,
            "window": active_window,
            "domain_priors": domain_priors,
            "domains": domain_priors,
            "top_app_profiles": app_profiles,
            "app_profiles": app_profiles,
            "top_profiles": app_profiles,
            "telemetry_window_seconds": TELEMETRY_WINDOW_SEC,
            "density_window_seconds": DENSITY_WINDOW_SEC,
        }
