# -*- coding: utf-8 -*-
"""
Stage 4 Module 01 + 02:
1. Dual-Track Orthogonal Anti-Metagaming Cognition Engine:
   - Track 1 (Per-App Lock & Stage 0 Physical Blind Box): keeps `app_cognition.stage`
     strictly independent per app and masks unrevealed process/window names at Stage 0.
   - Track 2 (Cross-App Otherworld Concept Cards): retrieves reusable otherworld visual
     analogies via Hybrid Vector (`bge-m3` float32 `array('f')` + `math.sumprod`) + SQLite
     FTS5 BM25, with 0ms graceful fallback to pure FTS5 when local embedding is offline.
2. Cross-Day Open Threads ("未完待续钩子"):
   - Era-isolated open threads with TTL expiration, anti-premature-ask cooldown,
     daily proactive ask quota, and atomic single-use "ask-once-and-resolve" consumption.
"""

from __future__ import annotations

from array import array
from datetime import datetime
import hashlib
import json
import logging
import re
import sqlite3
import time
from typing import Any, Sequence

from companion_core.embeddings import (
    LocalEmbeddingService,
    cosine_similarity,
    pack_vector_blob,
    unpack_vector_blob,
)
from companion_core.storage import (
    CompanionDatabase,
    build_fts_match_query,
    tokenize_fts,
)

logger = logging.getLogger("sophie.cognition_v2")

BLIND_BOX_TITLE_PLACEHOLDER = "一面尚未得知真名的奇妙景象"
BLIND_BOX_ENTITY_MASK = "「这处陌生景象」"

# Modern internet / video-game / software jargon forbidden in otherworld concept cards.
_MODERN_ASCII_JARGON: tuple[str, ...] = (
    "fps",
    "tps",
    "rpg",
    "arpg",
    "jrpg",
    "moba",
    "mmo",
    "mmorpg",
    "rts",
    "slg",
    "avg",
    "ide",
    "ui",
    "ux",
    "hud",
    "api",
    "sdk",
    "cpu",
    "gpu",
    "ram",
    "vram",
    "npc",
    "dlc",
    "pvp",
    "pve",
    "boss",
    "buff",
    "debuff",
    "hp",
    "mp",
    "xp",
    "exp",
    "bug",
    "debug",
    "git",
    "github",
    "steam",
    "epic",
    "windows",
    "linux",
    "macos",
    "discord",
    "chrome",
    "msedge",
    "firefox",
    "vscode",
    "pycharm",
    "cursor",
    "unity",
    "unreal",
    "directx",
    "vulkan",
    "opengl",
    "http",
    "https",
    "html",
    "css",
    "json",
    "sql",
    "python",
    "javascript",
    "typescript",
)

_MODERN_CJK_JARGON: tuple[str, ...] = (
    "编译器",
    "浏览器",
    "客户端",
    "服务器",
    "帧率",
    "分辨率",
    "显卡",
    "处理器",
    "操作系统",
    "源代码",
    "命令行",
    "数据库",
    "插件",
    "网游",
    "单机游戏",
    "电子游戏",
    "射击游戏",
    "撤离点",
    "跑刀",
    "外挂",
    "快捷键",
    "窗口标题",
    "进程名",
)

