# -*- coding: utf-8 -*-
"""
Sophie Companion Brain Orchestrator (`Slot A..E` + Dual-Axis Constraints + Offline Voice Fallback + Stop Cancellation).

Coordinates:
- Prompt assembly: EraPersona + Inline Tag Protocol (`[exp][posture][motion][ja]` + Chinese subtitle)
  + 4-Stage World Cognition Lock + Plugin Dynamic Blocks (MaiBot 6-Tier Affection Hint) + FTS5 Memories.
- Streaming reply pipeline (`Slot C` / `Slot B` / `Slot D` -> `Slot C`) with instant `stop_generation()`
  cancellation, missing-`[ja:...]` `Slot A` micro-translation fallback, and ordered TTS dispatch.
- Idle background `Slot E` (`memory_archivist`): distills user-taught software explanations into
  `app_cognition.sophie_notes`, extracts long-term companionship facts, and checks recipe milestones.
- Proactive banter anti-nagging state machine: 2 unanswered proactive remarks -> 20-minute quiet companion cooldown.
"""

from __future__ import annotations

import asyncio
from collections import deque
import ctypes
import json
import logging
from pathlib import Path
import re
import sys
import time
from typing import Any, Callable
import uuid

from companion_core.cognition_v2 import (
    BLIND_BOX_TITLE_PLACEHOLDER,
    CognitionV2Manager,
    parse_slot_e_archival_payload,
)
from companion_core.config import (
    ERAS_DIR,
    REPO_ROOT,
    SOPHIE_EXPRESSIONS,
    SOPHIE_MOTIONS,
    SOPHIE_POSTURES,
    ConfigStore,
    EraSkinCatalog,
)
from companion_core.embeddings import LocalEmbeddingService
from companion_core.llm_router import ChatMsg, FiveSlotRouter, ImageAttachment, LLMProviderError
from companion_core.plugin_host import PluginHost
from companion_core.rhythm_spectrum import RhythmSpectrumEngine
from companion_core.storage import CompanionDatabase, build_world_cognition_prompt_block
from companion_core.stt import STTManager
from companion_core.tag_parser import (
    EmittedBubbleChunk,
    StreamingBubbleChunker,
    clean_spoken_text,
    is_duplicate_fallback_ja,
    is_valid_japanese_voice_line,
    strip_all_tags_to_plain,
)
from companion_core.timeline_engine import WorkshopTimelineEngine
from companion_core.tts import TTSService

logger = logging.getLogger("sophie.orchestrator")

_DATA_URI_RE = re.compile(r"^data:(?P<mime>image/[a-zA-Z0-9.+-]+);base64,(?P<data>.+)$", re.DOTALL)
_JSON_BLOCK_RE = re.compile(r"\{.*\}", re.DOTALL)

MAJOR_TOUCH_ZONES = frozenset({"headtop", "face", "chest", "thighs", "legs", "skirt", "feet", "boots"})
_SENSITIVE_TOUCH_ZONES = frozenset({"chest", "thighs", "legs", "skirt", "feet", "boots"})
_SHELL_IGNORE_PROCS = frozenset(
    {"explorer", "dwm", "searchhost", "shellexperiencehost", "lockapp", "electron", "python", ""}
)
_NON_GAME_FULLSCREEN_PROCS = frozenset(
    {
        "chrome",
        "msedge",
        "firefox",
        "brave",
        "arc",
        "opera",
        "vivaldi",
        "potplayer",
        "potplayermini64",
        "potplayermini",
        "vlc",
        "mpv",
        "mpc-hc64",
        "mpc-hc",
        "mpc-be64",
        "wmplayer",
        "bilibili",
        "qqmusic",
        "cloudmusic",
        "spotify",
    }
)
_SELF_FOCUS_FG_RETENTION_SEC = 300.0

_TOUCH_ZONE_CAT_MAP: dict[str, str] = {
    "headtop": "touch_headtop",
    "face": "touch_face",
    "chest": "touch_chest",
    "thighs": "touch_thighs",
    "legs": "touch_thighs",
    "feet": "touch_feet",
    "boots": "touch_feet",
    "skirt": "touch_skirt",
    "pendant": "touch_pendant",
    "flask": "touch_flask",
    "flask_puff": "touch_flask_puff",
    "staff": "touch_staff",
    "book": "touch_book",
    "hand": "touch_hand",
    "morph_chibi": "morph_chibi",
    "morph_full": "morph_full",
    "chibi_drag": "chibi_drag",
    "chibi_perch": "chibi_perch",
    "chibi_side_peek": "chibi_side_peek",
    "sleep_nap": "sleep_nap",
    "teleport": "teleport",
}

_TOUCH_ZONE_SENSATION_MAP: dict[str, str] = {
    "headtop": "搭档伸手轻轻摸了摸你的头顶与红色三角头巾",
    "face": "搭档用手指轻轻戳了戳/捏了捏你的脸颊",
    "chest": "搭档突然伸手碰到了你的胸口（炼金外套系带与白色胸衣前侧的敏感位置）",
    "thighs": "搭档伸手碰到了你红裙下摆露出的大腿",
    "legs": "搭档伸手碰到了你红裙下摆露出的大腿",
    "skirt": "搭档轻轻拽了拽你的红裙褶边与白色蕾丝裙摆",
    "feet": "搭档俯身碰了碰你的棕色炼金短靴与脚踝",
    "boots": "搭档俯身碰了碰你的棕色炼金短靴与脚踝",
}

_DEFAULT_APP_PREFS_PATH = REPO_ROOT / "data" / "app_preferences.json"


def _default_is_process_alive(pid: int) -> bool:
    if sys.platform != "win32" or not pid or pid <= 0:
        return True
    try:
        from ctypes import wintypes

        k32 = ctypes.windll.kernel32
        hproc = k32.OpenProcess(0x1000, False, int(pid))
        if not hproc:
            return False
        try:
            code = wintypes.DWORD(0)
            if not k32.GetExitCodeProcess(hproc, ctypes.byref(code)):
                return False
            return int(code.value) == 259  # STILL_ACTIVE
        finally:
            k32.CloseHandle(hproc)
    except Exception:
        return True


