# -*- coding: utf-8 -*-
"""
Workshop Parallel Timeline & Partner Letter Scheduler (`companion_core/timeline_engine.py`).

Pure backend mechanism for:
- Loading & validating external `eras/<era_id>/workshop_events.json`
- SQLite cooldown history & unread partner letterbox persistence
- Bidirectional resonance selection (tag matching + optional `bge-m3` vector similarity)
"""

from __future__ import annotations

from array import array
from dataclasses import dataclass
from datetime import datetime
import hashlib
import json
from pathlib import Path
import time
from typing import Any

from companion_core.embeddings import LocalEmbeddingService, cosine_similarity
from companion_core.storage import CompanionDatabase

VALID_KINDS = frozenset({"daily_episode", "partner_letter"})
VALID_TIME_SLOTS = frozenset({"morning", "afternoon", "evening", "late_night", "any"})


@dataclass(frozen=True)
class WorkshopEvent:
    event_id: str
    era_id: str
    kind: str
    sender: str = ""
    time_slots: tuple[str, ...] = ("any",)
    resonance_tags: tuple[str, ...] = ()
    resonance_query: str = ""
    min_affection: float = 0.0
    cooldown_days: float = 7.0
    title: str = ""
    prompt_fact: str = ""
    letter_excerpt: str = ""


def classify_time_slot(local_dt: datetime) -> str:
    """Map local datetime to one of: morning, afternoon, evening, late_night."""
    h = local_dt.hour
    if 5 <= h < 11:
        return "morning"
    if 11 <= h < 17:
        return "afternoon"
    if 17 <= h < 23:
        return "evening"
    return "late_night"


def validate_workshop_events_payload(
    data: Any,
    *,
    expected_era_id: str = "",
) -> tuple[list[WorkshopEvent], list[str]]:
    """Validate raw JSON payload into `(valid_events, error_messages)`."""
    errors: list[str] = []
    valid: list[WorkshopEvent] = []

    if isinstance(data, dict) and "events" in data:
        raw_list = data["events"]
    elif isinstance(data, list):
        raw_list = data
    else:
        return [], ["Payload must be a list of event objects or a dict with an 'events' list."]

    if not isinstance(raw_list, list):
        return [], ["'events' field must be a list."]

    seen_ids: set[str] = set()
    for idx, item in enumerate(raw_list):
        prefix = f"events[{idx}]"
        if not isinstance(item, dict):
            errors.append(f"{prefix}: item must be a JSON object.")
            continue

        event_id = str(item.get("event_id") or "").strip()
        if not event_id:
            errors.append(f"{prefix}: missing required 'event_id'.")
            continue
        if event_id in seen_ids:
            errors.append(f"{prefix}: duplicate event_id '{event_id}'.")
            continue

        era_id = str(item.get("era_id") or expected_era_id).strip()
        if not era_id:
            errors.append(f"{prefix} ({event_id}): missing 'era_id'.")
            continue

        kind = str(item.get("kind") or "").strip()
        if kind not in VALID_KINDS:
            errors.append(f"{prefix} ({event_id}): invalid kind '{kind}'.")
            continue

        raw_slots = item.get("time_slots", ["any"])
        if not isinstance(raw_slots, (list, tuple)) or not raw_slots:
            errors.append(f"{prefix} ({event_id}): 'time_slots' must be a non-empty list.")
            continue
        slots: list[str] = []
        bad_slot = False
        for s in raw_slots:
            s_str = str(s).strip()
            if s_str not in VALID_TIME_SLOTS:
                errors.append(f"{prefix} ({event_id}): invalid time_slot '{s_str}'.")
                bad_slot = True
                break
            slots.append(s_str)
        if bad_slot:
            continue

        title = str(item.get("title") or "").strip()
        prompt_fact = str(item.get("prompt_fact") or "").strip()
        if not title or not prompt_fact:
            errors.append(f"{prefix} ({event_id}): 'title' and 'prompt_fact' are required.")
            continue

        raw_tags = item.get("resonance_tags") or []
        tags = tuple(str(t).strip() for t in raw_tags if str(t).strip()) if isinstance(raw_tags, (list, tuple)) else ()

        try:
            min_affection = float(item.get("min_affection", 0.0))
            cooldown_days = float(item.get("cooldown_days", 7.0))
        except (TypeError, ValueError):
            errors.append(f"{prefix} ({event_id}): 'min_affection' and 'cooldown_days' must be numeric.")
            continue

        seen_ids.add(event_id)
        valid.append(
            WorkshopEvent(
                event_id=event_id,
                era_id=era_id,
                kind=kind,
                sender=str(item.get("sender") or "").strip(),
                time_slots=tuple(slots),
                resonance_tags=tags,
                resonance_query=str(item.get("resonance_query") or "").strip(),
                min_affection=min_affection,
                cooldown_days=cooldown_days,
                title=title,
                prompt_fact=prompt_fact,
                letter_excerpt=str(item.get("letter_excerpt") or "").strip(),
            )
        )

    return valid, errors