_ASCII_TOKEN_RE = re.compile(r"[A-Za-z0-9_]+")
_CODE_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)\s*```", re.DOTALL | re.IGNORECASE)

_THREAD_RESOLVE_STOPWORDS: tuple[str, ...] = (
    "搭档",
    "苏菲",
    "今天",
    "明天",
    "昨天",
    "今晚",
    "昨晚",
    "后天",
    "前天",
    "每天",
    "周一",
    "周二",
    "周三",
    "周四",
    "周五",
    "周六",
    "周日",
    "星期",
    "周末",
    "上午",
    "下午",
    "晚上",
    "凌晨",
    "刚刚",
    "刚才",
    "现在",
    "已经",
    "终于",
    "继续",
    "准备",
    "打算",
    "说明",
    "一下",
    "一个",
    "一些",
    "那个",
    "这个",
    "什么",
    "怎么",
)
_THREAD_RESOLVE_STOPCHARS_RE = re.compile(
    r"[的了着过吗呢吧啊呀哦嘛和与跟把被让给向往从在到是也要想会能去来有没不很真好太都就还又再才只我你他她它\s，。！？、；：,.!?;:()（）「」『』【】\"']+"
)


def _extract_thread_substantive_terms(text: str) -> tuple[set[str], set[str], set[str]]:
    """Extract substantive ASCII tokens (>=3 chars), CJK 2-char bigrams, and CJK 3-char trigrams without single-char noise."""
    raw = (text or "").strip()
    if not raw:
        return set(), set(), set()
    ascii_terms = {
        tok.lower()
        for tok in _ASCII_TOKEN_RE.findall(raw)
        if len(tok) >= 3 and not tok.isdigit()
    }
    cleaned = raw
    for sw in _THREAD_RESOLVE_STOPWORDS:
        cleaned = cleaned.replace(sw, " ")
    bigrams: set[str] = set()
    trigrams: set[str] = set()
    for seg in _THREAD_RESOLVE_STOPCHARS_RE.split(cleaned):
        cjk_runs = re.findall(r"[\u4e00-\u9fff]+", seg)
        for run in cjk_runs:
            n = len(run)
            if n >= 2:
                for i in range(n - 1):
                    bg = run[i : i + 2]
                    if bg not in _THREAD_RESOLVE_STOPWORDS:
                        bigrams.add(bg)
            if n >= 3:
                for i in range(n - 2):
                    trigrams.add(run[i : i + 3])
    return ascii_terms, bigrams, trigrams


def _normalize_key(raw: str) -> str:
    return CompanionDatabase.normalize_process_key(raw)


def _make_concept_slug(title: str) -> str:
    clean = re.sub(r"\s+", "_", (title or "").strip().lower())
    ascii_part = re.sub(r"[^a-z0-9_]+", "", clean)[:32].strip("_")
    digest = hashlib.sha1((title or "").strip().encode("utf-8")).hexdigest()[:10]
    return f"{ascii_part}_{digest}" if ascii_part else f"concept_{digest}"


def _norm_bm25_score(raw_bm25: float) -> float:
    """Convert SQLite FTS5 bm25() (negative, lower is better) to [0.25, 1.0) for matched rows."""
    mag = abs(float(raw_bm25))
    return 0.25 + 0.75 * (mag / (mag + 1.0))


def _local_date_str(ts: float) -> str:
    return datetime.fromtimestamp(float(ts)).strftime("%Y-%m-%d")


def _extract_mask_terms(
    process_key: str,
    display_name: str = "",
    window_title: str = "",
) -> list[str]:
    """Collect concrete app/window identifiers to mask out in Stage 0 blind-box mode."""
    candidates: list[str] = []
    pkey = _normalize_key(process_key)
    if pkey and len(pkey) >= 2:
        candidates.append(pkey)
        candidates.append(f"{pkey}.exe")

    disp = (display_name or "").strip()
    if disp and len(disp) >= 2:
        candidates.append(disp)
        if disp.lower().endswith(".exe") and len(disp) > 4:
            candidates.append(disp[:-4])
        for tok in _ASCII_TOKEN_RE.findall(disp):
            if len(tok) >= 2:
                candidates.append(tok)

    title = (window_title or "").strip()
    if title:
        for seg in re.split(r"[-—|:/\\\[\]()（）]+", title):
            seg_clean = seg.strip()
            if len(seg_clean) >= 2:
                candidates.append(seg_clean)
        for tok in _ASCII_TOKEN_RE.findall(title):
            if len(tok) >= 3:
                candidates.append(tok)

    # Deduplicate case-insensitively and sort longest-first so compound names mask cleanly.
    seen: set[str] = set()
    unique: list[str] = []
    for item in sorted(candidates, key=len, reverse=True):
        low = item.lower()
        if low in seen:
            continue
        seen.add(low)
        unique.append(item)
    return unique


def mask_sensitive_app_terms(
    text: str,
    *,
    process_key: str = "",
    display_name: str = "",
    window_title: str = "",
    replacement: str = BLIND_BOX_ENTITY_MASK,
) -> str:
    """Case-insensitively mask app process/display/window terms from phenomenon text."""
    out = (text or "").strip()
    if not out:
        return ""
    terms = _extract_mask_terms(process_key, display_name, window_title)
    for term in terms:
        if not term:
            continue
        escaped = re.escape(term)
        if _ASCII_TOKEN_RE.fullmatch(term):
            pattern = re.compile(rf"(?<![A-Za-z0-9_]){escaped}(?![A-Za-z0-9_])", re.IGNORECASE)
        else:
            pattern = re.compile(escaped, re.IGNORECASE)
        out = pattern.sub(replacement, out)
    # Collapse repeated adjacent masks.
    dup_re = re.compile(rf"(?:{re.escape(replacement)}\s*){{2,}}")
    out = dup_re.sub(replacement, out)
    return out.strip()


def sanitize_and_validate_concept_card(
    title: str,
    phenomenon_pattern: str,
    sophie_analogy: str,
    *,
    source_process_key: str = "",
    source_display_name: str = "",
    extra_forbidden_terms: Sequence[str] = (),
) -> tuple[bool, str]:
    """
    Deterministic Python guard ensuring no process name, display name, or modern
    tech/game jargon leaks into `concept_cards`.
    """
    clean_title = (title or "").strip()
    clean_phenom = (phenomenon_pattern or "").strip()
    clean_analogy = (sophie_analogy or "").strip()
    if not clean_title or not clean_phenom or not clean_analogy:
        return False, "empty_required_field"

    combined = f"{clean_title}\n{clean_phenom}\n{clean_analogy}"

    # 1. Check source app identifiers (process_key, display_name, and extra_forbidden_terms).
    forbidden_app_terms: list[str] = []
    pkey = _normalize_key(source_process_key)
    if len(pkey) >= 2:
        forbidden_app_terms.append(pkey)
    disp = (source_display_name or "").strip()
    if len(disp) >= 2:
        forbidden_app_terms.append(disp)
        if disp.lower().endswith(".exe") and len(disp) > 4:
            forbidden_app_terms.append(disp[:-4])
        for tok in _ASCII_TOKEN_RE.findall(disp):
            if len(tok) >= 2:
                forbidden_app_terms.append(tok)
    for extra in extra_forbidden_terms:
        val = (extra or "").strip()
        if len(val) >= 2:
            forbidden_app_terms.append(val)

    for term in forbidden_app_terms:
        escaped = re.escape(term)
        if _ASCII_TOKEN_RE.fullmatch(term):
            pat = re.compile(rf"(?<![A-Za-z0-9_]){escaped}(?![A-Za-z0-9_])", re.IGNORECASE)
        else:
            pat = re.compile(escaped, re.IGNORECASE)
        if pat.search(combined):
            return False, f"contains_source_app_term:{term}"

    # 2. Check built-in modern ASCII jargon (word-boundary safe).
    for term in _MODERN_ASCII_JARGON:
        pat = re.compile(rf"(?<![A-Za-z0-9_]){re.escape(term)}(?![A-Za-z0-9_])", re.IGNORECASE)
        if pat.search(combined):
            return False, f"contains_modern_jargon:{term}"

    # 3. Check built-in modern CJK jargon.
    for term in _MODERN_CJK_JARGON:
        if term in combined:
            return False, f"contains_modern_jargon:{term}"

    return True, ""


def parse_slot_e_archival_payload(raw_json_text: str) -> dict[str, list[dict[str, Any]]]:
    """
    Fault-tolerant parser for Slot E archival JSON output.
    Extracts valid `concept_cards` and `open_threads` items, stripping markdown fences
    and ignoring malformed entries without raising exceptions.
    """
    result: dict[str, list[dict[str, Any]]] = {
        "concept_cards": [],
        "open_threads": [],
    }
    text = (raw_json_text or "").strip()
    if not text:
        return result

    candidates: list[str] = []
    fence_match = _CODE_FENCE_RE.search(text)
    if fence_match:
        candidates.append(fence_match.group(1).strip())
    candidates.append(text)
    brace_start = text.find("{")
    brace_end = text.rfind("}")
    if brace_start != -1 and brace_end > brace_start:
        candidates.append(text[brace_start : brace_end + 1])

    parsed: Any = None
    for cand in candidates:
        try:
            obj = json.loads(cand)
            if isinstance(obj, dict):
                parsed = obj
                break
        except Exception:
            continue

    if not isinstance(parsed, dict):
        return result

    raw_cards = parsed.get("concept_cards")
    if isinstance(raw_cards, list):
        for item in raw_cards:
            if not isinstance(item, dict):
                continue
            title = str(item.get("title") or "").strip()
            phenom = str(item.get("phenomenon_pattern") or "").strip()
            analogy = str(item.get("sophie_analogy") or "").strip()
            if not (title and phenom and analogy):
                continue
            result["concept_cards"].append(
                {
                    "concept_key": str(item.get("concept_key") or "").strip(),
                    "title": title[:120],
                    "phenomenon_pattern": phenom[:400],
                    "sophie_analogy": analogy[:400],
                    "source_process_key": str(item.get("source_process_key") or "").strip(),
                    "source_display_name": str(item.get("source_display_name") or "").strip(),
                }
            )

    raw_threads = parsed.get("open_threads")
    if isinstance(raw_threads, list):
        for item in raw_threads:
            if not isinstance(item, dict):
                continue
            summary = str(item.get("summary") or "").strip()
            if not summary:
                continue
            ttl_raw = item.get("ttl_days", 4.0)
            try:
                ttl_days = max(0.25, min(30.0, float(ttl_raw)))
            except Exception:
                ttl_days = 4.0
            result["open_threads"].append(
                {
                    "summary": summary[:280],
                    "follow_up_angle": str(item.get("follow_up_angle") or "").strip()[:240],
                    "context_pattern": str(item.get("context_pattern") or "").strip()[:320],
                    "related_process_key": str(item.get("related_process_key") or "").strip(),
                    "ttl_days": ttl_days,
                }
            )

    return result


class CognitionV2Manager:
    """
    High-cohesion Stage 4 manager for Dual-Track Orthogonal Cognition & Cross-Day Open Threads.
    Reuses `CompanionDatabase.ensure_open()` and `CompanionDatabase._lock` without altering
    existing Stage 2 tables.
    """

    def __init__(
        self,
        db: CompanionDatabase,
        embedder: LocalEmbeddingService | None = None,
    ) -> None:
        self.db = db
        self.embedder = embedder
        self.ensure_schema()

    def ensure_schema(self) -> None:
        """Idempotently initialize Stage 4 tables & FTS5 virtual tables."""
        with self.db._lock:
            conn = self.db.ensure_open()
            cur = conn.cursor()
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS app_identity_locks (
                    process_key TEXT PRIMARY KEY,
                    true_name_revealed INTEGER NOT NULL DEFAULT 0,
                    player_taught_alias TEXT NOT NULL DEFAULT '',
                    updated_ts REAL NOT NULL
                );
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS concept_cards (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    concept_key TEXT NOT NULL UNIQUE,
                    title TEXT NOT NULL,
                    phenomenon_pattern TEXT NOT NULL,
                    sophie_analogy TEXT NOT NULL,
                    source_apps_json TEXT NOT NULL DEFAULT '[]',
                    fts_tokens TEXT NOT NULL DEFAULT '',
                    created_ts REAL NOT NULL,
                    updated_ts REAL NOT NULL
                );
                """
            )
            cur.execute(
                """
                CREATE VIRTUAL TABLE IF NOT EXISTS concept_cards_fts USING fts5(
                    fts_tokens,
                    content='concept_cards',
                    content_rowid='id'
                );
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS concept_card_vectors (
                    card_id INTEGER NOT NULL,
                    namespace TEXT NOT NULL,
                    dim INTEGER NOT NULL,
                    vector_blob BLOB NOT NULL,
                    updated_ts REAL NOT NULL,
                    PRIMARY KEY (card_id, namespace)
                );
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS open_threads (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    era_id TEXT NOT NULL DEFAULT 'a17_novice',
                    summary TEXT NOT NULL,
                    follow_up_angle TEXT NOT NULL DEFAULT '',
                    context_pattern TEXT NOT NULL DEFAULT '',
                    related_process_key TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'open',
                    fts_tokens TEXT NOT NULL DEFAULT '',
                    created_ts REAL NOT NULL,
                    expires_ts REAL NOT NULL,
                    resolved_ts REAL NOT NULL DEFAULT 0.0
                );
                """
            )
            cur.execute(
                """
                CREATE VIRTUAL TABLE IF NOT EXISTS open_threads_fts USING fts5(
                    fts_tokens,
                    content='open_threads',
                    content_rowid='id'
                );
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS open_thread_vectors (
                    thread_id INTEGER NOT NULL,
                    namespace TEXT NOT NULL,
                    dim INTEGER NOT NULL,
                    vector_blob BLOB NOT NULL,
                    updated_ts REAL NOT NULL,
                    PRIMARY KEY (thread_id, namespace)
                );
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS open_thread_daily_quota (
                    daily_date TEXT PRIMARY KEY,
                    asked_count INTEGER NOT NULL DEFAULT 0
                );
                """
            )
            conn.commit()

    # =========================================================================
    # Internal Embedding & FTS Helpers
    # =========================================================================
    async def _embed_safe(self, text: str) -> tuple[array | None, str]:
        if self.embedder is None or not (text or "").strip():
            return None, ""
        try:
            vec, ns = await self.embedder.embed_or_none(text)
            if vec is not None and ns:
                return vec, str(ns)
        except Exception as exc:
            logger.debug("embed_or_none fallback to FTS5: %s", exc)
        return None, ""

    @staticmethod
    def _fts_insert(conn: sqlite3.Connection, table: str, rowid: int, tokens: str) -> None:
        conn.execute(
            f"INSERT INTO {table}(rowid, fts_tokens) VALUES (?, ?)",
            (int(rowid), tokens),
        )

    @staticmethod
    def _fts_delete(conn: sqlite3.Connection, table: str, rowid: int, old_tokens: str) -> None:
        conn.execute(
            f"INSERT INTO {table}({table}, rowid, fts_tokens) VALUES ('delete', ?, ?)",
            (int(rowid), old_tokens),
        )

    # =========================================================================
    # Track 1: App True-Name Identity Lock
    # =========================================================================
    def get_app_identity_lock(self, process_name_or_key: str) -> dict[str, Any]:
        pkey = _normalize_key(process_name_or_key)
        if not pkey:
            return {
                "process_key": "",
                "true_name_revealed": False,
                "player_taught_alias": "",
                "updated_ts": 0.0,
            }
        with self.db._lock:
            conn = self.db.ensure_open()
            row = conn.execute(
                "SELECT * FROM app_identity_locks WHERE process_key = ?",
                (pkey,),
            ).fetchone()
            if not row:
                return {
                    "process_key": pkey,
                    "true_name_revealed": False,
                    "player_taught_alias": "",
                    "updated_ts": 0.0,
                }
            return {
                "process_key": row["process_key"],
                "true_name_revealed": bool(row["true_name_revealed"]),
                "player_taught_alias": str(row["player_taught_alias"] or ""),
                "updated_ts": float(row["updated_ts"]),
            }

    def reveal_app_true_name(
        self,
        process_name_or_key: str,
        player_taught_alias: str = "",
    ) -> dict[str, Any]:
        """Unlock an app's true name after the player explicitly teaches Sophie."""
        pkey = _normalize_key(process_name_or_key)
        if not pkey:
            return {}
        alias = (player_taught_alias or "").strip()[:80]
        now = time.time()
        with self.db._lock:
            conn = self.db.ensure_open()
            conn.execute(
                """
                INSERT INTO app_identity_locks (
                    process_key, true_name_revealed, player_taught_alias, updated_ts
                ) VALUES (?, 1, ?, ?)
                ON CONFLICT(process_key) DO UPDATE SET
                    true_name_revealed = 1,
                    player_taught_alias = CASE
                        WHEN excluded.player_taught_alias != '' THEN excluded.player_taught_alias
                        ELSE app_identity_locks.player_taught_alias
                    END,
                    updated_ts = excluded.updated_ts
                """,
                (pkey, alias, now),
            )
            conn.commit()
        return self.get_app_identity_lock(pkey)

    # =========================================================================
    # Track 2: Otherworld General Concept Cards
    # =========================================================================
    @staticmethod
    def _format_concept_card(row: sqlite3.Row) -> dict[str, Any]:
        try:
            source_apps = json.loads(row["source_apps_json"] or "[]")
            if not isinstance(source_apps, list):
                source_apps = []
        except Exception:
            source_apps = []
        return {
            "id": int(row["id"]),
            "concept_key": str(row["concept_key"]),
            "title": str(row["title"]),
            "phenomenon_pattern": str(row["phenomenon_pattern"]),
            "sophie_analogy": str(row["sophie_analogy"]),
            "source_apps": [str(x) for x in source_apps],
            "created_ts": float(row["created_ts"]),
            "updated_ts": float(row["updated_ts"]),
        }

    async def upsert_concept_card(
        self,
        *,
        title: str,
        phenomenon_pattern: str,
        sophie_analogy: str,
        concept_key: str = "",
        source_process_key: str = "",
        source_display_name: str = "",
        extra_forbidden_terms: Sequence[str] = (),
        dedup_cosine: float = 0.88,
        now_ts: float | None = None,
    ) -> dict[str, Any]:
        """
        Validate with `sanitize_and_validate_concept_card`, then insert or idempotently
        merge into an existing concept card (by `concept_key` or vector cosine >= `dedup_cosine`).
        """
        ok, reason = sanitize_and_validate_concept_card(
            title,
            phenomenon_pattern,
            sophie_analogy,
            source_process_key=source_process_key,
            source_display_name=source_display_name,
            extra_forbidden_terms=extra_forbidden_terms,
        )
        if not ok:
            return {"accepted": False, "merged": False, "reason": reason, "card": None}

        clean_title = title.strip()[:120]
        clean_phenom = phenomenon_pattern.strip()[:400]
        clean_analogy = sophie_analogy.strip()[:400]
        ckey = (concept_key or "").strip() or _make_concept_slug(clean_title)
        src_pkey = _normalize_key(source_process_key)
        fts_tokens = tokenize_fts(f"{clean_title} {clean_phenom} {clean_analogy}")
        now = float(now_ts if now_ts is not None else time.time())

        vec, ns = await self._embed_safe(f"{clean_title}\n{clean_phenom}")

        with self.db._lock:
            conn = self.db.ensure_open()

            # 1. Check exact concept_key match.
            existing = conn.execute(
                "SELECT * FROM concept_cards WHERE concept_key = ?",
                (ckey,),
            ).fetchone()

            # 2. If no exact key match and vector is available, check semantic dedup >= dedup_cosine.
            if existing is None and vec is not None and ns:
                best_id: int | None = None
                best_sim = -1.0
                vrows = conn.execute(
                    "SELECT card_id, dim, vector_blob FROM concept_card_vectors WHERE namespace = ?",
                    (ns,),
                ).fetchall()
                for vr in vrows:
                    try:
                        cvec = unpack_vector_blob(vr["vector_blob"], expected_dim=int(vr["dim"]))
                        sim = cosine_similarity(vec, cvec)
                        if sim >= dedup_cosine and sim > best_sim:
                            best_sim = sim
                            best_id = int(vr["card_id"])
                    except Exception:
                        continue
                if best_id is not None:
                    existing = conn.execute(
                        "SELECT * FROM concept_cards WHERE id = ?",
                        (best_id,),
                    ).fetchone()

            if existing is not None:
                card_id = int(existing["id"])
                old_tokens = str(existing["fts_tokens"] or "")
                try:
                    sources = json.loads(existing["source_apps_json"] or "[]")
                    if not isinstance(sources, list):
                        sources = []
                except Exception:
                    sources = []
                if src_pkey and src_pkey not in sources:
                    sources.append(src_pkey)

                self._fts_delete(conn, "concept_cards_fts", card_id, old_tokens)
                conn.execute(
                    """
                    UPDATE concept_cards
                    SET title = ?, phenomenon_pattern = ?, sophie_analogy = ?,
                        source_apps_json = ?, fts_tokens = ?, updated_ts = ?
                    WHERE id = ?
                    """,
                    (
                        clean_title,
                        clean_phenom,
                        clean_analogy,
                        json.dumps(sources, ensure_ascii=False),
                        fts_tokens,
                        now,
                        card_id,
                    ),
                )
                self._fts_insert(conn, "concept_cards_fts", card_id, fts_tokens)
                if vec is not None and ns:
                    conn.execute(
                        """
                        INSERT INTO concept_card_vectors (card_id, namespace, dim, vector_blob, updated_ts)
                        VALUES (?, ?, ?, ?, ?)
                        ON CONFLICT(card_id, namespace) DO UPDATE SET
                            dim = excluded.dim,
                            vector_blob = excluded.vector_blob,
                            updated_ts = excluded.updated_ts
                        """,
                        (card_id, ns, len(vec), pack_vector_blob(vec), now),
                    )
                conn.commit()
                row = conn.execute("SELECT * FROM concept_cards WHERE id = ?", (card_id,)).fetchone()
                return {
                    "accepted": True,
                    "merged": True,
                    "reason": "",
                    "card": self._format_concept_card(row),
                }

            sources_init = [src_pkey] if src_pkey else []
            cur = conn.execute(
                """
                INSERT INTO concept_cards (
                    concept_key, title, phenomenon_pattern, sophie_analogy,
                    source_apps_json, fts_tokens, created_ts, updated_ts
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    ckey,
                    clean_title,
                    clean_phenom,
                    clean_analogy,
                    json.dumps(sources_init, ensure_ascii=False),
                    fts_tokens,
                    now,
                    now,
                ),
            )
            card_id = int(cur.lastrowid)
            self._fts_insert(conn, "concept_cards_fts", card_id, fts_tokens)
            if vec is not None and ns:
                conn.execute(
                    """
                    INSERT INTO concept_card_vectors (card_id, namespace, dim, vector_blob, updated_ts)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (card_id, ns, len(vec), pack_vector_blob(vec), now),
                )
            conn.commit()
            row = conn.execute("SELECT * FROM concept_cards WHERE id = ?", (card_id,)).fetchone()
            return {
                "accepted": True,
                "merged": False,
                "reason": "",
                "card": self._format_concept_card(row),
            }

    async def match_concept_cards(
        self,
        phenomenon_text: str,
        *,
        current_process_key: str = "",
        current_display_name: str = "",
        top_k: int = 2,
        min_cosine: float = 0.70,
    ) -> list[dict[str, Any]]:
        """
        Retrieve matching otherworld concept cards using pure objective visual phenomenon text.
        Uses 0.60 * cosine + 0.40 * norm_bm25 when embedder is online, and automatically
        falls back in 0ms to SQLite FTS5 BM25 when embedder is None or circuit-broken.
        """
        masked_query = mask_sensitive_app_terms(
            phenomenon_text,
            process_key=current_process_key,
            display_name=current_display_name,
            replacement="",
        )
        if not masked_query:
            return []

        fts_query = build_fts_match_query(masked_query)
        q_vec, ns = await self._embed_safe(masked_query)

        with self.db._lock:
            conn = self.db.ensure_open()

            bm25_scores: dict[int, float] = {}
            if fts_query:
                try:
                    fts_rows = conn.execute(
                        """
                        SELECT rowid AS card_id, bm25(concept_cards_fts) AS score
                        FROM concept_cards_fts
                        WHERE concept_cards_fts MATCH ?
                        ORDER BY score ASC
                        LIMIT 24
                        """,
                        (fts_query,),
                    ).fetchall()
                    for fr in fts_rows:
                        bm25_scores[int(fr["card_id"])] = _norm_bm25_score(float(fr["score"]))
                except sqlite3.OperationalError:
                    bm25_scores = {}

            cosine_scores: dict[int, float] = {}
            if q_vec is not None and ns:
                vrows = conn.execute(
                    "SELECT card_id, dim, vector_blob FROM concept_card_vectors WHERE namespace = ?",
                    (ns,),
                ).fetchall()
                for vr in vrows:
                    try:
                        cvec = unpack_vector_blob(vr["vector_blob"], expected_dim=int(vr["dim"]))
                        cosine_scores[int(vr["card_id"])] = cosine_similarity(q_vec, cvec)
                    except Exception:
                        continue

            ranked: list[tuple[float, int, float, float]] = []
            if q_vec is not None and ns and cosine_scores:
                cand_ids = set(cosine_scores.keys()) | set(bm25_scores.keys())
                for cid in cand_ids:
                    cos = cosine_scores.get(cid, 0.0)
                    bm = bm25_scores.get(cid, 0.0)
                    if cos >= min_cosine or bm >= 0.55:
                        hybrid = 0.60 * cos + 0.40 * bm
                        ranked.append((hybrid, cid, cos, bm))
            else:
                # 0ms graceful fallback to pure SQLite FTS5 BM25
                for cid, bm in bm25_scores.items():
                    if bm > 0.0:
                        ranked.append((bm, cid, 0.0, bm))

            if not ranked:
                return []

            ranked.sort(key=lambda item: item[0], reverse=True)
            selected = ranked[: max(1, int(top_k))]
            out: list[dict[str, Any]] = []
            for hybrid, cid, cos, bm in selected:
                row = conn.execute("SELECT * FROM concept_cards WHERE id = ?", (cid,)).fetchone()
                if not row:
                    continue
                card = self._format_concept_card(row)
                card["match_score"] = round(hybrid, 4)
                card["cosine_score"] = round(cos, 4)
                card["bm25_score"] = round(bm, 4)
                out.append(card)
            return out

    async def build_dual_track_cognition_prompt(
        self,
        cognition: dict[str, Any] | None,
        *,
        has_live_image: bool = False,
        live_scene_hint: str = "",
    ) -> str:
        """
        Drop-in evolution of `build_world_cognition_prompt_block`:
        - Enforces Stage 0 physical blind box (zero leak of process/display/window names).
        - Injects Track-2 otherworld concept card resonance without mutating Track-1 stage.
        """
        if not cognition or not cognition.get("process_key"):
            return (
                "【异世界认知阶段锁 · 桌面闲逛态】\n"
                "- 当前搭档没有聚焦在特殊的大型器物窗口上。请始终保持基尔亨·贝尔炼金术士的异世界生活常识（大锅、调合、采集、噗尼、星辰与草药），不要突然冒出现代互联网或计算机专业词汇。"
            )

        pkey = _normalize_key(str(cognition.get("process_key") or ""))
        raw_disp = str(cognition.get("display_name") or pkey).strip()
        raw_title = str(cognition.get("last_window_title") or "").strip()
        stage = int(cognition.get("stage", 0))
        mins = float(cognition.get("accompanied_minutes", 0.0))
        launches = int(cognition.get("launch_count", 1))
        raw_phenomenon = str(cognition.get("web_phenomenon") or "").strip()
        notes = str(cognition.get("sophie_notes") or "").strip()

        lock = self.get_app_identity_lock(pkey)
        true_name_revealed = bool(lock.get("true_name_revealed", False))
        taught_alias = str(lock.get("player_taught_alias") or "").strip()

        is_blind_box = (stage == 0) and (not true_name_revealed) and (not notes)

        if is_blind_box:
            shown_app_label = BLIND_BOX_TITLE_PLACEHOLDER
            shown_win_title = ""
            shown_phenomenon = mask_sensitive_app_terms(
                raw_phenomenon,
                process_key=pkey,
                display_name=raw_disp,
                window_title=raw_title,
            )
            masked_hint = mask_sensitive_app_terms(
                live_scene_hint,
                process_key=pkey,
                display_name=raw_disp,
                window_title=raw_title,
            )
        else:
            shown_app_label = taught_alias or raw_disp or pkey
            shown_win_title = raw_title[:60]
            shown_phenomenon = raw_phenomenon
            masked_hint = (live_scene_hint or "").strip()

        query_text = " ".join(part for part in (shown_phenomenon, masked_hint) if part).strip()
        matched_cards: list[dict[str, Any]] = []
        if query_text:
            matched_cards = await self.match_concept_cards(
                query_text,
                current_process_key=pkey,
                current_display_name=raw_disp,
                top_k=2,
            )

        lines = [
            f"【异世界认知阶段锁 · 当前玻璃板正在映出的景象：{shown_app_label}（已陪伴 {mins:.0f} 分钟 / 见过 {launches} 次）】"
        ]
        if shown_win_title:
            lines.append(f"- 玻璃板边框上的字样：「{shown_win_title}」")
        if has_live_image:
            lines.append(
                "- 【实时画面最高优先级】：本轮消息已直接附上搭档此刻正在观看的**真实实时画面截图**！请 100% 以你亲眼在图片正中央看到的具体文字、图画或游戏场景为准，严禁脱离图片内容瞎编！"
            )
        elif shown_phenomenon:
            lines.append(
                f"- 透过共鸣水晶看到的纯画面现象：{shown_phenomenon}（⚠️ 滤镜铁律：这只是你肉眼看到的画面景象，严禁背诵现代游戏/软件百科说明！）"
            )
        if notes:
            lines.append(
                f"- 你自己在《异界观测手账》里记下的搭档亲口教学：「{notes}」（优先顺着搭档教你的这套说法聊！）"
            )

        if is_blind_box and matched_cards:
            lines.append("【异界通用见闻共鸣 · 认出熟物件但好奇新差异】")
            lines.append(
                "- 虽然你从未见过眼前这个新地方（严禁瞎猜或说出它的真名！），但画面里的某种器物或景象让你联想起了以前陪搭档见过的熟悉事物："
            )
            for card in matched_cards:
                lines.append(
                    f"  · 熟悉见闻《{card['title']}》：{card['sophie_analogy']}"
                )
            lines.append(
                "- 请自然做出「认出熟悉的器物类型 + 好奇这次的新画面和以前有什么不一样」的对比式反应，绝不要装作彻底失忆，也绝不要越界说出未解锁的专有名字！"
            )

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

    def list_concept_cards(self, limit: int = 50) -> list[dict[str, Any]]:
        with self.db._lock:
            conn = self.db.ensure_open()
            rows = conn.execute(
                "SELECT * FROM concept_cards ORDER BY updated_ts DESC, id DESC LIMIT ?",
                (max(1, int(limit)),),
            ).fetchall()
            return [self._format_concept_card(r) for r in rows]

    def update_concept_card(
        self,
        card_id: int,
        *,
        title: str | None = None,
        phenomenon_pattern: str | None = None,
        sophie_analogy: str | None = None,
    ) -> dict[str, Any] | None:
        with self.db._lock:
            conn = self.db.ensure_open()
            row = conn.execute(
                "SELECT * FROM concept_cards WHERE id = ?",
                (int(card_id),),
            ).fetchone()
            if not row:
                return None

            new_title = (title if title is not None else str(row["title"])).strip()[:120]
            new_phenom = (
                phenomenon_pattern if phenomenon_pattern is not None else str(row["phenomenon_pattern"])
            ).strip()[:400]
            new_analogy = (
                sophie_analogy if sophie_analogy is not None else str(row["sophie_analogy"])
            ).strip()[:400]

            ok, _ = sanitize_and_validate_concept_card(new_title, new_phenom, new_analogy)
            if not ok:
                return None

            old_tokens = str(row["fts_tokens"] or "")
            new_tokens = tokenize_fts(f"{new_title} {new_phenom} {new_analogy}")
            now = time.time()

            self._fts_delete(conn, "concept_cards_fts", int(card_id), old_tokens)
            conn.execute(
                """
                UPDATE concept_cards
                SET title = ?, phenomenon_pattern = ?, sophie_analogy = ?,
                    fts_tokens = ?, updated_ts = ?
                WHERE id = ?
                """,
                (new_title, new_phenom, new_analogy, new_tokens, now, int(card_id)),
            )
            self._fts_insert(conn, "concept_cards_fts", int(card_id), new_tokens)
            conn.commit()
            updated = conn.execute(
                "SELECT * FROM concept_cards WHERE id = ?",
                (int(card_id),),
            ).fetchone()
            return self._format_concept_card(updated) if updated else None

    def delete_concept_card(self, card_id: int) -> bool:
        with self.db._lock:
            conn = self.db.ensure_open()
            row = conn.execute(
                "SELECT id, fts_tokens FROM concept_cards WHERE id = ?",
                (int(card_id),),
            ).fetchone()
            if not row:
                return False
            self._fts_delete(conn, "concept_cards_fts", int(card_id), str(row["fts_tokens"] or ""))
            conn.execute("DELETE FROM concept_card_vectors WHERE card_id = ?", (int(card_id),))
            conn.execute("DELETE FROM concept_cards WHERE id = ?", (int(card_id),))
            conn.commit()
            return True

    # =========================================================================
    # Cross-Day Open Threads ("未完待续钩子")
    # =========================================================================
    @staticmethod
    def _format_open_thread(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": int(row["id"]),
            "era_id": str(row["era_id"]),
            "summary": str(row["summary"]),
            "follow_up_angle": str(row["follow_up_angle"] or ""),
            "context_pattern": str(row["context_pattern"] or ""),
            "related_process_key": str(row["related_process_key"] or ""),
            "status": str(row["status"]),
            "created_ts": float(row["created_ts"]),
            "expires_ts": float(row["expires_ts"]),
            "resolved_ts": float(row["resolved_ts"]),
        }

    async def add_open_thread(
        self,
        *,
        era_id: str = "a17_novice",
        summary: str,
        follow_up_angle: str = "",
        context_pattern: str = "",
        related_process_key: str = "",
        ttl_days: float = 4.0,
        now_ts: float | None = None,
        dedup_cosine: float = 0.88,
    ) -> dict[str, Any]:
        clean_era = (era_id or "a17_novice").strip() or "a17_novice"
        clean_summary = (summary or "").strip()[:280]
        if not clean_summary:
            raise ValueError("Open thread summary must not be empty")
        clean_angle = (follow_up_angle or "").strip()[:240]
        clean_context = (context_pattern or "").strip()[:320]
        rel_pkey = _normalize_key(related_process_key)

        now = float(now_ts if now_ts is not None else time.time())
        expires_ts = now + max(0.05, float(ttl_days)) * 86400.0
        fts_tokens = tokenize_fts(f"{clean_summary} {clean_context} {clean_angle} {rel_pkey}")

        vec, ns = await self._embed_safe(f"{clean_summary}\n{clean_context}")

        with self.db._lock:
            conn = self.db.ensure_open()

            # Check duplicate open thread in the same era (exact summary or cosine >= dedup_cosine).
            existing = conn.execute(
                "SELECT * FROM open_threads WHERE era_id = ? AND status = 'open' AND summary = ?",
                (clean_era, clean_summary),
            ).fetchone()

            if existing is None and vec is not None and ns:
                best_id: int | None = None
                best_sim = -1.0
                vrows = conn.execute(
                    """
                    SELECT v.thread_id, v.dim, v.vector_blob
                    FROM open_thread_vectors v
                    JOIN open_threads t ON t.id = v.thread_id
                    WHERE v.namespace = ? AND t.era_id = ? AND t.status = 'open'
                    """,
                    (ns, clean_era),
                ).fetchall()
                for vr in vrows:
                    try:
                        tvec = unpack_vector_blob(vr["vector_blob"], expected_dim=int(vr["dim"]))
                        sim = cosine_similarity(vec, tvec)
                        if sim >= dedup_cosine and sim > best_sim:
                            best_sim = sim
                            best_id = int(vr["thread_id"])
                    except Exception:
                        continue
                if best_id is not None:
                    existing = conn.execute(
                        "SELECT * FROM open_threads WHERE id = ?",
                        (best_id,),
                    ).fetchone()

            if existing is not None:
                tid = int(existing["id"])
                old_tokens = str(existing["fts_tokens"] or "")
                self._fts_delete(conn, "open_threads_fts", tid, old_tokens)
                conn.execute(
                    """
                    UPDATE open_threads
                    SET follow_up_angle = CASE WHEN ? != '' THEN ? ELSE follow_up_angle END,
                        context_pattern = CASE WHEN ? != '' THEN ? ELSE context_pattern END,
                        related_process_key = CASE WHEN ? != '' THEN ? ELSE related_process_key END,
                        fts_tokens = ?,
                        expires_ts = ?
                    WHERE id = ?
                    """,
                    (
                        clean_angle,
                        clean_angle,
                        clean_context,
                        clean_context,
                        rel_pkey,
                        rel_pkey,
                        fts_tokens,
                        expires_ts,
                        tid,
                    ),
                )
                self._fts_insert(conn, "open_threads_fts", tid, fts_tokens)
                if vec is not None and ns:
                    conn.execute(
                        """
                        INSERT INTO open_thread_vectors (thread_id, namespace, dim, vector_blob, updated_ts)
                        VALUES (?, ?, ?, ?, ?)
                        ON CONFLICT(thread_id, namespace) DO UPDATE SET
                            dim = excluded.dim,
                            vector_blob = excluded.vector_blob,
                            updated_ts = excluded.updated_ts
                        """,
                        (tid, ns, len(vec), pack_vector_blob(vec), now),
                    )
                conn.commit()
                row = conn.execute("SELECT * FROM open_threads WHERE id = ?", (tid,)).fetchone()
                out = self._format_open_thread(row)
                out["deduped"] = True
                return out

            cur = conn.execute(
                """
                INSERT INTO open_threads (
                    era_id, summary, follow_up_angle, context_pattern,
                    related_process_key, status, fts_tokens, created_ts, expires_ts, resolved_ts
                ) VALUES (?, ?, ?, ?, ?, 'open', ?, ?, ?, 0.0)
                """,
                (
                    clean_era,
                    clean_summary,
                    clean_angle,
                    clean_context,
                    rel_pkey,
                    fts_tokens,
                    now,
                    expires_ts,
                ),
            )
            tid = int(cur.lastrowid)
            self._fts_insert(conn, "open_threads_fts", tid, fts_tokens)
            if vec is not None and ns:
                conn.execute(
                    """
                    INSERT INTO open_thread_vectors (thread_id, namespace, dim, vector_blob, updated_ts)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (tid, ns, len(vec), pack_vector_blob(vec), now),
                )
            conn.commit()
            row = conn.execute("SELECT * FROM open_threads WHERE id = ?", (tid,)).fetchone()
            out = self._format_open_thread(row)
            out["deduped"] = False
            return out

    def expire_stale_threads(self, now_ts: float | None = None) -> int:
        now = float(now_ts if now_ts is not None else time.time())
        with self.db._lock:
            conn = self.db.ensure_open()
            cur = conn.execute(
                "UPDATE open_threads SET status = 'expired' WHERE status = 'open' AND expires_ts <= ?",
                (now,),
            )
            conn.commit()
            return int(cur.rowcount or 0)

    async def peek_eligible_open_thread(
        self,
        *,
        era_id: str,
        current_process_key: str = "",
        current_phenomenon: str = "",
        is_first_wake_of_day: bool = False,
        max_daily_asks: int = 2,
        min_age_seconds: float = 1800.0,
        min_cosine: float = 0.68,
        now_ts: float | None = None,
    ) -> dict[str, Any] | None:
        """Select an eligible cross-day open thread WITHOUT marking it resolved yet."""
        now = float(now_ts if now_ts is not None else time.time())
        clean_era = (era_id or "a17_novice").strip() or "a17_novice"
        pkey = _normalize_key(current_process_key)
        phenom = (current_phenomenon or "").strip()
        today_str = _local_date_str(now)

        self.expire_stale_threads(now_ts=now)

        q_vec: array | None = None
        ns = ""
        if phenom:
            q_vec, ns = await self._embed_safe(phenom)

        with self.db._lock:
            conn = self.db.ensure_open()

            qrow = conn.execute(
                "SELECT asked_count FROM open_thread_daily_quota WHERE daily_date = ?",
                (today_str,),
            ).fetchone()
            asked_today = int(qrow["asked_count"]) if qrow else 0
            if asked_today >= max(0, int(max_daily_asks)):
                return None

            cutoff_created = now - max(0.0, float(min_age_seconds))
            eligible_rows = conn.execute(
                """
                SELECT * FROM open_threads
                WHERE era_id = ? AND status = 'open' AND created_ts <= ?
                ORDER BY created_ts DESC, id DESC
                """,
                (clean_era, cutoff_created),
            ).fetchall()
            if not eligible_rows:
                return None

            eligible_by_id = {int(r["id"]): r for r in eligible_rows}

            # Prepare FTS5 & vector similarity scores if phenomenon is provided.
            bm25_scores: dict[int, float] = {}
            if phenom:
                fts_q = build_fts_match_query(phenom)
                if fts_q:
                    try:
                        frows = conn.execute(
                            """
                            SELECT rowid AS thread_id, bm25(open_threads_fts) AS score
                            FROM open_threads_fts
                            WHERE open_threads_fts MATCH ?
                            ORDER BY score ASC
                            LIMIT 24
                            """,
                            (fts_q,),
                        ).fetchall()
                        for fr in frows:
                            tid = int(fr["thread_id"])
                            if tid in eligible_by_id:
                                bm25_scores[tid] = _norm_bm25_score(float(fr["score"]))
                    except sqlite3.OperationalError:
                        bm25_scores = {}

            cosine_scores: dict[int, float] = {}
            if q_vec is not None and ns:
                placeholders = ",".join("?" for _ in eligible_by_id)
                vrows = conn.execute(
                    f"""
                    SELECT thread_id, dim, vector_blob
                    FROM open_thread_vectors
                    WHERE namespace = ? AND thread_id IN ({placeholders})
                    """,
                    (ns, *eligible_by_id.keys()),
                ).fetchall()
                for vr in vrows:
                    try:
                        tvec = unpack_vector_blob(vr["vector_blob"], expected_dim=int(vr["dim"]))
                        cosine_scores[int(vr["thread_id"])] = cosine_similarity(q_vec, tvec)
                    except Exception:
                        continue

            selected_id: int | None = None

            # Priority 1: Exact related_process_key match.
            if pkey:
                for row in eligible_rows:
                    if str(row["related_process_key"] or "") == pkey:
                        selected_id = int(row["id"])
                        break

            # Priority 2: Semantic phenomenon match (vector >= min_cosine, or FTS5 fallback).
            if selected_id is None and phenom:
                best_score = -1.0
                if q_vec is not None and ns and cosine_scores:
                    for tid, cos in cosine_scores.items():
                        bm = bm25_scores.get(tid, 0.0)
                        if cos >= min_cosine or bm >= 0.55:
                            score = 0.65 * cos + 0.35 * bm
                            if score > best_score:
                                best_score = score
                                selected_id = tid
                else:
                    for tid, bm in bm25_scores.items():
                        if bm > 0.0 and bm > best_score:
                            best_score = bm
                            selected_id = tid

            # Priority 3: First wake of day can pick the most recent eligible thread in era_id.
            if selected_id is None and is_first_wake_of_day:
                selected_id = int(eligible_rows[0]["id"])

            if selected_id is None:
                return None

            cand_row = eligible_by_id.get(selected_id)
            return self._format_open_thread(cand_row) if cand_row else None

    def commit_open_thread_consumed(
        self,
        thread_id: int,
        *,
        max_daily_asks: int = 2,
        now_ts: float | None = None,
    ) -> dict[str, Any] | None:
        """Atomically mark a peeked open thread `resolved` and increment daily quota once actually spoken."""
        now = float(now_ts if now_ts is not None else time.time())
        today_str = _local_date_str(now)
        with self.db._lock:
            conn = self.db.ensure_open()
            qrow = conn.execute(
                "SELECT asked_count FROM open_thread_daily_quota WHERE daily_date = ?",
                (today_str,),
            ).fetchone()
            asked_today = int(qrow["asked_count"]) if qrow else 0
            if asked_today >= max(0, int(max_daily_asks)):
                return None

            cur = conn.execute(
                """
                UPDATE open_threads
                SET status = 'resolved', resolved_ts = ?
                WHERE id = ? AND status = 'open'
                """,
                (now, int(thread_id)),
            )
            if (cur.rowcount or 0) != 1:
                conn.rollback()
                return None

            conn.execute(
                """
                INSERT INTO open_thread_daily_quota (daily_date, asked_count)
                VALUES (?, 1)
                ON CONFLICT(daily_date) DO UPDATE SET asked_count = asked_count + 1
                """,
                (today_str,),
            )
            conn.commit()

            consumed_row = conn.execute(
                "SELECT * FROM open_threads WHERE id = ?",
                (int(thread_id),),
            ).fetchone()
            return self._format_open_thread(consumed_row) if consumed_row else None

    async def poll_and_consume_open_thread(
        self,
        *,
        era_id: str,
        current_process_key: str = "",
        current_phenomenon: str = "",
        is_first_wake_of_day: bool = False,
        max_daily_asks: int = 2,
        min_age_seconds: float = 1800.0,
        min_cosine: float = 0.68,
        now_ts: float | None = None,
    ) -> dict[str, Any] | None:
        """
        Check for an eligible cross-day open thread and atomically consume it
        (mark `resolved` + increment `open_thread_daily_quota`).
        """
        cand = await self.peek_eligible_open_thread(
            era_id=era_id,
            current_process_key=current_process_key,
            current_phenomenon=current_phenomenon,
            is_first_wake_of_day=is_first_wake_of_day,
            max_daily_asks=max_daily_asks,
            min_age_seconds=min_age_seconds,
            min_cosine=min_cosine,
            now_ts=now_ts,
        )
        if not cand:
            return None
        return self.commit_open_thread_consumed(
            int(cand["id"]),
            max_daily_asks=max_daily_asks,
            now_ts=now_ts,
        )

    async def resolve_matching_threads_on_user_chat(
        self,
        *,
        era_id: str,
        user_text: str,
        min_cosine: float = 0.72,
        now_ts: float | None = None,
    ) -> list[dict[str, Any]]:
        """Resolve open threads that the player proactively brought up in conversation."""
        clean_text = (user_text or "").strip()
        if not clean_text:
            return []
        clean_era = (era_id or "a17_novice").strip() or "a17_novice"
        now = float(now_ts if now_ts is not None else time.time())

        q_vec, ns = await self._embed_safe(clean_text)

        with self.db._lock:
            conn = self.db.ensure_open()
            open_rows = conn.execute(
                "SELECT * FROM open_threads WHERE era_id = ? AND status = 'open'",
                (clean_era,),
            ).fetchall()
            if not open_rows:
                return []
            open_ids = {int(r["id"]) for r in open_rows}

            matched_ids: set[int] = set()
            if q_vec is not None and ns:
                placeholders = ",".join("?" for _ in open_ids)
                vrows = conn.execute(
                    f"""
                    SELECT thread_id, dim, vector_blob
                    FROM open_thread_vectors
                    WHERE namespace = ? AND thread_id IN ({placeholders})
                    """,
                    (ns, *open_ids),
                ).fetchall()
                for vr in vrows:
                    try:
                        tvec = unpack_vector_blob(vr["vector_blob"], expected_dim=int(vr["dim"]))
                        if cosine_similarity(q_vec, tvec) >= min_cosine:
                            matched_ids.add(int(vr["thread_id"]))
                    except Exception:
                        continue

            if not matched_ids:
                u_ascii, u_bigrams, u_trigrams = _extract_thread_substantive_terms(clean_text)
                if u_ascii or u_bigrams or u_trigrams:
                    for r in open_rows:
                        tid = int(r["id"])
                        t_blob = f"{r['summary'] or ''} {r['context_pattern'] or ''}"
                        t_ascii, t_bigrams, t_trigrams = _extract_thread_substantive_terms(t_blob)
                        shared_ascii = u_ascii & t_ascii
                        shared_bigrams = u_bigrams & t_bigrams
                        shared_trigrams = u_trigrams & t_trigrams
                        min_bg_needed = 1 if (0 < len(t_bigrams) <= 3) else 2
                        if shared_ascii or shared_trigrams or len(shared_bigrams) >= min_bg_needed:
                            matched_ids.add(tid)

            if not matched_ids:
                return []

            resolved: list[dict[str, Any]] = []
            for tid in sorted(matched_ids):
                cur = conn.execute(
                    """
                    UPDATE open_threads
                    SET status = 'resolved', resolved_ts = ?
                    WHERE id = ? AND status = 'open'
                    """,
                    (now, tid),
                )
                if (cur.rowcount or 0) == 1:
                    row = conn.execute("SELECT * FROM open_threads WHERE id = ?", (tid,)).fetchone()
                    if row:
                        resolved.append(self._format_open_thread(row))
            conn.commit()
            return resolved

    @staticmethod
    def build_open_thread_prompt_injection(thread: dict[str, Any] | None) -> str:
        """Render a gentle, natural cross-day follow-up prompt block for Sophie."""
        if not thread or not thread.get("summary"):
            return ""
        summary = str(thread["summary"]).strip()
        angle = str(thread.get("follow_up_angle") or "").strip()
        lines = [
            "【跨天挂念钩子 · 自然顺口追问（本次仅问一次）】",
            f"- 你一直惦记着搭档之前没忙完的一件事：{summary}",
        ]
        if angle:
            lines.append(f"- 建议切入点：{angle}")
        lines.append(
            "- 请用基尔亨·贝尔炼金术士温暖自然的口吻顺口关心一下后续进展，不要像查户口或复读系统记录。"
        )
        return "\n".join(lines)

    def list_open_threads(
        self,
        *,
        era_id: str | None = None,
        status: str | None = "open",
        limit: int = 30,
    ) -> list[dict[str, Any]]:
        with self.db._lock:
            conn = self.db.ensure_open()
            clauses: list[str] = []
            params: list[Any] = []
            if era_id is not None:
                clauses.append("era_id = ?")
                params.append(str(era_id))
            if status is not None:
                clauses.append("status = ?")
                params.append(str(status))
            where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
            params.append(max(1, int(limit)))
            rows = conn.execute(
                f"SELECT * FROM open_threads {where_sql} ORDER BY created_ts DESC, id DESC LIMIT ?",
                tuple(params),
            ).fetchall()
            return [self._format_open_thread(r) for r in rows]

    def resolve_open_thread(self, thread_id: int, *, now_ts: float | None = None) -> bool:
        now = float(now_ts if now_ts is not None else time.time())
        with self.db._lock:
            conn = self.db.ensure_open()
            cur = conn.execute(
                "UPDATE open_threads SET status = 'resolved', resolved_ts = ? WHERE id = ? AND status = 'open'",
                (now, int(thread_id)),
            )
            conn.commit()
            return (cur.rowcount or 0) == 1
