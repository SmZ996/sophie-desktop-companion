# -*- coding: utf-8 -*-
"""Three pluggable `aiohttp` STT engines: Bailian DashScope, Soniox Realtime, and Local Offline WAV API."""

from __future__ import annotations

from array import array
import asyncio
from collections import deque
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
import io
import json
import logging
import math
import re
import sys
import time
from typing import Any
import uuid
import wave

import aiohttp

from companion_core.config import ConfigStore
from companion_core.embeddings import is_local_or_lan_url
from companion_core.stt.base import (
    SOPHIE_HOTWORDS,
    STTProvider,
    StatusCallback,
    TranscriptCallback,
    WakeWordCallback,
    get_stt_config,
    resolve_stt_api_key,
    resolve_stt_proxy_url,
)

logger = logging.getLogger("sophie.stt.providers")

BAILIAN_WS_ENDPOINTS: dict[str, str] = {
    "beijing": "wss://dashscope.aliyuncs.com/api-ws/v1/inference",
    "singapore": "wss://dashscope-intl.aliyuncs.com/api-ws/v1/inference",
}
BAILIAN_HTTP_PROBE_ENDPOINTS: dict[str, str] = {
    "beijing": "https://dashscope.aliyuncs.com",
    "singapore": "https://dashscope-intl.aliyuncs.com",
}
DEFAULT_BAILIAN_STT_MODEL = "qwen-audio-3.1-asr-flash-streaming"
DEFAULT_SONIOX_STT_MODEL = "stt-rt-v6"
SONIOX_WS_ENDPOINT = "wss://stt-rt.soniox.com/transcribe-websocket"
SILENT_PCM_100MS = b"\x00" * 3200  # 16000Hz * 0.1s * 2 bytes

_SENSEVOICE_TAG_RE = re.compile(r"<\|[A-Za-z0-9_.-]+\|>")

WSConnector = Callable[..., Awaitable[Any]]


def normalize_bailian_region(raw: str | None) -> str:
    """Normalize UI/config Bailian region aliases (`cn-beijing`, `ap-southeast-1`, etc.)."""
    val = (raw or "auto").strip().lower()
    if val in ("beijing", "cn-beijing"):
        return "beijing"
    if val in ("singapore", "ap-southeast-1", "intl"):
        return "singapore"
    return "auto"


def build_bailian_vocabulary(hotwords: tuple[str, ...] = SOPHIE_HOTWORDS) -> dict[str, int]:
    """Build DashScope inline `vocabulary` mapping (`word -> weight`, Latin words weighted higher)."""
    return {
        w: (50 if (w.isascii() and any(c.isalpha() for c in w)) else 4)
        for w in hotwords
        if w.strip()
    }


def build_bailian_parameters(
    *,
    model: str,
    sample_rate: int = 16000,
    hotwords_enabled: bool = True,
    hotwords: tuple[str, ...] = SOPHIE_HOTWORDS,
) -> dict[str, Any]:
    """Build DashScope `run-task` parameters compatible with both `qwen-audio-*-streaming` and `paraformer-*`."""
    params: dict[str, Any] = {
        "format": "pcm",
        "sample_rate": int(sample_rate),
        "language_hints": ["zh", "ja"],
        "heartbeat": True,
    }
    if not (model or "").strip().lower().startswith("paraformer"):
        params["vad_model"] = "near_meeting_16k"
        if hotwords_enabled:
            params["vocabulary"] = build_bailian_vocabulary(hotwords)
    return params


def pcm16_rms(pcm_bytes: bytes) -> float:
    """Compute 16-bit signed LE mono PCM RMS amplitude in `[0.0, 32768.0]` via `array('h') + math.sumprod`."""
    if len(pcm_bytes) < 2:
        return 0.0
    samples = array("h")
    samples.frombytes(pcm_bytes[: len(pcm_bytes) - (len(pcm_bytes) % 2)])
    if sys.byteorder != "little":
        samples.byteswap()
    return math.sqrt(math.sumprod(samples, samples) / len(samples)) if samples else 0.0


def _pcm16_to_wav_bytes(pcm_bytes: bytes, *, sample_rate: int = 16000) -> bytes:
    """Wrap raw s16le mono PCM bytes into a valid RIFF WAV container strictly in memory."""
    usable = pcm_bytes[: len(pcm_bytes) - (len(pcm_bytes) % 2)]
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(int(sample_rate))
        wf.writeframes(usable)
    return buf.getvalue()