class WorkshopTimelineEngine:
    """Manages parallel workshop episodes and partner letters with cooldowns & resonance."""

    def __init__(
        self,
        db: CompanionDatabase,
        eras_dir: Path | None = None,
        embedder: LocalEmbeddingService | None = None,
    ) -> None:
        self.db = db
        self.eras_dir = eras_dir
        self.embedder = embedder
        self._memory_events: dict[str, list[WorkshopEvent]] = {}
        self._schema_ready = False

    def ensure_schema(self) -> None:
        if self._schema_ready:
            return
        conn = self.db.ensure_open()
        with self.db._lock:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS workshop_event_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    era_id TEXT NOT NULL,
                    event_id TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    sender TEXT NOT NULL DEFAULT '',
                    title TEXT NOT NULL,
                    letter_excerpt TEXT NOT NULL DEFAULT '',
                    is_read INTEGER NOT NULL DEFAULT 0,
                    triggered_ts REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_workshop_event_history_lookup
                    ON workshop_event_history (era_id, event_id, triggered_ts);

                CREATE TABLE IF NOT EXISTS workshop_event_vectors (
                    era_id TEXT NOT NULL,
                    event_id TEXT NOT NULL,
                    namespace TEXT NOT NULL,
                    dim INTEGER NOT NULL,
                    vector_blob BLOB NOT NULL,
                    PRIMARY KEY (era_id, event_id, namespace)
                );
                """
            )
            conn.commit()
        self._schema_ready = True

    def register_events_in_memory(self, era_id: str, events: list[WorkshopEvent | dict[str, Any]]) -> list[str]:
        """Register or hot-inject events for `era_id` in memory. Returns validation errors."""
        if not events:
            self._memory_events[era_id] = []
            return []
        if all(isinstance(e, WorkshopEvent) for e in events):
            self._memory_events[era_id] = list(events)  # type: ignore[arg-type]
            return []
        valid, errors = validate_workshop_events_payload(events, expected_era_id=era_id)
        self._memory_events[era_id] = valid
        return errors

    def load_era_events(self, era_id: str) -> list[WorkshopEvent]:
        """Load events from memory or `eras/<era_id>/workshop_events.json`. Missing file -> `[]`."""
        if era_id in self._memory_events:
            return self._memory_events[era_id]
        if self.eras_dir is None:
            return []
        path = self.eras_dir / era_id / "workshop_events.json"
        if not path.is_file():
            return []
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return []
        valid, _ = validate_workshop_events_payload(raw, expected_era_id=era_id)
        self._memory_events[era_id] = valid
        return valid

    def _get_last_triggered_map(self, era_id: str) -> dict[str, float]:
        self.ensure_schema()
        conn = self.db.ensure_open()
        with self.db._lock:
            rows = conn.execute(
                """
                SELECT event_id, MAX(triggered_ts) AS last_ts
                FROM workshop_event_history
                WHERE era_id = ?
                GROUP BY event_id
                """,
                (era_id,),
            ).fetchall()
        return {str(r["event_id"]): float(r["last_ts"]) for r in rows}

    def _get_cached_vector(self, era_id: str, event_id: str, namespace: str) -> array | None:
        self.ensure_schema()
        conn = self.db.ensure_open()
        with self.db._lock:
            row = conn.execute(
                """
                SELECT dim, vector_blob FROM workshop_event_vectors
                WHERE era_id = ? AND event_id = ? AND namespace = ?
                """,
                (era_id, event_id, namespace),
            ).fetchone()
        if row is None:
            return None
        vec = array("f")
        vec.frombytes(row["vector_blob"])
        return vec

    def _save_cached_vector(self, era_id: str, event_id: str, namespace: str, vec: array) -> None:
        self.ensure_schema()
        conn = self.db.ensure_open()
        with self.db._lock:
            conn.execute(
                """
                INSERT OR REPLACE INTO workshop_event_vectors (era_id, event_id, namespace, dim, vector_blob)
                VALUES (?, ?, ?, ?, ?)
                """,
                (era_id, event_id, namespace, len(vec), vec.tobytes()),
            )
            conn.commit()

    async def select_eligible_event(
        self,
        *,
        era_id: str,
        affection_score: float = 10.0,
        user_state_text: str = "",
        local_dt: datetime | None = None,
        now_ts: float | None = None,
        prefer_kind: str | None = None,
    ) -> dict[str, Any] | None:
        """Filter eligible events and score resonance WITHOUT writing history consumption yet."""
        self.ensure_schema()
        events = self.load_era_events(era_id)
        if not events:
            return None

        dt = local_dt or datetime.now()
        ts = float(now_ts if now_ts is not None else time.time())
        slot = classify_time_slot(dt)
        last_map = self._get_last_triggered_map(era_id)

        candidates: list[WorkshopEvent] = []
        for ev in events:
            if "any" not in ev.time_slots and slot not in ev.time_slots:
                continue
            if affection_score < ev.min_affection:
                continue
            last_ts = last_map.get(ev.event_id)
            if last_ts is not None and (ts - last_ts) < (ev.cooldown_days * 86400.0):
                continue
            candidates.append(ev)

        if not candidates:
            return None

        clean_state = (user_state_text or "").strip()
        state_lower = clean_state.lower()
        state_vec: array | None = None
        vec_ns = ""
        if self.embedder is not None and clean_state:
            state_vec, vec_ns = await self.embedder.embed_or_none(clean_state)

        date_seed = dt.strftime("%Y-%m-%d")
        best_ev: WorkshopEvent | None = None
        best_score = -1.0
        best_tag_score = 0.0
        best_vec_score = 0.0

        for ev in candidates:
            tag_score = 0.0
            if ev.resonance_tags and state_lower:
                hits = sum(1 for t in ev.resonance_tags if t.lower() in state_lower)
                tag_score = hits / len(ev.resonance_tags)

            vec_score = 0.0
            if state_vec is not None and vec_ns and ev.resonance_query:
                ev_vec = self._get_cached_vector(era_id, ev.event_id, vec_ns)
                if ev_vec is None and self.embedder is not None:
                    fetched_vec, fetched_ns = await self.embedder.embed_or_none(ev.resonance_query)
                    if fetched_vec is not None and fetched_ns == vec_ns:
                        self._save_cached_vector(era_id, ev.event_id, vec_ns, fetched_vec)
                        ev_vec = fetched_vec
                if ev_vec is not None:
                    vec_score = max(0.0, cosine_similarity(state_vec, ev_vec))

            prefer_bonus = 0.15 if (prefer_kind and ev.kind == prefer_kind) else 0.0
            tie_digest = hashlib.sha256(f"{date_seed}:{ev.event_id}".encode("utf-8")).hexdigest()
            tie_breaker = int(tie_digest[:8], 16) / 0xFFFFFFFF * 1e-6

            total_score = tag_score * 0.5 + vec_score * 0.5 + prefer_bonus + tie_breaker
            if best_ev is None or total_score > best_score:
                best_ev = ev
                best_score = total_score
                best_tag_score = tag_score
                best_vec_score = vec_score

        assert best_ev is not None
        return {
            "history_id": 0,
            "era_id": best_ev.era_id,
            "event_id": best_ev.event_id,
            "kind": best_ev.kind,
            "sender": best_ev.sender,
            "title": best_ev.title,
            "prompt_fact": best_ev.prompt_fact,
            "letter_excerpt": best_ev.letter_excerpt,
            "time_slot": slot,
            "score": round(best_score, 6),
            "tag_score": round(best_tag_score, 6),
            "vec_score": round(best_vec_score, 6),
            "triggered_ts": ts,
        }

    def commit_event_consumed(self, snapshot: dict[str, Any], *, now_ts: float | None = None) -> dict[str, Any]:
        """Persist a selected workshop event into `workshop_event_history` once actually spoken."""
        self.ensure_schema()
        ts = float(now_ts if now_ts is not None else snapshot.get("triggered_ts") or time.time())
        conn = self.db.ensure_open()
        with self.db._lock:
            cur = conn.execute(
                """
                INSERT INTO workshop_event_history
                    (era_id, event_id, kind, sender, title, letter_excerpt, is_read, triggered_ts)
                VALUES (?, ?, ?, ?, ?, ?, 0, ?)
                """,
                (
                    str(snapshot.get("era_id") or "a17_novice"),
                    str(snapshot.get("event_id") or ""),
                    str(snapshot.get("kind") or "daily_vignette"),
                    str(snapshot.get("sender") or ""),
                    str(snapshot.get("title") or ""),
                    str(snapshot.get("letter_excerpt") or ""),
                    ts,
                ),
            )
            conn.commit()
            history_id = int(cur.lastrowid or 0)
        committed = dict(snapshot)
        committed["history_id"] = history_id
        committed["triggered_ts"] = ts
        return committed

    async def select_and_consume_event(
        self,
        *,
        era_id: str,
        affection_score: float = 10.0,
        user_state_text: str = "",
        local_dt: datetime | None = None,
        now_ts: float | None = None,
        prefer_kind: str | None = None,
    ) -> dict[str, Any] | None:
        """Filter eligible events, score resonance, consume winner into history, and return snapshot."""
        cand = await self.select_eligible_event(
            era_id=era_id,
            affection_score=affection_score,
            user_state_text=user_state_text,
            local_dt=local_dt,
            now_ts=now_ts,
            prefer_kind=prefer_kind,
        )
        if cand is None:
            return None
        return self.commit_event_consumed(cand, now_ts=cand["triggered_ts"])

    def list_partner_letters(
        self,
        era_id: str | None = None,
        unread_only: bool = False,
        limit: int = 30,
    ) -> list[dict[str, Any]]:
        """Query partner letters from `workshop_event_history` for the journal letterbox."""
        self.ensure_schema()
        clauses = ["kind = 'partner_letter'"]
        params: list[Any] = []
        if era_id:
            clauses.append("era_id = ?")
            params.append(era_id)
        if unread_only:
            clauses.append("is_read = 0")
        params.append(max(1, int(limit)))

        sql = f"""
            SELECT id, era_id, event_id, sender, title, letter_excerpt, is_read, triggered_ts
            FROM workshop_event_history
            WHERE {' AND '.join(clauses)}
            ORDER BY triggered_ts DESC, id DESC
            LIMIT ?
        """
        conn = self.db.ensure_open()
        with self.db._lock:
            rows = conn.execute(sql, params).fetchall()
        return [
            {
                "history_id": int(r["id"]),
                "era_id": str(r["era_id"]),
                "event_id": str(r["event_id"]),
                "sender": str(r["sender"]),
                "title": str(r["title"]),
                "letter_excerpt": str(r["letter_excerpt"]),
                "is_read": bool(r["is_read"]),
                "triggered_ts": float(r["triggered_ts"]),
            }
            for r in rows
        ]

    def mark_letter_read(self, history_id: int) -> bool:
        """Mark a partner letter as read. Returns True if a row was updated."""
        self.ensure_schema()
        conn = self.db.ensure_open()
        with self.db._lock:
            cur = conn.execute(
                "UPDATE workshop_event_history SET is_read = 1 WHERE id = ? AND kind = 'partner_letter'",
                (int(history_id),),
            )
            conn.commit()
            return cur.rowcount > 0
