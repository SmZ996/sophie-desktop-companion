# -*- coding: utf-8 -*-
"""
SQLite (WAL + FTS5) store for:
1. `app_cognition`: Real desktop application accompaniment stats (`launch_count`, `accompanied_seconds`),
   4-stage otherworld cognition lock (`Stage 0..3`), secret web-probe objective visual phenomenon cache,
   and user-taught `sophie_notes`.
2. `alchemy_recipes`: Milestone "✦ 炼金配方灵光一闪" entries inspired by accompanying the user's apps.
3. `handbook_entries` + FTS5: Long-term companionship memories, user-pinned chat bubbles ("📖 记入手账"),
   and episode summaries isolated/tagged by `era_id`.
4. `affection_state` & `affection_log`: MaiBot `feyumy`-inspired 6-tier affection score `[-20, 100]`,
   damping counters, lock state, and recent score-change audit trail.
"""

from __future__ import annotations

import json
from pathlib import Path
import re
import sqlite3
import threading
import time
from typing import Any

from companion_core.config import REPO_ROOT
from companion_core.embeddings import cosine_similarity, pack_vector_blob, unpack_vector_blob

_ASCII_WORD_RE = re.compile(r"[A-Za-z0-9_]+")
_CJK_RUN_RE = re.compile(r"[\u4e00-\u9fff]+")


def tokenize_fts(text: str) -> str:
    tokens: list[str] = []
    for w in _ASCII_WORD_RE.findall(text or ""):
        low = w.lower()
        if low:
            tokens.append(low)
    for run in _CJK_RUN_RE.findall(text or ""):
        n = len(run)
        if n == 1:
            tokens.append(run)
        else:
            for i in range(n - 1):
                tokens.append(run[i : i + 2])
            for ch in run:
                tokens.append(ch)
    return " ".join(tokens)


def build_fts_match_query(query: str) -> str:
    toks = tokenize_fts(query).split()
    if not toks:
        return ""
    seen: set[str] = set()
    out: list[str] = []
    for t in toks:
        if t in seen:
            continue
        seen.add(t)
        safe = t.replace('"', "")
        if safe:
            out.append(f'"{safe}"')
        if len(out) >= 20:
            break
    return " OR ".join(out)


def compute_cognition_stage(
    launch_count: int,
    accompanied_minutes: float,
    has_user_taught_note: bool,
) -> tuple[int, str]:
    """Map real accompaniment telemetry to the 4-stage otherworld knowledge lock (Design §3.1)."""
    if accompanied_minutes >= 1800.0:  # 30 hours+
        return 3, "Stage 3 · 老搭档里程碑"
    if accompanied_minutes >= 300.0:  # 5 ~ 30 hours
        return 2, "Stage 2 · 默契常客"
    if has_user_taught_note or accompanied_minutes >= 30.0 or (launch_count >= 3 and accompanied_minutes >= 5.0):
        return 1, "Stage 1 · 懵懂学舌"
    return 0, "Stage 0 · 初见未知"


# Built-in otherworld alchemy recipe inspiration templates for milestone unlocks!
BUILTIN_RECIPE_INSPIRATIONS: list[dict[str, Any]] = [
    {
        "match_keywords": ("cs2", "valorant", "tarkov", "escapefromtarkov", "apex", "overwatch", "pubg", "helldivers"),
        "recipe_id": "dazzling_uni_bag",
        "title": "《超眩目海胆闪光袋》",
        "ingredients": "金色海胆 ×3 · 雷鸣结晶 ×1 · 噗尼噗尼珠·蓝 ×2",
        "sophie_quote": "看你在那个铁管喷火的遗迹里老是被白光闪得捂眼睛，要是我把发光海胆塞进布袋里调合一下，丢出去一定也能让魔物晕头转向！",
    },
    {
        "match_keywords": ("code", "cursor", "pycharm", "idea", "devenv", "windsurf", "wezterm", "windowsterminal", "powershell"),
        "recipe_id": "rune_clarity_tea",
        "title": "《清醒薄荷符文茶》",
        "ingredients": "基尔亨薄荷 ×2 · 清澈山泉 ×1 · 星辰砂糖 ×1",
        "sophie_quote": "看你对着黑石板上密密麻麻的五彩符文阵一坐就是大半天，一定很费脑力吧！泡一壶清凉回神的薄荷茶放在大锅边温着给你！",
    },
    {
        "match_keywords": ("chrome", "msedge", "firefox", "arc", "brave"),
        "recipe_id": "thousand_scroll_lens",
        "title": "《万象速览水晶镜》",
        "ingredients": "打磨水晶片 ×2 · 银丝线 ×1 · 忘却草露水 ×1",
        "sophie_quote": "这面玻璃板上居然能一页一页翻出几百张不同的画卷！要是给普拉芙妲也配一副能自动挑重点的水晶眼镜就好啦！",
    },
    {
        "match_keywords": ("cloudmusic", "qqmusic", "spotify", "foobar", "potplayer", "bilibili", "vlc"),
        "recipe_id": "echoing_breeze_chime",
        "title": "《留声微风八音瓶》",
        "ingredients": "共鸣水晶碎屑 ×2 · 妖精风铃草 ×1 · 玻璃烧瓶 ×1",
        "sophie_quote": "没有吟游诗人在房间里，盒子却能自己唱出这么好听的曲子！我也想调合一个能把工坊风声和琴声存起来的玻璃瓶！",
    },
    {
        "match_keywords": ("eldenring", "genshin", "starrail", "wuwa", "atelier", "sophie", "monsterhunter", "cyberpunk", "bg3"),
        "recipe_id": "traveler_stamina_sweets",
        "title": "《远征旅人的噗尼软糖》",
        "ingredients": "七彩噗尼果冻 ×2 · 蜂蜜 ×2 · 太阳花蜜粉 ×1",
        "sophie_quote": "去那么广阔危险的异界冒险，包里怎么能不备点甜甜的恢复点心呢？嚼一颗马上就能恢复精神继续出发啦！",
    },
]