async def _invoke_callback(cb: Callable[..., Any], *args: Any) -> None:
    res = cb(*args)
    if asyncio.iscoroutine(res):
        await res


class _WSConnectionAdapter:
    """Unifies real `aiohttp.ClientWebSocketResponse` and unit-test mock WebSockets."""

    def __init__(
        self,
        raw_ws: Any,
        *,
        owned_session: aiohttp.ClientSession | None = None,
    ) -> None:
        self._ws = raw_ws
        self._session = owned_session

    async def send_str(self, text: str) -> None:
        if hasattr(self._ws, "send_str"):
            await self._ws.send_str(text)
        else:
            await self._ws.send(text)

    async def send_bytes(self, data: bytes) -> None:
        if hasattr(self._ws, "send_bytes"):
            await self._ws.send_bytes(data)
        else:
            await self._ws.send(data)

    async def __aiter__(self) -> AsyncIterator[str | bytes]:
        async for item in self._ws:
            msg_type = getattr(item, "type", None)
            if msg_type is not None:
                if msg_type == aiohttp.WSMsgType.TEXT:
                    yield str(item.data)
                elif msg_type == aiohttp.WSMsgType.BINARY:
                    yield bytes(item.data)
                elif msg_type == aiohttp.WSMsgType.ERROR:
                    exc = (
                        self._ws.exception()
                        if hasattr(self._ws, "exception") and callable(self._ws.exception)
                        else None
                    )
                    raise exc or RuntimeError(f"WebSocket error frame: {getattr(item, 'data', '')!r}")
                elif msg_type in (
                    aiohttp.WSMsgType.CLOSE,
                    aiohttp.WSMsgType.CLOSING,
                    aiohttp.WSMsgType.CLOSED,
                ):
                    break
            elif isinstance(item, (str, bytes)):
                yield item

    async def close(self) -> None:
        if hasattr(self._ws, "close"):
            try:
                await self._ws.close()
            except Exception:
                pass
        if self._session is not None and not self._session.closed:
            try:
                await self._session.close()
            except Exception:
                pass


def _wrap_ws(conn: Any) -> _WSConnectionAdapter:
    return conn if isinstance(conn, _WSConnectionAdapter) else _WSConnectionAdapter(conn)


async def _enter_or_await_response(req_call: Any) -> tuple[Any, bool]:
    if hasattr(req_call, "__aenter__"):
        resp = await req_call.__aenter__()
        return resp, True
    resp = await req_call
    return resp, False


async def probe_bailian_region(
    config: ConfigStore | Mapping[str, Any] | None = None,
    *,
    http_session: Any | None = None,
    timeout_sec: float = 3.0,
) -> dict[str, Any]:
    """Probe Bailian Beijing vs Singapore endpoint latency via `aiohttp.ClientSession`."""
    stt_cfg = get_stt_config(config)
    b_proxy = str((stt_cfg.get("bailian") or {}).get("proxy_url") or "").strip()

    async def _probe_one(region: str, url: str) -> tuple[str, float | None]:
        local = is_local_or_lan_url(url)
        proxy = None if local else resolve_stt_proxy_url(config, url, provider_proxy_url=b_proxy)
        t0 = time.perf_counter()
        owned: aiohttp.ClientSession | None = None
        req_ctx: Any = None
        entered = False
        try:
            sess = http_session
            if sess is None:
                owned = aiohttp.ClientSession(
                    timeout=aiohttp.ClientTimeout(total=max(0.3, float(timeout_sec))),
                    trust_env=False,
                )
                sess = owned
            req_ctx = sess.get(url, proxy=proxy)
            resp, entered = await _enter_or_await_response(req_ctx)
            _ = getattr(resp, "status", getattr(resp, "status_code", 200))
            elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            return region, elapsed_ms
        except Exception:
            return region, None
        finally:
            if entered and req_ctx is not None:
                try:
                    await req_ctx.__aexit__(None, None, None)
                except Exception:
                    pass
            if owned is not None and not owned.closed:
                await owned.close()

    results = await asyncio.gather(
        *(_probe_one(reg, url) for reg, url in BAILIAN_HTTP_PROBE_ENDPOINTS.items())
    )
    latencies: dict[str, float | None] = dict(results)
    reachable = {k: v for k, v in latencies.items() if v is not None}
    best_region = min(reachable, key=lambda k: reachable[k] or 1e9) if reachable else "beijing"
    return {
        "best_region": best_region,
        "latencies_ms": latencies,
    }


