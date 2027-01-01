# -*- coding: utf-8 -*-
"""Thread-safe TOML configuration store, secret masking, atomic writer & catalog discovery."""

from __future__ import annotations

import copy
import json
import os
from pathlib import Path
import re
import threading
import time
import tomllib
from typing import Any
import uuid

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_EXAMPLE_TOML = REPO_ROOT / "config" / "settings.example.toml"
DEFAULT_USER_TOML = REPO_ROOT / "config" / "settings.toml"
ERAS_DIR = REPO_ROOT / "eras"
SKINS_DIR = REPO_ROOT / "skins"

SLOT_NAMES = (
    "fast_gate",
    "visual_mind",
    "persona_replyer",
    "tool_planner",
    "memory_archivist",
)

SOPHIE_EXPRESSIONS = (
    "normal",
    "happy",
    "wink",
    "soft",
    "shy",
    "excited",
    "thinking",
    "surprised",
    "shocked",
    "speechless",
    "pout",
    "proud",
    "calm",
)

SOPHIE_POSTURES = (
    "idle",
    "akimbo",
    "behind",
    "flask",
    "staff",
    "book",
)

SOPHIE_MOTIONS = (
    "lean_sway",
    "curious_lean",
    "humming",
    "bounce",
    "sigh",
    "startle",
    "greet",
    "headpat",
    "nod",
    "tilt",
    "swirl_flask",
    "teleport",
)

_BARE_KEY_RE = re.compile(r"^[A-Za-z0-9_-]+$")


def mask_secret(secret: str) -> str:
    clean = (secret or "").strip()
    if not clean:
        return ""
    if len(clean) <= 8:
        return "•" * len(clean)
    return f"{clean[:4]}••••{clean[-4:]}"


def deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    merged = copy.deepcopy(base)
    for key, val in override.items():
        if isinstance(val, dict) and isinstance(merged.get(key), dict):
            merged[key] = deep_merge(merged[key], val)
        else:
            merged[key] = copy.deepcopy(val)
    return merged


def _fmt_toml_key(key: str) -> str:
    return key if _BARE_KEY_RE.match(key) else json.dumps(key, ensure_ascii=False)


def _fmt_toml_val(val: Any) -> str:
    if isinstance(val, bool):
        return "true" if val else "false"
    if isinstance(val, int):
        return str(val)
    if isinstance(val, float):
        return repr(val)
    if isinstance(val, str):
        return json.dumps(val, ensure_ascii=False)
    if isinstance(val, list):
        if not val:
            return "[]"
        if all(isinstance(item, dict) for item in val):
            lines = ["["]
            for item in val:
                pairs = ", ".join(
                    f"{_fmt_toml_key(str(k))} = {_fmt_toml_val(v)}"
                    for k, v in item.items()
                    if v is not None
                )
                lines.append(f"  {{ {pairs} }},")
            lines.append("]")
            return "\n".join(lines)
        return "[" + ", ".join(_fmt_toml_val(x) for x in val) + "]"
    if isinstance(val, dict):
        pairs = ", ".join(
            f"{_fmt_toml_key(str(k))} = {_fmt_toml_val(v)}"
            for k, v in val.items()
            if v is not None
        )
        return f"{{ {pairs} }}" if pairs else "{}"
    raise TypeError(f"Unsupported TOML value type: {type(val)!r}")


def dump_toml_document(data: dict[str, Any], *, header_comment: str = "") -> str:
    lines: list[str] = []
    if header_comment.strip():
        for line in header_comment.strip().splitlines():
            lines.append(line if line.startswith("#") else f"# {line}")
        lines.append("")

    def _emit_table(prefix: list[str], table: dict[str, Any]) -> None:
        scalars: list[tuple[str, Any]] = []
        subtables: list[tuple[str, dict[str, Any]]] = []
        for k, v in table.items():
            if v is None:
                continue
            if isinstance(v, dict):
                subtables.append((str(k), v))
            else:
                scalars.append((str(k), v))
        if prefix and (scalars or not subtables):
            lines.append("[" + ".".join(_fmt_toml_key(p) for p in prefix) + "]")
            for k, v in scalars:
                lines.append(f"{_fmt_toml_key(k)} = {_fmt_toml_val(v)}")
            lines.append("")
        elif not prefix and scalars:
            for k, v in scalars:
                lines.append(f"{_fmt_toml_key(k)} = {_fmt_toml_val(v)}")
            lines.append("")
        for sub_k, sub_v in subtables:
            _emit_table([*prefix, sub_k], sub_v)

    _emit_table([], data)
    rendered = "\n".join(lines).rstrip() + "\n"
    tomllib.loads(rendered)
    return rendered


