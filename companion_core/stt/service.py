# -*- coding: utf-8 -*-
"""Runtime STT manager bridging `aiohttp.web` `/ws/audio`, SemanticEchoGuard, providers & TurnTaking."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping
import logging
from typing import Any, Protocol, runtime_checkable

from companion_core.config import ConfigStore
from companion_core.stt.base import (
    DisabledSTTProvider,
    STTProvider,
    get_stt_config,
    mask_stt_config,
)
from companion_core.stt.echo_guard import SemanticEchoGuard, strip_inline_voice_tags
from companion_core.stt.providers import (
    BailianRealtimeSTTProvider,
    LocalOfflineSTTProvider,
    SonioxRealtimeSTTProvider,
)
from companion_core.stt.turn_taking import TurnTakingController

logger = logging.getLogger("sophie.stt.service")

LaunchChatFn = Callable[[str, int], Awaitable[None]]
InterruptBrainFn = Callable[[str], Awaitable[None] | None]


@runtime_checkable
class AudioWSClient(Protocol):
    """Protocol satisfied by `aiohttp.web.WebSocketResponse` and unit-test fake clients."""

    async def send_json(self, data: Any) -> Any: ...


class STTManager:
    """Owns active STT provider, `/ws/audio` sockets, `SemanticEchoGuard` & `TurnTakingController`."""

    def __init__(
        self,
        config: ConfigStore | Mapping[str, Any],
        *,
        echo_guard: SemanticEchoGuard | None = None,
        turn_taking: TurnTakingController | None = None,
        provider_override: STTProvider | None = None,
        launch_chat: LaunchChatFn | None = None,
        interrupt_brain: InterruptBrainFn | None = None,
    ) -> None:
        self.config = config
        self.echo_guard = echo_guard or SemanticEchoGuard()
        self.turn_taking = turn_taking or TurnTakingController()
        self._provider_override = provider_override
        self._launch_chat = launch_chat
        self._interrupt_brain = interrupt_brain

        self.connections: set[AudioWSClient] = set()
        self._send_lock = asyncio.Lock()
        self._companion_mode: str = "idle"
        self._brain_busy_state: str = "idle"  # "idle" | "generating" | "speaking"

        stt_cfg = get_stt_config(config)
        self._session_mode: str = str(stt_cfg.get("mode") or "ptt")
        self._state: str = "idle" if bool(stt_cfg.get("enabled", False)) else "disabled"
        self._detail: str = ""
        self._paused_reason: str = ""
        self._ptt_holding: bool = False
        self._ptt_segments: list[str] = []
        self._ptt_latest_partial: str = ""

        self.provider: STTProvider = self._build_provider()
        self._wire_provider(self.provider)
        self.turn_taking.set_callbacks(broadcast_interrupt=self._handle_turn_interrupt_broadcast)

    @property
    def companion_mode(self) -> str:
        return self._companion_mode

    @property
    def brain_busy_state(self) -> str:
        return self._brain_busy_state

    def register_client(self, ws: AudioWSClient) -> None:
        self.connections.add(ws)

    def unregister_client(self, ws: AudioWSClient) -> None:
        self.connections.discard(ws)

    def set_launch_chat(self, fn: LaunchChatFn) -> None:
        self._launch_chat = fn

    def set_interrupt_brain(self, fn: InterruptBrainFn) -> None:
        self._interrupt_brain = fn

    async def _handle_turn_interrupt_broadcast(self, payload: dict[str, Any]) -> None:
        await self.broadcast_json(payload)
        if self._interrupt_brain is not None:
            reason = str(payload.get("reason") or "stt_interrupt")
            res = self._interrupt_brain(reason)
            if asyncio.iscoroutine(res):
                await res

    def _build_provider(self) -> STTProvider:
        if self._provider_override is not None:
            return self._provider_override
        stt_cfg = get_stt_config(self.config)
        if not bool(stt_cfg.get("enabled", False)):
            return DisabledSTTProvider()
        name = str(stt_cfg.get("provider") or "disabled").strip().lower()
        if name == "bailian":
            return BailianRealtimeSTTProvider(self.config)
        if name == "soniox":
            return SonioxRealtimeSTTProvider(self.config)
        if name == "local_offline":
            return LocalOfflineSTTProvider(self.config)
        return DisabledSTTProvider()

    def _wire_provider(self, provider: STTProvider) -> None:
        provider.on_transcript(self._on_provider_transcript)
        provider.on_status(self._on_provider_status)

    async def reload_from_config(self) -> None:
        """Hot-switch provider after STT settings update."""
        await self.provider.stop_session()
        stt_cfg = get_stt_config(self.config)
        self._session_mode = str(stt_cfg.get("mode") or "ptt")
        self.provider = self._build_provider()
        self._wire_provider(self.provider)
        if not bool(stt_cfg.get("enabled", False)):
            self._state = "disabled"
            self._detail = "语音听写已关闭"
        else:
            self._state = "idle"
            self._detail = f"已切换至 {self.provider.name}"
        await self._broadcast_status()

    async def broadcast_json(self, payload: dict[str, Any]) -> None:
        stale: list[AudioWSClient] = []
        async with self._send_lock:
            targets = list(self.connections)
            for ws in targets:
                try:
                    await ws.send_json(payload)
                except Exception:
                    stale.append(ws)
            for ws in stale:
                self.connections.discard(ws)

    async def _broadcast_status(self) -> None:
        await self.broadcast_json(
            {
                "type": "stt.status",
                "state": self._state,
                "provider": self.provider.name,
                "mode": self._session_mode,
                "detail": self._detail,
            }
        )

    async def _on_provider_status(self, state: str, detail: str) -> None:
        self._state = state
        self._detail = detail
        await self._broadcast_status()

    def on_brain_state_changed(
        self,
        status: str,
        *,
        active_utterance_id: str | None = None,
        spoken_utterance_ids: list[str] | None = None,
        now_ts: float | None = None,
    ) -> None:
        """Hook for Sophie brain's 3 busy states (`generating` / `speaking` / `idle`)."""
        norm = (status or "idle").strip().lower()
        if norm not in ("generating", "speaking", "idle"):
            norm = "idle"
        self._brain_busy_state = norm
        if norm == "speaking":
            self.echo_guard.update_playback_state(
                playing=True,
                active_utterance_id=active_utterance_id,
                spoken_utterance_ids=spoken_utterance_ids,
                now_ts=now_ts,
            )
            self.turn_taking.update_playback_state(
                playing=True,
                active_utterance_id=active_utterance_id,
                spoken_utterance_ids=spoken_utterance_ids,
            )
        elif norm == "idle":
            self.echo_guard.update_playback_state(
                playing=False,
                active_utterance_id=None,
                spoken_utterance_ids=spoken_utterance_ids,
                now_ts=now_ts,
            )
            self.turn_taking.update_playback_state(
                playing=False,
                active_utterance_id=None,
                spoken_utterance_ids=spoken_utterance_ids,
            )

    def register_assistant_speech(
        self,
        text: str,
        *,
        spoken_text: str | None = None,
        utterance_id: str | None = None,
        chunk_id: str | None = None,
        epoch: int | None = None,
        channel: str | None = None,
        now_ts: float | None = None,
    ) -> None:
        """Register Sophie's Chinese bubble subtitle + `[ja:...]` voice line for anti-echo & truncation."""
        self.echo_guard.record_assistant_line(
            text,
            spoken_text=spoken_text,
            utterance_id=utterance_id,
            now_ts=now_ts,
        )
        if epoch is not None and utterance_id:
            self.turn_taking.record_emitted_chunk(
                epoch,
                utterance_id,
                strip_inline_voice_tags(text),
                chunk_id=chunk_id,
                channel=channel,
            )

    async def _on_provider_transcript(self, text: str, is_final: bool) -> None:
        if self.echo_guard.should_drop_as_echo(text, mode=self._session_mode):
            logger.debug("Dropped loudspeaker self-echo transcript: %r", text)
            return

        if self._session_mode == "ptt" and self._ptt_holding:
            if is_final:
                self._ptt_segments.append(text)
                self._ptt_latest_partial = ""
                preview = " ".join(self._ptt_segments).strip()
            else:
                self._ptt_latest_partial = text
                preview = " ".join([*self._ptt_segments, text]).strip()
            if preview:
                await self.broadcast_json(
                    {
                        "type": "stt.transcript",
                        "text": preview,
                        "is_final": False,
                    }
                )
            return

        await self.broadcast_json(
            {
                "type": "stt.transcript",
                "text": text,
                "is_final": is_final,
            }
        )

        if not is_final:
            if self._session_mode == "auto":
                await self.turn_taking.notify_user_speech_onset(text, reason="speech_word")
            return

        if self._launch_chat is not None:
            reason = "ptt" if self._session_mode == "ptt" else "speech_word"
            await self.turn_taking.handle_user_speech(
                text,
                reason=reason,
                launch_chat=self._launch_chat,
            )

    def _should_pause_auto(self) -> str:
        if self._companion_mode == "hibernated":
            return "休眠中已暂停听写"
        if self._companion_mode == "companion_game":
            if bool(get_stt_config(self.config).get("pause_in_companion_game", True)):
                return "陪玩模式已自动暂停常驻听写（仍可按键说话）"
        return ""

    async def on_companion_mode_changed(self, mode: str) -> None:
        """Pause/resume `auto` STT stream when entering/leaving `companion_game` or `hibernated`."""
        self._companion_mode = (mode or "idle").strip()
        if self._companion_mode == "hibernated":
            self._paused_reason = "休眠中已暂停听写"
            self._ptt_holding = False
            self._ptt_segments.clear()
            self._ptt_latest_partial = ""
            if self.provider.is_active:
                await self.provider.stop_session()
            self._state = "idle"
            self._detail = self._paused_reason
            await self._broadcast_status()
            return

        if self._companion_mode == "companion_game" and self._session_mode == "auto":
            reason = self._should_pause_auto()
            if reason:
                self._paused_reason = reason
                if self.provider.is_active:
                    await self.provider.stop_session()
                self._state = "idle"
                self._detail = reason
                await self._broadcast_status()
                return

        if self._paused_reason:
            self._paused_reason = ""
            if bool(get_stt_config(self.config).get("enabled", False)):
                self._state = "idle"
                self._detail = "已恢复听写就绪"
                await self._broadcast_status()

    on_assistant_mode_changed = on_companion_mode_changed

    async def handle_control_frame(self, data: Mapping[str, Any]) -> None:
        msg_type = str(data.get("type") or "").strip()
        if msg_type == "audio.session_start":
            stt_cfg = get_stt_config(self.config)
            default_mode = str(stt_cfg.get("mode") or "ptt").strip().lower()
            mode = str(data.get("mode") or default_mode).strip().lower()
            if mode not in ("auto", "ptt"):
                mode = "ptt"
            sample_rate = int(data.get("sample_rate", 16000))

            if self._companion_mode == "hibernated":
                self._session_mode = mode
                self._state = "idle"
                self._detail = "休眠中已暂停听写"
                await self._broadcast_status()
                return
            if mode == "auto" and self._should_pause_auto():
                self._session_mode = mode
                self._state = "idle"
                self._detail = self._should_pause_auto()
                await self._broadcast_status()
                return
            if not bool(stt_cfg.get("enabled", False)):
                self._session_mode = mode
                self._state = "disabled"
                self._detail = "请先在设置中启用语音听写"
                await self._broadcast_status()
                return

            self._session_mode = mode
            if mode == "ptt":
                self._ptt_holding = True
                self._ptt_segments.clear()
                self._ptt_latest_partial = ""
                if (
                    self.echo_guard.playing
                    or self.turn_taking.assistant_playing
                    or self._brain_busy_state == "speaking"
                    or self.turn_taking.active is not None
                ):
                    await self.turn_taking.interrupt_active(reason="ptt", commit_spoken=True)
            else:
                self._ptt_holding = False
                self._ptt_segments.clear()
                self._ptt_latest_partial = ""
            await self.provider.start_session(mode=mode, sample_rate=sample_rate)
            return

        if msg_type == "audio.ptt_end":
            await self.provider.finish_utterance()
            was_holding = self._ptt_holding
            self._ptt_holding = False
            parts = list(self._ptt_segments)
            if self._ptt_latest_partial.strip():
                parts.append(self._ptt_latest_partial.strip())
            self._ptt_segments.clear()
            self._ptt_latest_partial = ""
            await self.provider.stop_session()

            full_text = " ".join(parts).strip()
            if full_text:
                await self.broadcast_json(
                    {
                        "type": "stt.transcript",
                        "text": full_text,
                        "is_final": True,
                    }
                )
                self._state = "idle"
                self._detail = "按键语音已发送"
                await self._broadcast_status()
                if self._launch_chat is not None:
                    await self.turn_taking.handle_user_speech(
                        full_text,
                        reason="ptt",
                        launch_chat=self._launch_chat,
                    )
            elif was_holding:
                self._state = "idle"
                self._detail = "已结束按键倾听"
                await self._broadcast_status()
            return

        if msg_type == "audio.session_stop":
            self._ptt_holding = False
            self._ptt_segments.clear()
            self._ptt_latest_partial = ""
            await self.provider.stop_session()
            self._state = (
                "idle" if bool(get_stt_config(self.config).get("enabled", False)) else "disabled"
            )
            self._detail = "听写已停止"
            await self._broadcast_status()
            return

        if msg_type == "audio.playback_state":
            playing = bool(data.get("playing", False))
            active_id = data.get("active_utterance_id")
            spoken_ids = data.get("spoken_utterance_ids") or []
            clean_spoken_ids = spoken_ids if isinstance(spoken_ids, list) else []
            self._brain_busy_state = "speaking" if playing else (
                "idle" if self._brain_busy_state == "speaking" else self._brain_busy_state
            )
            self.echo_guard.update_playback_state(
                playing=playing,
                active_utterance_id=str(active_id) if active_id else None,
                spoken_utterance_ids=clean_spoken_ids,
            )
            self.turn_taking.update_playback_state(
                playing=playing,
                active_utterance_id=str(active_id) if active_id else None,
                spoken_utterance_ids=clean_spoken_ids,
            )

    async def handle_pcm_frame(self, pcm_bytes: bytes) -> None:
        if not self.provider.is_active:
            return
        await self.provider.push_pcm(pcm_bytes)

    async def stop(self) -> None:
        self._ptt_holding = False
        self._ptt_segments.clear()
        self._ptt_latest_partial = ""
        await self.provider.stop_session()

    def masked_config(self) -> dict[str, Any]:
        return mask_stt_config(get_stt_config(self.config))

    def health_status(self) -> dict[str, Any]:
        stt_cfg = get_stt_config(self.config)
        return {
            "enabled": bool(stt_cfg.get("enabled", False)),
            "provider": self.provider.name,
            "mode": self._session_mode,
            "companion_mode": self._companion_mode,
            "brain_busy_state": self._brain_busy_state,
            "state": self._state,
            "is_active": self.provider.is_active,
            "turn_epoch": self.turn_taking.turn_epoch,
            "audio_clients": len(self.connections),
        }
