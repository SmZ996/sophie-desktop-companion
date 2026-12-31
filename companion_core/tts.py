# -*- coding: utf-8 -*-
"""
Three-channel TTS dispatcher (`fish_audio` / `gpt_sovits` / `bubble_only`) using `aiohttp`.

Guarantees:
- Explicit `model: s2.1-pro-free` header & dedicated `proxy_url` on Fish Audio (zero HTTP 402 surprises).
- Mandatory proxy bypass (`trust_env=False`, `proxy=None`) on loopback `127.0.0.1:9880` GPT-SoVITS.
- Graceful timeout / offline degradation to `bubble_only` so chat never hangs.
"""

from __future__ import annotations

import asyncio
import base64
from dataclasses import dataclass
import io
import logging
import math
from typing import Any
from urllib.parse import urlparse
import urllib.request
import wave

import aiohttp

from companion_core.config import ConfigStore
from companion_core.tag_parser import clean_spoken_text

logger = logging.getLogger("sophie.tts")

DEFAULT_SOPHIE_FISH_REF = "4b0ce1a9f71f4551a8923b69a112705a"
DEFAULT_FISH_MODEL = "s2.1-pro-free"


def is_loopback_url(url: str) -> bool:
    host = (urlparse(url or "").hostname or "").strip().lower()
    return host in ("127.0.0.1", "localhost", "::1")


def audio_format_to_mime(fmt: str, content_type: str | None = None) -> str:
    ct = (content_type or "").split(";")[0].strip().lower()
    if ct.startswith("audio/"):
        return ct
    low = (fmt or "mp3").strip().lower()
    if low == "wav":
        return "audio/wav"
    if low == "ogg":
        return "audio/ogg"
    return "audio/mpeg"