class _BaseActiveSTTProvider(STTProvider):
    def __init__(self) -> None:
        self._wake_callbacks: list[WakeWordCallback] = []
        self._transcript_callbacks: list[TranscriptCallback] = []
        self._status_callbacks: list[StatusCallback] = []
        self._active = False
        self._mode = "ptt"
        self._sample_rate = 16000

    @property
    def is_active(self) -> bool:
        return self._active

    def on_wake_word(self, callback: WakeWordCallback) -> None:
        self._wake_callbacks.append(callback)

    def on_transcript(self, callback: TranscriptCallback) -> None:
        self._transcript_callbacks.append(callback)

    def on_status(self, callback: StatusCallback) -> None:
        self._status_callbacks.append(callback)

    async def _emit_transcript(self, text: str, is_final: bool) -> None:
        clean = (text or "").strip()
        if not clean:
            return
        for cb in list(self._transcript_callbacks):
            await _invoke_callback(cb, clean, is_final)

    async def _emit_status(self, state: str, detail: str = "") -> None:
        for cb in list(self._status_callbacks):
            await _invoke_callback(cb, state, detail)

    async def start_listening(self) -> None:
        await self.start_session(mode="auto", sample_rate=16000)

    async def stop_listening(self) -> None:
        await self.stop_session()