class AppPreferenceStore:
    """Lazy JSON store persisting per-app game companion choices (`yes` / `no`)."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = Path(path) if path is not None else _DEFAULT_APP_PREFS_PATH
        self._data: dict[str, str] | None = None

    def _ensure_loaded(self) -> dict[str, str]:
        if self._data is not None:
            return self._data
        if self.path.is_file():
            try:
                raw = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    self._data = {
                        str(k).strip().lower(): str(v)
                        for k, v in raw.items()
                        if v in ("yes", "no")
                    }
                    return self._data
            except Exception as exc:
                logger.warning("Failed to load app preferences (%s); starting fresh", exc)
        self._data = {}
        return self._data

    def get(self, process_key: str | None) -> str | None:
        key = CompanionDatabase.normalize_process_key(process_key or "")
        if not key:
            return None
        return self._ensure_loaded().get(key)

    def set(self, process_key: str | None, choice: str) -> None:
        key = CompanionDatabase.normalize_process_key(process_key or "")
        if not key or choice not in ("yes", "no"):
            return
        data = self._ensure_loaded()
        data[key] = choice
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

INLINE_TAG_PROTOCOL_PROMPT = (
    "【演出标签与中日双轨配音格式（必须严格遵守）】\n"
    "你的每一句回复都由后台实时驱动桌面 2.5D 立绘与日文语音声带。请在每句话（或每段自然语气转折）开头附上内联方括号标签，紧接着写给搭档看的**自然中文气泡台词**：\n"
    "`[exp:表情][posture:常驻姿态][motion:微动作][ja:地道自然的苏菲日文口语配音]中文气泡台词`\n"
    "- 可选 `exp`（12种）：`normal` | `happy` | `wink` | `soft` | `shy` | `excited` | `thinking` | `surprised` | `shocked` | `speechless` | `pout` | `proud` | `calm`\n"
    "- 可选 `posture`（6种，按需切换）：`idle` | `akimbo`(双手叉腰) | `behind`(背手前倾) | `flask`(摇炼金药水瓶) | `staff`(持魔法杖) | `book`(翻配方书)\n"
    "- 可选 `motion`：`greet`(竖手招手) | `curious_lean`(凑近看) | `lean_sway` | `humming` | `bounce` | `sigh` | `startle` | `headpat`\n"
    "- `[ja:...]` 铁律：里面必须写**纯正地道的日文口语（含平假名/片假名）**，与后面的中文意思一致但符合苏菲日文原版语气，绝不在 `[ja:...]` 里写中文或括号动作词！\n"
    "- 示范：`[exp:excited][posture:book][motion:curious_lean][ja:わぁっ、ガラス板の向こうで何か光ってるよ！これ、新しい調合のヒントになるかも！]哇，玻璃板那边有什么东西在发光耶！说不定能变成新调合配方的灵感哦！`"
)

SINGLE_TRACK_ZH_PROTOCOL_PROMPT = (
    "【演出标签格式】\n"
    "请在回复开头附上立绘动作表情标签，随后直接写自然中文台词：\n"
    "`[exp:happy][posture:behind][motion:curious_lean]中文气泡台词`\n"
    "（可选 exp: normal/happy/wink/soft/shy/excited/thinking/surprised/shocked/speechless/pout/proud/calm；"
    "可选 posture: idle/akimbo/behind/flask/staff/book；可选 motion: greet/curious_lean/lean_sway/humming/bounce/sigh/startle/headpat）"
)


class CompanionOrchestrator:
    def __init__(
        self,
        *,
        config: ConfigStore,
        catalog: EraSkinCatalog,
        db: CompanionDatabase,
        tts: TTSService,
        router: FiveSlotRouter,
        ws_broadcast_fn,
        embedder: LocalEmbeddingService | None = None,
        prefs_path: Path | None = None,
        process_alive_fn: Callable[[int], bool] | None = None,
    ) -> None:
        self.config = config
        self.catalog = catalog
        self.db = db
        self.tts = tts
        self.router = router
        self.embedder = embedder or LocalEmbeddingService(config)
        self.ws_broadcast = ws_broadcast_fn
        self.app_prefs = AppPreferenceStore(prefs_path)
        self._is_process_alive = process_alive_fn or _default_is_process_alive

        self.plugin_host = PluginHost(
            config=config,
            db=db,
            router=router,
            perform_callback=self.perform_direct,
            ui_broadcast_callback=self.broadcast_ui_event,
        )
        self.plugin_host.load_all()

        # Stage 4 Companion Evolution Engines
        self.cognition_v2 = CognitionV2Manager(self.db, self.embedder)
        self.rhythm = RhythmSpectrumEngine(self.db)
        self.timeline = WorkshopTimelineEngine(self.db, eras_dir=ERAS_DIR, embedder=self.embedder)
        self.stt = STTManager(
            self.config,
            launch_chat=self._on_stt_voice_chat,
            interrupt_brain=self.stop_generation,
        )

        self._short_history: deque[dict[str, str]] = deque(maxlen=10)
        self._unarchived_turns: list[dict[str, Any]] = []
        self._archive_lock: asyncio.Lock = asyncio.Lock()
        self._idle_archive_task: asyncio.Task[Any] | None = None
        self._active_gen_task: asyncio.Task[Any] | None = None
        self._active_gen_kind: str = ""
        self._active_req_id: str | None = None
        self._bg_tasks: set[asyncio.Task[Any]] = set()
        self._backfill_lock: asyncio.Lock = asyncio.Lock()

        # Desktop perception, proactive anti-repeat & voice mutex state
        self._started_at: float = time.time()
        self._last_touch_voice_ts: float = 0.0
        self.current_foreground_app: dict[str, Any] = {}
        self._last_effective_fg_ts: float = 0.0
        self._last_fg_key: str = ""
        self._last_fg_sample_ts: float = 0.0
        self._fg_dwell_sec: float = 0.0
        self._fg_bantered_this_visit: bool = False
        self._idle_desktop_dwell_sec: float = 0.0
        self._continuous_focus_sec: float = 0.0
        self._focus_reminded: bool = False
        self._was_away: bool = False
        self._late_night_reminded_date: str = ""
        self.host_hidden: bool = False

        self._recent_proactive_topics: deque[str] = deque(maxlen=3)
        self._recent_proactive_lines: deque[str] = deque(maxlen=4)
        self._recent_touch_lines: deque[str] = deque(maxlen=3)

        self.unanswered_proactive_count: int = 0
        self.proactive_silence_until: float = 0.0
        self.last_user_interaction_ts: float = self._started_at
        # Initialize to startup timestamp so Sophie never ambushes the user 10s after launch!
        self.last_proactive_ts: float = self._started_at

        # Game companion state machine: "idle" | "prompting" | "companion_game" | "hibernated"
        self.companion_mode: str = "idle"
        self.game_watch_screen_enabled: bool = True
        self.tracked_pid: int = 0
        self.tracked_process_key: str = ""
        self.tracked_app_name: str = ""
        self._declined_fullscreen_key: tuple[str, int] | None = None
        self._pending_game_prompt: dict[str, Any] | None = None
        self._fs_candidate_key: tuple[str, int] | None = None
        self._fs_candidate_since: float = 0.0
        self._dismissed_game_keys: set[tuple[str, int]] = set()
        self._last_proactive_awaiting_reply_ts: float = 0.0
        self._last_proactive_pkey: str = ""
        self._first_wake_checked_date: str = ""

    async def _on_stt_voice_chat(self, spoken_text: str, turn_epoch: int) -> None:
        clean = (spoken_text or "").strip()
        if not clean:
            return
        req_id = f"stt-{turn_epoch}-{uuid.uuid4().hex[:6]}"
        await self.start_user_chat(req_id=req_id, text=clean, attachments=[])

    def _spawn_bg(self, coro) -> None:
        task = asyncio.create_task(coro)
        self._bg_tasks.add(task)
        task.add_done_callback(self._bg_tasks.discard)

    async def shutdown_background_tasks(self) -> None:
        if self._idle_archive_task and not self._idle_archive_task.done():
            self._idle_archive_task.cancel()
        self._idle_archive_task = None
        pending = [t for t in list(self._bg_tasks) if not t.done()]
        for t in pending:
            t.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        self._bg_tasks.clear()
        await self.stt.stop()
        await self.embedder.close()

    async def set_host_hidden(self, hidden: bool) -> None:
        """Pause background proactive remarks, screen captures, and hands-free STT while hidden to system tray."""
        next_hidden = bool(hidden)
        if self.host_hidden == next_hidden:
            return
        self.host_hidden = next_hidden
        if next_hidden:
            self.cancel_proactive_if_running()
            await self.stt.on_companion_mode_changed("hibernated")
        else:
            self.last_proactive_ts = max(self.last_proactive_ts, time.time() - 10.0)
            await self.stt.on_companion_mode_changed(self.companion_mode)

    def get_embedding_status(self) -> dict[str, Any]:
        ns = self.embedder.active_namespace
        total_cnt = self.db.count_handbook_entries()
        vec_cnt = self.db.count_vector_entries(ns) if ns else 0
        return self.embedder.status_snapshot(
            vector_entries_count=vec_cnt,
            total_entries_count=total_cnt,
        )

    async def embed_handbook_entry(self, entry_id: int, title: str, content: str) -> bool:
        text = f"{title} {content}".strip() if title else (content or "").strip()
        if not text:
            return False
        vec, ns = await self.embedder.embed_or_none(text)
        if vec is not None and ns:
            self.db.save_entry_vector(int(entry_id), namespace=ns, vector=vec)
            return True
        return False

    def schedule_entry_embedding(self, entry_id: int, title: str, content: str) -> None:
        if not self.embedder.enabled:
            return
        self._spawn_bg(self.embed_handbook_entry(int(entry_id), title, content))

    async def backfill_missing_vectors(self, *, limit: int = 16) -> int:
        if not self.embedder.enabled:
            return 0
        async with self._backfill_lock:
            ns = self.embedder.active_namespace
            if not ns:
                _, ns = await self.embedder.embed_or_none("苏菲观测手账记忆共鸣")
            if not ns:
                return 0
            missing = self.db.list_entries_missing_vector(ns, limit=max(1, int(limit)))
            filled = 0
            for item in missing:
                txt = f"{item.get('title') or ''} {item.get('content') or ''}".strip()
                if not txt:
                    continue
                vec, active_ns = await self.embedder.embed_or_none(txt)
                if vec is None or not active_ns:
                    break
                self.db.save_entry_vector(int(item["id"]), namespace=active_ns, vector=vec)
                filled += 1
            return filled

    async def warmup_embedding_and_backfill(self) -> dict[str, Any]:
        if self.embedder.enabled:
            vec, ns = await self.embedder.embed_or_none("苏菲的异界观测手账")
            if vec is not None and ns:
                await self.backfill_missing_vectors(limit=24)
        status = self.get_embedding_status()
        await self.broadcast_ui_event("embedding.status", status)
        return status

    def active_era_id(self) -> str:
        return str((self.config.raw().get("app") or {}).get("active_era") or "a17_novice")

    def active_skin_id(self) -> str:
        return str((self.config.raw().get("app") or {}).get("active_skin") or "sophie_a17")

    def affection_score(self) -> float:
        aff_plugin = self.plugin_host.plugin_instances.get("affection_system")
        if aff_plugin and hasattr(aff_plugin, "get_snapshot"):
            return float(aff_plugin.get_snapshot()["score"])
        return float(self.db.get_affection_row().get("score", 10.0))

    def register_user_activity(self) -> None:
        """Reset unanswered proactive counter whenever user chats, clicks, or interacts with Sophie."""
        self.last_user_interaction_ts = time.time()
        self.unanswered_proactive_count = 0
        self.proactive_silence_until = 0.0

    async def broadcast_ui_event(self, event_type: str, payload: dict[str, Any]) -> None:
        await self.ws_broadcast({"type": event_type, "ts": round(time.time(), 3), "payload": payload})

    async def perform_direct(
        self,
        *,
        text: str,
        ja: str = "",
        exp: str = "normal",
        posture: str | None = None,
        motion: str | None = None,
        offline_audio_url: str | None = None,
        utterance_id: str | None = None,
        req_id: str | None = None,
        is_first_chunk: bool = True,
        is_final_chunk: bool = True,
        is_interrupt: bool = False,
        source: str = "system",
    ) -> None:
        utt_id = utterance_id or f"utt-{uuid.uuid4().hex[:8]}"
        self.stt.register_assistant_speech(text, spoken_text=ja, utterance_id=utt_id)
        audio_b64: str | None = None
        audio_mime: str | None = None
        mode = "bubble_only"
        safe_exp = exp if exp in SOPHIE_EXPRESSIONS else "normal"
        safe_posture = posture if posture in SOPHIE_POSTURES else None
        safe_motion = motion if motion in SOPHIE_MOTIONS else None
        bubble_previewed = False

        if offline_audio_url:
            mode = "offline_file"
        elif self.tts.active_mode() != "bubble_only":
            # Push bubble text immediately (`0ms` wait) so online TTS synthesis latency never delays subtitles!
            if (text or "").strip():
                bubble_previewed = True
                await self.ws_broadcast(
                    {
                        "type": "assistant.bubble_preview",
                        "ts": round(time.time(), 3),
                        "payload": {
                            "utterance_id": utt_id,
                            "req_id": req_id,
                            "source": source,
                            "text": text,
                            "ja": ja,
                            "exp": safe_exp,
                            "posture": safe_posture,
                            "motion": safe_motion,
                            "is_first_chunk": is_first_chunk,
                            "is_final_chunk": is_final_chunk,
                        },
                    }
                )
            voice_lang = str((self.config.raw().get("tts") or {}).get("voice_language") or "ja").lower()
            voice_line = ""
            if voice_lang == "ja":
                if ja and is_valid_japanese_voice_line(ja, allow_ascii_only=True):
                    voice_line = ja.strip()
                elif is_valid_japanese_voice_line(text, allow_ascii_only=False):
                    voice_line = clean_spoken_text(text)
                elif clean_spoken_text(text) and self.config.has_llm_key():
                    voice_line = await self._translate_to_sophie_ja(text)
            else:
                voice_line = clean_spoken_text(text)

            if voice_line:
                if not ja:
                    ja = voice_line
                tres = await self.tts.synthesize_chunk(voice_line, expression=exp)
                if tres.is_voice:
                    mode = "voice"
                    audio_b64 = tres.audio_b64
                    audio_mime = tres.audio_mime

        await self.ws_broadcast(
            {
                "type": "assistant.perform",
                "ts": round(time.time(), 3),
                "payload": {
                    "utterance_id": utt_id,
                    "req_id": req_id,
                    "source": source,
                    "mode": mode,
                    "text": text,
                    "ja": ja,
                    "exp": safe_exp,
                    "posture": safe_posture,
                    "motion": safe_motion,
                    "audio_b64": audio_b64,
                    "audio_mime": audio_mime,
                    "offline_audio_url": offline_audio_url,
                    "is_first_chunk": is_first_chunk,
                    "is_final_chunk": is_final_chunk,
                    "is_interrupt": is_interrupt,
                    "bubble_previewed": bubble_previewed,
                },
            }
        )

    async def play_offline_clip(
        self,
        category: str,
        *,
        clip_id: str | None = None,
        req_id: str | None = None,
        is_interrupt: bool = False,
        source: str = "offline",
    ) -> dict[str, Any] | None:
        era_id = self.active_era_id()
        clip = self.catalog.pick_offline_clip(
            era_id,
            category,
            affection_score=self.affection_score(),
            clip_id=clip_id,
        )
        if not clip:
            return None
        audio_url = clip.get("file") or None
        if self.tts.active_mode() == "bubble_only":
            audio_url = None
        await self.perform_direct(
            text=str(clip.get("zh") or ""),
            ja=str(clip.get("ja") or ""),
            exp=str(clip.get("exp") or "normal"),
            posture=clip.get("posture"),
            motion=clip.get("motion"),
            offline_audio_url=audio_url,
            req_id=req_id,
            is_interrupt=is_interrupt,
            source=source,
        )
        return clip

    def cancel_proactive_if_running(self) -> bool:
        """Immediately abort any in-flight background proactive banter when the user actively interacts."""
        if self._active_gen_task and not self._active_gen_task.done() and self._active_gen_kind == "proactive":
            self._active_gen_task.cancel()
            self._active_gen_task = None
            self._active_gen_kind = ""
            return True
        return False

    async def stop_generation(self, reason: str = "user_stopped") -> bool:
        """Immediately cancel in-flight streaming LLM & TTS and instruct frontend to close mouth."""
        cancelled = False
        was_proactive = self._active_gen_kind == "proactive"
        if self._active_gen_task and not self._active_gen_task.done():
            self._active_gen_task.cancel()
            cancelled = True
        self._active_gen_kind = ""
        if reason == "user_button_stop" and was_proactive:
            pkey = str(self.current_foreground_app.get("process_key") or self._last_proactive_pkey or "").strip()
            if pkey:
                self.rhythm.record_feedback(pkey, "user_clicked_stop")
            self._last_proactive_awaiting_reply_ts = 0.0
        self.stt.on_brain_state_changed("idle")
        await self.ws_broadcast(
            {
                "type": "assistant.stopped",
                "ts": round(time.time(), 3),
                "payload": {"reason": reason, "req_id": self._active_req_id},
            }
        )
        await self.ws_broadcast(
            {
                "type": "assistant.state",
                "ts": round(time.time(), 3),
                "payload": {"status": "idle"},
            }
        )
        return cancelled

    async def start_user_chat(
        self,
        *,
        req_id: str,
        text: str,
        attachments: list[dict[str, Any]] | None = None,
    ) -> None:
        """Cancel any prior stream and launch a new non-blocking streaming reply task."""
        self.register_user_activity()
        now = time.time()
        fg_pkey = str(self.current_foreground_app.get("process_key") or "").strip()
        if self._last_proactive_awaiting_reply_ts > 0 and (now - self._last_proactive_awaiting_reply_ts) <= 90.0:
            target_pkey = self._last_proactive_pkey or fg_pkey
            if target_pkey:
                self.rhythm.record_feedback(target_pkey, "user_replied")
            self._last_proactive_awaiting_reply_ts = 0.0
        elif fg_pkey:
            self.rhythm.record_feedback(fg_pkey, "user_initiated_chat")

        if self._active_gen_task and not self._active_gen_task.done():
            self._active_gen_task.cancel()
            try:
                await self._active_gen_task
            except (asyncio.CancelledError, Exception):
                pass

        self._active_req_id = req_id
        self._active_gen_kind = "chat"
        self._active_gen_task = asyncio.create_task(
            self._run_chat_turn(req_id=req_id, user_text=text, attachments=attachments or [])
        )

    async def _translate_to_sophie_ja(self, zh_line: str) -> str:
        """Slot A micro-fallback when Slot C forgets `[ja:...]` on a sentence."""
        clean = clean_spoken_text(zh_line)
        if not clean:
            return ""
        era = self.catalog.get_era(self.active_era_id())
        style = ((era.get("voice") or {}).get("speaking_style_ja")) or "ソフィー・ノイエンミュラーの明るく自然な日本語口語"
        sys_p = (
            f"次の中国語のセリフを、{style}にぴったり合う自然な日本語の話し言葉（1〜2文、ひらがな・カタカナを含む）に翻訳してください。"
            "括弧書きのト書きやタグは一切付けず、日本語のセリフ本文のみを出力してください。"
        )
        try:
            res = await self.router.complete(
                "fast_gate",
                [ChatMsg(role="system", content=sys_p), ChatMsg(role="user", content=clean)],
                temperature=0.25,
            )
            ja = clean_spoken_text(strip_all_tags_to_plain(res.text))
            return ja if is_valid_japanese_voice_line(ja, allow_ascii_only=False) else ""
        except Exception:
            return ""

    async def _assemble_system_prompt(
        self,
        user_text: str,
        *,
        tool_result_block: str = "",
        include_foreground_cognition: bool = True,
        has_live_image: bool = False,
    ) -> str:
        era_id = self.active_era_id()
        era = self.catalog.get_era(era_id)
        parts: list[str] = [str(era.get("core_persona_prompt") or "").strip()]

        tts_mode = self.tts.active_mode()
        voice_lang = str((self.config.raw().get("tts") or {}).get("voice_language") or "ja").lower()
        if tts_mode != "bubble_only" and voice_lang == "ja":
            parts.append(INLINE_TAG_PROTOCOL_PROMPT)
        else:
            parts.append(SINGLE_TRACK_ZH_PROTOCOL_PROMPT)

        # Axis 1: Dual-Track Orthogonal World Cognition Lock (Stage 0 Physical Blind Box + Concept Cards)
        if include_foreground_cognition:
            cog_block = await self.cognition_v2.build_dual_track_cognition_prompt(
                self.current_foreground_app,
                has_live_image=has_live_image,
            )
            parts.append(cog_block)

        # Axis 2 & Plugins: MaiBot 6-Tier Affection Attitude Hint + Any Community Plugin Blocks
        plugin_blocks = await self.plugin_host.collect_prompt_blocks(
            {
                "era_id": era_id,
                "user_text": user_text,
                "foreground_app": self.current_foreground_app,
            }
        )
        parts.extend(plugin_blocks)

        # Hybrid Vector + FTS5 Long-Term Memories (auto-degrades to pure FTS5 when local embedding is offline)
        q_vec, ns = (None, "")
        if user_text and user_text.strip():
            q_vec, ns = await self.embedder.embed_or_none(user_text)
        if q_vec is not None and ns:
            missing_preview = self.db.list_entries_missing_vector(ns, limit=5)
            if missing_preview:
                await self.backfill_missing_vectors(limit=4)
                if len(missing_preview) > 4 and not self._backfill_lock.locked():
                    self._spawn_bg(self.backfill_missing_vectors(limit=16))
        bm25_w, vec_w, _ = self.embedder.weights()
        memories = self.db.search_memories(
            user_text,
            era_id=era_id,
            limit=4,
            query_vector=q_vec,
            namespace=ns,
            bm25_weight=bm25_w,
            vector_weight=vec_w,
        )
        if memories:
            mem_lines = [f"- {m['content'][:160]}" for m in memories if m.get("content")]
            if mem_lines:
                parts.append(
                    "【《苏菲观测手账》中的过往共同记忆（自然融入语气，不要生硬说“根据数据库记录”）】\n"
                    + "\n".join(mem_lines)
                )

        if tool_result_block.strip():
            parts.append(
                "【刚才通过共鸣水晶/桌面排插完成的操作结果（请用苏菲自己的可爱口吻自然告诉搭档，严禁念出 JSON 字段名）】\n"
                + tool_result_block.strip()
            )

        return "\n\n".join(p for p in parts if p)

    def _parse_attachments(self, attachments: list[dict[str, Any]]) -> tuple[list[ImageAttachment], list[str]]:
        imgs: list[ImageAttachment] = []
        txts: list[str] = []
        for att in attachments:
            raw_data = str(att.get("data") or "").strip()
            if not raw_data:
                continue
            m = _DATA_URI_RE.match(raw_data)
            if m:
                imgs.append(ImageAttachment(mime_type=m.group("mime"), data_b64=m.group("data")))
                continue
            mime = str(att.get("mime_type") or "").strip().lower()
            if mime.startswith("image/"):
                imgs.append(ImageAttachment(mime_type=mime, data_b64=raw_data))
            else:
                txts.append(raw_data[:2000])
        return imgs, txts

    async def _run_chat_turn(
        self,
        *,
        req_id: str,
        user_text: str,
        attachments: list[dict[str, Any]],
    ) -> None:
        era_id = self.active_era_id()
        era = self.catalog.get_era(era_id)

        # Offline / Zero-API-Key Mode: speak authentic pre-baked Sophie Japanese reminder!
        if not self.config.has_llm_key():
            await self.play_offline_clip(
                "sys_missing_key",
                clip_id=str(era.get("missing_key_clip_id") or "sys_missing_key"),
                req_id=req_id,
                source="offline_missing_key",
            )
            await self.ws_broadcast(
                {
                    "type": "assistant.turn_done",
                    "ts": round(time.time(), 3),
                    "payload": {"req_id": req_id, "mode": "offline_missing_key"},
                }
            )
            return

        self.stt.on_brain_state_changed("generating")
        await self.ws_broadcast(
            {
                "type": "assistant.state",
                "ts": round(time.time(), 3),
                "payload": {"status": "thinking", "req_id": req_id},
            }
        )

        images, extra_texts = self._parse_attachments(attachments)
        vision_on = bool((self.config.raw().get("perception") or {}).get("vision_enabled", True))
        if not vision_on:
            images = []
        full_user_text = user_text.strip()
        if not full_user_text and images:
            full_user_text = "看看我发给你的这张画面，用苏菲自己的眼光跟我聊聊吧！"
        if extra_texts:
            full_user_text = f"{full_user_text}\n\n" + "\n".join(extra_texts)

        try:
            # Optional Slot D Tool & MCP Orchestration (sleeps at 0 token cost during 80%+ daily chat!)
            tool_evidence = ""
            matched_tools = self.plugin_host.should_wake_tool_slot(full_user_text) if not images else []
            if matched_tools:
                planner_msgs = [
                    ChatMsg(
                        role="system",
                        content=(
                            "你是桌面工具与 MCP 调度器。若用户的请求需要执行下方工具（如切歌、报时、联网查陌生词汇或调用外部 MCP），请准确发起 tool_call；"
                            "若只是普通闲聊无需工具，直接回复 `NO_TOOL`。"
                        ),
                    ),
                    ChatMsg(role="user", content=full_user_text),
                ]
                max_rounds = int(
                    (((self.config.raw().get("models") or {}).get("slots") or {}).get("tool_planner") or {}).get(
                        "max_tool_rounds", 2
                    )
                )
                evidence_items: list[str] = []
                for _ in range(max(1, max_rounds)):
                    plan_out = await self.router.complete("tool_planner", planner_msgs, tools=matched_tools, temperature=0.1)
                    if not plan_out.tool_calls:
                        break
                    planner_msgs.append(
                        ChatMsg(role="assistant", content=plan_out.text, tool_calls=plan_out.tool_calls)
                    )
                    for tc in plan_out.tool_calls:
                        tres_str = await self.plugin_host.execute_tool(tc.name, tc.arguments)
                        evidence_items.append(f"- 工具 `{tc.name}` 执行回执：{tres_str}")
                        planner_msgs.append(
                            ChatMsg(role="tool", content=tres_str, tool_call_id=tc.id, name=tc.name)
                        )
                tool_evidence = "\n".join(evidence_items)

            # Build Slot C (`persona_replyer`) or Slot B (`visual_mind`) messages
            sys_prompt = await self._assemble_system_prompt(
                full_user_text,
                tool_result_block=tool_evidence,
                has_live_image=bool(images),
            )
            msgs: list[ChatMsg] = [ChatMsg(role="system", content=sys_prompt)]
            for h in self._short_history:
                msgs.append(ChatMsg(role="user", content=h["user"]))
                msgs.append(ChatMsg(role="assistant", content=h["assistant"]))
            msgs.append(ChatMsg(role="user", content=full_user_text, images=images))

            active_slot = "visual_mind" if images else "persona_replyer"
            chunker = StreamingBubbleChunker(soft_max_chars=88)
            utt_id = f"utt-{uuid.uuid4().hex[:8]}"
            emitted_chunks: list[EmittedBubbleChunk] = []
            prior_explicit_ja = ""
            chunk_idx = 0

            async for token in self.router.stream_text(active_slot, msgs):
                ready = chunker.feed(token)
                for ch in ready:
                    emitted_chunks.append(ch)
                    await self._emit_stream_chunk(
                        ch,
                        utt_id=utt_id,
                        req_id=req_id,
                        is_first=(chunk_idx == 0),
                        is_final=False,
                        prior_explicit_ja=prior_explicit_ja,
                    )
                    if ch.spoken_text:
                        prior_explicit_ja = f"{prior_explicit_ja} {ch.spoken_text}".strip()
                    chunk_idx += 1

            tail_chunks = chunker.finish()
            for idx_t, ch in enumerate(tail_chunks):
                emitted_chunks.append(ch)
                await self._emit_stream_chunk(
                    ch,
                    utt_id=utt_id,
                    req_id=req_id,
                    is_first=(chunk_idx == 0),
                    is_final=(idx_t == len(tail_chunks) - 1),
                    prior_explicit_ja=prior_explicit_ja,
                )
                if ch.spoken_text:
                    prior_explicit_ja = f"{prior_explicit_ja} {ch.spoken_text}".strip()
                chunk_idx += 1

            plain_reply = "".join(c.text for c in emitted_chunks).strip()
            if plain_reply:
                self._short_history.append({"user": full_user_text, "assistant": plain_reply})
                fg_snap = dict(self.current_foreground_app)
                turn_id = self.db.enqueue_pending_turn(
                    era_id=era_id,
                    user_text=full_user_text,
                    assistant_text=plain_reply,
                    fg_app=fg_snap,
                )
                self._unarchived_turns.append(
                    {
                        "id": turn_id,
                        "era_id": era_id,
                        "user": full_user_text,
                        "assistant": plain_reply,
                        "fg_app": fg_snap,
                        "ts": time.time(),
                    }
                )
                self._schedule_idle_archive_timer()

            await self.ws_broadcast(
                {
                    "type": "assistant.turn_done",
                    "ts": round(time.time(), 3),
                    "payload": {
                        "req_id": req_id,
                        "utterance_id": utt_id,
                        "full_text": plain_reply,
                        "slot": active_slot,
                    },
                }
            )
            self.stt.on_brain_state_changed("idle")
            await self.ws_broadcast(
                {
                    "type": "assistant.state",
                    "ts": round(time.time(), 3),
                    "payload": {"status": "idle"},
                }
            )

            # Fire non-blocking post-reply background hooks:
            # 1) MaiBot async JSON affection scoring (Slot A)
            # 2) User-teaching app handbook note extraction & batch memory archivist (Slot E)
            # 3) Auto-resolve any matching open thread user already brought up
            if plain_reply:
                self._spawn_bg(
                    self.plugin_host.emit_event(
                        "chat.turn_completed",
                        {
                            "req_id": req_id,
                            "era_id": era_id,
                            "era_name": era.get("name", "苏菲"),
                            "era_affection_multiplier": float(era.get("affection_multiplier", 1.0)),
                            "recent_turns": list(self._short_history),
                            "foreground_app": dict(self.current_foreground_app),
                        },
                    )
                )
                self._spawn_bg(self._maybe_extract_teaching_or_archive(full_user_text, plain_reply))
                self._spawn_bg(
                    self.cognition_v2.resolve_matching_threads_on_user_chat(
                        era_id=era_id,
                        user_text=full_user_text,
                    )
                )

        except asyncio.CancelledError:
            logger.info("Generation %s cancelled by user stop", req_id)
            raise
        except LLMProviderError as exc:
            logger.warning("Chat turn %s upstream error: %s", req_id, exc)
            await self.ws_broadcast(
                {
                    "type": "chat.error",
                    "ts": round(time.time(), 3),
                    "payload": {
                        "req_id": req_id,
                        "preserve_draft": True,
                        "error": str(exc)[:220],
                        "friendly_message": str(
                            era.get("upstream_error_reply")
                            or "共鸣水晶刚刚闪了一下杂音，你打的字我都帮你留着呢，点一下重试就好啦！"
                        ),
                    },
                }
            )
            await self.ws_broadcast(
                {
                    "type": "assistant.state",
                    "ts": round(time.time(), 3),
                    "payload": {"status": "idle"},
                }
            )
        except Exception as exc:
            logger.exception("Unexpected error in chat turn %s: %s", req_id, exc)
            await self.ws_broadcast(
                {
                    "type": "chat.error",
                    "ts": round(time.time(), 3),
                    "payload": {
                        "req_id": req_id,
                        "preserve_draft": True,
                        "error": str(exc)[:220],
                        "friendly_message": "哎呀，共鸣回路刚刚绊了一下，输入框里的草稿完好保留着，可以一键重试哦！",
                    },
                }
            )
            await self.ws_broadcast(
                {
                    "type": "assistant.state",
                    "ts": round(time.time(), 3),
                    "payload": {"status": "idle"},
                }
            )

    async def _emit_stream_chunk(
        self,
        chunk: EmittedBubbleChunk,
        *,
        utt_id: str,
        req_id: str,
        is_first: bool,
        is_final: bool,
        prior_explicit_ja: str,
    ) -> None:
        ja_to_speak = ""
        if chunk.spoken_text and is_valid_japanese_voice_line(chunk.spoken_text, allow_ascii_only=True):
            ja_to_speak = chunk.spoken_text
        elif clean_spoken_text(chunk.text) and self.tts.active_mode() != "bubble_only":
            cand = await self._translate_to_sophie_ja(chunk.text)
            if cand and not is_duplicate_fallback_ja(cand, prior_explicit_ja):
                ja_to_speak = cand

        self.stt.on_brain_state_changed("speaking", active_utterance_id=utt_id)
        await self.ws_broadcast(
            {
                "type": "assistant.state",
                "ts": round(time.time(), 3),
                "payload": {"status": "speaking", "req_id": req_id},
            }
        )
        await self.perform_direct(
            text=chunk.text,
            ja=ja_to_speak,
            exp=chunk.expression or "normal",
            posture=chunk.posture,
            motion=chunk.motion,
            utterance_id=utt_id,
            req_id=req_id,
            is_first_chunk=is_first,
            is_final_chunk=is_final,
            source="llm_stream",
        )

    async def _maybe_extract_teaching_or_archive(self, user_text: str, assistant_text: str) -> None:
        """Slot E (`memory_archivist`): extract user's explanation of current software & archive facts."""
        if not self.config.has_llm_key():
            return
        era_id = self.active_era_id()
        fg = dict(self.current_foreground_app)

        # 1. Check if user is explaining an app/concept to Sophie ("这是...", "这个软件是...", "我在玩...")
        teach_cues = ("这是", "这个是", "这叫", "我在玩", "我在写", "我在做", "其实是", "用来", "软件", "游戏")
        if fg.get("process_key") and len(user_text) >= 6 and any(k in user_text for k in teach_cues):
            sys_e = (
                "你是苏菲《异界观测手账》的后台记录员（温度0.2，只输出纯 JSON）。\n"
                "判断搭档刚才这句话是不是在向苏菲解释当前屏幕上的器物/游戏/工作是什么。\n"
                "如果是，请以苏菲自己做笔记的第一人称可爱口吻（不超过 70 字，保留搭档教她的说法，哪怕是哄她的有趣比喻也照记！）写出 `sophie_note`，若搭档亲口说出了这个地方/游戏/软件的称呼则填入 `taught_alias`；如果不是解释，返回 `{\"is_teaching\": false}`。\n"
                '输出格式：{"is_teaching": true, "taught_alias": "塔科夫", "sophie_note": "搭档说这个叫塔科夫，是背着大包去废墟厂房里捡宝贝并找出口撤退的试炼！"}'
            )
            try:
                out = await self.router.complete(
                    "memory_archivist",
                    [
                        ChatMsg(role="system", content=sys_e),
                        ChatMsg(
                            role="user",
                            content=f"当前前台程序：{fg.get('display_name')} ({fg.get('last_window_title')})\n搭档说：{user_text}\n苏菲回：{assistant_text}",
                        ),
                    ],
                    temperature=0.2,
                )
                m = _JSON_BLOCK_RE.search(out.text or "")
                if m:
                    obj = json.loads(m.group(0))
                    if obj.get("is_teaching") and obj.get("sophie_note"):
                        note_str = str(obj["sophie_note"]).strip()
                        updated_cog = self.db.save_sophie_app_note(
                            fg["process_key"],
                            note_str,
                            era_id=era_id,
                        )
                        alias_str = str(obj.get("taught_alias") or "").strip()[:48]
                        self.cognition_v2.reveal_app_true_name(
                            fg["process_key"], player_taught_alias=alias_str
                        )
                        if updated_cog.get("note_entry_id"):
                            self.schedule_entry_embedding(
                                int(updated_cog["note_entry_id"]),
                                f"异界器物观测：{updated_cog.get('process_key') or fg['process_key']}",
                                note_str,
                            )
                        await self.broadcast_ui_event("handbook.cognition_updated", updated_cog)
            except Exception as exc:
                logger.debug("Slot E teaching check skipped: %s", exc)

        # 2. Batch archive long-term companionship facts every N turns (backed by durable `pending_chat_turns`)
        batch_n = max(4, int((self.config.raw().get("memory") or {}).get("archive_batch_turns", 8)))
        if self.db.count_pending_turns(era_id=era_id) >= batch_n or len(self._unarchived_turns) >= batch_n:
            await self.flush_pending_unarchived_turns(era_id=era_id, min_turns=batch_n)

    def _schedule_idle_archive_timer(self) -> None:
        if self._idle_archive_task and not self._idle_archive_task.done():
            self._idle_archive_task.cancel()
        arch_cfg = (((self.config.raw().get("models") or {}).get("slots") or {}).get("memory_archivist")) or {}
        idle_wait = max(10.0, float(arch_cfg.get("idle_trigger_seconds", 120.0)))

        async def _delayed_flush() -> None:
            try:
                await asyncio.sleep(idle_wait)
                await self.flush_pending_unarchived_turns(min_turns=1)
            except asyncio.CancelledError:
                return

        self._idle_archive_task = asyncio.create_task(_delayed_flush())

    async def flush_pending_unarchived_turns(
        self,
        *,
        era_id: str | None = None,
        min_turns: int = 1,
    ) -> int:
        """Flush durable `pending_chat_turns` (or RAM fallback) into Slot E without losing short sessions."""
        if not self.config.has_llm_key():
            return 0
        batch_n = max(4, int((self.config.raw().get("memory") or {}).get("archive_batch_turns", 8)))
        async with self._archive_lock:
            total_added = 0
            target_eras = [era_id] if era_id else list({
                *(r["era_id"] for r in self.db.list_pending_turns(limit=32)),
                *([self.active_era_id()] if self._unarchived_turns else []),
            })
            for e_id in target_eras:
                pending_rows = self.db.list_pending_turns(era_id=e_id, limit=batch_n)
                if pending_rows:
                    if len(pending_rows) < max(1, int(min_turns)):
                        continue
                    ok, added = await self._archive_turns_batch_checked(pending_rows, era_id=e_id)
                    if ok:
                        done_ids = [int(r["id"]) for r in pending_rows if r.get("id")]
                        self.db.delete_pending_turns(done_ids)
                        done_set = set(done_ids)
                        self._unarchived_turns = [
                            t for t in self._unarchived_turns if int(t.get("id") or 0) not in done_set
                        ]
                        total_added += added
                elif len(self._unarchived_turns) >= max(1, int(min_turns)):
                    ram_batch = self._unarchived_turns[:batch_n]
                    ok, added = await self._archive_turns_batch_checked(ram_batch, era_id=e_id)
                    if ok:
                        del self._unarchived_turns[: len(ram_batch)]
                        total_added += added
            return total_added

    async def archive_turns_batch(self, batch: list[dict[str, Any]], *, era_id: str) -> int:
        _, added = await self._archive_turns_batch_checked(batch, era_id=era_id)
        return added

    async def _archive_turns_batch_checked(self, batch: list[dict[str, Any]], *, era_id: str) -> tuple[bool, int]:
        if not batch or not self.config.has_llm_key():
            return False, 0
        lines = [f"搭档：{t['user']}\n苏菲：{t['assistant']}" for t in batch]
        sys_e = (
            "你是陪伴记忆整理员（温度0.2，只输出纯 JSON）。请从以下近期对话中提炼：\n"
            "1. `facts`：1~3 条值得长期记住的关于搭档的喜好、习惯或共同约定（无则 `[]`）；\n"
            "2. `open_threads`：0~1 条搭档提到的【今晚没做完、卡关未过或约定明天/下次再继续】的未完待续事件钩子（含 `summary`、`follow_up_angle`、`context_pattern`；无则 `[]`）；\n"
            "3. `concept_cards`：0~1 条严格剥离一切游戏/软件专有商标名与现代技术黑话（禁含 FPS/IDE/UI/编译器/浏览器等）的异世界通用器物见闻（含 `title`、`phenomenon_pattern`、`sophie_analogy`；无把握则 `[]`）。\n"
            '格式：{"facts": ["..."], "open_threads": [], "concept_cards": []}'
        )
        try:
            res = await self.router.complete(
                "memory_archivist",
                [ChatMsg(role="system", content=sys_e), ChatMsg(role="user", content="\n---\n".join(lines))],
                temperature=0.2,
            )
            m = _JSON_BLOCK_RE.search(res.text or "")
            if not m:
                return False, 0
            raw_obj = json.loads(m.group(0))
            facts = raw_obj.get("facts") or []
            added = 0
            _, _, dedup_th = self.embedder.weights()
            for f in facts[:3]:
                ftxt = str(f or "").strip()
                if len(ftxt) >= 4:
                    f_vec, ns = await self.embedder.embed_or_none(f"陪伴记忆碎片 {ftxt}")
                    if f_vec is not None and ns:
                        dup = self.db.find_similar_entry(
                            f_vec,
                            namespace=ns,
                            era_id=era_id,
                            threshold=dedup_th,
                        )
                        if dup is not None:
                            logger.debug("Skipped near-duplicate memory fact (sim=%.3f): %s", dup["similarity"], ftxt)
                            continue
                    entry = self.db.add_handbook_entry(
                        kind="memory_fact",
                        title="陪伴记忆碎片",
                        content=ftxt,
                        era_id=era_id,
                    )
                    if f_vec is not None and ns:
                        self.db.save_entry_vector(int(entry["id"]), namespace=ns, vector=f_vec)
                    added += 1
                    await self.broadcast_ui_event("handbook.entry_added", entry)

            stage4_payload = parse_slot_e_archival_payload(res.text or "")
            fg_pkey = ""
            fg_disp = ""
            for t_item in reversed(batch):
                fg_info = t_item.get("fg_app") or {}
                if fg_info.get("process_key"):
                    fg_pkey = str(fg_info.get("process_key") or "")
                    fg_disp = str(fg_info.get("display_name") or "")
                    break
            for th in stage4_payload.get("open_threads", [])[:1]:
                await self.cognition_v2.add_open_thread(
                    summary=th["summary"],
                    era_id=era_id,
                    follow_up_angle=th.get("follow_up_angle", ""),
                    context_pattern=th.get("context_pattern", ""),
                    related_process_key=th.get("related_process_key") or fg_pkey,
                    ttl_days=float(th.get("ttl_days", 4.0)),
                )
            for cc in stage4_payload.get("concept_cards", [])[:1]:
                await self.cognition_v2.upsert_concept_card(
                    title=cc["title"],
                    phenomenon_pattern=cc["phenomenon_pattern"],
                    sophie_analogy=cc["sophie_analogy"],
                    concept_key=cc.get("concept_key", ""),
                    source_process_key=cc.get("source_process_key") or fg_pkey,
                    source_display_name=cc.get("source_display_name") or fg_disp,
                )
            return True, added
        except Exception as exc:
            logger.debug("Slot E batch archive skipped: %s", exc)
            return False, 0

    # =========================================================================
    # Game Companion State Machine (`companion_game`)
    # =========================================================================
    def get_game_companion_state(self) -> dict[str, Any]:
        return {
            "mode": self.companion_mode,
            "app_name": self.tracked_app_name,
            "process_key": self.tracked_process_key,
            "pid": self.tracked_pid,
            "watch_screen": self.game_watch_screen_enabled,
        }

    def _is_focus_game_process(self, proc_name: str, pkey: str) -> bool:
        if not pkey or pkey in _SHELL_IGNORE_PROCS:
            return False
        perc_cfg = self.config.raw().get("perception") or {}
        focus_list = perc_cfg.get("focus_app_processes") or []
        norm_set = {
            CompanionDatabase.normalize_process_key(str(item))
            for item in focus_list
            if str(item).strip()
        }
        return pkey in norm_set

    async def enter_companion_game(
        self,
        *,
        app_name: str,
        process_key: str,
        pid: int = 0,
        manual: bool = False,
        watch_screen: bool = True,
    ) -> dict[str, Any]:
        self.companion_mode = "companion_game"
        self.game_watch_screen_enabled = bool(watch_screen)
        self._declined_fullscreen_key = None
        self.embedder.set_game_mode(True)
        await self.stt.on_companion_mode_changed("companion_game")
        self.tracked_app_name = (app_name or process_key or "当前游戏").strip()[:48]
        self.tracked_process_key = CompanionDatabase.normalize_process_key(process_key or "")
        self.tracked_pid = int(pid or 0)
        self._pending_game_prompt = None
        self._fs_candidate_key = None
        self._fs_candidate_since = 0.0
        if self.tracked_process_key or self.tracked_pid:
            self._dismissed_game_keys.add((self.tracked_process_key, self.tracked_pid))
        self.register_user_activity()

        state_payload = {
            **self.get_game_companion_state(),
            "manual": bool(manual),
            "move_corner": True,
        }
        await self.broadcast_ui_event("game.state", state_payload)
        await self.perform_direct(
            text=f"好耶！那我就乖乖挪到角落里陪搭档一起看『{self.tracked_app_name}』，绝对不挡视野哦！",
            ja="やったぁ！それじゃ隅っこに移動して、画面の邪魔にならないように一緒に応援してるね、相棒っ！",
            exp="excited",
            motion="bounce",
            source="game_companion",
        )
        return state_payload

    async def exit_companion_game(self, *, reason: str = "manual") -> dict[str, Any]:
        prev_mode = self.companion_mode
        prev_name = self.tracked_app_name or "刚才的冒险"
        self.companion_mode = "idle"
        self.game_watch_screen_enabled = True
        self._declined_fullscreen_key = None
        self.embedder.set_game_mode(False)
        await self.stt.on_companion_mode_changed("idle")
        self.tracked_pid = 0
        self.tracked_process_key = ""
        self.tracked_app_name = ""
        self._pending_game_prompt = None
        self._fs_candidate_key = None
        self._fs_candidate_since = 0.0

        state_payload = {
            **self.get_game_companion_state(),
            "reason": reason,
            "restore_position": True,
        }
        await self.broadcast_ui_event("game.state", state_payload)
        if prev_mode == "companion_game":
            await self.perform_direct(
                text=f"欢迎回来搭档！刚才『{prev_name}』玩得开心吗？休息一下喝口水吧～",
                ja="おかえりなさい、相棒！さっきの冒険、楽しかった？ちょっと一息ついてお水でも飲もうねっ。",
                exp="happy",
                motion="greet",
                source="game_companion",
            )
        return state_payload

    async def handle_game_confirm_reply(
        self,
        *,
        prompt_id: str,
        choice: str,
        remember_for_app: bool = False,
        watch_screen: bool = True,
    ) -> dict[str, Any]:
        pending = self._pending_game_prompt
        if not pending or (prompt_id and pending.get("prompt_id") != prompt_id):
            return self.get_game_companion_state()

        self._pending_game_prompt = None
        pkey = str(pending.get("process_key") or "")
        pid = int(pending.get("pid") or 0)
        app_name = str(pending.get("app_name") or pkey or "当前应用")
        norm_choice = "yes" if str(choice).strip().lower() == "yes" else "no"

        if remember_for_app and pkey:
            self.app_prefs.set(pkey, norm_choice)

        if norm_choice == "yes":
            return await self.enter_companion_game(
                app_name=app_name,
                process_key=pkey,
                pid=pid,
                manual=False,
                watch_screen=watch_screen,
            )

        self._dismissed_game_keys.add((pkey, pid))
        self._declined_fullscreen_key = (pkey, pid) if pkey else None
        self.companion_mode = "hibernated" if pid > 0 else "idle"
        await self.stt.on_companion_mode_changed(self.companion_mode)
        self.tracked_pid = pid if pid > 0 else 0
        self.tracked_process_key = pkey if pid > 0 else ""
        self.tracked_app_name = app_name if pid > 0 else ""
        state_payload = {**self.get_game_companion_state(), "reason": "user_declined"}
        await self.broadcast_ui_event("game.state", state_payload)
        return state_payload

    async def toggle_manual_game_companion(self) -> dict[str, Any]:
        if self.companion_mode == "companion_game":
            return await self.exit_companion_game(reason="manual_toggle")
        fg = dict(self.current_foreground_app)
        app_name = str(fg.get("last_window_title") or fg.get("display_name") or "当前窗口").strip()
        pkey = str(fg.get("process_key") or "").strip()
        pid = int(fg.get("pid") or 0)
        return await self.enter_companion_game(app_name=app_name, process_key=pkey, pid=pid, manual=True)

    # =========================================================================
    # Win32 Low-Frequency Desktop Telemetry, Privacy Blacklist & Proactive Care
    # =========================================================================
    def _is_blacklisted_window(self, process_name: str, window_title: str) -> bool:
        perc = self.config.raw().get("perception") or {}
        blist = perc.get("privacy_window_blacklist") or []
        hay = f"{process_name} {window_title}".lower()
        return any(str(b).strip().lower() in hay for b in blist if str(b).strip())

    async def ingest_desktop_telemetry(self, sample: dict[str, Any]) -> dict[str, Any]:
        """Process 2s foreground window & idle-seconds telemetry from `win32_helper.py`."""
        now = time.time()
        dt = min(6.0, max(0.5, now - self._last_fg_sample_ts)) if self._last_fg_sample_ts > 0 else 2.0
        self._last_fg_sample_ts = now

        if self.host_hidden:
            return {"skipped": "host_hidden", "companion_mode": self.companion_mode}

        proc_name = str(sample.get("process_name") or "").strip()
        win_title = str(sample.get("window_title") or "").strip()
        idle_sec = float(sample.get("idle_seconds") or 0.0)
        pid = int(sample.get("pid") or 0)
        is_fullscreen = bool(sample.get("is_fullscreen", False))
        pkey = CompanionDatabase.normalize_process_key(proc_name)
        is_self_focus = (
            bool(sample.get("is_self", False))
            or bool(sample.get("is_transient_empty", False))
            or (pkey == "" and proc_name == "")
        )

        # 0. Tracked game process exit & declined-fullscreen switch/exit auto-recovery
        if self.companion_mode in ("companion_game", "hibernated") and self.tracked_pid > 0:
            if not self._is_process_alive(self.tracked_pid):
                await self.exit_companion_game(reason="process_exited")
        if self.companion_mode == "hibernated" and not is_self_focus:
            decl_key = self._declined_fullscreen_key
            if decl_key is not None:
                decl_pkey, _ = decl_key
                if pkey != decl_pkey or not is_fullscreen:
                    self.companion_mode = "idle"
                    self.tracked_pid = 0
                    self.tracked_process_key = ""
                    self.tracked_app_name = ""
                    await self.stt.on_companion_mode_changed("idle")
                    await self.broadcast_ui_event(
                        "game.state", {**self.get_game_companion_state(), "reason": "left_declined_fullscreen"}
                    )
            elif pkey != self.tracked_process_key or not is_fullscreen:
                self.companion_mode = "idle"
                self.tracked_pid = 0
                self.tracked_process_key = ""
                self.tracked_app_name = ""
                await self.stt.on_companion_mode_changed("idle")
                await self.broadcast_ui_event(
                    "game.state", {**self.get_game_companion_state(), "reason": "left_declined_fullscreen"}
                )
        elif (
            self.companion_mode == "idle"
            and self._declined_fullscreen_key is not None
            and not is_self_focus
            and is_fullscreen
            and (pkey, pid) == self._declined_fullscreen_key
        ):
            self.companion_mode = "hibernated"
            self.tracked_pid = pid
            self.tracked_process_key = pkey
            await self.stt.on_companion_mode_changed("hibernated")
            await self.broadcast_ui_event(
                "game.state", {**self.get_game_companion_state(), "reason": "reentered_declined_fullscreen"}
            )

        # 1. Privacy Blacklist Hard Gate: skip immediately without logging or storing!
        if self._is_blacklisted_window(proc_name, win_title):
            return {"skipped": "privacy_blacklist"}

        if self._last_proactive_awaiting_reply_ts > 0 and (now - self._last_proactive_awaiting_reply_ts) > 95.0:
            if self._last_proactive_pkey:
                self.rhythm.record_feedback(self._last_proactive_pkey, "proactive_ignored")
            self._last_proactive_awaiting_reply_ts = 0.0

        perc_cfg = self.config.raw().get("perception") or {}
        away_thresh_sec = max(60.0, float(perc_cfg.get("away_return_minutes", 15)) * 60.0)
        focus_thresh_sec = max(120.0, float(perc_cfg.get("focus_reminder_minutes", 45)) * 60.0)

        # 2. Away & Return Detection (suppressed while hibernated)
        if self.companion_mode != "hibernated":
            if idle_sec >= away_thresh_sec:
                self._was_away = True
                self._continuous_focus_sec = 0.0
            elif self._was_away and idle_sec < 8.0:
                self._was_away = False
                await self._try_proactive_care_or_banter("care_return")
            elif idle_sec < 90.0:
                self._continuous_focus_sec += dt
                if self._continuous_focus_sec >= focus_thresh_sec and not self._focus_reminded:
                    if await self._try_proactive_care_or_banter("care_focus"):
                        self._focus_reminded = True
            else:
                if idle_sec > 300.0:
                    self._continuous_focus_sec = 0.0
                    self._focus_reminded = False

            # 3. Late-night gentle sleep nudge (01:00 ~ 04:30 once per date, NEVER within first 5 min of startup!)
            lt = time.localtime(now)
            today_str = time.strftime("%Y-%m-%d", lt)
            if (
                1 <= lt.tm_hour <= 4
                and (now - self._started_at) >= 300.0
                and self._late_night_reminded_date != today_str
                and idle_sec < 60.0
            ):
                if await self._try_proactive_care_or_banter("care_late_night"):
                    self._late_night_reminded_date = today_str

        # 4. Foreground Application Cognition, Fullscreen Game Detection & Proactive Banter
        is_explicit_focus_game = self._is_focus_game_process(proc_name, pkey)

        # 4a. Fullscreen / Focus-App automatic game companion prompt (4.0s debounce; browsers & video players excluded by default)
        if (
            self.companion_mode == "idle"
            and bool(perc_cfg.get("fullscreen_check_enabled", True))
            and pkey not in _SHELL_IGNORE_PROCS
            and ((is_fullscreen and pkey not in _NON_GAME_FULLSCREEN_PROCS) or is_explicit_focus_game)
            and (pkey, pid) not in self._dismissed_game_keys
        ):
            cand_key = (pkey, pid)
            if self._fs_candidate_key != cand_key:
                self._fs_candidate_key = cand_key
                self._fs_candidate_since = now
            elif (now - self._fs_candidate_since) >= 4.0:
                self._fs_candidate_key = None
                self._fs_candidate_since = 0.0
                app_label = (win_title or proc_name or pkey)[:48]
                saved_pref = self.app_prefs.get(pkey)
                if saved_pref == "yes":
                    await self.enter_companion_game(app_name=app_label, process_key=pkey, pid=pid)
                elif saved_pref == "no":
                    self._dismissed_game_keys.add(cand_key)
                    self._declined_fullscreen_key = cand_key
                    self.companion_mode = "hibernated" if pid > 0 else "idle"
                    await self.stt.on_companion_mode_changed(self.companion_mode)
                    self.tracked_pid = pid if pid > 0 else 0
                    self.tracked_process_key = pkey if pid > 0 else ""
                    self.tracked_app_name = app_label if pid > 0 else ""
                    await self.broadcast_ui_event(
                        "game.state", {**self.get_game_companion_state(), "reason": "pref_no"}
                    )
                else:
                    prompt_id = f"game-{uuid.uuid4().hex[:8]}"
                    self._pending_game_prompt = {
                        "prompt_id": prompt_id,
                        "app_name": app_label,
                        "process_key": pkey,
                        "pid": pid,
                        "created_at": now,
                    }
                    self.companion_mode = "prompting"
                    await self.broadcast_ui_event(
                        "game.confirm_prompt",
                        {
                            "prompt_id": prompt_id,
                            "app_name": app_label,
                            "process_key": pkey,
                            "pid": pid,
                            "text": (
                                f"检测到正在运行『{app_label}』，要让苏菲挪到角落开启游戏陪玩吗？"
                                "（默认约每 40 秒截取当前游戏窗口画面发给视觉模型吐槽，也可勾选仅陪伴不看屏）"
                            ),
                            "yes_label": "🎮 一起玩（开启陪玩）",
                            "no_label": "🌙 先安静退下",
                            "timeout_sec": 15,
                            "default_choice": "no",
                        },
                    )
        elif self.companion_mode == "idle":
            self._fs_candidate_key = None
            self._fs_candidate_since = 0.0

        # 4b. Sophie's own focused chat/drawer window (`is_self_focus`) -> preserve last effective foreground app!
        if is_self_focus and self.current_foreground_app.get("process_key") and (now - self._last_effective_fg_ts) <= _SELF_FOCUS_FG_RETENTION_SEC:
            return {
                "ok": True,
                "foreground": self.current_foreground_app,
                "companion_mode": self.companion_mode,
                "retained_self_focus": True,
            }

        # 4b-2. Real Windows Desktop (`explorer.exe` or stale empty) -> reset foreground app & allow pure `idle_chat`
        if pkey in {"explorer", ""}:
            self.current_foreground_app = {}
            self._last_fg_key = ""
            self._fg_dwell_sec = 0.0
            self._fg_bantered_this_visit = False
            if idle_sec < 120.0 and self.companion_mode == "idle":
                self._idle_desktop_dwell_sec += dt
                if (
                    self._idle_desktop_dwell_sec >= 10.0
                    and self.config.has_llm_key()
                    and self.can_proactive_speak()
                ):
                    self._idle_desktop_dwell_sec = 0.0
                    self.start_proactive_banter(trigger_kind="idle_chat")
            else:
                self._idle_desktop_dwell_sec = 0.0
            return {"ok": True, "foreground": self.current_foreground_app, "companion_mode": self.companion_mode}

        # 4c. Normal application window
        if pkey not in _SHELL_IGNORE_PROCS and idle_sec < 180.0:
            self._idle_desktop_dwell_sec = 0.0
            is_switch = pkey != self._last_fg_key
            if is_switch:
                self._last_fg_key = pkey
                self._fg_dwell_sec = 0.0
                self._fg_bantered_this_visit = False
            else:
                self._fg_dwell_sec += dt

            cog = self.db.record_foreground_sample(
                proc_name,
                win_title,
                dt if not is_switch else 0.5,
                is_new_switch=is_switch,
                pid=pid,
            )
            cog["pid"] = pid
            self.current_foreground_app = cog
            self._last_effective_fg_ts = now
            self.rhythm.ingest_telemetry(
                process_name=proc_name,
                window_title=win_title,
                idle_seconds=idle_sec,
                is_fullscreen=is_fullscreen,
                now_ts=now,
            )

            if cog.get("is_first_ever") or not cog.get("web_probed"):
                self._spawn_bg(
                    self.plugin_host.emit_event(
                        "app.first_encounter",
                        {
                            "process_key": pkey,
                            "display_name": proc_name,
                            "window_title": win_title,
                        },
                    )
                )

            if is_switch:
                await self.plugin_host.emit_event("desktop.window_switched", cog)

            # Proactive remark scheduling
            if self.companion_mode == "companion_game":
                # Companion game mode: shorter cooldown, exempt from 3-turn same-app limit, optional screen capture!
                if idle_sec < 120.0 and self.config.has_llm_key() and self.can_proactive_speak():
                    if perc_cfg.get("vision_enabled", True) and self.game_watch_screen_enabled:
                        self.last_proactive_ts = time.time()
                        await self.broadcast_ui_event(
                            "proactive.request_screen",
                            {"trigger_kind": "game_watch", "force_screen": True},
                        )
                    else:
                        self.start_proactive_banter(trigger_kind="game_watch")
            elif self.companion_mode == "idle":
                screen_watch_on = bool(
                    perc_cfg.get("vision_enabled", True) and perc_cfg.get("proactive_screen_enabled", False)
                )
                # When proactive screen watching is ON, keep sampling live screen changes on cooldown even within the same app!
                if (
                    screen_watch_on
                    and self._fg_dwell_sec >= 10.0
                    and idle_sec < 60.0
                    and self.config.has_llm_key()
                    and self.can_proactive_speak()
                ):
                    self._fg_bantered_this_visit = True
                    self.last_proactive_ts = time.time()
                    await self.broadcast_ui_event(
                        "proactive.request_screen",
                        {"trigger_kind": "window_dwell", "force_screen": False},
                    )
                elif (
                    not screen_watch_on
                    and not self._fg_bantered_this_visit
                    and self._fg_dwell_sec >= 10.0
                    and idle_sec < 45.0
                    and self.config.has_llm_key()
                    and self.can_proactive_speak()
                ):
                    self._fg_bantered_this_visit = True
                    topic_sig = f"{pkey}:{win_title[:24]}"
                    if topic_sig in self._recent_proactive_topics:
                        # Same window already talked about within last 3 proactive turns -> switch to pure idle chat!
                        self.start_proactive_banter(trigger_kind="idle_chat")
                    else:
                        self.start_proactive_banter(trigger_kind="window_dwell")

            # Check Atelier recipe eureka milestone!
            recipe = self.db.check_and_unlock_milestone_recipe(
                pkey,
                era_id=self.active_era_id(),
                min_minutes=15.0,
            )
            if recipe:
                await self.broadcast_ui_event("handbook.recipe_unlocked", recipe)
                await self._try_proactive_offline_care("recipe_eureka", force_allow=True)

        return {"ok": True, "foreground": self.current_foreground_app, "companion_mode": self.companion_mode}

    def can_proactive_speak(self, *, force_allow: bool = False) -> bool:
        if self.host_hidden:
            return False
        if force_allow:
            return True
        if self.companion_mode == "hibernated":
            return False
        if self._active_gen_task and not self._active_gen_task.done():
            return False
        perc = self.config.raw().get("perception") or {}
        freq = str(perc.get("banter_frequency") or "normal").lower()
        if freq == "off":
            return False
        now = time.time()
        if (now - self._last_touch_voice_ts) < 12.0:
            return False
        if self.companion_mode == "companion_game":
            min_gap = 25.0 if freq == "high" else (40.0 if freq == "normal" else 90.0)
        else:
            min_gap = 65.0 if freq == "high" else (150.0 if freq == "normal" else 360.0)
            fg_pkey = str(self.current_foreground_app.get("process_key") or "").strip()
            if fg_pkey and bool(perc.get("adaptive_rhythm_enabled", True)):
                tier_map = {"high": "lively", "normal": "normal", "quiet": "quiet", "off": "muted"}
                rdec = self.rhythm.evaluate_rhythm(
                    fg_pkey,
                    base_cooldown_sec=min_gap,
                    user_frequency_tier=tier_map.get(freq, "normal"),
                    now_ts=now,
                )
                if rdec.suppress_proactive:
                    return False
                min_gap = rdec.effective_cooldown_sec
        if now - self.last_proactive_ts < min_gap:
            return False
        return True

    def _mark_proactive_emitted(self) -> None:
        # No 20-minute auto-silence lock: player controls frequency or `off` directly.
        self.last_proactive_ts = time.time()
        self.proactive_silence_until = 0.0

    @staticmethod
    def _coalesce_single_short_utterance(
        chunks: list[EmittedBubbleChunk],
        *,
        max_chars: int = 58,
    ) -> tuple[str, str, str, str | None, str | None]:
        """Merge punctuation-split chunks into ONE crisp bubble + ONE TTS call so exclamation marks never machine-gun 3~4 clips."""
        exp: str | None = None
        posture: str | None = None
        motion: str | None = None
        zh_parts: list[str] = []
        ja_parts: list[str] = []
        zh_len = 0

        for ch in chunks:
            txt = (ch.text or "").strip()
            spk = (ch.spoken_text or "").strip()
            if exp is None and ch.expression:
                exp = ch.expression
            if posture is None and ch.posture:
                posture = ch.posture
            if motion is None and ch.motion:
                motion = ch.motion

            # Keep short interjection prefixes ("咿呀？！") paired with their main clause,
            # but cap verbose multi-sentence outputs cleanly at a sentence boundary once >= 14 chars!
            if zh_len >= 14 and txt and (zh_len + len(txt)) > max_chars:
                break
            if txt:
                zh_parts.append(txt)
                zh_len += len(txt)
            if spk:
                ja_parts.append(spk)
            if zh_len >= max_chars:
                break

        return (
            "".join(zh_parts).strip(),
            " ".join(ja_parts).strip(),
            exp or "normal",
            posture,
            motion,
        )

    def start_proactive_banter(
        self,
        *,
        trigger_kind: str = "window_dwell",
        attachments: list[dict[str, Any]] | None = None,
        force_allow: bool = False,
    ) -> asyncio.Task[Any] | None:
        """Mount proactive banter onto the single global `_active_gen_task` mutex slot."""
        if not self.can_proactive_speak(force_allow=force_allow):
            return None
        if self._active_gen_task and not self._active_gen_task.done():
            if not force_allow:
                return None
            self._active_gen_task.cancel()
        # Reserve timestamp synchronously BEFORE coroutine starts to prevent same-frame double firing!
        self._mark_proactive_emitted()
        self._active_gen_kind = "proactive"
        self._active_gen_task = asyncio.create_task(
            self.trigger_proactive_banter(
                trigger_kind=trigger_kind,
                attachments=attachments,
                force_allow=True,
                _already_reserved=True,
            )
        )
        return self._active_gen_task

    async def _try_proactive_care_or_banter(self, category: str) -> bool:
        if not self.can_proactive_speak():
            return False
        if self.config.has_llm_key():
            return self.start_proactive_banter(trigger_kind=category) is not None
        return await self._try_proactive_offline_care(category)

    async def trigger_proactive_banter(
        self,
        *,
        trigger_kind: str = "window_dwell",
        attachments: list[dict[str, Any]] | None = None,
        force_allow: bool = False,
        _already_reserved: bool = False,
    ) -> bool:
        """Speak an unscripted 1-sentence live LLM remark as ONE coalesced utterance with 3-turn topic dedup & `[SILENT]` guard."""
        if not _already_reserved:
            if not self.can_proactive_speak(force_allow=force_allow):
                return False
            self._mark_proactive_emitted()
        if not self.config.has_llm_key():
            fallback_cat = trigger_kind if trigger_kind.startswith("care_") else "greeting"
            return await self._try_proactive_offline_care(fallback_cat, force_allow=True)

        fg = dict(self.current_foreground_app)
        pkey = str(fg.get("process_key") or "").strip()
        raw_app_disp = str(fg.get("display_name") or "桌面").strip()
        raw_win_title = str(fg.get("last_window_title") or "").strip()
        stage_num = int(fg.get("stage", 0)) if pkey else 0
        id_lock = self.cognition_v2.get_app_identity_lock(pkey) if pkey else {}
        is_blind_stage0 = (
            bool(pkey)
            and stage_num == 0
            and not bool(id_lock.get("true_name_revealed", False))
            and not str(fg.get("sophie_notes") or "").strip()
        )
        app_disp = (
            BLIND_BOX_TITLE_PLACEHOLDER
            if is_blind_stage0
            else (str(id_lock.get("player_taught_alias") or "").strip() or raw_app_disp)
        )
        win_title = "" if is_blind_stage0 else raw_win_title

        images, _ = self._parse_attachments(attachments or [])
        vision_on = bool((self.config.raw().get("perception") or {}).get("vision_enabled", True))
        if not vision_on:
            images = []
        has_live_screen = bool(images)

        is_game_mode = self.companion_mode == "companion_game" or trigger_kind == "game_watch"
        effective_kind = trigger_kind
        # CRITICAL: Never downgrade a live screen-capture proactive call into blind `idle_chat`!
        if effective_kind == "window_dwell" and not is_game_mode and not has_live_screen:
            topic_sig = f"{pkey}:{win_title[:24]}" if pkey else ""
            if not pkey or (topic_sig and topic_sig in self._recent_proactive_topics):
                effective_kind = "idle_chat"
            elif topic_sig:
                self._recent_proactive_topics.append(topic_sig)

        if effective_kind == "idle_chat":
            images = []
            has_live_screen = False
        include_fg_cognition = effective_kind != "idle_chat"

        visual_focus_rule = (
            "【实时看图聚焦铁律】：本条消息附带了搭档此刻活动窗口的实时画面截图！"
            "请把视线 100% 放在**画面中央搭档真正正在看的主体内容**上（例如正在读写的正文段落/剧情对话、网页里的文章/帖子/插画/视频内容、代码核心区或游戏实时场景）；"
            "**彻底忽略**周边无关杂项（严禁吐槽浏览器顶部标签栏、左侧文件目录树、底部状态栏按钮；若画面角落出现戴红头巾的炼金术士少女或二头身小人，那是你自己投在屏幕上的分身，必须完全忽略你自己！）。"
        )

        if effective_kind == "care_focus":
            cue = f"（系统情境提示：搭档已经连续专心盯着『{app_disp}』忙了好久啦。请主动温和地提醒搭档喝口水活动肩膀。）"
        elif effective_kind == "care_return":
            cue = "（系统情境提示：搭档离开了一阵子刚刚回到屏幕前！请开心地向搭档招手欢迎回来。）"
        elif effective_kind == "care_late_night":
            cue = "（系统情境提示：现在已经是凌晨深夜了，搭档还在屏幕前忙着。请心疼又带点小撒娇地催搭档早点休息睡觉。）"
        elif effective_kind == "idle_chat":
            cue = (
                "（系统情境提示：现在搭档正安静地待在桌面旁休息。请不要提及任何电脑软件、窗口或程序名，"
                "自然随意地用苏菲的口吻开启一句异世界炼金工坊日常纯闲聊——可以聊聊炼金调合灵感、普拉芙妲、噗尼、基尔亨·贝尔的天气点心，或温柔关心搭档今天的状态。）"
            )
        elif is_game_mode:
            game_name = self.tracked_app_name or app_disp
            cue = (
                f"（系统情境提示：你正开启「游戏陪玩模式」蹲在屏幕角落陪搭档玩『{game_name}』。\n"
                f"{visual_focus_rule if has_live_screen else ''}\n"
                "【[SILENT] 静默守卫铁律】：如果画面处于暂停菜单、加载黑屏、挂机静止，或与你上一句吐槽时毫无明显变化，请只输出纯标记 `[SILENT]`，不要说任何废话；"
                "如果战况、探索或剧情有新鲜变化，请针对画面核心内容自然元气地吐槽或加油 1 句！）"
            )
        elif has_live_screen:
            cue = (
                f"（系统情境提示：你正蹲在桌面上陪搭档看眼前的画面。\n"
                f"{visual_focus_rule}\n"
                "请严格遵守你的时代人设与【四阶段世界认知锁】，挑一个画面正中央最有趣或搭档最专注的具体内容细节，像坐在他身边的搭档一样自然搭 1 句话（绝不要生硬报软件名或照念窗口标题）！"
                "如果画面内容与下方『近期你刚主动说过的话』完全相同、搭档还没翻页，请只输出 `[SILENT]`。）"
            )
        else:
            title_part = f"，窗口上写着『{win_title[:68]}』" if win_title else ""
            cue = (
                f"（系统情境提示：你正蹲在桌面上陪搭档，透过发光玻璃板看到搭档正在使用『{app_disp}』{title_part}。"
                "请严格遵守你的时代人设与上方的【四阶段世界认知锁】，自然随意地主动搭一句话，绝不要像汇报监控一样生硬报软件全名！）"
            )

        today_str = time.strftime("%Y-%m-%d")
        is_first_wake_today = self._first_wake_checked_date != today_str
        if is_first_wake_today:
            self._first_wake_checked_date = today_str

        # Stage 4 (02): Peek Cross-Day Open Threads ("未完待续钩子", committed ONLY after spoken!)
        open_thread = None
        if not is_game_mode:
            open_thread = await self.cognition_v2.peek_eligible_open_thread(
                era_id=self.active_era_id(),
                current_process_key=pkey,
                current_phenomenon=str(fg.get("web_phenomenon") or win_title),
                is_first_wake_of_day=is_first_wake_today,
            )

        # Stage 4 (04): Peek Parallel Workshop Timeline & Partner Letters (committed ONLY after spoken!)
        workshop_ev = None
        if open_thread is None and effective_kind in ("idle_chat", "care_late_night"):
            workshop_ev = await self.timeline.select_eligible_event(
                era_id=self.active_era_id(),
                affection_score=self.affection_score(),
                user_state_text=f"{effective_kind} {raw_win_title}".strip(),
            )

        if open_thread is not None:
            cue += "\n" + self.cognition_v2.build_open_thread_prompt_injection(open_thread)
        elif workshop_ev is not None:
            cue += (
                f"\n【工坊平行时间线此刻发生的真实小插曲（请自然融进这句话里跟搭档分享共鸣）】：{workshop_ev['prompt_fact']}"
            )

        cue += "\n【强制格式】：本次主动搭话只说 1 句自然短口语（45 字以内，仅在开头输出 1 组标签，绝不多段长篇大论）。"
        if self._recent_proactive_lines:
            recent_block = "\n".join(f"- {line}" for line in self._recent_proactive_lines)
            cue += f"\n【近期你刚主动说过的话，严禁重复相同话题与句式】：\n{recent_block}"

        req_id = f"proactive-{uuid.uuid4().hex[:8]}"
        utt_id = f"utt-{uuid.uuid4().hex[:8]}"
        self._active_req_id = req_id
        active_slot = "visual_mind" if images else "persona_replyer"
        collected_chunks: list[EmittedBubbleChunk] = []
        chunker = StreamingBubbleChunker(soft_max_chars=120)

        self.stt.on_brain_state_changed("generating")
        await self.ws_broadcast(
            {
                "type": "assistant.state",
                "ts": round(time.time(), 3),
                "payload": {"status": "generating", "source": "proactive", "req_id": req_id},
            }
        )

        try:
            sys_prompt = await self._assemble_system_prompt(
                win_title or app_disp if include_fg_cognition else "炼金工坊日常闲聊",
                include_foreground_cognition=include_fg_cognition,
                has_live_image=has_live_screen,
            )
            msgs: list[ChatMsg] = [ChatMsg(role="system", content=sys_prompt)]
            for h in list(self._short_history)[-4:]:
                msgs.append(ChatMsg(role="user", content=h["user"]))
                msgs.append(ChatMsg(role="assistant", content=h["assistant"]))
            msgs.append(ChatMsg(role="user", content=cue, images=images))

            silent_checked = not (is_game_mode or has_live_screen)
            silent_buf = ""

            async for token in self.router.stream_text(active_slot, msgs):
                if not silent_checked:
                    silent_buf += token
                    stripped_up = silent_buf.strip().upper()
                    if "[SILENT]" in stripped_up:
                        logger.info("Companion game banter suppressed by [SILENT] guard")
                        return False
                    if len(stripped_up) < 10 and stripped_up.startswith("["):
                        continue
                    silent_checked = True
                    feed_text = silent_buf
                    silent_buf = ""
                else:
                    feed_text = token
                collected_chunks.extend(chunker.feed(feed_text))

            if not silent_checked:
                stripped_up = silent_buf.strip().upper()
                if not stripped_up or "[SILENT]" in stripped_up or stripped_up == "SILENT":
                    logger.info("Companion game banter suppressed by [SILENT] guard")
                    return False
                collected_chunks.extend(chunker.feed(silent_buf))

            collected_chunks.extend(chunker.finish())
            plain_reply, ja_reply, exp, posture, motion = self._coalesce_single_short_utterance(
                collected_chunks, max_chars=58
            )
            if not plain_reply or "[SILENT]" in plain_reply.upper():
                return False

            if posture is None and pkey and not is_game_mode:
                rdec = self.rhythm.evaluate_rhythm(pkey)
                if rdec.recommended_posture in SOPHIE_POSTURES:
                    posture = rdec.recommended_posture

            # Commit peeked open_thread / workshop_ev ONLY now that a non-silent utterance is genuinely spoken!
            if open_thread is not None and open_thread.get("id"):
                self.cognition_v2.commit_open_thread_consumed(int(open_thread["id"]))
            elif workshop_ev is not None:
                committed_ev = self.timeline.commit_event_consumed(workshop_ev)
                if committed_ev.get("kind") == "partner_letter":
                    await self.broadcast_ui_event("handbook.letter_received", committed_ev)

            self._recent_proactive_lines.append(plain_reply[:60])
            self._short_history.append(
                {
                    "user": "（桌面陪伴情境：苏菲主动开口搭话）",
                    "assistant": plain_reply,
                }
            )
            self._last_proactive_awaiting_reply_ts = time.time()
            self._last_proactive_pkey = pkey
            self.stt.on_brain_state_changed("speaking", active_utterance_id=utt_id)
            await self.ws_broadcast(
                {
                    "type": "assistant.state",
                    "ts": round(time.time(), 3),
                    "payload": {"status": "speaking", "source": "proactive", "req_id": req_id},
                }
            )
            await self.perform_direct(
                text=plain_reply,
                ja=ja_reply,
                exp=exp,
                posture=posture,
                motion=motion,
                utterance_id=utt_id,
                req_id=req_id,
                is_first_chunk=True,
                is_final_chunk=True,
                source="proactive",
            )
            await self.ws_broadcast(
                {
                    "type": "assistant.turn_done",
                    "ts": round(time.time(), 3),
                    "payload": {
                        "req_id": req_id,
                        "utterance_id": utt_id,
                        "full_text": plain_reply,
                        "slot": active_slot,
                        "trigger_kind": effective_kind,
                    },
                }
            )
            return True
        except asyncio.CancelledError:
            logger.info("Proactive banter %s cancelled silently", req_id)
            return False
        except Exception as exc:
            collected_chunks.extend(chunker.finish())
            plain_reply, ja_reply, exp, posture, motion = self._coalesce_single_short_utterance(
                collected_chunks, max_chars=58
            )
            if plain_reply:
                logger.warning(
                    "Proactive LLM banter interrupted after partial text; emitting coalesced text without offline clip fallback: %s",
                    exc,
                )
                if open_thread is not None and open_thread.get("id"):
                    self.cognition_v2.commit_open_thread_consumed(int(open_thread["id"]))
                elif workshop_ev is not None:
                    committed_ev = self.timeline.commit_event_consumed(workshop_ev)
                    if committed_ev.get("kind") == "partner_letter":
                        await self.broadcast_ui_event("handbook.letter_received", committed_ev)
                self._recent_proactive_lines.append(plain_reply[:60])
                self._short_history.append(
                    {
                        "user": "（桌面陪伴情境：苏菲主动开口搭话）",
                        "assistant": plain_reply,
                    }
                )
                await self.perform_direct(
                    text=plain_reply,
                    ja=ja_reply,
                    exp=exp,
                    posture=posture,
                    motion=motion,
                    utterance_id=utt_id,
                    req_id=req_id,
                    is_first_chunk=True,
                    is_final_chunk=True,
                    source="proactive",
                )
                return True
            logger.warning("Proactive LLM banter degraded cleanly to offline clip: %s", exc)
            fallback_cat = trigger_kind if trigger_kind.startswith("care_") else "greeting"
            clip = await self.play_offline_clip(fallback_cat, source="proactive_care")
            if clip and clip.get("zh"):
                self._short_history.append(
                    {
                        "user": "（桌面陪伴情境：苏菲主动关怀搭话）",
                        "assistant": str(clip["zh"]),
                    }
                )
            return clip is not None
        finally:
            if self._active_req_id == req_id:
                self._active_gen_kind = ""
                self.stt.on_brain_state_changed("idle")
                await self.ws_broadcast(
                    {
                        "type": "assistant.state",
                        "ts": round(time.time(), 3),
                        "payload": {"status": "idle"},
                    }
                )

    # =========================================================================
    # Major Touch Zones: Live Slot-C 4-Dimensional Context Reply (Single-Route Mutex)
    # =========================================================================
    def start_llm_touch_reply(
        self,
        *,
        zone: str,
        form: str = "full",
        pose: str = "idle",
    ) -> asyncio.Task[Any] | None:
        # User touch always preempts any in-flight background proactive banter,
        # while ignoring duplicate touch requests if a user chat or touch_llm is already running!
        self.cancel_proactive_if_running()
        if self._active_gen_task and not self._active_gen_task.done():
            return None
        self._last_touch_voice_ts = time.time()
        self._active_gen_kind = "touch_llm"
        self._active_gen_task = asyncio.create_task(
            self.trigger_llm_touch_reply(zone=zone, form=form, pose=pose)
        )
        return self._active_gen_task

    def _build_touch_context_cue(self, *, zone: str, form: str, pose: str) -> str:
        sensation = _TOUCH_ZONE_SENSATION_MAP.get(zone, "搭档伸手轻轻碰了碰你")
        form_desc = (
            f"二头身 Q 版（当前姿态：{pose or 'idle'}）"
            if form == "chibi"
            else f"等比全身 2.5D（当前姿态：{pose or 'idle'}）"
        )
        score = self.affection_score()
        cap_mode = str((self.config.raw().get("affection") or {}).get("relationship_cap_mode") or "open_romance")
        is_sensitive = zone in _SENSITIVE_TOUCH_ZONES

        if not is_sensitive:
            if score < 20.0:
                attitude = f"当前好感度 {score:.1f}（普通亲昵部位）：略微害羞吃惊，但保持苏菲礼貌可爱的少女反应。"
            elif score < 45.0:
                attitude = f"当前好感度 {score:.1f}（普通亲昵部位）：元气开心、非常享受搭档的亲昵互动。"
            else:
                attitude = f"当前好感度 {score:.1f}（普通亲昵部位）：非常信赖依恋搭档，会主动蹭蹭手心亲昵撒娇。"
        else:
            if score < 20.0:
                attitude = (
                    f"当前好感度 {score:.1f}（敏感部位）：吓一跳连忙护住衣服微微后缩、脸红慌乱抗议提醒注意分寸"
                    "（保持苏菲呆萌慌张的少女感，严禁生硬客服式道德说教）。"
                )
            elif score < 45.0:
                attitude = f"当前好感度 {score:.1f}（敏感部位）：脸颊通红、又羞又痒地小声嗔怪搭档在恶作剧。"
            else:
                rel_hint = "开放思慕微暧昧（open_romance）" if cap_mode == "open_romance" else "温馨生死挚友（warm_bestie）"
                attitude = (
                    f"当前好感度 {score:.1f}（敏感部位 · 上限模式：{rel_hint}）："
                    "心跳加速耳根通红、不推开搭档，带着羞怯与信赖软声撒娇。"
                )

        recent_block = ""
        if self._recent_touch_lines:
            recent_block = "\n- 近期触摸你说过的台词（严禁复读，必须换全新反应与措辞）：\n" + "\n".join(
                f"  · {line}" for line in self._recent_touch_lines
            )

        return (
            "【桌面触碰四维情境单（请直接以苏菲口吻做出即时鲜活反应，不要复述提示词）】\n"
            f"- 维度1（触碰部位与衣着触感）：{sensation}\n"
            f"- 维度2（当前形态与陪伴现场）：你此刻处于 {form_desc}，结合上方世界认知锁中的桌面陪伴情境。\n"
            f"- 维度3（好感度 × 部位敏感度尺度锚点，只定态度不锁台词）：{attitude}\n"
            "- 维度4（极速单句硬约束）：严格只输出 1 句自然口语（38 字以内），开头仅附 1 组 `[exp:...][motion:...][ja:...]` 标签。"
            f"{recent_block}"
        )

    async def trigger_llm_touch_reply(
        self,
        *,
        zone: str,
        form: str = "full",
        pose: str = "idle",
    ) -> bool:
        """Generate a live 1-sentence Slot C reply as ONE coalesced utterance, falling back to offline clip ONLY on pre-text error."""
        self._last_touch_voice_ts = time.time()
        fallback_cat = _TOUCH_ZONE_CAT_MAP.get(zone, "touch_body")
        if not self.config.has_llm_key():
            clip = await self.play_offline_clip(fallback_cat, source="touch")
            return clip is not None

        req_id = f"touch-{uuid.uuid4().hex[:8]}"
        utt_id = f"utt-{uuid.uuid4().hex[:8]}"
        self._active_req_id = req_id
        collected_chunks: list[EmittedBubbleChunk] = []
        chunker = StreamingBubbleChunker(soft_max_chars=120)

        await self.ws_broadcast(
            {
                "type": "assistant.state",
                "ts": round(time.time(), 3),
                "payload": {"status": "generating", "source": "touch_llm", "req_id": req_id},
            }
        )

        try:
            cue = self._build_touch_context_cue(zone=zone, form=form, pose=pose)
            sys_prompt = await self._assemble_system_prompt(f"桌面触摸互动:{zone}")
            msgs: list[ChatMsg] = [
                ChatMsg(role="system", content=sys_prompt),
                ChatMsg(role="user", content=cue),
            ]

            async for token in self.router.stream_text("persona_replyer", msgs):
                collected_chunks.extend(chunker.feed(token))
            collected_chunks.extend(chunker.finish())

            plain_reply, ja_reply, exp, posture, motion = self._coalesce_single_short_utterance(
                collected_chunks, max_chars=54
            )
            if not plain_reply:
                clip = await self.play_offline_clip(fallback_cat, source="touch")
                return clip is not None

            self._recent_touch_lines.append(plain_reply[:50])
            await self.ws_broadcast(
                {
                    "type": "assistant.state",
                    "ts": round(time.time(), 3),
                    "payload": {"status": "speaking", "source": "touch_llm", "req_id": req_id},
                }
            )
            await self.perform_direct(
                text=plain_reply,
                ja=ja_reply,
                exp=exp,
                posture=posture,
                motion=motion,
                utterance_id=utt_id,
                req_id=req_id,
                is_first_chunk=True,
                is_final_chunk=True,
                source="touch_llm",
            )
            await self.ws_broadcast(
                {
                    "type": "assistant.turn_done",
                    "ts": round(time.time(), 3),
                    "payload": {
                        "req_id": req_id,
                        "utterance_id": utt_id,
                        "full_text": plain_reply,
                        "slot": "persona_replyer",
                        "source": "touch_llm",
                    },
                }
            )
            return True
        except asyncio.CancelledError:
            logger.info("LLM touch reply %s cancelled silently", req_id)
            return False
        except Exception as exc:
            collected_chunks.extend(chunker.finish())
            plain_reply, ja_reply, exp, posture, motion = self._coalesce_single_short_utterance(
                collected_chunks, max_chars=54
            )
            if plain_reply:
                logger.warning(
                    "LLM touch reply interrupted after partial text; emitting coalesced line without offline fallback: %s",
                    exc,
                )
                self._recent_touch_lines.append(plain_reply[:50])
                await self.perform_direct(
                    text=plain_reply,
                    ja=ja_reply,
                    exp=exp,
                    posture=posture,
                    motion=motion,
                    utterance_id=utt_id,
                    req_id=req_id,
                    is_first_chunk=True,
                    is_final_chunk=True,
                    source="touch_llm",
                )
                return True
            logger.warning("LLM touch reply failed before first chunk; falling back to offline clip: %s", exc)
            clip = await self.play_offline_clip(fallback_cat, source="touch")
            return clip is not None
        finally:
            if self._active_req_id == req_id:
                self._active_gen_kind = ""
                self.stt.on_brain_state_changed("idle")
                await self.ws_broadcast(
                    {
                        "type": "assistant.state",
                        "ts": round(time.time(), 3),
                        "payload": {"status": "idle"},
                    }
                )

    async def _try_proactive_offline_care(self, category: str, *, force_allow: bool = False) -> bool:
        if not self.can_proactive_speak(force_allow=force_allow):
            return False
        self._mark_proactive_emitted()
        clip = await self.play_offline_clip(category, source="proactive_care")
        if clip and clip.get("zh"):
            self._short_history.append(
                {
                    "user": "（桌面陪伴情境：苏菲主动关怀搭话）",
                    "assistant": str(clip["zh"]),
                }
            )
        return clip is not None