class ConfigStore:
    """Thread-safe configuration manager with atomic TOML persistence and secret masking."""

    _HEADER = (
        "# 苏菲桌面陪伴 (Sophie Desktop Companion) · 本地私有运行配置\n"
        "# 已受 .gitignore 保护，严禁提交至 Git 仓库或随发行包分发。"
    )

    def __init__(
        self,
        *,
        example_path: Path | None = None,
        user_path: Path | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self.example_path = Path(example_path) if example_path else DEFAULT_EXAMPLE_TOML
        self.user_path = Path(user_path) if user_path else DEFAULT_USER_TOML
        self._data: dict[str, Any] = {}
        self._loaded_at: float = 0.0
        self.reload()

    def reload(self) -> dict[str, Any]:
        with self.example_path.open("rb") as fh:
            defaults = tomllib.load(fh)
        if self.user_path.is_file():
            with self.user_path.open("rb") as fh:
                overrides = tomllib.load(fh)
            merged = deep_merge(defaults, overrides)
            # Auto-upgrade official built-in plugins unless user explicitly put them in `plugins.disabled`
            def_plugins = list((defaults.get("plugins") or {}).get("enabled") or [])
            cur_plugins = list((merged.get("plugins") or {}).get("enabled") or [])
            disabled_plugins = set((merged.get("plugins") or {}).get("disabled") or [])
            if def_plugins and cur_plugins:
                for dp in def_plugins:
                    if dp not in cur_plugins and dp not in disabled_plugins:
                        cur_plugins.append(dp)
                merged.setdefault("plugins", {})["enabled"] = cur_plugins
        else:
            merged = defaults
        with self._lock:
            self._data = merged
            self._loaded_at = time.time()
            return copy.deepcopy(self._data)

    def raw(self) -> dict[str, Any]:
        with self._lock:
            return copy.deepcopy(self._data)

    def save_patch(self, updater_fn) -> dict[str, Any]:
        with self._lock:
            current = copy.deepcopy(self._data)
            updater_fn(current)
            toml_text = dump_toml_document(current, header_comment=self._HEADER)
            self.user_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.user_path.with_name(
                f"{self.user_path.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp"
            )
            try:
                tmp.write_text(toml_text, encoding="utf-8")
                os.replace(tmp, self.user_path)
            finally:
                if tmp.exists():
                    try:
                        tmp.unlink()
                    except OSError:
                        pass
            self._data = current
            self._loaded_at = time.time()
            return self.masked_view()

    def resolve_secret(self, block: dict[str, Any], key_field: str = "api_key", env_field: str = "api_key_env") -> str:
        direct = str(block.get(key_field) or "").strip()
        if direct:
            return direct
        env_name = str(block.get(env_field) or "").strip()
        if env_name:
            return str(os.environ.get(env_name) or "").strip()
        return ""

    def has_llm_key(self) -> bool:
        raw = self.raw()
        models = raw.get("models") or {}
        if self.resolve_secret(models.get("primary") or {}):
            p = models.get("primary") or {}
            if str(p.get("base_url") or "").strip() and str(p.get("model") or "").strip():
                return True
        sec = models.get("secondary") or {}
        if sec.get("enabled") and self.resolve_secret(sec):
            return True
        for prov in (models.get("providers") or {}).values():
            if isinstance(prov, dict) and self.resolve_secret(prov):
                return True
        for ov in (models.get("slot_overrides") or {}).values():
            if isinstance(ov, dict) and self.resolve_secret(ov) and str(ov.get("base_url") or "").strip() and str(ov.get("model") or "").strip():
                return True
        return False

    def resolve_fish_api_key(self) -> str:
        raw = self.raw()
        fish = ((raw.get("tts") or {}).get("fish_audio")) or {}
        return self.resolve_secret(fish)

    def resolve_embedding_api_key(self) -> str:
        raw = self.raw()
        emb = raw.get("embedding") or {}
        return self.resolve_secret(emb)

    def resolve_search_api_key(self, provider: str) -> str:
        raw = self.raw()
        sec = raw.get("search") or {}
        if provider == "bocha":
            return self.resolve_secret(sec, "bocha_api_key", "bocha_api_key_env")
        if provider == "tavily":
            return self.resolve_secret(sec, "tavily_api_key", "tavily_api_key_env")
        return ""

    def masked_view(self) -> dict[str, Any]:
        """Return 100% secret-masked configuration view safe for HTTP/WS UI consumption."""
        raw = self.raw()
        app_sec = raw.get("app") or {}
        ui_sec = raw.get("ui") or {}
        sc_sec = raw.get("shortcuts") or {}
        models_sec = raw.get("models") or {}
        primary = models_sec.get("primary") or {}
        secondary = models_sec.get("secondary") or {}
        overrides = models_sec.get("slot_overrides") or {}
        tts_sec = raw.get("tts") or {}
        fish_sec = tts_sec.get("fish_audio") or {}
        gsv_sec = tts_sec.get("gpt_sovits") or {}
        perc_sec = raw.get("perception") or {}
        aff_sec = raw.get("affection") or {}
        emb_sec = raw.get("embedding") or {}
        search_sec = raw.get("search") or {}
        plugins_sec = raw.get("plugins") or {}
        mcp_sec = raw.get("mcp") or {}
        stt_sec = raw.get("stt") or {}
        sw_sec = raw.get("season_weather") or {}
        stt_bailian = stt_sec.get("bailian") or {}
        stt_soniox = stt_sec.get("soniox") or {}
        stt_local = stt_sec.get("local_offline") or {}
        stt_b_key = self.resolve_secret(stt_bailian, "api_key", "api_key_env") or str(os.environ.get("DASHSCOPE_API_KEY") or "").strip()
        stt_s_key = self.resolve_secret(stt_soniox, "api_key", "api_key_env") or str(os.environ.get("SONIOX_API_KEY") or "").strip()

        p_key = self.resolve_secret(primary)
        s_key = self.resolve_secret(secondary)
        fish_key = self.resolve_fish_api_key()
        emb_key = self.resolve_embedding_api_key()
        bocha_key = self.resolve_search_api_key("bocha")
        tavily_key = self.resolve_search_api_key("tavily")

        slot_view: dict[str, dict[str, Any]] = {}
        for sname in SLOT_NAMES:
            ov = overrides.get(sname) or {}
            src = str(ov.get("source") or "primary").strip()
            if src not in ("primary", "secondary", "custom"):
                src = "primary"
            ov_key = self.resolve_secret(ov)
            ov_base_url = str(ov.get("base_url") or "").strip()
            ov_model = str(ov.get("model") or "").strip()
            ov_kind = str(ov.get("kind") or "openai_compatible").strip()
            if ov_kind not in ("openai_compatible", "gemini"):
                ov_kind = "openai_compatible"
            ov_enabled = bool(ov.get("enabled", False) or ov_base_url or ov_model or ov_key)
            slot_view[sname] = {
                "enabled": ov_enabled,
                "source": src,
                "kind": ov_kind,
                "base_url": ov_base_url,
                "model": ov_model,
                "has_api_key": bool(ov_key),
                "api_key_masked": mask_secret(ov_key),
            }

        return {
            "llm_configured": self.has_llm_key(),
            "app": {
                "locale": str(app_sec.get("locale") or "zh-CN"),
                "active_era": str(app_sec.get("active_era") or "a17_novice"),
                "active_skin": str(app_sec.get("active_skin") or "sophie_a17"),
                "first_run_completed": bool(app_sec.get("first_run_completed", False)),
                "auto_launch": bool(app_sec.get("auto_launch", False)),
            },
            "ui": {
                "bubble_font_tier": str(ui_sec.get("bubble_font_tier") or "normal"),
                "bubble_collapse_lines": int(ui_sec.get("bubble_collapse_lines", 6)),
                "bubble_collapse_chars": int(ui_sec.get("bubble_collapse_chars", 140)),
                "show_bubble_with_voice": bool(ui_sec.get("show_bubble_with_voice", True)),
                "auto_roam_interval_minutes": max(1, int(ui_sec.get("auto_roam_interval_minutes", 10))),
            },
            "shortcuts": {
                "toggle_chat": str(sc_sec.get("toggle_chat") or "Alt+Space"),
                "toggle_handbook": str(sc_sec.get("toggle_handbook") or "Ctrl+Alt+H"),
                "emergency_mute": str(sc_sec.get("emergency_mute") or "Ctrl+Alt+M"),
            },
            "models": {
                "primary": {
                    "kind": str(primary.get("kind") or "openai_compatible"),
                    "base_url": str(primary.get("base_url") or ""),
                    "model": str(primary.get("model") or ""),
                    "has_api_key": bool(p_key),
                    "api_key_masked": mask_secret(p_key),
                },
                "secondary": {
                    "enabled": bool(secondary.get("enabled", False)),
                    "kind": str(secondary.get("kind") or "gemini"),
                    "base_url": str(secondary.get("base_url") or "https://generativelanguage.googleapis.com/v1beta"),
                    "model": str(secondary.get("model") or ""),
                    "has_api_key": bool(s_key),
                    "api_key_masked": mask_secret(s_key),
                },
                "slot_overrides": slot_view,
            },
            "tts": {
                "mode": str(tts_sec.get("mode") or "fish_audio"),
                "preferred_engine": str(tts_sec.get("preferred_engine") or "fish_audio"),
                "voice_language": str(tts_sec.get("voice_language") or "ja"),
                "first_chunk_timeout_sec": float(tts_sec.get("first_chunk_timeout_sec", 10.0)),
                "fallback_to_bubble_on_error": bool(tts_sec.get("fallback_to_bubble_on_error", True)),
                "fish_audio": {
                    "base_url": str(fish_sec.get("base_url") or "https://api.fish.audio/v1/tts"),
                    "model": str(fish_sec.get("model") or "s2.1-pro-free"),
                    "reference_id": str(fish_sec.get("reference_id") or "4b0ce1a9f71f4551a8923b69a112705a"),
                    "format": str(fish_sec.get("format") or "mp3"),
                    "proxy_url": str(fish_sec.get("proxy_url") or ""),
                    "has_api_key": bool(fish_key),
                    "api_key_masked": mask_secret(fish_key),
                },
                "gpt_sovits": {
                    "base_url": str(gsv_sec.get("base_url") or "http://127.0.0.1:9880"),
                    "endpoint": str(gsv_sec.get("endpoint") or "/tts"),
                    "default_ref_audio_path": str(gsv_sec.get("default_ref_audio_path") or ""),
                    "default_prompt_text": str(gsv_sec.get("default_prompt_text") or ""),
                    "prompt_lang": str(gsv_sec.get("prompt_lang") or "ja"),
                    "text_lang": str(gsv_sec.get("text_lang") or "ja"),
                    "media_type": str(gsv_sec.get("media_type") or "wav"),
                    "gpt_weights_path": str(gsv_sec.get("gpt_weights_path") or ""),
                    "sovits_weights_path": str(gsv_sec.get("sovits_weights_path") or ""),
                },
            },
            "perception": {
                "banter_frequency": str(perc_sec.get("banter_frequency") or "normal"),
                "vision_enabled": bool(perc_sec.get("vision_enabled", True)),
                "proactive_screen_enabled": bool(perc_sec.get("proactive_screen_enabled", False)),
                "fullscreen_check_enabled": bool(perc_sec.get("fullscreen_check_enabled", True)),
                "focus_app_processes": [
                    str(x).strip()
                    for x in (perc_sec.get("focus_app_processes") or [])
                    if str(x).strip()
                ],
                "llm_touch_enabled": bool(perc_sec.get("llm_touch_enabled", True)),
                "focus_reminder_minutes": int(perc_sec.get("focus_reminder_minutes", 45)),
                "away_return_minutes": int(perc_sec.get("away_return_minutes", 15)),
            },
            "affection": {
                "relationship_cap_mode": str(aff_sec.get("relationship_cap_mode") or "open_romance"),
                "locked": bool(aff_sec.get("locked", False)),
                "high_tier_damping_threshold": float(aff_sec.get("high_tier_damping_threshold", 40.0)),
                "high_tier_negative_multiplier": float(aff_sec.get("high_tier_negative_multiplier", 0.5)),
                "consecutive_negative_threshold": int(aff_sec.get("consecutive_negative_threshold", 3)),
                "eval_cooldown_seconds": int(aff_sec.get("eval_cooldown_seconds", 60)),
            },
            "embedding": {
                "enabled": bool(emb_sec.get("enabled", True)),
                "provider": str(emb_sec.get("provider") or "ollama")
                if str(emb_sec.get("provider") or "ollama") in ("ollama", "openai_compatible")
                else "ollama",
                "base_url": str(emb_sec.get("base_url") or "http://127.0.0.1:11434"),
                "model": str(emb_sec.get("model") or "bge-m3"),
                "game_mode_cpu_only": bool(emb_sec.get("game_mode_cpu_only", True)),
                "bm25_weight": float(emb_sec.get("bm25_weight", 0.45)),
                "vector_weight": float(emb_sec.get("vector_weight", 0.55)),
                "dedup_similarity_threshold": float(emb_sec.get("dedup_similarity_threshold", 0.90)),
                "offline_cooldown_sec": float(emb_sec.get("offline_cooldown_sec", 30.0)),
                "has_api_key": bool(emb_key),
                "api_key_masked": mask_secret(emb_key),
            },
            "search": {
                "enabled": bool(search_sec.get("enabled", True)),
                "provider": str(search_sec.get("provider") or "duckduckgo"),
                "proxy_url": str(search_sec.get("proxy_url") or ""),
                "has_bocha_key": bool(bocha_key),
                "bocha_key_masked": mask_secret(bocha_key),
                "has_tavily_key": bool(tavily_key),
                "tavily_key_masked": mask_secret(tavily_key),
            },
            "plugins": {
                "enabled": list(plugins_sec.get("enabled") or []),
                "disabled": list(plugins_sec.get("disabled") or []),
            },
            "stt": {
                "enabled": bool(stt_sec.get("enabled", False)),
                "mode": str(stt_sec.get("mode") or "ptt") if str(stt_sec.get("mode") or "ptt") in ("ptt", "auto") else "ptt",
                "provider": str(stt_sec.get("provider") or "bailian"),
                "ptt_hotkey": str(stt_sec.get("ptt_hotkey") or "Mouse4"),
                "pause_in_companion_game": bool(stt_sec.get("pause_in_companion_game", True)),
                "hotwords_enabled": bool(stt_sec.get("hotwords_enabled", True)),
                "proxy_url": str(stt_sec.get("proxy_url") or ""),
                "bailian": {
                    "model": str(stt_bailian.get("model") or "qwen-audio-3.1-asr-flash-streaming"),
                    "region": str(stt_bailian.get("region") or "auto"),
                    "has_api_key": bool(stt_b_key),
                    "api_key_masked": mask_secret(stt_b_key),
                },
                "soniox": {
                    "model": str(stt_soniox.get("model") or "stt-rt-v6"),
                    "has_api_key": bool(stt_s_key),
                    "api_key_masked": mask_secret(stt_s_key),
                },
                "local_offline": {
                    "base_url": str(stt_local.get("base_url") or "http://127.0.0.1:9890"),
                    "endpoint": str(stt_local.get("endpoint") or "/api/v1/asr"),
                    "model": str(stt_local.get("model") or "sensevoice-small"),
                    "energy_threshold": float(stt_local.get("energy_threshold", 420.0)),
                    "silence_duration_ms": int(stt_local.get("silence_duration_ms", 650)),
                    "max_segment_sec": float(stt_local.get("max_segment_sec", 18.0)),
                },
            },
            "season_weather": {
                "enabled": bool(sw_sec.get("enabled", True)),
                "birthday_mmdd": str(sw_sec.get("birthday_mmdd") or ""),
                "weather_enabled": bool(sw_sec.get("weather_enabled", False)),
                "city": str(sw_sec.get("city") or ""),
            },
            "mcp": {
                "enabled": bool(mcp_sec.get("enabled", False)),
                "servers": list(mcp_sec.get("servers") or []),
            },
        }


class EraSkinCatalog:
    """Zero-code asset discovery for `eras/<era_id>/` and `skins/<skin_id>/`."""

    def __init__(self, *, eras_dir: Path = ERAS_DIR, skins_dir: Path = SKINS_DIR) -> None:
        self.eras_dir = eras_dir
        self.skins_dir = skins_dir
        self.eras: dict[str, dict[str, Any]] = {}
        self.builtin_clips: dict[str, list[dict[str, Any]]] = {}
        self.skins: dict[str, dict[str, Any]] = {}
        self.refresh()

    def refresh(self) -> None:
        eras: dict[str, dict[str, Any]] = {}
        clips_map: dict[str, list[dict[str, Any]]] = {}
        if self.eras_dir.is_dir():
            for sub in sorted(self.eras_dir.iterdir()):
                if not sub.is_dir():
                    continue
                pfile = sub / "persona.json"
                if not pfile.is_file():
                    continue
                try:
                    pdata = json.loads(pfile.read_text(encoding="utf-8"))
                    era_id = str(pdata.get("era_id") or sub.name).strip()
                    eras[era_id] = pdata
                    clips_list = self._load_era_clips(era_id, sub)
                    clips_map[era_id] = clips_list
                except Exception:
                    continue

        # Resolve `fallback_era_voices` / `reuse_audio_from` for secondary eras
        base_a17_by_id = {c["id"]: c for c in clips_map.get("a17_novice", [])}
        for era_id, clist in list(clips_map.items()):
            if era_id == "a17_novice":
                continue
            merged_by_id = dict(base_a17_by_id)
            for item in clist:
                reuse_id = item.get("reuse_audio_from")
                if reuse_id and reuse_id in base_a17_by_id and not item.get("file"):
                    item = {**item, "file": base_a17_by_id[reuse_id].get("file")}
                merged_by_id[item["id"]] = item
            clips_map[era_id] = list(merged_by_id.values())

        skins: dict[str, dict[str, Any]] = {}
        if self.skins_dir.is_dir():
            for sub in sorted(self.skins_dir.iterdir()):
                if not sub.is_dir():
                    continue
                sfile = sub / "skin.json"
                if not sfile.is_file():
                    continue
                try:
                    sdata = json.loads(sfile.read_text(encoding="utf-8"))
                    sid = str(sdata.get("skin_id") or sub.name).strip()
                    skins[sid] = sdata
                except Exception:
                    continue

        self.eras = eras
        self.builtin_clips = clips_map
        self.skins = skins

    def _load_era_clips(self, era_id: str, era_folder: Path) -> list[dict[str, Any]]:
        baked_manifest = REPO_ROOT / "web_25d" / "assets" / "voices" / era_id / "manifest.json"
        if baked_manifest.is_file():
            try:
                mdata = json.loads(baked_manifest.read_text(encoding="utf-8"))
                if isinstance(mdata.get("clips"), list) and mdata["clips"]:
                    return mdata["clips"]
            except Exception:
                pass
        cfile = era_folder / "builtin_clips.json"
        if cfile.is_file():
            try:
                cdata = json.loads(cfile.read_text(encoding="utf-8"))
                rel_dir = str(cdata.get("voice_dir") or f"assets/voices/{era_id}")
                out = []
                for c in cdata.get("clips") or []:
                    cid = c.get("id", "")
                    audio_id = c.get("reuse_audio_from") or cid
                    rel_mp3 = f"{rel_dir}/{audio_id}.mp3"
                    has_file = (REPO_ROOT / "web_25d" / rel_mp3).is_file()
                    out.append({**c, "file": rel_mp3 if has_file else ""})
                return out
            except Exception:
                pass
        return []

    def get_era(self, era_id: str) -> dict[str, Any]:
        if era_id in self.eras:
            return self.eras[era_id]
        if "a17_novice" in self.eras:
            return self.eras["a17_novice"]
        return next(iter(self.eras.values()), {"era_id": "a17_novice", "name": "苏菲 · 初代新手期"})

    def pick_offline_clip(
        self,
        era_id: str,
        category: str,
        *,
        affection_score: float = 10.0,
        clip_id: str | None = None,
    ) -> dict[str, Any] | None:
        clips = self.builtin_clips.get(era_id) or self.builtin_clips.get("a17_novice") or []
        if not clips:
            return None
        if clip_id:
            for c in clips:
                if c.get("id") == clip_id:
                    return c
        tier = "low" if affection_score < 20.0 else ("high" if affection_score >= 45.0 else "normal")
        exact = [c for c in clips if c.get("category") == category and c.get("affection_tier") == tier]
        if exact:
            return exact[int(time.time() * 10) % len(exact)]
        any_tier = [c for c in clips if c.get("category") == category and c.get("affection_tier") in ("any", "normal")]
        if any_tier:
            return any_tier[int(time.time() * 10) % len(any_tier)]
        cat_all = [c for c in clips if c.get("category") == category]
        if cat_all:
            return cat_all[0]
        return None