FALLBACK_MILESTONE_RECIPE = {
    "recipe_id": "resonance_warm_milk",
    "title": "《共鸣暖心蜂蜜热奶》",
    "ingredients": "基尔亨鲜奶 ×2 · 金色蜂巢蜜 ×1 · 暖身肉桂粉 ×1",
    "sophie_quote": "不知不觉隔着这面发光玻璃板陪了你这么久！调合一杯暖乎乎的蜂蜜热牛奶，以后不管忙什么我都在这边陪你！",
}


class CompanionDatabase:
    """Thread-safe SQLite database backing world cognition, observation handbook, memories & affection."""

    def __init__(self, db_path: str | Path | None = None) -> None:
        resolved = Path(db_path) if db_path else (REPO_ROOT / "data" / "sophie_companion.db")
        if not resolved.is_absolute() and str(resolved) != ":memory:":
            resolved = REPO_ROOT / resolved
        self.db_path = resolved
        self._lock = threading.RLock()
        self._conn: sqlite3.Connection | None = None
        self.ensure_open()

    def ensure_open(self) -> sqlite3.Connection:
        with self._lock:
            if self._conn is None:
                if str(self.db_path) != ":memory:":
                    self.db_path.parent.mkdir(parents=True, exist_ok=True)
                conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
                conn.row_factory = sqlite3.Row
                self._init_schema(conn)
                self._conn = conn
            return self._conn

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                try:
                    self._conn.close()
                except Exception:
                    pass
                self._conn = None

    @staticmethod
    def _init_schema(conn: sqlite3.Connection) -> None:
        cur = conn.cursor()
        cur.execute("PRAGMA journal_mode=WAL;")
        cur.execute("PRAGMA synchronous=NORMAL;")
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS app_cognition (
                process_key TEXT PRIMARY KEY,
                display_name TEXT NOT NULL,
                last_window_title TEXT NOT NULL DEFAULT '',
                launch_count INTEGER NOT NULL DEFAULT 1,
                accompanied_seconds REAL NOT NULL DEFAULT 0.0,
                web_phenomenon TEXT NOT NULL DEFAULT '',
                web_probed INTEGER NOT NULL DEFAULT 0,
                sophie_notes TEXT NOT NULL DEFAULT '',
                recipe_unlocked INTEGER NOT NULL DEFAULT 0,
                first_seen_ts REAL NOT NULL,
                last_seen_ts REAL NOT NULL
            );
            """
        )
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS alchemy_recipes (
                recipe_id TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                ingredients TEXT NOT NULL,
                sophie_quote TEXT NOT NULL,
                source_app TEXT NOT NULL DEFAULT '',
                era_id TEXT NOT NULL DEFAULT 'a17_novice',
                unlocked_ts REAL NOT NULL
            );
            """
        )
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS handbook_entries (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                kind TEXT NOT NULL,          -- 'pinned_quote' | 'memory_fact' | 'episode' | 'app_note'
                era_id TEXT NOT NULL DEFAULT 'a17_novice',
                title TEXT NOT NULL DEFAULT '',
                content TEXT NOT NULL,
                ja_voice TEXT NOT NULL DEFAULT '',
                fts_tokens TEXT NOT NULL DEFAULT '',
                created_ts REAL NOT NULL
            );
            """
        )
        cur.execute(
            """
            CREATE VIRTUAL TABLE IF NOT EXISTS handbook_fts USING fts5(
                fts_tokens,
                content='handbook_entries',
                content_rowid='id'
            );
            """
        )
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS handbook_vectors (
                entry_id INTEGER NOT NULL,
                namespace TEXT NOT NULL,
                dim INTEGER NOT NULL,
                vector_blob BLOB NOT NULL,
                updated_ts REAL NOT NULL,
                PRIMARY KEY (entry_id, namespace)
            );
            """
        )
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS affection_state (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                score REAL NOT NULL DEFAULT 10.0,
                locked INTEGER NOT NULL DEFAULT 0,
                last_eval_ts REAL NOT NULL DEFAULT 0.0,
                daily_date TEXT NOT NULL DEFAULT '',
                daily_eval_count INTEGER NOT NULL DEFAULT 0,
                consecutive_negatives INTEGER NOT NULL DEFAULT 0,
                daily_greeted_date TEXT NOT NULL DEFAULT '',
                daily_touch_gain REAL NOT NULL DEFAULT 0.0
            );
            """
        )
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS affection_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                delta REAL NOT NULL,
                score_after REAL NOT NULL,
                source TEXT NOT NULL,        -- 'dialog_eval' | 'touch' | 'daily_greet' | 'manual'
                reason TEXT NOT NULL,
                created_ts REAL NOT NULL
            );
            """
        )
        cur.execute(
            "INSERT OR IGNORE INTO affection_state (id, score, locked) VALUES (1, 10.0, 0);"
        )
        try:
            cur.execute("ALTER TABLE app_cognition ADD COLUMN last_seen_pid INTEGER NOT NULL DEFAULT 0;")
        except sqlite3.OperationalError:
            pass
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS pending_chat_turns (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                era_id TEXT NOT NULL DEFAULT 'a17_novice',
                user_text TEXT NOT NULL,
                assistant_text TEXT NOT NULL,
                fg_app_json TEXT NOT NULL DEFAULT '{}',
                created_ts REAL NOT NULL
            );
            """
        )
        conn.commit()

    # =========================================================================
    # App Cognition & Otherworld 4-Stage Knowledge Lock
    # =========================================================================
    @staticmethod
    def normalize_process_key(process_name: str) -> str:
        clean = (process_name or "").strip().lower()
        if clean.endswith(".exe"):
            clean = clean[:-4]
        return clean

    def record_foreground_sample(
        self,
        process_name: str,
        window_title: str,
        delta_seconds: float,
        *,
        is_new_switch: bool = False,
        pid: int = 0,
    ) -> dict[str, Any]:
        pkey = self.normalize_process_key(process_name)
        if not pkey:
            return {}
        now = time.time()
        disp = (process_name or pkey).strip()
        clean_title = (window_title or "").strip()[:140]
        clean_pid = max(0, int(pid or 0))

        with self._lock:
            conn = self.ensure_open()
            row = conn.execute(
                "SELECT * FROM app_cognition WHERE process_key = ?", (pkey,)
            ).fetchone()
            is_first_ever = row is None
            if is_first_ever:
                conn.execute(
                    """
                    INSERT INTO app_cognition (
                        process_key, display_name, last_window_title, launch_count,
                        accompanied_seconds, first_seen_ts, last_seen_ts, last_seen_pid
                    ) VALUES (?, ?, ?, 1, ?, ?, ?, ?)
                    """,
                    (pkey, disp, clean_title, max(0.0, float(delta_seconds)), now, now, clean_pid),
                )
            else:
                prev_pid = int(row["last_seen_pid"]) if "last_seen_pid" in row.keys() else 0
                prev_seen_ts = float(row["last_seen_ts"] or 0.0)
                if clean_pid > 0:
                    inc_launch = 1 if (prev_pid > 0 and clean_pid != prev_pid) else 0
                    next_pid = clean_pid
                else:
                    inc_launch = 1 if (is_new_switch and (now - prev_seen_ts) >= 1800.0) else 0
                    next_pid = prev_pid
                conn.execute(
                    """
                    UPDATE app_cognition
                    SET last_window_title = CASE WHEN ? != '' THEN ? ELSE last_window_title END,
                        launch_count = launch_count + ?,
                        accompanied_seconds = accompanied_seconds + ?,
                        last_seen_ts = ?,
                        last_seen_pid = ?
                    WHERE process_key = ?
                    """,
                    (clean_title, clean_title, inc_launch, max(0.0, float(delta_seconds)), now, next_pid, pkey),
                )
            conn.commit()
            updated = self.get_app_cognition(pkey)
            updated["is_first_ever"] = is_first_ever
            return updated

    def enqueue_pending_turn(
        self,
        *,
        era_id: str,
        user_text: str,
        assistant_text: str,
        fg_app: dict[str, Any] | None = None,
        now_ts: float | None = None,
    ) -> int:
        now = float(now_ts if now_ts is not None else time.time())
        fg_json = json.dumps(fg_app or {}, ensure_ascii=False)
        with self._lock:
            conn = self.ensure_open()
            cur = conn.execute(
                """
                INSERT INTO pending_chat_turns (era_id, user_text, assistant_text, fg_app_json, created_ts)
                VALUES (?, ?, ?, ?, ?)
                """,
                ((era_id or "a17_novice").strip() or "a17_novice", user_text, assistant_text, fg_json, now),
            )
            conn.commit()
            return int(cur.lastrowid or 0)

    def list_pending_turns(self, *, era_id: str | None = None, limit: int = 16) -> list[dict[str, Any]]:
        with self._lock:
            conn = self.ensure_open()
            if era_id:
                rows = conn.execute(
                    "SELECT * FROM pending_chat_turns WHERE era_id = ? ORDER BY id ASC LIMIT ?",
                    (str(era_id), max(1, int(limit))),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM pending_chat_turns ORDER BY id ASC LIMIT ?",
                    (max(1, int(limit)),),
                ).fetchall()
            out: list[dict[str, Any]] = []
            for r in rows:
                try:
                    fg = json.loads(r["fg_app_json"] or "{}")
                except Exception:
                    fg = {}
                out.append(
                    {
                        "id": int(r["id"]),
                        "era_id": str(r["era_id"]),
                        "user": str(r["user_text"]),
                        "assistant": str(r["assistant_text"]),
                        "fg_app": fg if isinstance(fg, dict) else {},
                        "ts": float(r["created_ts"]),
                    }
                )
            return out

    def count_pending_turns(self, *, era_id: str | None = None) -> int:
        with self._lock:
            conn = self.ensure_open()
            if era_id:
                row = conn.execute(
                    "SELECT COUNT(*) AS cnt FROM pending_chat_turns WHERE era_id = ?",
                    (str(era_id),),
                ).fetchone()
            else:
                row = conn.execute("SELECT COUNT(*) AS cnt FROM pending_chat_turns").fetchone()
            return int(row["cnt"] or 0) if row else 0

    def delete_pending_turns(self, turn_ids: list[int]) -> int:
        clean_ids = [int(i) for i in turn_ids if int(i) > 0]
        if not clean_ids:
            return 0
        placeholders = ",".join("?" for _ in clean_ids)
        with self._lock:
            conn = self.ensure_open()
            cur = conn.execute(
                f"DELETE FROM pending_chat_turns WHERE id IN ({placeholders})",
                tuple(clean_ids),
            )
            conn.commit()
            return int(cur.rowcount or 0)

    def get_app_cognition(self, process_name_or_key: str) -> dict[str, Any]:
        pkey = self.normalize_process_key(process_name_or_key)
        if not pkey:
            return {}
        with self._lock:
            conn = self.ensure_open()
            row = conn.execute(
                "SELECT * FROM app_cognition WHERE process_key = ?", (pkey,)
            ).fetchone()
            if not row:
                return {}
            return self._format_cognition_row(row)

    @staticmethod
    def _format_cognition_row(row: sqlite3.Row) -> dict[str, Any]:
        mins = round(float(row["accompanied_seconds"]) / 60.0, 2)
        notes = str(row["sophie_notes"] or "").strip()
        stage_num, stage_label = compute_cognition_stage(
            int(row["launch_count"]), mins, bool(notes)
        )
        return {
            "process_key": row["process_key"],
            "display_name": row["display_name"],
            "last_window_title": row["last_window_title"],
            "launch_count": int(row["launch_count"]),
            "accompanied_seconds": round(float(row["accompanied_seconds"]), 1),
            "accompanied_minutes": mins,
            "stage": stage_num,
            "stage_label": stage_label,
            "web_phenomenon": str(row["web_phenomenon"] or ""),
            "web_probed": bool(row["web_probed"]),
            "sophie_notes": notes,
            "recipe_unlocked": bool(row["recipe_unlocked"]),
            "first_seen_ts": float(row["first_seen_ts"]),
            "last_seen_ts": float(row["last_seen_ts"]),
        }

    def list_app_cognitions(self, limit: int = 40) -> list[dict[str, Any]]:
        with self._lock:
            conn = self.ensure_open()
            rows = conn.execute(
                "SELECT * FROM app_cognition ORDER BY accompanied_seconds DESC, last_seen_ts DESC LIMIT ?",
                (max(1, int(limit)),),
            ).fetchall()
            return [self._format_cognition_row(r) for r in rows]

    def save_web_phenomenon(self, process_name_or_key: str, phenomenon: str) -> None:
        pkey = self.normalize_process_key(process_name_or_key)
        if not pkey:
            return
        with self._lock:
            conn = self.ensure_open()
            conn.execute(
                "UPDATE app_cognition SET web_phenomenon = ?, web_probed = 1 WHERE process_key = ?",
                ((phenomenon or "").strip()[:360], pkey),
            )
            conn.commit()

    def save_sophie_app_note(self, process_name_or_key: str, note: str, *, era_id: str = "a17_novice") -> dict[str, Any]:
        pkey = self.normalize_process_key(process_name_or_key)
        clean_note = (note or "").strip()[:400]
        if not pkey:
            return {}
        now = time.time()
        with self._lock:
            conn = self.ensure_open()
            row = conn.execute("SELECT * FROM app_cognition WHERE process_key = ?", (pkey,)).fetchone()
            if not row:
                conn.execute(
                    """
                    INSERT INTO app_cognition (
                        process_key, display_name, launch_count, accompanied_seconds,
                        sophie_notes, first_seen_ts, last_seen_ts
                    ) VALUES (?, ?, 1, 60.0, ?, ?, ?)
                    """,
                    (pkey, process_name_or_key, clean_note, now, now),
                )
            else:
                conn.execute(
                    "UPDATE app_cognition SET sophie_notes = ?, last_seen_ts = ? WHERE process_key = ?",
                    (clean_note, now, pkey),
                )
            conn.commit()
        note_entry_id: int | None = None
        if clean_note:
            note_entry = self.add_handbook_entry(
                kind="app_note",
                title=f"异界器物观测：{pkey}",
                content=clean_note,
                era_id=era_id,
            )
            note_entry_id = int(note_entry["id"])
        out_cog = self.get_app_cognition(pkey)
        if note_entry_id is not None:
            out_cog["note_entry_id"] = note_entry_id
        return out_cog

    def check_and_unlock_milestone_recipe(
        self,
        process_name_or_key: str,
        *,
        era_id: str = "a17_novice",
        min_minutes: float = 15.0,
        force: bool = False,
    ) -> dict[str, Any] | None:
        """Unlock an Atelier Sophie-style recipe inspiration when an app hits accompaniment milestone."""
        cog = self.get_app_cognition(process_name_or_key)
        if not cog:
            return None
        if cog["recipe_unlocked"] and not force:
            return None
        if not force and cog["accompanied_minutes"] < min_minutes:
            return None

        pkey = cog["process_key"]
        chosen = None
        for tmpl in BUILTIN_RECIPE_INSPIRATIONS:
            if any(kw in pkey for kw in tmpl["match_keywords"]):
                chosen = tmpl
                break
        if chosen is None:
            chosen = {
                **FALLBACK_MILESTONE_RECIPE,
                "recipe_id": f"resonance_{pkey[:20]}",
            }

        now = time.time()
        with self._lock:
            conn = self.ensure_open()
            existing = conn.execute(
                "SELECT * FROM alchemy_recipes WHERE recipe_id = ?", (chosen["recipe_id"],)
            ).fetchone()
            conn.execute(
                "UPDATE app_cognition SET recipe_unlocked = 1 WHERE process_key = ?",
                (pkey,),
            )
            if existing and not force:
                conn.commit()
                return None
            conn.execute(
                """
                INSERT OR REPLACE INTO alchemy_recipes (
                    recipe_id, title, ingredients, sophie_quote, source_app, era_id, unlocked_ts
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    chosen["recipe_id"],
                    chosen["title"],
                    chosen["ingredients"],
                    chosen["sophie_quote"],
                    cog["display_name"],
                    era_id,
                    now,
                ),
            )
            conn.commit()
        return {
            "recipe_id": chosen["recipe_id"],
            "title": chosen["title"],
            "ingredients": chosen["ingredients"],
            "sophie_quote": chosen["sophie_quote"],
            "source_app": cog["display_name"],
            "era_id": era_id,
            "unlocked_ts": now,
        }

    def add_custom_recipe(
        self,
        *,
        recipe_id: str,
        title: str,
        ingredients: str,
        sophie_quote: str,
        source_app: str = "",
        era_id: str = "a17_novice",
    ) -> dict[str, Any]:
        now = time.time()
        with self._lock:
            conn = self.ensure_open()
            conn.execute(
                """
                INSERT OR REPLACE INTO alchemy_recipes (
                    recipe_id, title, ingredients, sophie_quote, source_app, era_id, unlocked_ts
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (recipe_id, title, ingredients, sophie_quote, source_app, era_id, now),
            )
            conn.commit()
        return {
            "recipe_id": recipe_id,
            "title": title,
            "ingredients": ingredients,
            "sophie_quote": sophie_quote,
            "source_app": source_app,
            "era_id": era_id,
            "unlocked_ts": now,
        }

    def list_recipes(self) -> list[dict[str, Any]]:
        with self._lock:
            conn = self.ensure_open()
            rows = conn.execute(
                "SELECT * FROM alchemy_recipes ORDER BY unlocked_ts DESC"
            ).fetchall()
            return [dict(r) for r in rows]

    # =========================================================================
    # Handbook Entries & Long-Term FTS5 Memory Recall
    # =========================================================================
    def add_handbook_entry(
        self,
        *,
        kind: str,
        content: str,
        title: str = "",
        ja_voice: str = "",
        era_id: str = "a17_novice",
    ) -> dict[str, Any]:
        clean_content = (content or "").strip()
        if not clean_content:
            raise ValueError("Handbook content cannot be empty")
        now = time.time()
        toks = tokenize_fts(f"{title} {clean_content}")
        with self._lock:
            conn = self.ensure_open()
            cur = conn.execute(
                """
                INSERT INTO handbook_entries (kind, era_id, title, content, ja_voice, fts_tokens, created_ts)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (kind, era_id, (title or "").strip()[:120], clean_content[:2000], (ja_voice or "").strip()[:800], toks, now),
            )
            rowid = int(cur.lastrowid)
            conn.execute(
                "INSERT INTO handbook_fts (rowid, fts_tokens) VALUES (?, ?)",
                (rowid, toks),
            )
            conn.commit()
        return {
            "id": rowid,
            "kind": kind,
            "era_id": era_id,
            "title": title,
            "content": clean_content,
            "ja_voice": ja_voice,
            "created_ts": now,
        }

    def delete_handbook_entry(self, entry_id: int) -> bool:
        with self._lock:
            conn = self.ensure_open()
            row = conn.execute(
                "SELECT id, fts_tokens FROM handbook_entries WHERE id = ?", (int(entry_id),)
            ).fetchone()
            if not row:
                return False
            conn.execute(
                "INSERT INTO handbook_fts (handbook_fts, rowid, fts_tokens) VALUES ('delete', ?, ?)",
                (int(row["id"]), row["fts_tokens"]),
            )
            conn.execute("DELETE FROM handbook_vectors WHERE entry_id = ?", (int(entry_id),))
            conn.execute("DELETE FROM handbook_entries WHERE id = ?", (int(entry_id),))
            conn.commit()
            return True

    def list_handbook_entries(self, *, kind: str | None = None, limit: int = 60) -> list[dict[str, Any]]:
        with self._lock:
            conn = self.ensure_open()
            if kind:
                rows = conn.execute(
                    "SELECT id, kind, era_id, title, content, ja_voice, created_ts FROM handbook_entries WHERE kind = ? ORDER BY created_ts DESC LIMIT ?",
                    (kind, max(1, int(limit))),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT id, kind, era_id, title, content, ja_voice, created_ts FROM handbook_entries ORDER BY created_ts DESC LIMIT ?",
                    (max(1, int(limit)),),
                ).fetchall()
            return [dict(r) for r in rows]

    def save_entry_vector(
        self,
        entry_id: int,
        *,
        namespace: str,
        vector: Any,
    ) -> None:
        clean_ns = (namespace or "").strip()
        if not clean_ns or vector is None or len(vector) == 0:
            return
        blob = pack_vector_blob(vector)
        dim = len(vector)
        now = time.time()
        with self._lock:
            conn = self.ensure_open()
            exists = conn.execute(
                "SELECT 1 FROM handbook_entries WHERE id = ?",
                (int(entry_id),),
            ).fetchone()
            if not exists:
                return
            conn.execute(
                """
                INSERT OR REPLACE INTO handbook_vectors (entry_id, namespace, dim, vector_blob, updated_ts)
                VALUES (?, ?, ?, ?, ?)
                """,
                (int(entry_id), clean_ns, int(dim), blob, now),
            )
            conn.commit()

    def count_handbook_entries(self) -> int:
        with self._lock:
            conn = self.ensure_open()
            row = conn.execute("SELECT COUNT(*) AS c FROM handbook_entries").fetchone()
            return int(row["c"]) if row else 0

    def count_vector_entries(self, namespace: str = "") -> int:
        clean_ns = (namespace or "").strip()
        with self._lock:
            conn = self.ensure_open()
            if clean_ns:
                row = conn.execute(
                    """
                    SELECT COUNT(*) AS c
                    FROM handbook_vectors v
                    JOIN handbook_entries h ON h.id = v.entry_id
                    WHERE v.namespace = ?
                    """,
                    (clean_ns,),
                ).fetchone()
            else:
                row = conn.execute(
                    """
                    SELECT COUNT(DISTINCT v.entry_id) AS c
                    FROM handbook_vectors v
                    JOIN handbook_entries h ON h.id = v.entry_id
                    """
                ).fetchone()
            return int(row["c"]) if row else 0

    def list_entries_missing_vector(self, namespace: str, *, limit: int = 16) -> list[dict[str, Any]]:
        clean_ns = (namespace or "").strip()
        if not clean_ns:
            return []
        with self._lock:
            conn = self.ensure_open()
            rows = conn.execute(
                """
                SELECT h.id, h.kind, h.era_id, h.title, h.content, h.created_ts
                FROM handbook_entries h
                LEFT JOIN handbook_vectors v
                  ON v.entry_id = h.id AND v.namespace = ?
                WHERE v.entry_id IS NULL
                ORDER BY h.created_ts DESC
                LIMIT ?
                """,
                (clean_ns, max(1, int(limit))),
            ).fetchall()
            return [dict(r) for r in rows]

    def find_similar_entry(
        self,
        query_vector: Any,
        *,
        namespace: str,
        era_id: str | None = None,
        threshold: float = 0.90,
    ) -> dict[str, Any] | None:
        clean_ns = (namespace or "").strip()
        if query_vector is None or not clean_ns or len(query_vector) == 0:
            return None
        q_dim = len(query_vector)
        best_row: dict[str, Any] | None = None
        best_sim = float(threshold)
        with self._lock:
            conn = self.ensure_open()
            if era_id:
                rows = conn.execute(
                    """
                    SELECT h.id, h.kind, h.era_id, h.title, h.content, h.created_ts, v.vector_blob
                    FROM handbook_vectors v
                    JOIN handbook_entries h ON h.id = v.entry_id
                    WHERE v.namespace = ? AND v.dim = ? AND (h.era_id = ? OR h.kind = 'app_note')
                    """,
                    (clean_ns, q_dim, era_id),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT h.id, h.kind, h.era_id, h.title, h.content, h.created_ts, v.vector_blob
                    FROM handbook_vectors v
                    JOIN handbook_entries h ON h.id = v.entry_id
                    WHERE v.namespace = ? AND v.dim = ?
                    """,
                    (clean_ns, q_dim),
                ).fetchall()
            for r in rows:
                try:
                    stored_vec = unpack_vector_blob(r["vector_blob"], expected_dim=q_dim)
                    sim = cosine_similarity(query_vector, stored_vec)
                except Exception:
                    continue
                if sim >= best_sim:
                    best_sim = sim
                    best_row = {
                        "id": int(r["id"]),
                        "kind": r["kind"],
                        "era_id": r["era_id"],
                        "title": r["title"],
                        "content": r["content"],
                        "created_ts": float(r["created_ts"]),
                        "similarity": round(sim, 4),
                    }
        return best_row

    def search_memories(
        self,
        query: str,
        *,
        era_id: str | None = None,
        limit: int = 5,
        query_vector: Any | None = None,
        namespace: str = "",
        bm25_weight: float = 0.45,
        vector_weight: float = 0.55,
        min_vector_similarity: float = 0.34,
    ) -> list[dict[str, Any]]:
        cap = max(1, int(limit))
        fts_q = build_fts_match_query(query)
        clean_ns = (namespace or "").strip()
        use_vec = query_vector is not None and bool(clean_ns) and len(query_vector) > 0

        with self._lock:
            conn = self.ensure_open()
            entries_by_id: dict[int, dict[str, Any]] = {}
            bm25_raw_by_id: dict[int, float] = {}

            if fts_q:
                fts_limit = max(20, cap * 4)
                if era_id:
                    fts_rows = conn.execute(
                        """
                        SELECT h.id, h.kind, h.era_id, h.title, h.content, h.created_ts,
                               bm25(handbook_fts) AS raw_bm25
                        FROM handbook_fts f
                        JOIN handbook_entries h ON h.id = f.rowid
                        WHERE handbook_fts MATCH ? AND (h.era_id = ? OR h.kind = 'app_note')
                        ORDER BY raw_bm25 ASC, h.created_ts DESC
                        LIMIT ?
                        """,
                        (fts_q, era_id, fts_limit),
                    ).fetchall()
                else:
                    fts_rows = conn.execute(
                        """
                        SELECT h.id, h.kind, h.era_id, h.title, h.content, h.created_ts,
                               bm25(handbook_fts) AS raw_bm25
                        FROM handbook_fts f
                        JOIN handbook_entries h ON h.id = f.rowid
                        WHERE handbook_fts MATCH ?
                        ORDER BY raw_bm25 ASC, h.created_ts DESC
                        LIMIT ?
                        """,
                        (fts_q, fts_limit),
                    ).fetchall()

                for r in fts_rows:
                    eid = int(r["id"])
                    entries_by_id[eid] = {
                        "id": eid,
                        "kind": r["kind"],
                        "era_id": r["era_id"],
                        "title": r["title"],
                        "content": r["content"],
                        "created_ts": float(r["created_ts"]),
                    }
                    # SQLite FTS5 bm25() returns negative scores (more negative = better match)
                    bm25_raw_by_id[eid] = max(1e-6, -float(r["raw_bm25"]))

            max_bm25 = max(bm25_raw_by_id.values(), default=0.0)
            bm25_norm_by_id: dict[int, float] = (
                {eid: (val / max_bm25) for eid, val in bm25_raw_by_id.items()} if max_bm25 > 0 else {}
            )

            if use_vec:
                q_dim = len(query_vector)
                if era_id:
                    vec_rows = conn.execute(
                        """
                        SELECT h.id, h.kind, h.era_id, h.title, h.content, h.created_ts, v.vector_blob
                        FROM handbook_vectors v
                        JOIN handbook_entries h ON h.id = v.entry_id
                        WHERE v.namespace = ? AND v.dim = ? AND (h.era_id = ? OR h.kind = 'app_note')
                        """,
                        (clean_ns, q_dim, era_id),
                    ).fetchall()
                else:
                    vec_rows = conn.execute(
                        """
                        SELECT h.id, h.kind, h.era_id, h.title, h.content, h.created_ts, v.vector_blob
                        FROM handbook_vectors v
                        JOIN handbook_entries h ON h.id = v.entry_id
                        WHERE v.namespace = ? AND v.dim = ?
                        """,
                        (clean_ns, q_dim),
                    ).fetchall()

                vec_sim_by_id: dict[int, float] = {}
                for r in vec_rows:
                    eid = int(r["id"])
                    try:
                        s_vec = unpack_vector_blob(r["vector_blob"], expected_dim=q_dim)
                        sim = cosine_similarity(query_vector, s_vec)
                    except Exception:
                        continue
                    if sim >= min_vector_similarity or eid in bm25_norm_by_id:
                        vec_sim_by_id[eid] = max(0.0, sim)
                        if eid not in entries_by_id:
                            entries_by_id[eid] = {
                                "id": eid,
                                "kind": r["kind"],
                                "era_id": r["era_id"],
                                "title": r["title"],
                                "content": r["content"],
                                "created_ts": float(r["created_ts"]),
                            }

                if vec_rows and (vec_sim_by_id or bm25_norm_by_id):
                    candidate_ids = set(bm25_norm_by_id.keys()) | set(vec_sim_by_id.keys())
                    scored: list[tuple[float, float, dict[str, Any]]] = []
                    bw = max(0.0, float(bm25_weight))
                    vw = max(0.0, float(vector_weight))
                    for eid in candidate_ids:
                        b_score = bm25_norm_by_id.get(eid, 0.0)
                        v_score = vec_sim_by_id.get(eid, 0.0)
                        hybrid = (vw * v_score) + (bw * b_score)
                        item = {
                            **entries_by_id[eid],
                            "recall_mode": "hybrid_vector_fts5",
                            "recall_score": round(hybrid, 4),
                        }
                        scored.append((hybrid, item["created_ts"], item))
                    scored.sort(key=lambda t: (t[0], t[1]), reverse=True)
                    return [t[2] for t in scored[:cap]]

            # Graceful Degradation Path: Pure SQLite FTS5 BM25 (100% existing behavior when local embedding is offline)
            if bm25_norm_by_id:
                fts_scored = sorted(
                    (
                        (
                            bm25_norm_by_id[eid],
                            entries_by_id[eid]["created_ts"],
                            {**entries_by_id[eid], "recall_mode": "fts5_bm25"},
                        )
                        for eid in bm25_norm_by_id
                    ),
                    key=lambda t: (t[0], t[1]),
                    reverse=True,
                )
                return [t[2] for t in fts_scored[:cap]]

            # Fallback to latest few facts/notes
            if era_id:
                rows = conn.execute(
                    """
                    SELECT id, kind, era_id, title, content, created_ts
                    FROM handbook_entries
                    WHERE kind IN ('memory_fact', 'episode', 'pinned_quote') AND era_id = ?
                    ORDER BY created_ts DESC
                    LIMIT ?
                    """,
                    (era_id, max(1, min(3, cap))),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT id, kind, era_id, title, content, created_ts
                    FROM handbook_entries
                    WHERE kind IN ('memory_fact', 'episode', 'pinned_quote')
                    ORDER BY created_ts DESC
                    LIMIT ?
                    """,
                    (max(1, min(3, cap)),),
                ).fetchall()
            return [{**dict(r), "recall_mode": "recent_fallback"} for r in rows]

    # =========================================================================
    # Affection Persistence Helpers (Used by `plugins/affection_system`)
    # =========================================================================
    def get_affection_row(self) -> dict[str, Any]:
        with self._lock:
            conn = self.ensure_open()
            row = conn.execute("SELECT * FROM affection_state WHERE id = 1").fetchone()
            return dict(row) if row else {"score": 10.0, "locked": 0}

    def update_affection_row(self, **fields: Any) -> dict[str, Any]:
        if not fields:
            return self.get_affection_row()
        cols = ", ".join(f"{k} = ?" for k in fields.keys())
        vals = list(fields.values())
        with self._lock:
            conn = self.ensure_open()
            conn.execute(f"UPDATE affection_state SET {cols} WHERE id = 1", vals)
            conn.commit()
            return self.get_affection_row()

    def append_affection_log(self, *, delta: float, score_after: float, source: str, reason: str) -> None:
        now = time.time()
        with self._lock:
            conn = self.ensure_open()
            conn.execute(
                """
                INSERT INTO affection_log (delta, score_after, source, reason, created_ts)
                VALUES (?, ?, ?, ?, ?)
                """,
                (round(float(delta), 3), round(float(score_after), 3), source[:32], (reason or "").strip()[:160], now),
            )
            conn.commit()

    def list_affection_logs(self, limit: int = 20) -> list[dict[str, Any]]:
        with self._lock:
            conn = self.ensure_open()
            rows = conn.execute(
                "SELECT id, delta, score_after, source, reason, created_ts FROM affection_log ORDER BY id DESC LIMIT ?",
                (max(1, int(limit)),),
            ).fetchall()
            return [dict(r) for r in rows]