def synthesize_demo_chime_wav(*, duration_sec: float = 1.15, sample_rate: int = 24000) -> bytes:
    """Pure-stdlib warm alchemy chime WAV fallback for zero-network audio pipeline testing."""
    sr = max(8000, int(sample_rate))
    dur = max(0.3, min(4.0, float(duration_sec)))
    n = int(sr * dur)
    buf_pcm = bytearray(n * 2)
    notes = (523.25, 659.25, 783.99, 659.25)
    for i in range(n):
        t = i / sr
        note = notes[min(len(notes) - 1, int((t / dur) * len(notes)))]
        syll = 0.5 + 0.5 * math.sin(2.0 * math.pi * 4.2 * t - math.pi / 2.0)
        env = math.sin(math.pi * min(1.0, t / dur)) * (syll ** 1.3)
        val = (
            0.56 * math.sin(2.0 * math.pi * note * t)
            + 0.22 * math.sin(2.0 * math.pi * note * 2.0 * t)
        ) * env * 0.34
        s16 = max(-32767, min(32767, int(val * 32767)))
        buf_pcm[i * 2 : i * 2 + 2] = int(s16).to_bytes(2, "little", signed=True)

    out = io.BytesIO()
    with wave.open(out, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(bytes(buf_pcm))
    return out.getvalue()


@dataclass
class TTSResult:
    mode: str  # "voice" | "bubble_only"
    provider: str
    audio_b64: str | None = None
    audio_mime: str | None = None
    fallback_reason: str | None = None

    @property
    def is_voice(self) -> bool:
        return self.mode == "voice" and bool(self.audio_b64)


class TTSService:
    """Three-channel TTS synthesizer with live hot-switch and automatic silent fallback."""

    def __init__(self, config: ConfigStore) -> None:
        self.config = config
        self._sovits_lock = asyncio.Lock()
        self._loaded_weights: dict[str, str] = {}
        self._fish_pool_lock = asyncio.Lock()
        self._pooled_fish_session: aiohttp.ClientSession | None = None
        self._pooled_fish_key: tuple[str, bool] | None = None

    async def close(self) -> None:
        async with self._fish_pool_lock:
            if self._pooled_fish_session is not None and not self._pooled_fish_session.closed:
                try:
                    await self._pooled_fish_session.close()
                except Exception:
                    pass
            self._pooled_fish_session = None
            self._pooled_fish_key = None

    @staticmethod
    def _resolve_effective_proxy(explicit_proxy: str | None, target_url: str) -> str | None:
        if is_loopback_url(target_url):
            return None
        clean = (explicit_proxy or "").strip()
        if clean:
            return clean
        # Fallback to Windows Registry / OS system proxy (`aiohttp` trust_env only reads env vars, not Win32 registry)
        try:
            sys_proxies = urllib.request.getproxies() or {}
            scheme = (urlparse(target_url).scheme or "https").lower()
            cand = (sys_proxies.get(scheme) or sys_proxies.get("all") or sys_proxies.get("http") or "").strip()
            return cand or None
        except Exception:
            return None

    async def _get_or_create_fish_session(self, proxy_url: str | None, loopback: bool) -> aiohttp.ClientSession:
        key = (proxy_url or "", loopback)
        async with self._fish_pool_lock:
            if (
                self._pooled_fish_session is not None
                and not self._pooled_fish_session.closed
                and self._pooled_fish_key == key
            ):
                return self._pooled_fish_session
            if self._pooled_fish_session is not None and not self._pooled_fish_session.closed:
                try:
                    await self._pooled_fish_session.close()
                except Exception:
                    pass
            timeout = aiohttp.ClientTimeout(total=15, connect=7)
            connector = aiohttp.TCPConnector(limit=6, keepalive_timeout=45.0)
            sess = aiohttp.ClientSession(
                timeout=timeout,
                connector=connector,
                trust_env=(proxy_url is None and not loopback),
            )
            self._pooled_fish_session = sess
            self._pooled_fish_key = key
            return sess

    async def _reset_fish_session(self) -> None:
        await self.close()

    def active_mode(self) -> str:
        raw = self.config.raw().get("tts") or {}
        mode = str(raw.get("mode") or "fish_audio").strip().lower()
        return mode if mode in ("fish_audio", "gpt_sovits", "bubble_only") else "bubble_only"

    async def synthesize_chunk(
        self,
        text: str,
        *,
        expression: str | None = None,
        override_mode: str | None = None,
    ) -> TTSResult:
        spoken = clean_spoken_text(text)
        mode = (override_mode or self.active_mode()).strip().lower()
        if not spoken or mode == "bubble_only":
            return TTSResult(mode="bubble_only", provider="bubble_only")

        tts_cfg = self.config.raw().get("tts") or {}
        timeout_sec = max(2.5, float(tts_cfg.get("first_chunk_timeout_sec", 10.0)))
        if mode == "fish_audio":
            timeout_sec = max(timeout_sec, 12.0)
        fallback_ok = bool(tts_cfg.get("fallback_to_bubble_on_error", True))

        try:
            async with asyncio.timeout(timeout_sec):
                if mode == "fish_audio":
                    return await self._synth_fish_audio(spoken, tts_cfg)
                if mode == "gpt_sovits":
                    return await self._synth_gpt_sovits(spoken, tts_cfg, expression=expression)
                return TTSResult(mode="bubble_only", provider="bubble_only")
        except TimeoutError:
            reason = f"timeout_{timeout_sec:.1f}s"
            logger.warning("TTS %s timed out (%s), degrading to bubble_only", mode, reason)
            if not fallback_ok:
                raise
            return TTSResult(mode="bubble_only", provider=mode, fallback_reason=reason)
        except Exception as exc:
            reason = f"{type(exc).__name__}: {exc}"
            logger.warning("TTS %s failed (%s), degrading to bubble_only", mode, reason)
            if not fallback_ok:
                raise
            return TTSResult(mode="bubble_only", provider=mode, fallback_reason=reason)

    async def _synth_fish_audio(self, spoken_text: str, tts_cfg: dict[str, Any]) -> TTSResult:
        fish_cfg = tts_cfg.get("fish_audio") or {}
        api_key = self.config.resolve_fish_api_key()
        if not api_key:
            return TTSResult(mode="bubble_only", provider="fish_audio", fallback_reason="missing_api_key")

        base_url = str(fish_cfg.get("base_url") or "https://api.fish.audio/v1/tts").strip()
        model = str(fish_cfg.get("model") or DEFAULT_FISH_MODEL).strip() or DEFAULT_FISH_MODEL
        ref_id = str(fish_cfg.get("reference_id") or DEFAULT_SOPHIE_FISH_REF).strip()
        fmt = str(fish_cfg.get("format") or "mp3").strip().lower()
        latency = str(fish_cfg.get("latency") or "balanced").strip()
        loopback = is_loopback_url(base_url)
        proxy_url = self._resolve_effective_proxy(fish_cfg.get("proxy_url"), base_url)

        payload: dict[str, Any] = {
            "text": spoken_text,
            "format": fmt,
            "latency": latency,
        }
        if ref_id:
            payload["reference_id"] = ref_id

        headers = {
            "Authorization": f"Bearer {api_key}",
            "model": model,
            "Content-Type": "application/json",
            "Accept": "*/*",
        }

        last_exc: Exception | None = None
        for attempt in range(2):
            sess = await self._get_or_create_fish_session(proxy_url, loopback)
            try:
                async with sess.post(base_url, headers=headers, json=payload, proxy=proxy_url) as resp:
                    body = await resp.read()
                    if resp.status == 402:
                        raise RuntimeError(f"Fish Audio HTTP 402 (请保持免费模型 {DEFAULT_FISH_MODEL})")
                    if resp.status >= 400:
                        raise RuntimeError(
                            f"Fish Audio HTTP {resp.status}: {body[:160].decode('utf-8', errors='replace')}"
                        )
                    if not body:
                        raise RuntimeError("Fish Audio returned empty audio")
                    mime = audio_format_to_mime(fmt, resp.headers.get("Content-Type"))
                    return TTSResult(
                        mode="voice",
                        provider="fish_audio",
                        audio_b64=base64.b64encode(body).decode("ascii"),
                        audio_mime=mime,
                    )
            except (aiohttp.ClientConnectorError, aiohttp.ServerDisconnectedError, aiohttp.ClientOSError) as exc:
                last_exc = exc
                await self._reset_fish_session()
                if attempt == 0:
                    logger.info("Fish Audio proxy/TLS cold handshake reset (%s); retrying once with fresh pool...", exc)
                    await asyncio.sleep(0.25)
                    continue
                raise
        assert last_exc is not None
        raise last_exc

    async def _synth_gpt_sovits(
        self,
        spoken_text: str,
        tts_cfg: dict[str, Any],
        *,
        expression: str | None = None,
    ) -> TTSResult:
        gsv_cfg = tts_cfg.get("gpt_sovits") or {}
        base_url = str(gsv_cfg.get("base_url") or "http://127.0.0.1:9880").strip().rstrip("/")
        endpoint = str(gsv_cfg.get("endpoint") or "/tts").strip()
        if not endpoint.startswith("/"):
            endpoint = "/" + endpoint
        url = f"{base_url}{endpoint}"

        ref_audio = str(gsv_cfg.get("default_ref_audio_path") or "").strip()
        prompt_text = str(gsv_cfg.get("default_prompt_text") or "").strip()
        prompt_lang = str(gsv_cfg.get("prompt_lang") or "ja").strip()

        emotion_refs = gsv_cfg.get("emotion_refs") or {}
        if expression and isinstance(emotion_refs, dict):
            ev = emotion_refs.get(expression) or emotion_refs.get(expression.lower())
            if isinstance(ev, str) and ev.strip():
                ref_audio = ev.strip()
            elif isinstance(ev, dict) and ev.get("ref_audio_path"):
                ref_audio = str(ev["ref_audio_path"]).strip()
                prompt_text = str(ev.get("prompt_text") or prompt_text).strip()
                prompt_lang = str(ev.get("prompt_lang") or prompt_lang).strip()

        if not ref_audio:
            return TTSResult(mode="bubble_only", provider="gpt_sovits", fallback_reason="missing_ref_audio")

        media_type = str(gsv_cfg.get("media_type") or "wav").strip().lower()
        text_lang = str(gsv_cfg.get("text_lang") or "ja").strip()
        gpt_w = str(gsv_cfg.get("gpt_weights_path") or "").strip()
        sov_w = str(gsv_cfg.get("sovits_weights_path") or "").strip()

        payload = {
            "text": spoken_text,
            "text_lang": text_lang,
            "ref_audio_path": ref_audio,
            "prompt_text": prompt_text,
            "prompt_lang": prompt_lang,
            "media_type": media_type,
            "text_split_method": "cut5",
            "parallel_infer": False,
        }

        loopback = is_loopback_url(base_url)
        timeout = aiohttp.ClientTimeout(total=18, connect=5)
        async with self._sovits_lock:
            async with aiohttp.ClientSession(timeout=timeout, trust_env=not loopback) as sess:
                for kind, wpath in (("gpt", gpt_w), ("sovits", sov_w)):
                    if not wpath:
                        continue
                    ck = f"{base_url}|{kind}"
                    if self._loaded_weights.get(ck) == wpath:
                        continue
                    async with sess.get(f"{base_url}/set_{kind}_weights", params={"weights_path": wpath}) as wresp:
                        if wresp.status >= 400:
                            raise RuntimeError(f"GPT-SoVITS set_{kind}_weights HTTP {wresp.status}")
                    self._loaded_weights[ck] = wpath

                async with sess.post(url, json=payload) as resp:
                    body = await resp.read()
                    if resp.status >= 400:
                        raise RuntimeError(f"GPT-SoVITS HTTP {resp.status}")
                    if not body:
                        raise RuntimeError("GPT-SoVITS returned empty audio")
                    mime = audio_format_to_mime(media_type, resp.headers.get("Content-Type"))
                    return TTSResult(
                        mode="voice",
                        provider="gpt_sovits",
                        audio_b64=base64.b64encode(body).decode("ascii"),
                        audio_mime=mime,
                    )