class BailianRealtimeSTTProvider(_BaseActiveSTTProvider):
    """Alibaba Cloud Bailian (DashScope) realtime `aiohttp` WebSocket STT with region auto-fallback."""

    name = "bailian"

    def __init__(
        self,
        config: ConfigStore | Mapping[str, Any],
        *,
        ws_connector: WSConnector | None = None,
        keepalive_interval_sec: float = 1.0,
    ) -> None:
        super().__init__()
        self.config = config
        self._ws_connector = ws_connector
        self._keepalive_interval_sec = max(0.05, float(keepalive_interval_sec))
        self.detected_region: str = str(
            (get_stt_config(config).get("bailian") or {}).get("detected_region") or ""
        ).strip()
        self._ws: _WSConnectionAdapter | None = None
        self._task_id: str = ""
        self._last_pcm_ts: float = 0.0
        self._recv_task: asyncio.Task[None] | None = None
        self._keepalive_task: asyncio.Task[None] | None = None
        self._task_ready_event: asyncio.Event | None = None
        self._task_finished_event: asyncio.Event | None = None
        self._startup_error: str = ""

    def _candidate_regions(self, configured_region: str) -> list[str]:
        reg = normalize_bailian_region(configured_region)
        if reg in BAILIAN_WS_ENDPOINTS:
            return [reg]
        if normalize_bailian_region(self.detected_region) == "singapore":
            return ["singapore", "beijing"]
        return ["beijing", "singapore"]

    async def _default_connect(self, url: str, headers: dict[str, str]) -> _WSConnectionAdapter:
        local = is_local_or_lan_url(url)
        stt_cfg = get_stt_config(self.config)
        b_proxy = str((stt_cfg.get("bailian") or {}).get("proxy_url") or "").strip()
        proxy = None if local else resolve_stt_proxy_url(self.config, url, provider_proxy_url=b_proxy)
        session = aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(connect=6.0, sock_connect=6.0),
            trust_env=False,
        )
        try:
            ws = await session.ws_connect(
                url,
                headers=headers,
                proxy=proxy,
                heartbeat=20.0,
                timeout=aiohttp.ClientWSTimeout(ws_close=5.0),
            )
            return _WSConnectionAdapter(ws, owned_session=session)
        except Exception:
            await session.close()
            raise

    async def start_session(self, *, mode: str = "auto", sample_rate: int = 16000) -> None:
        await self.stop_session()
        self._mode = mode
        self._sample_rate = int(sample_rate)

        stt_cfg = get_stt_config(self.config)
        b_cfg = stt_cfg.get("bailian") or {}
        api_key = resolve_stt_api_key(self.config, "bailian")
        if not api_key:
            await self._emit_status("error", "未配置百炼 DashScope API Key")
            return

        model = (
            str(b_cfg.get("model") or DEFAULT_BAILIAN_STT_MODEL).strip()
            or DEFAULT_BAILIAN_STT_MODEL
        )
        region_cfg = normalize_bailian_region(str(b_cfg.get("region") or "auto"))
        top_hotwords = bool(stt_cfg.get("hotwords_enabled", True))
        hotwords_enabled = bool(b_cfg.get("hotwords_enabled", top_hotwords))
        connector = self._ws_connector or self._default_connect

        last_err: Exception | str | None = None
        for region in self._candidate_regions(region_cfg):
            url = BAILIAN_WS_ENDPOINTS[region]
            headers = {"Authorization": f"Bearer {api_key}"}
            try:
                raw_ws = await connector(url, headers=headers)
                ws = _wrap_ws(raw_ws)
                task_id = uuid.uuid4().hex
                params = build_bailian_parameters(
                    model=model,
                    sample_rate=self._sample_rate,
                    hotwords_enabled=hotwords_enabled,
                )
                run_task = {
                    "header": {
                        "action": "run-task",
                        "task_id": task_id,
                        "streaming": "duplex",
                    },
                    "payload": {
                        "task_group": "audio",
                        "task": "asr",
                        "function": "recognition",
                        "model": model,
                        "parameters": params,
                        "input": {},
                    },
                }
                self._ws = ws
                self._task_id = task_id
                self._startup_error = ""
                self._task_ready_event = asyncio.Event()
                self._task_finished_event = asyncio.Event()
                self._active = True
                self._last_pcm_ts = time.monotonic()
                self._recv_task = asyncio.create_task(
                    self._recv_loop(), name="sophie-stt-bailian-recv"
                )
                await ws.send_str(json.dumps(run_task, ensure_ascii=False))

                handshake_wait = 0.08 if self._ws_connector is not None else 4.0
                try:
                    await asyncio.wait_for(self._task_ready_event.wait(), timeout=handshake_wait)
                except asyncio.TimeoutError:
                    if self._ws_connector is None:
                        raise RuntimeError("等待百炼 task-started 超时")

                if self._startup_error:
                    err_detail = self._startup_error
                    await self.stop_session()
                    last_err = err_detail
                    logger.warning("Bailian STT region=%s rejected task: %s", region, err_detail)
                    continue

                self.detected_region = region
                self._keepalive_task = asyncio.create_task(
                    self._keepalive_loop(), name="sophie-stt-bailian-ka"
                )
                await self._emit_status("listening", f"百炼已连接（{region}）")
                return
            except Exception as exc:
                last_err = exc
                await self.stop_session()
                logger.warning("Bailian STT region=%s failed: %s", region, exc)

        self._active = False
        await self._emit_status("error", f"百炼连接失败：{last_err}")

    async def _recv_loop(self) -> None:
        ws = self._ws
        if ws is None:
            return
        try:
            async for raw in ws:
                if isinstance(raw, bytes):
                    continue
                try:
                    data = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                header = data.get("header") or {}
                event = str(header.get("event") or "")
                if event == "task-started":
                    if self._task_ready_event is not None:
                        self._task_ready_event.set()
                elif event == "result-generated":
                    if self._task_ready_event is not None and not self._task_ready_event.is_set():
                        self._task_ready_event.set()
                    sentence = ((data.get("payload") or {}).get("output") or {}).get("sentence") or {}
                    if not isinstance(sentence, dict) or sentence.get("heartbeat"):
                        continue
                    text = str(sentence.get("text") or "").strip()
                    is_final = bool(sentence.get("sentence_end", False))
                    if text:
                        await self._emit_transcript(text, is_final)
                elif event == "task-finished":
                    if self._task_finished_event is not None:
                        self._task_finished_event.set()
                    self._active = False
                    return
                elif event == "task-failed":
                    err_code = str(header.get("error_code") or "")
                    err_msg = str(header.get("error_message") or "task-failed")
                    full_err = f"{err_code}: {err_msg}".strip(": ")
                    if self._task_ready_event is not None and not self._task_ready_event.is_set():
                        self._startup_error = full_err
                        self._task_ready_event.set()
                        return
                    if self._task_finished_event is not None:
                        self._task_finished_event.set()
                    self._active = False
                    await self._emit_status("error", f"百炼识别失败：{full_err}")
                    return
        except asyncio.CancelledError:
            return
        except Exception as exc:
            if self._active:
                logger.warning("Bailian STT recv loop error: %s", exc)
                await self._emit_status("error", f"百炼连接中断：{exc}")

    async def _keepalive_loop(self) -> None:
        try:
            while self._active and self._ws is not None:
                await asyncio.sleep(self._keepalive_interval_sec)
                if not self._active or self._ws is None:
                    break
                if (time.monotonic() - self._last_pcm_ts) >= self._keepalive_interval_sec:
                    try:
                        await self._ws.send_bytes(SILENT_PCM_100MS)
                        self._last_pcm_ts = time.monotonic()
                    except Exception:
                        break
        except asyncio.CancelledError:
            return

    async def push_pcm(self, pcm_bytes: bytes) -> None:
        if not self._active or self._ws is None or not pcm_bytes:
            return
        await self._ws.send_bytes(pcm_bytes)
        self._last_pcm_ts = time.monotonic()

    async def finish_utterance(self) -> None:
        if not self._active or self._ws is None:
            return
        if self._keepalive_task is not None and not self._keepalive_task.done():
            self._keepalive_task.cancel()
        finish_frame = {
            "header": {
                "action": "finish-task",
                "task_id": self._task_id,
                "streaming": "duplex",
            },
            "payload": {"input": {}},
        }
        try:
            await self._ws.send_str(json.dumps(finish_frame, ensure_ascii=False))
            if self._task_finished_event is not None:
                wait_sec = 0.08 if self._ws_connector is not None else 2.2
                await asyncio.wait_for(self._task_finished_event.wait(), timeout=wait_sec)
        except (asyncio.TimeoutError, Exception) as exc:
            logger.debug("Bailian finish-task wait skipped: %s", exc)

    async def stop_session(self) -> None:
        was_active = self._active
        self._active = False
        for task in (self._keepalive_task, self._recv_task):
            if task is not None and not task.done():
                task.cancel()
                try:
                    await task
                except (asyncio.CancelledError, Exception):
                    pass
        self._keepalive_task = None
        self._recv_task = None
        ws = self._ws
        self._ws = None
        if ws is not None:
            if was_active and self._task_id:
                try:
                    await ws.send_str(
                        json.dumps(
                            {
                                "header": {
                                    "action": "finish-task",
                                    "task_id": self._task_id,
                                    "streaming": "duplex",
                                },
                                "payload": {"input": {}},
                            },
                            ensure_ascii=False,
                        )
                    )
                except Exception:
                    pass
            await ws.close()
        self._task_id = ""

    def health_status(self) -> dict[str, Any]:
        return {
            "enabled": bool(get_stt_config(self.config).get("enabled", False)),
            "provider": self.name,
            "is_active": self.is_active,
            "detected_region": self.detected_region,
        }