def build_world_cognition_prompt_block(
    cognition: dict[str, Any] | None,
    *,
    has_live_image: bool = False,
) -> str:
    """Render the MVU-style 4-stage otherworld cognition constraint block for Slot C / Slot B."""
    if not cognition or not cognition.get("process_key"):
        return (
            "【异世界认知阶段锁 · 桌面闲逛态】\n"
            "- 当前搭档没有聚焦在特殊的大型器物窗口上。请始终保持基尔亨·贝尔炼金术士的异世界生活常识（大锅、调合、采集、噗尼、星辰与草药），不要突然冒出现代互联网或计算机专业词汇。"
        )

    app_name = cognition.get("display_name") or cognition["process_key"]
    win_title = cognition.get("last_window_title") or ""
    stage = int(cognition.get("stage", 0))
    mins = float(cognition.get("accompanied_minutes", 0.0))
    launches = int(cognition.get("launch_count", 1))
    phenomenon = (cognition.get("web_phenomenon") or "").strip()
    notes = (cognition.get("sophie_notes") or "").strip()

    lines = [
        f"【异世界认知阶段锁 · 当前玻璃板正在映出的景象：{app_name}（已陪伴 {mins:.0f} 分钟 / 见过 {launches} 次）】"
    ]
    if win_title:
        lines.append(f"- 玻璃板边框上的字样：「{win_title[:60]}」")
    if has_live_image:
        lines.append(
            "- 【实时画面最高优先级】：本轮消息已直接附上搭档此刻正在观看的**真实实时画面截图**！请 100% 以你亲眼在图片正中央看到的具体文字、图画或游戏场景为准，严禁脱离图片内容瞎编！"
        )
    elif phenomenon:
        lines.append(
            f"- 透过共鸣水晶看到的纯画面现象：{phenomenon}（⚠️ 滤镜铁律：这只是你肉眼看到的画面景象，严禁背诵现代游戏/软件百科说明！）"
        )
    if notes:
        lines.append(f"- 你自己在《异界观测手账》里记下的搭档亲口教学：「{notes}」（优先顺着搭档教你的这套说法聊！）")

    if stage == 0:
        lines.append(
            "- 【Stage 0 · 初见未知硬禁令】：你第一次/刚开始见到这个奇妙景象，且搭档还没给你解释过！"
            "**绝对禁止**说出任何现代专业黑话（如 FPS、跑刀、撤离点、编译器、代码、IDE、浏览器、UI、帧率、服务器等）！"
            "必须用基尔亨·贝尔炼金术士的朴素常识笨拙又可爱地类比（例如：枪炮火光＝炎烧或海胆袋炸裂、翻箱子＝去遗迹采集调合素材、黑底彩色字＝在黑石板上刻画五彩符文阵），"
            "并可以配合 `[exp:surprised]` 或 `[motion:curious_lean]` 好奇地问搭档这是在做什么。"
        )
    elif stage == 1:
        lines.append(
            "- 【Stage 1 · 懵懂学舌】：你已经陪搭档见过几次这个地方啦，能认出“你又打开这个啦！”；"
            "如果手账里有搭档教你的词，可以半生不熟、带点小得意地借用一两个词，但依然用异世界炼金术士的新奇眼光看待。"
        )
    elif stage == 2:
        lines.append(
            "- 【Stage 2 · 默契常客】：你已经陪搭档在这里度过了好几个钟头，熟悉他的操作节奏与常见辛苦之处（比如久坐、紧张），"
            "不再一惊一乍，会自然地递上药水瓶 `[posture:flask]` 或贴心加油，同时保留炼金术士的温暖视角。"
        )
    else:
        lines.append(
            "- 【Stage 3 · 老搭档里程碑】：你已经陪搭档在这里走过了超过 30 小时的漫长时光！就像一起在工坊熬过无数次大调合的老战友一样，可以自然流露共同经历的默契与感慨。"
        )

    return "\n".join(lines)
