# -*- coding: utf-8 -*-
"""Pluggable STT abstraction, Atelier Sophie hotwords, config merging, secret masking & proxy routing."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable, Mapping
import logging
import os
from typing import Any
from urllib.parse import urlparse
import urllib.request

from companion_core.config import ConfigStore, deep_merge, mask_secret
from companion_core.embeddings import is_local_or_lan_url

logger = logging.getLogger("sophie.stt.base")

WakeWordCallback = Callable[[str], Awaitable[None] | None]
TranscriptCallback = Callable[[str, bool], Awaitable[None] | None]
StatusCallback = Callable[[str, str], Awaitable[None] | None]

SOPHIE_HOTWORDS: tuple[str, ...] = (
    "苏菲",
    "苏菲·诺伊恩缪拉",
    "普拉芙妲",
    "摩妮卡",
    "奥斯卡",
    "拉米洁儿",
    "菲莉丝",
    "莉迪",
    "苏瑞",
    "基尔亨·贝尔",
    "洛伊提尔",
    "炼金工房",
    "炼金术",
    "炼金釜",
    "调合",
    "噗尼",
    "海胆袋",
    "炎烧",
    "观测手账",
    "Sophie",
    "Plachta",
    "ソフィー",
    "プラフタ",
)

DEFAULT_STT_CONFIG: dict[str, Any] = {
    "enabled": False,
    "mode": "ptt",
    "provider": "bailian",
    "ptt_hotkey": "Mouse4",
    "pause_in_companion_game": True,
    "hotwords_enabled": True,
    "proxy_url": "",
    "bailian": {
        "api_key": "",
        "model": "qwen-audio-3.1-asr-flash-streaming",
        "region": "auto",
    },
    "soniox": {
        "api_key": "",
        "model": "stt-rt-v6",
    },
    "local_offline": {
        "base_url": "http://127.0.0.1:9890",
        "endpoint": "/api/v1/asr",
        "model": "sensevoice-small",
        "energy_threshold": 420.0,
        "silence_duration_ms": 650,
        "max_segment_sec": 18.0,
    },
}

_STT_DIRECT_KEYS = frozenset(
    {"provider", "ptt_hotkey", "pause_in_companion_game", "bailian", "soniox", "local_offline"}
)


def _extract_raw_root(config: ConfigStore | Mapping[str, Any] | None) -> dict[str, Any]:
    if config is None:
        return {}
    if hasattr(config, "raw") and callable(config.raw):
        raw_val = config.raw()
        return dict(raw_val) if isinstance(raw_val, Mapping) else {}
    if isinstance(config, Mapping):
        return dict(config)
    return {}


def get_stt_config(config: ConfigStore | Mapping[str, Any] | None) -> dict[str, Any]:
    """Merge `config.raw().get("stt")` onto `DEFAULT_STT_CONFIG` with env-var API key fallback."""
    raw_root = _extract_raw_root(config)
    stt_section = raw_root.get("stt")
    if isinstance(stt_section, dict):
        raw_stt: dict[str, Any] = stt_section
    elif "stt" not in raw_root and (_STT_DIRECT_KEYS & raw_root.keys()):
        raw_stt = raw_root
    else:
        raw_stt = {}

    merged = deep_merge(DEFAULT_STT_CONFIG, raw_stt)

    mode = str(merged.get("mode") or "ptt").strip().lower()
    merged["mode"] = mode if mode in ("ptt", "auto") else "ptt"

    bailian_cfg = merged.get("bailian")
    if not isinstance(bailian_cfg, dict):
        bailian_cfg = dict(DEFAULT_STT_CONFIG["bailian"])
        merged["bailian"] = bailian_cfg
    b_key = str(bailian_cfg.get("api_key") or "").strip()
    if not b_key:
        b_env_field = str(bailian_cfg.get("api_key_env") or "").strip()
        if b_env_field:
            b_key = str(os.environ.get(b_env_field) or "").strip()
        if not b_key:
            b_key = str(os.environ.get("DASHSCOPE_API_KEY") or "").strip()
    bailian_cfg["api_key"] = b_key

    soniox_cfg = merged.get("soniox")
    if not isinstance(soniox_cfg, dict):
        soniox_cfg = dict(DEFAULT_STT_CONFIG["soniox"])
        merged["soniox"] = soniox_cfg
    s_key = str(soniox_cfg.get("api_key") or "").strip()
    if not s_key:
        s_env_field = str(soniox_cfg.get("api_key_env") or "").strip()
        if s_env_field:
            s_key = str(os.environ.get(s_env_field) or "").strip()
        if not s_key:
            s_key = str(os.environ.get("SONIOX_API_KEY") or "").strip()
    soniox_cfg["api_key"] = s_key

    return merged


def resolve_stt_api_key(config: ConfigStore | Mapping[str, Any] | None, provider: str) -> str:
    """Resolve effective API key for `bailian` or `soniox` (config value -> env fallback)."""
    stt_cfg = get_stt_config(config)
    sub = stt_cfg.get((provider or "").strip().lower())
    if not isinstance(sub, Mapping):
        return ""
    return str(sub.get("api_key") or "").strip()


def mask_stt_config(stt_cfg: Mapping[str, Any]) -> dict[str, Any]:
    """Return a deep-copied STT config dict with `bailian.api_key` and `soniox.api_key` 100% masked."""
    merged = deep_merge(DEFAULT_STT_CONFIG, dict(stt_cfg or {}))
    if "api_key" in merged:
        merged["api_key"] = mask_secret(str(merged.get("api_key") or ""))
    for prov_key in ("bailian", "soniox"):
        sub = merged.get(prov_key)
        if isinstance(sub, dict):
            raw_secret = str(sub.get("api_key") or "").strip()
            masked = mask_secret(raw_secret)
            sub["api_key"] = masked
            sub["has_api_key"] = bool(raw_secret)
            sub["api_key_masked"] = masked
    return merged


def resolve_stt_proxy_url(
    config: ConfigStore | Mapping[str, Any] | None,
    target_url: str,
    *,
    provider_proxy_url: str = "",
) -> str | None:
    """Resolve outbound HTTP/WS proxy URL while strictly bypassing local/LAN addresses."""
    if is_local_or_lan_url(target_url):
        return None

    explicit_provider = (provider_proxy_url or "").strip()
    if explicit_provider:
        return explicit_provider

    raw_root = _extract_raw_root(config)
    stt_cfg = get_stt_config(config)
    stt_proxy = str(stt_cfg.get("proxy_url") or "").strip()
    if stt_proxy:
        return stt_proxy

    tts_sec = raw_root.get("tts")
    if isinstance(tts_sec, Mapping):
        tts_proxy = str(tts_sec.get("proxy_url") or "").strip()
        if tts_proxy:
            return tts_proxy
        fish_sec = tts_sec.get("fish_audio")
        if isinstance(fish_sec, Mapping):
            fish_proxy = str(fish_sec.get("proxy_url") or "").strip()
            if fish_proxy:
                return fish_proxy

    try:
        sys_proxies = urllib.request.getproxies() or {}
        raw_scheme = (urlparse(target_url or "").scheme or "https").lower()
        lookup_scheme = {"wss": "https", "ws": "http"}.get(raw_scheme, raw_scheme)
        cand = (
            sys_proxies.get(lookup_scheme)
            or sys_proxies.get("https")
            or sys_proxies.get("all")
            or sys_proxies.get("http")
            or ""
        ).strip()
        return cand or None
    except Exception:
        return None


class STTProvider(ABC):
    """Abstract streaming speech-to-text interface fed by frontend Chromium AEC3 PCM."""

    name: str = "base"

    @property
    @abstractmethod
    def is_active(self) -> bool:
        """Return True when an STT streaming/capture session is actively running."""

    @abstractmethod
    async def start_listening(self) -> None:
        """Start an STT session (defaults to `auto` mode at `16000Hz`)."""

    @abstractmethod
    async def stop_listening(self) -> None:
        """Stop listening and release any upstream WebSocket/HTTP resources."""

    @abstractmethod
    def on_wake_word(self, callback: WakeWordCallback) -> None:
        """Register callback invoked when a wake word is detected."""

    @abstractmethod
    def on_transcript(self, callback: TranscriptCallback) -> None:
        """Register callback invoked with `(text, is_final)` transcripts."""

    def on_status(self, callback: StatusCallback) -> None:
        """Optional callback invoked with `(state, detail)` status transitions."""
        return None

    async def start_session(self, *, mode: str = "auto", sample_rate: int = 16000) -> None:
        """Open a streaming session for `16kHz s16le mono PCM` frames."""
        await self.start_listening()

    async def push_pcm(self, pcm_bytes: bytes) -> None:
        """Feed one raw `16000Hz 16-bit LE mono PCM` chunk (typically ~100ms = 3200 bytes)."""
        return None

    async def finish_utterance(self) -> None:
        """Flush current utterance immediately (called on `audio.ptt_end`)."""
        return None

    async def stop_session(self) -> None:
        """Close the active streaming session cleanly."""
        await self.stop_listening()

    def health_status(self) -> dict[str, Any]:
        return {
            "enabled": False,
            "provider": self.name,
            "is_active": self.is_active,
        }


class DisabledSTTProvider(STTProvider):
    """Default no-op STT stub that never opens any microphone or upstream connection."""

    name = "disabled"

    def __init__(self) -> None:
        self._wake_callbacks: list[WakeWordCallback] = []
        self._transcript_callbacks: list[TranscriptCallback] = []
        self._status_callbacks: list[StatusCallback] = []

    @property
    def is_active(self) -> bool:
        return False

    async def start_listening(self) -> None:
        return None

    async def stop_listening(self) -> None:
        return None

    def on_wake_word(self, callback: WakeWordCallback) -> None:
        self._wake_callbacks.append(callback)

    def on_transcript(self, callback: TranscriptCallback) -> None:
        self._transcript_callbacks.append(callback)

    def on_status(self, callback: StatusCallback) -> None:
        self._status_callbacks.append(callback)

    def health_status(self) -> dict[str, Any]:
        return {
            "enabled": False,
            "provider": self.name,
            "is_active": False,
        }