class SonioxRealtimeSTTProvider(_BaseActiveSTTProvider):
    """Soniox realtime streaming `aiohttp` WebSocket STT supporting proxy routing & ZH/JA/EN hints."""

    name = "soniox"

    def __init__(
        self,
        config: ConfigStore | Mapping[str, Any],
        *,
        ws_connector: WSConnector | None = None,
    ) -> None:
        super().__init__()
        self.config = config
        self._ws_connector = ws_connector
        self._ws: _WSConnectionAdapter | None = None
        self._recv_task: asyncio.Task[None] | None = None
        self._final_tokens: list[str] = []
        self._finalize_event: asyncio.Event | None = None

    async def _default_connect(self, url: str, *, proxy_url: str = "") -> _WSConnectionAdapter:
        local = is_local_or_lan_url(url)
        proxy = (
            None
            if local
            else (
                (proxy_url or "").strip()
                or resolve_stt_proxy_url(self.config, url)
            )
        )
        session = aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(connect=6.0, sock_connect=6.0),
            trust_env=False,
        )
        try:
            ws = await session.ws_connect(
                url,
                proxy=proxy,
                heartbeat=20.0,
                timeout=aiohttp.ClientWSTimeout(ws_close=5.0),
            )
            return _WSConnectionAdapter(ws, owned_session=session)
        except Exception:
            await session.close()
            raise

    async def start_session(self, *, mode: str = "auto", sample_rate: int = 16000) -> None:
        await self.stop_session()
        self._mode = mode
        self._sample_rate = int(sample_rate)
        self._final_tokens.clear()

        stt_cfg = get_stt_config(self.config)
        s_cfg = stt_cfg.get("soniox") or {}
        api_key = resolve_stt_api_key(self.config, "soniox")
        if not api_key:
            await self._emit_status("error", "未配置 Soniox API Key")
            return

        model = (
            str(s_cfg.get("model") or DEFAULT_SONIOX_STT_MODEL).strip()
            or DEFAULT_SONIOX_STT_MODEL
        )
        explicit_proxy = str(s_cfg.get("proxy_url") or "").strip()
        resolved_proxy = (
            resolve_stt_proxy_url(
                self.config, SONIOX_WS_ENDPOINT, provider_proxy_url=explicit_proxy
            )
            or ""
        )
        hotwords_enabled = bool(
            s_cfg.get("hotwords_enabled", stt_cfg.get("hotwords_enabled", True))
        )
        connector = self._ws_connector or self._default_connect

        try:
            raw_ws = await connector(SONIOX_WS_ENDPOINT, proxy_url=resolved_proxy)
            ws = _wrap_ws(raw_ws)
            init_payload: dict[str, Any] = {
                "api_key": api_key,
                "model": model,
                "audio_format": "pcm_s16le",
                "sample_rate": self._sample_rate,
                "num_channels": 1,
                "language_hints": ["zh", "ja", "en"],
                "enable_endpoint_detection": (mode != "ptt"),
            }
            if hotwords_enabled:
                use_object_ctx = "preview" not in model.lower()
                init_payload["context"] = (
                    {"terms": list(SOPHIE_HOTWORDS)}
                    if use_object_ctx
                    else "；".join(SOPHIE_HOTWORDS)
                )

            self._finalize_event = asyncio.Event()
            await ws.send_str(json.dumps(init_payload, ensure_ascii=False))
            self._ws = ws
            self._active = True
            self._recv_task = asyncio.create_task(
                self._recv_loop(), name="sophie-stt-soniox-recv"
            )
            await self._emit_status("listening", f"Soniox 已连接（{model}）")
        except Exception as exc:
            self._active = False
            logger.warning("Soniox STT connect failed: %s", exc)
            await self._emit_status("error", f"Soniox 连接失败：{exc}")

    async def _recv_loop(self) -> None:
        ws = self._ws
        if ws is None:
            return
        try:
            async for raw in ws:
                if isinstance(raw, bytes):
                    continue
                try:
                    data = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                if data.get("error_code") or data.get("error_message"):
                    err = str(data.get("error_message") or data.get("error_code"))
                    await self._emit_status("error", f"Soniox 错误：{err}")
                    continue

                tokens = data.get("tokens") or []
                non_final_parts: list[str] = []
                saw_end = False
                for tok in tokens:
                    if not isinstance(tok, dict):
                        continue
                    t_text = str(tok.get("text") or "")
                    if t_text in ("<end>", "<fin>"):
                        saw_end = True
                        continue
                    if tok.get("is_final"):
                        self._final_tokens.append(t_text)
                    else:
                        non_final_parts.append(t_text)

                if saw_end or data.get("finished"):
                    full_final = "".join(self._final_tokens).strip()
                    self._final_tokens.clear()
                    if full_final:
                        await self._emit_transcript(full_final, True)
                    if self._finalize_event is not None:
                        self._finalize_event.set()
                else:
                    partial = ("".join(self._final_tokens) + "".join(non_final_parts)).strip()
                    if partial:
                        await self._emit_transcript(partial, False)
        except asyncio.CancelledError:
            return
        except Exception as exc:
            if self._active:
                logger.warning("Soniox recv loop error: %s", exc)
                await self._emit_status("error", f"Soniox 连接中断：{exc}")

    async def push_pcm(self, pcm_bytes: bytes) -> None:
        if not self._active or self._ws is None or not pcm_bytes:
            return
        await self._ws.send_bytes(pcm_bytes)

    async def finish_utterance(self) -> None:
        if not self._active or self._ws is None:
            return
        if self._finalize_event is not None:
            self._finalize_event.clear()
        try:
            await self._ws.send_str(json.dumps({"type": "finalize"}))
            if self._finalize_event is not None:
                wait_sec = 0.06 if self._ws_connector is not None else 1.6
                await asyncio.wait_for(self._finalize_event.wait(), timeout=wait_sec)
        except (asyncio.TimeoutError, Exception):
            pass
        if self._final_tokens:
            pending = "".join(self._final_tokens).strip()
            self._final_tokens.clear()
            if pending:
                await self._emit_transcript(pending, True)

    async def stop_session(self) -> None:
        self._active = False
        self._final_tokens.clear()
        if self._recv_task is not None and not self._recv_task.done():
            self._recv_task.cancel()
            try:
                await self._recv_task
            except (asyncio.CancelledError, Exception):
                pass
        self._recv_task = None
        ws = self._ws
        self._ws = None
        if ws is not None:
            try:
                await ws.send_str("")
            except Exception:
                pass
            await ws.close()

    def health_status(self) -> dict[str, Any]:
        return {
            "enabled": bool(get_stt_config(self.config).get("enabled", False)),
            "provider": self.name,
            "is_active": self.is_active,
        }


class LocalOfflineSTTProvider(_BaseActiveSTTProvider):
    """Local `127.0.0.1:9890` SenseVoice / Faster-Whisper WAV HTTP adapter using `aiohttp` + stdlib VAD.

    Uses pure in-memory WAV wrapping + `array('h')` & `math.sumprod` 16-bit PCM RMS segmentation.
    ZERO temporary audio files are ever written to disk and loopback traffic strictly bypasses proxies.
    """

    name = "local_offline"

    def __init__(
        self,
        config: ConfigStore | Mapping[str, Any],
        *,
        http_session: Any | None = None,
        energy_threshold: float | None = None,
        silence_duration_ms: int | None = None,
        max_segment_sec: float | None = None,
    ) -> None:
        super().__init__()
        self.config = config
        self._http_session = http_session
        self._energy_threshold_override = (
            float(energy_threshold) if energy_threshold is not None else None
        )
        self._silence_duration_ms_override = (
            int(silence_duration_ms) if silence_duration_ms is not None else None
        )
        self._max_segment_sec_override = (
            float(max_segment_sec) if max_segment_sec is not None else None
        )

        self._pre_roll: deque[bytes] = deque(maxlen=3)
        self._segment_buf = bytearray()
        self._in_speech = False
        self._silence_ms = 0.0

    def _effective_vad_params(self) -> tuple[float, float, float]:
        cfg = get_stt_config(self.config).get("local_offline") or {}
        thresh = (
            self._energy_threshold_override
            if self._energy_threshold_override is not None
            else float(cfg.get("energy_threshold", 420.0))
        )
        if 0.0 < thresh < 1.0:
            thresh *= 32768.0
        silence_ms = (
            float(self._silence_duration_ms_override)
            if self._silence_duration_ms_override is not None
            else float(cfg.get("silence_duration_ms", 650))
        )
        max_sec = (
            self._max_segment_sec_override
            if self._max_segment_sec_override is not None
            else float(cfg.get("max_segment_sec", 18.0))
        )
        return max(1.0, thresh), max(50.0, silence_ms), max(1.0, max_sec)

    async def start_session(self, *, mode: str = "auto", sample_rate: int = 16000) -> None:
        self._mode = mode
        self._sample_rate = max(8000, int(sample_rate))
        self._pre_roll.clear()
        self._segment_buf.clear()
        self._in_speech = False
        self._silence_ms = 0.0
        self._active = True
        await self._emit_status("listening", f"本地离线识别就绪（{mode}）")

    async def push_pcm(self, pcm_bytes: bytes) -> None:
        if not self._active or not pcm_bytes:
            return
        usable = pcm_bytes[: len(pcm_bytes) - (len(pcm_bytes) % 2)]
        if not usable:
            return
        if self._mode == "ptt":
            self._segment_buf.extend(usable)
            return

        energy_threshold, silence_duration_ms, max_segment_sec = self._effective_vad_params()
        rms = pcm16_rms(usable)
        is_voiced = rms >= energy_threshold
        chunk_ms = (len(usable) / 2.0) * 1000.0 / float(self._sample_rate)

        if not self._in_speech:
            if is_voiced:
                self._in_speech = True
                self._silence_ms = 0.0
                for pre in self._pre_roll:
                    self._segment_buf.extend(pre)
                self._pre_roll.clear()
                self._segment_buf.extend(usable)
            else:
                self._pre_roll.append(usable)
            return

        self._segment_buf.extend(usable)
        max_bytes = int(max_segment_sec * self._sample_rate * 2)
        if max_bytes > 0 and len(self._segment_buf) >= max_bytes:
            await self._flush_segment()
            return

        if is_voiced:
            self._silence_ms = 0.0
        else:
            self._silence_ms += chunk_ms
            if self._silence_ms >= silence_duration_ms:
                await self._flush_segment()

    async def finish_utterance(self) -> None:
        if not self._active:
            return
        if self._segment_buf:
            await self._flush_segment()

    @staticmethod
    def _extract_asr_text(payload: Any) -> str:
        if not isinstance(payload, Mapping):
            return ""
        raw_text = payload.get("text")
        if isinstance(raw_text, str) and raw_text.strip():
            return _SENSEVOICE_TAG_RE.sub("", raw_text).strip()
        res = payload.get("result")
        if isinstance(res, str) and res.strip():
            return _SENSEVOICE_TAG_RE.sub("", res).strip()
        if isinstance(res, list):
            parts = [
                str(item.get("text") or "").strip()
                for item in res
                if isinstance(item, Mapping) and str(item.get("text") or "").strip()
            ]
            if parts:
                return _SENSEVOICE_TAG_RE.sub("", " ".join(parts)).strip()
        return ""

    async def _flush_segment(self) -> None:
        raw_pcm = bytes(self._segment_buf)
        self._segment_buf.clear()
        self._pre_roll.clear()
        self._in_speech = False
        self._silence_ms = 0.0
        if len(raw_pcm) < 640:  # < 20ms at 16kHz ignored
            return

        wav_bytes = _pcm16_to_wav_bytes(raw_pcm, sample_rate=self._sample_rate)
        cfg = get_stt_config(self.config).get("local_offline") or {}
        base_url = str(cfg.get("base_url") or "http://127.0.0.1:9890").strip().rstrip("/")
        endpoint = str(cfg.get("endpoint") or "/api/v1/asr").strip()
        if not endpoint.startswith("/"):
            endpoint = f"/{endpoint}"
        url = f"{base_url}{endpoint}"
        model = str(cfg.get("model") or "sensevoice-small").strip()
        language = str(cfg.get("language") or "auto").strip()

        form = aiohttp.FormData()
        form.add_field(
            "file",
            wav_bytes,
            filename="audio.wav",
            content_type="audio/wav",
        )
        form.add_field("model", model)
        if language and language != "auto":
            form.add_field("language", language)

        local = is_local_or_lan_url(url)
        proxy = None if local else resolve_stt_proxy_url(self.config, url)

        await self._emit_status("recognizing", "本地识别转写中…")
        owned_session: aiohttp.ClientSession | None = None
        req_ctx: Any = None
        entered = False
        try:
            session = self._http_session
            if session is None:
                owned_session = aiohttp.ClientSession(
                    timeout=aiohttp.ClientTimeout(total=15.0),
                    trust_env=False,
                )
                session = owned_session

            req_ctx = session.post(url, data=form, proxy=proxy)
            resp, entered = await _enter_or_await_response(req_ctx)
            status = int(getattr(resp, "status", getattr(resp, "status_code", 200)))
            if status >= 400:
                await self._emit_status("error", f"本地离线识别 HTTP {status}")
                return

            json_call = resp.json()
            payload = await json_call if asyncio.iscoroutine(json_call) else json_call
            text = self._extract_asr_text(payload)
            if text:
                await self._emit_transcript(text, True)
            await self._emit_status("listening", "本地离线识别监听中")
        except Exception as exc:
            logger.warning("Local offline STT request failed: %s", exc)
            await self._emit_status("error", f"本地离线识别请求失败：{exc}")
        finally:
            if entered and req_ctx is not None:
                try:
                    await req_ctx.__aexit__(None, None, None)
                except Exception:
                    pass
            if owned_session is not None and not owned_session.closed:
                await owned_session.close()

    async def stop_session(self) -> None:
        self._active = False
        self._pre_roll.clear()
        self._segment_buf.clear()
        self._in_speech = False
        self._silence_ms = 0.0

    def health_status(self) -> dict[str, Any]:
        return {
            "enabled": bool(get_stt_config(self.config).get("enabled", False)),
            "provider": self.name,
            "is_active": self.is_active,
        }
