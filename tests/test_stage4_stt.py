# -*- coding: utf-8 -*-
"""Offline deterministic unit tests for Stage 4 Module 05 3-channel STT architecture (`aiohttp` + stdlib)."""

from __future__ import annotations

from array import array
import asyncio
from dataclasses import dataclass
import io
import json
import math
import os
from pathlib import Path
import sys
import tempfile
from typing import Any
import unittest
from unittest import mock
import wave

import aiohttp

_PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from companion_core.config import ConfigStore, dump_toml_document
from companion_core.stt import (
    AudioWSClient,
    BAILIAN_WS_ENDPOINTS,
    BailianRealtimeSTTProvider,
    DEFAULT_STT_CONFIG,
    DisabledSTTProvider,
    LocalOfflineSTTProvider,
    SONIOX_WS_ENDPOINT,
    SOPHIE_HOTWORDS,
    STTManager,
    STTProvider,
    SemanticEchoGuard,
    SonioxRealtimeSTTProvider,
    TurnTakingController,
    build_bailian_parameters,
    build_bailian_vocabulary,
    get_stt_config,
    mask_stt_config,
    pcm16_rms,
    probe_bailian_region,
    resolve_stt_api_key,
    resolve_stt_proxy_url,
)


def _make_sine_pcm16(
    *,
    amplitude: int = 4000,
    freq_hz: float = 440.0,
    duration_ms: int = 100,
    sample_rate: int = 16000,
) -> bytes:
    num_samples = int(sample_rate * (duration_ms / 1000.0))
    samples = array(
        "h",
        (
            int(amplitude * math.sin(2.0 * math.pi * freq_hz * (idx / sample_rate)))
            for idx in range(num_samples)
        ),
    )
    if sys.byteorder != "little":
        samples.byteswap()
    return samples.tobytes()


class _FakeServerAudioWS:
    """Fake `aiohttp.web.WebSocketResponse` satisfying `AudioWSClient` protocol."""

    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []

    async def send_json(self, data: Any) -> None:
        self.sent.append(dict(data))


class _ControllableSTTProvider(STTProvider):
    """In-memory controllable STT provider for manager, PTT, and game-mode tests."""

    name = "fake_stt"

    def __init__(self) -> None:
        self._active = False
        self.mode = "ptt"
        self.sample_rate = 16000
        self.start_count = 0
        self.stop_count = 0
        self.finish_count = 0
        self.pushed_pcm: list[bytes] = []
        self._transcript_cbs: list[Any] = []
        self._status_cbs: list[Any] = []
        self._wake_cbs: list[Any] = []
        self.flush_on_finish: tuple[str, bool] | None = None

    @property
    def is_active(self) -> bool:
        return self._active

    async def start_listening(self) -> None:
        await self.start_session(mode="auto", sample_rate=16000)

    async def stop_listening(self) -> None:
        await self.stop_session()

    def on_wake_word(self, callback: Any) -> None:
        self._wake_cbs.append(callback)

    def on_transcript(self, callback: Any) -> None:
        self._transcript_cbs.append(callback)

    def on_status(self, callback: Any) -> None:
        self._status_cbs.append(callback)

    async def start_session(self, *, mode: str = "auto", sample_rate: int = 16000) -> None:
        self._active = True
        self.mode = mode
        self.sample_rate = sample_rate
        self.start_count += 1
        for cb in list(self._status_cbs):
            res = cb("listening", f"fake({mode})")
            if asyncio.iscoroutine(res):
                await res

    async def push_pcm(self, pcm_bytes: bytes) -> None:
        if self._active:
            self.pushed_pcm.append(pcm_bytes)

    async def finish_utterance(self) -> None:
        self.finish_count += 1
        if self.flush_on_finish is not None:
            txt, is_final = self.flush_on_finish
            self.flush_on_finish = None
            await self.emit_transcript(txt, is_final)

    async def stop_session(self) -> None:
        if self._active:
            self.stop_count += 1
        self._active = False

    async def emit_transcript(self, text: str, is_final: bool) -> None:
        for cb in list(self._transcript_cbs):
            res = cb(text, is_final)
            if asyncio.iscoroutine(res):
                await res


@dataclass
class _FakeAiohttpWSMessage:
    type: aiohttp.WSMsgType
    data: Any


class _FakeAiohttpUpstreamWS:
    """Simulates `aiohttp.ClientWebSocketResponse` (`send_str`, `send_bytes`, `WSMessage` iteration)."""

    def __init__(self, *, on_send_str: Any = None) -> None:
        self.sent_texts: list[str] = []
        self.sent_binaries: list[bytes] = []
        self.closed = False
        self._queue: asyncio.Queue[_FakeAiohttpWSMessage] = asyncio.Queue()
        self._on_send_str = on_send_str

    def push_server_json(self, payload: dict[str, Any]) -> None:
        self._queue.put_nowait(
            _FakeAiohttpWSMessage(
                type=aiohttp.WSMsgType.TEXT,
                data=json.dumps(payload, ensure_ascii=False),
            )
        )

    def push_server_close(self) -> None:
        self._queue.put_nowait(
            _FakeAiohttpWSMessage(type=aiohttp.WSMsgType.CLOSED, data=None)
        )

    async def send_str(self, text: str) -> None:
        self.sent_texts.append(text)
        if self._on_send_str is not None:
            self._on_send_str(self, text)

    async def send_bytes(self, data: bytes) -> None:
        self.sent_binaries.append(bytes(data))

    async def close(self) -> None:
        if not self.closed:
            self.closed = True
            self.push_server_close()

    def __aiter__(self) -> _FakeAiohttpUpstreamWS:
        return self

    async def __anext__(self) -> _FakeAiohttpWSMessage:
        msg = await self._queue.get()
        if msg.type in (
            aiohttp.WSMsgType.CLOSE,
            aiohttp.WSMsgType.CLOSING,
            aiohttp.WSMsgType.CLOSED,
        ):
            raise StopAsyncIteration
        return msg


class _FakeHTTPResponseCtx:
    def __init__(self, status: int, payload: dict[str, Any]) -> None:
        self.status = status
        self._payload = payload

    async def __aenter__(self) -> _FakeHTTPResponseCtx:
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        return None

    async def json(self) -> dict[str, Any]:
        return dict(self._payload)


class _BufMultipartSink:
    def __init__(self) -> None:
        self.buf = bytearray()

    async def write(self, chunk: bytes) -> None:
        self.buf.extend(chunk)


class _FakeAiohttpSession:
    def __init__(
        self,
        *,
        post_payload: dict[str, Any] | None = None,
        post_status: int = 200,
        get_delays_sec: dict[str, float] | None = None,
    ) -> None:
        self.posts: list[dict[str, Any]] = []
        self.gets: list[dict[str, Any]] = []
        self._post_payload = post_payload or {"text": "苏菲今天想调合海胆袋"}
        self._post_status = post_status
        self._get_delays = get_delays_sec or {}

    def post(self, url: str, *, data: Any = None, proxy: str | None = None) -> _FakeHTTPResponseCtx:
        self.posts.append({"url": url, "data": data, "proxy": proxy})
        return _FakeHTTPResponseCtx(self._post_status, self._post_payload)

    def get(self, url: str, *, proxy: str | None = None) -> Any:
        delay = float(self._get_delays.get(url, 0.0))
        self.gets.append({"url": url, "proxy": proxy})

        class _DelayedGetCtx:
            async def __aenter__(self_inner) -> _FakeHTTPResponseCtx:
                if delay > 0:
                    await asyncio.sleep(delay)
                return _FakeHTTPResponseCtx(200, {"ok": True})

            async def __aexit__(self_inner, exc_type: Any, exc: Any, tb: Any) -> None:
                return None

        return _DelayedGetCtx()


class TestStage4SophieSTT(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self._tmpdir.name)

    def tearDown(self) -> None:
        self._tmpdir.cleanup()

    def _build_config_store(self, override_data: dict[str, Any]) -> ConfigStore:
        example_toml = self.tmp_path / "settings.example.toml"
        user_toml = self.tmp_path / "settings.toml"
        example_toml.write_text(
            dump_toml_document({"app": {"locale": "zh-CN"}}),
            encoding="utf-8",
        )
        user_toml.write_text(
            dump_toml_document(override_data),
            encoding="utf-8",
        )
        return ConfigStore(example_path=example_toml, user_path=user_toml)

    async def test_01_config_merge_default_ptt_env_fallback_and_secret_masking(self) -> None:
        bailian_secret = "sk-bailian-9876543210abcdef"
        soniox_short_secret = "snx12345"
        store = self._build_config_store(
            {
                "stt": {
                    "enabled": True,
                    "bailian": {"api_key": bailian_secret},
                }
            }
        )
        with mock.patch.dict(
            os.environ,
            {"SONIOX_API_KEY": soniox_short_secret, "DASHSCOPE_API_KEY": "env-ignored-when-explicit"},
            clear=False,
        ):
            cfg = get_stt_config(store)
            self.assertEqual(DEFAULT_STT_CONFIG["mode"], "ptt")
            self.assertEqual(cfg["mode"], "ptt")
            self.assertEqual(cfg["ptt_hotkey"], "Mouse4")
            self.assertTrue(cfg["pause_in_companion_game"])
            self.assertEqual(cfg["bailian"]["api_key"], bailian_secret)
            self.assertEqual(cfg["soniox"]["api_key"], soniox_short_secret)
            self.assertEqual(cfg["local_offline"]["endpoint"], "/api/v1/asr")
            self.assertEqual(cfg["local_offline"]["energy_threshold"], 420.0)
            self.assertEqual(cfg["local_offline"]["silence_duration_ms"], 650)

            masked = mask_stt_config(cfg)
            dumped = json.dumps(masked, ensure_ascii=False)
            self.assertNotIn(bailian_secret, dumped)
            self.assertNotIn("9876543210ab", dumped)
            self.assertNotIn(soniox_short_secret, dumped)
            self.assertEqual(masked["bailian"]["api_key"], "sk-b••••cdef")
            self.assertTrue(masked["bailian"]["has_api_key"])
            self.assertEqual(masked["soniox"]["api_key"], "••••••••")
            self.assertTrue(masked["soniox"]["has_api_key"])

        with mock.patch.dict(
            os.environ,
            {"DASHSCOPE_API_KEY": "sk-env-dashscope-key-2027"},
            clear=False,
        ):
            empty_store = self._build_config_store({})
            self.assertEqual(
                resolve_stt_api_key(empty_store, "bailian"),
                "sk-env-dashscope-key-2027",
            )

    async def test_02_proxy_routing_loopback_lan_bypass_and_public_fallback(self) -> None:
        cfg_data = {
            "stt": {"proxy_url": "http://127.0.0.1:7890"},
            "tts": {"proxy_url": "http://127.0.0.1:7891"},
        }
        with mock.patch("urllib.request.getproxies", return_value={"https": "http://127.0.0.1:10809"}):
            for local_url in (
                "http://127.0.0.1:9890/api/v1/asr",
                "http://localhost:9890/api/v1/asr",
                "http://192.168.1.50:9890/api/v1/asr",
                "http://10.0.0.8:9890/api/v1/asr",
            ):
                self.assertIsNone(
                    resolve_stt_proxy_url(
                        cfg_data, local_url, provider_proxy_url="http://127.0.0.1:9999"
                    )
                )

            self.assertEqual(
                resolve_stt_proxy_url(cfg_data, SONIOX_WS_ENDPOINT),
                "http://127.0.0.1:7890",
            )
            self.assertEqual(
                resolve_stt_proxy_url(
                    {"tts": {"proxy_url": "http://127.0.0.1:7891"}},
                    SONIOX_WS_ENDPOINT,
                ),
                "http://127.0.0.1:7891",
            )
            self.assertEqual(
                resolve_stt_proxy_url({}, BAILIAN_WS_ENDPOINTS["singapore"]),
                "http://127.0.0.1:10809",
            )

    async def test_03_sophie_hotwords_and_bailian_parameter_builder(self) -> None:
        expected_words = {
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
        }
        self.assertTrue(expected_words.issubset(set(SOPHIE_HOTWORDS)))
        for legacy_kurisu in ("牧濑红莉栖", "Kurisu", "Amadeus", "冈部"):
            self.assertNotIn(legacy_kurisu, SOPHIE_HOTWORDS)

        vocab = build_bailian_vocabulary()
        self.assertEqual(vocab["Sophie"], 50)
        self.assertEqual(vocab["Plachta"], 50)
        self.assertEqual(vocab["苏菲·诺伊恩缪拉"], 4)
        self.assertEqual(vocab["プラフタ"], 4)

        qwen_params = build_bailian_parameters(
            model="qwen-audio-3.1-asr-flash-streaming",
            sample_rate=16000,
            hotwords_enabled=True,
        )
        self.assertEqual(qwen_params["vad_model"], "near_meeting_16k")
        self.assertIn("vocabulary", qwen_params)
        self.assertEqual(qwen_params["vocabulary"]["噗尼"], 4)

        paraformer_params = build_bailian_parameters(
            model="paraformer-realtime-v2",
            sample_rate=16000,
            hotwords_enabled=True,
        )
        self.assertNotIn("vad_model", paraformer_params)
        self.assertNotIn("vocabulary", paraformer_params)

    async def test_04_semantic_echo_guard_bilingual_zh_ja_grace_window_and_ptt_bypass(self) -> None:
        guard = SemanticEchoGuard(history_window_sec=4.0, stop_grace_sec=0.8, overlap_threshold=0.72)
        t0 = 1000.0
        guard.update_playback_state(playing=True, active_utterance_id="utt-1", now_ts=t0)
        guard.record_assistant_line(
            "[exp:happy][posture:flask][ja:こんにちは、今日も錬金釜でプニゼリーを調合しよう！]（轻笑）你好呀，今天也用炼金釜调合噗尼果冻吧！",
            utterance_id="utt-1",
            now_ts=t0,
        )

        # Active playback: drops both Chinese and Japanese speaker echoes in auto mode.
        self.assertTrue(
            guard.should_drop_as_echo("今天也用炼金釜调合噗尼果冻吧", mode="auto", now_ts=t0 + 0.2)
        )
        self.assertTrue(
            guard.should_drop_as_echo("今日も錬金釜でプニゼリーを調合しよう", mode="auto", now_ts=t0 + 0.2)
        )
        # Distinct user interruption during playback is NOT dropped.
        self.assertFalse(
            guard.should_drop_as_echo("等一下苏菲，先帮我看看天气", mode="auto", now_ts=t0 + 0.2)
        )
        # PTT mode NEVER drops even an exact repetition of Sophie's words.
        self.assertFalse(
            guard.should_drop_as_echo("今天也用炼金釜调合噗尼果冻吧", mode="ptt", now_ts=t0 + 0.2)
        )

        # Stop playback -> inside 0.8s room reverb grace period, delayed echo is still dropped.
        t_stop = t0 + 1.5
        guard.update_playback_state(playing=False, now_ts=t_stop)
        self.assertTrue(
            guard.should_drop_as_echo("プニゼリーを調合しよう", mode="auto", now_ts=t_stop + 0.65)
        )
        # After 0.8s grace expires, user repeating the phrase is allowed through.
        self.assertFalse(
            guard.should_drop_as_echo("プニゼリーを調合しよう", mode="auto", now_ts=t_stop + 0.95)
        )

    async def test_05_turn_taking_1char_cough_ignored_vs_2char_onset_interrupt(self) -> None:
        interrupts: list[dict[str, Any]] = []

        async def _on_interrupt(payload: dict[str, Any]) -> None:
            interrupts.append(payload)

        tt = TurnTakingController(broadcast_interrupt=_on_interrupt)
        epoch = tt.begin_turn("讲讲炼金术", utterance_id="u1", input_source="voice")
        never_ending = asyncio.create_task(asyncio.sleep(30.0))
        tt.attach_task(epoch, never_ending)
        tt.record_emitted_chunk(epoch, "u1", "炼金术最重要的是倾听材料的心声哦。", chunk_id="c1")
        tt.update_playback_state(playing=True, active_utterance_id="u1", spoken_utterance_ids=["c1"])

        try:
            r_punct = await tt.notify_user_speech_onset("……？！")
            self.assertEqual(r_punct["action"], "ignored")
            self.assertFalse(never_ending.cancelled())

            r_flicker = await tt.notify_user_speech_onset("嗯")
            self.assertEqual(r_flicker["action"], "ignored_short_flicker")
            self.assertFalse(never_ending.cancelled())
            self.assertEqual(len(interrupts), 0)

            r_cut = await tt.notify_user_speech_onset("等等苏菲")
            await asyncio.sleep(0)
            self.assertEqual(r_cut["action"], "interrupted_onset")
            self.assertEqual(r_cut["committed_text"], "炼金术最重要的是倾听材料的心声哦。")
            self.assertTrue(never_ending.cancelled())
            self.assertEqual(len(interrupts), 1)
            self.assertEqual(interrupts[0]["type"], "stt.interrupt")
        finally:
            if not never_ending.done():
                never_ending.cancel()

    async def test_06_turn_taking_pre_speech_supplement_merges_prompt(self) -> None:
        committed_records: list[tuple[str, str, str]] = []
        launched_chats: list[tuple[str, int]] = []

        async def _commit_mem(user_t: str, assistant_t: str, ch: str) -> None:
            committed_records.append((user_t, assistant_t, ch))

        async def _launch(text: str, ep: int) -> None:
            launched_chats.append((text, ep))

        tt = TurnTakingController(commit_memory=_commit_mem)
        ep1 = tt.begin_turn("帮我查一下调合配方", input_source="voice")
        draft_task = asyncio.create_task(asyncio.sleep(30.0))
        tt.attach_task(ep1, draft_task)

        try:
            onset = await tt.notify_user_speech_onset("还要加上炎烧")
            await asyncio.sleep(0)
            self.assertEqual(onset["action"], "supplement_hold")
            self.assertTrue(draft_task.cancelled())
            self.assertEqual(len(committed_records), 0)

            res = await tt.handle_user_speech("还要加上炎烧品质99", launch_chat=_launch)
            self.assertEqual(res["action"], "supplemented")
            self.assertEqual(res["combined_text"], "帮我查一下调合配方\n还要加上炎烧品质99")
            self.assertEqual(len(launched_chats), 1)
            self.assertEqual(launched_chats[0][0], "帮我查一下调合配方\n还要加上炎烧品质99")
        finally:
            if not draft_task.done():
                draft_task.cancel()

    async def test_07_turn_taking_post_speech_interrupt_commits_only_spoken_sentences(self) -> None:
        committed_records: list[tuple[str, str, str]] = []
        launched_chats: list[tuple[str, int]] = []

        async def _commit_mem(user_t: str, assistant_t: str, ch: str) -> None:
            committed_records.append((user_t, assistant_t, ch))

        async def _launch(text: str, ep: int) -> None:
            launched_chats.append((text, ep))

        tt = TurnTakingController(commit_memory=_commit_mem)
        ep1 = tt.begin_turn("今天去哪里采集？", utterance_id="utt-a", input_source="voice")
        gen_task = asyncio.create_task(asyncio.sleep(30.0))
        tt.attach_task(ep1, gen_task)

        tt.record_emitted_chunk(ep1, "utt-a", "我们先去忘却的苗圃采草药。", chunk_id="utt-a-0")
        tt.record_emitted_chunk(ep1, "utt-a", "顺便捡一些高品质海胆！", chunk_id="utt-a-1")
        tt.record_emitted_chunk(ep1, "utt-a", "最后再去基尔亨·贝尔买面粉。", chunk_id="utt-a-2")
        # Only first two sentences actually played out of speakers before user interrupted:
        tt.update_playback_state(
            playing=True,
            active_utterance_id="utt-a",
            spoken_utterance_ids=["utt-a-0", "utt-a-1"],
        )

        try:
            assert tt.active is not None
            self.assertEqual(
                tt.extract_spoken_text(tt.active),
                "我们先去忘却的苗圃采草药。顺便捡一些高品质海胆！",
            )
            res = await tt.handle_user_speech("不去了，直接回工房调合吧", launch_chat=_launch)
            await asyncio.sleep(0)
            self.assertEqual(res["action"], "interrupted")
            self.assertEqual(
                res["committed_text"],
                "我们先去忘却的苗圃采草药。顺便捡一些高品质海胆！",
            )
            self.assertEqual(len(committed_records), 1)
            self.assertNotIn("基尔亨·贝尔", committed_records[0][1])
            self.assertEqual(launched_chats[-1][0], "不去了，直接回工房调合吧")
        finally:
            if not gen_task.done():
                gen_task.cancel()

    async def test_08_ptt_hold_accumulates_across_pauses_interrupts_speaking_and_closes_on_end(self) -> None:
        fake_prov = _ControllableSTTProvider()
        fake_prov.flush_on_finish = ("最后一句也要带上", True)
        launched: list[tuple[str, int]] = []
        brain_interrupts: list[str] = []

        async def _launch(text: str, ep: int) -> None:
            launched.append((text, ep))

        async def _interrupt_brain(reason: str) -> None:
            brain_interrupts.append(reason)

        mgr = STTManager(
            {"stt": {"enabled": True, "mode": "ptt"}},
            provider_override=fake_prov,
            launch_chat=_launch,
            interrupt_brain=_interrupt_brain,
        )
        ws_client = _FakeServerAudioWS()
        self.assertIsInstance(ws_client, AudioWSClient)
        mgr.register_client(ws_client)

        # Sophie is currently speaking when user presses PTT button:
        mgr.on_brain_state_changed("speaking", active_utterance_id="utt-live")
        await mgr.handle_control_frame({"type": "audio.session_start", "mode": "ptt", "sample_rate": 16000})
        self.assertTrue(fake_prov.is_active)
        self.assertEqual(brain_interrupts, ["ptt"])

        # User speaks with multiple pauses while keeping PTT key held down:
        await fake_prov.emit_transcript("苏菲你好", True)
        await fake_prov.emit_transcript("我想问一下普拉芙妲", True)
        await fake_prov.emit_transcript("关于炼金釜的", False)
        self.assertEqual(len(launched), 0)

        # User releases PTT button -> flushes remaining text, closes stream, and fires launch_chat once:
        await mgr.handle_control_frame({"type": "audio.ptt_end"})
        self.assertFalse(fake_prov.is_active)
        self.assertEqual(fake_prov.finish_count, 1)
        self.assertGreaterEqual(fake_prov.stop_count, 1)
        self.assertEqual(len(launched), 1)
        self.assertEqual(
            launched[0][0],
            "苏菲你好 我想问一下普拉芙妲 最后一句也要带上",
        )
        final_transcripts = [
            m for m in ws_client.sent if m.get("type") == "stt.transcript" and m.get("is_final") is True
        ]
        self.assertEqual(len(final_transcripts), 1)

    async def test_09_companion_game_pauses_auto_but_allows_ptt_and_hibernated_blocks_all(self) -> None:
        fake_prov = _ControllableSTTProvider()
        launched: list[tuple[str, int]] = []

        async def _launch(text: str, ep: int) -> None:
            launched.append((text, ep))

        mgr = STTManager(
            {"stt": {"enabled": True, "mode": "auto", "pause_in_companion_game": True}},
            provider_override=fake_prov,
            launch_chat=_launch,
        )
        await mgr.handle_control_frame({"type": "audio.session_start", "mode": "auto"})
        self.assertTrue(fake_prov.is_active)

        # Entering `companion_game` auto-pauses background `auto` stream:
        await mgr.on_companion_mode_changed("companion_game")
        self.assertFalse(fake_prov.is_active)

        # Attempting to re-open `auto` while in `companion_game` stays paused:
        await mgr.handle_control_frame({"type": "audio.session_start", "mode": "auto"})
        self.assertFalse(fake_prov.is_active)

        # Pressing PTT hotkey in `companion_game` IS 100% allowed:
        await mgr.handle_control_frame({"type": "audio.session_start", "mode": "ptt"})
        self.assertTrue(fake_prov.is_active)
        await fake_prov.emit_transcript("苏菲看我打过了这个噗尼王", True)
        await mgr.handle_control_frame({"type": "audio.ptt_end"})
        self.assertFalse(fake_prov.is_active)
        self.assertEqual(len(launched), 1)
        self.assertEqual(launched[0][0], "苏菲看我打过了这个噗尼王")

        # Entering `hibernated` via legacy alias blocks even PTT:
        await mgr.on_assistant_mode_changed("hibernated")
        await mgr.handle_control_frame({"type": "audio.session_start", "mode": "ptt"})
        self.assertFalse(fake_prov.is_active)

        # Leaving back to `idle` restores readiness:
        await mgr.on_companion_mode_changed("idle")
        self.assertEqual(mgr.health_status()["companion_mode"], "idle")

    async def test_10_brain_three_state_hook_and_register_assistant_speech(self) -> None:
        fake_prov = _ControllableSTTProvider()
        mgr = STTManager(
            {"stt": {"enabled": True, "mode": "auto"}},
            provider_override=fake_prov,
        )
        ep = mgr.turn_taking.begin_turn("苏菲你在干嘛", utterance_id="u-brain")
        mgr.on_brain_state_changed("generating", active_utterance_id="u-brain", now_ts=2000.0)
        self.assertEqual(mgr.brain_busy_state, "generating")
        self.assertFalse(mgr.echo_guard.playing)

        mgr.register_assistant_speech(
            "[exp:wink][ja:調合のレシピを読んでいるよ！]我正在看调合配方书哦！",
            utterance_id="u-brain",
            chunk_id="u-brain-0",
            epoch=ep,
            now_ts=2000.1,
        )
        mgr.on_brain_state_changed(
            "speaking",
            active_utterance_id="u-brain",
            spoken_utterance_ids=["u-brain-0"],
            now_ts=2000.1,
        )
        self.assertTrue(mgr.echo_guard.playing)
        self.assertTrue(
            mgr.echo_guard.should_drop_as_echo("調合のレシピを読んでいるよ", mode="auto", now_ts=2000.2)
        )
        assert mgr.turn_taking.active is not None
        self.assertEqual(
            mgr.turn_taking.extract_spoken_text(mgr.turn_taking.active),
            "我正在看调合配方书哦！",
        )

        mgr.on_brain_state_changed("idle", now_ts=2002.0)
        self.assertFalse(mgr.echo_guard.playing)

    async def test_11_bailian_provider_offline_protocol_and_region_auto_fallback(self) -> None:
        connected_urls: list[str] = []
        created_sockets: list[_FakeAiohttpUpstreamWS] = []

        def _handle_client_text(ws: _FakeAiohttpUpstreamWS, raw: str, url: str) -> None:
            frame = json.loads(raw)
            action = (frame.get("header") or {}).get("action")
            task_id = (frame.get("header") or {}).get("task_id")
            if action == "run-task":
                if url == BAILIAN_WS_ENDPOINTS["beijing"]:
                    ws.push_server_json(
                        {
                            "header": {
                                "event": "task-failed",
                                "task_id": task_id,
                                "error_code": "InvalidApiKey",
                                "error_message": "Region key mismatch",
                            }
                        }
                    )
                else:
                    ws.push_server_json({"header": {"event": "task-started", "task_id": task_id}})
            elif action == "finish-task":
                ws.push_server_json(
                    {
                        "header": {"event": "result-generated", "task_id": task_id},
                        "payload": {
                            "output": {
                                "sentence": {
                                    "text": "苏菲帮我调合炎烧",
                                    "sentence_end": True,
                                }
                            }
                        },
                    }
                )
                ws.push_server_json({"header": {"event": "task-finished", "task_id": task_id}})

        async def _fake_connector(url: str, headers: dict[str, str]) -> _FakeAiohttpUpstreamWS:
            self.assertEqual(headers.get("Authorization"), "Bearer sk-test-intl-key")
            connected_urls.append(url)
            sock = _FakeAiohttpUpstreamWS(
                on_send_str=lambda s, txt: _handle_client_text(s, txt, url)
            )
            created_sockets.append(sock)
            return sock

        transcripts: list[tuple[str, bool]] = []
        provider = BailianRealtimeSTTProvider(
            {
                "stt": {
                    "enabled": True,
                    "bailian": {
                        "api_key": "sk-test-intl-key",
                        "region": "auto",
                        "model": "qwen-audio-3.1-asr-flash-streaming",
                    },
                }
            },
            ws_connector=_fake_connector,
            keepalive_interval_sec=5.0,
        )
        provider.on_transcript(lambda t, fin: transcripts.append((t, fin)))

        await provider.start_session(mode="ptt", sample_rate=16000)
        self.assertTrue(provider.is_active)
        self.assertEqual(provider.detected_region, "singapore")
        self.assertEqual(
            connected_urls,
            [BAILIAN_WS_ENDPOINTS["beijing"], BAILIAN_WS_ENDPOINTS["singapore"]],
        )

        active_sock = created_sockets[-1]
        run_frame = json.loads(active_sock.sent_texts[0])
        self.assertEqual(run_frame["header"]["action"], "run-task")
        self.assertIn("苏菲", run_frame["payload"]["parameters"]["vocabulary"])

        pcm_chunk = _make_sine_pcm16(duration_ms=100)
        await provider.push_pcm(pcm_chunk)
        self.assertEqual(active_sock.sent_binaries, [pcm_chunk])

        await provider.finish_utterance()
        await provider.stop_session()
        self.assertFalse(provider.is_active)
        self.assertEqual(transcripts, [("苏菲帮我调合炎烧", True)])

    async def test_12_soniox_provider_offline_token_accumulation_and_end_settlement(self) -> None:
        captured_proxy: list[str] = []
        sockets: list[_FakeAiohttpUpstreamWS] = []

        def _on_soniox_send(ws: _FakeAiohttpUpstreamWS, raw: str) -> None:
            if not raw:
                return
            payload = json.loads(raw)
            if "api_key" in payload:
                ws.push_server_json(
                    {
                        "tokens": [
                            {"text": "普拉芙妲", "is_final": True},
                            {"text": "在吗", "is_final": False},
                        ]
                    }
                )
            elif payload.get("type") == "finalize":
                ws.push_server_json(
                    {
                        "tokens": [
                            {"text": "在炼金工房吗", "is_final": True},
                            {"text": "<end>", "is_final": True},
                        ]
                    }
                )

        async def _fake_soniox_connect(url: str, *, proxy_url: str = "") -> _FakeAiohttpUpstreamWS:
            self.assertEqual(url, SONIOX_WS_ENDPOINT)
            captured_proxy.append(proxy_url)
            sock = _FakeAiohttpUpstreamWS(on_send_str=_on_soniox_send)
            sockets.append(sock)
            return sock

        transcripts: list[tuple[str, bool]] = []
        provider = SonioxRealtimeSTTProvider(
            {
                "stt": {
                    "enabled": True,
                    "proxy_url": "http://127.0.0.1:7890",
                    "soniox": {"api_key": "snx-test-key", "model": "stt-rt-v6"},
                }
            },
            ws_connector=_fake_soniox_connect,
        )
        provider.on_transcript(lambda t, fin: transcripts.append((t, fin)))

        await provider.start_session(mode="ptt", sample_rate=16000)
        self.assertEqual(captured_proxy, ["http://127.0.0.1:7890"])
        init_msg = json.loads(sockets[0].sent_texts[0])
        self.assertFalse(init_msg["enable_endpoint_detection"])
        self.assertIn("普拉芙妲", init_msg["context"]["terms"])

        await asyncio.sleep(0.03)
        await provider.push_pcm(_make_sine_pcm16(duration_ms=100))
        await provider.finish_utterance()
        await provider.stop_session()

        self.assertIn(("普拉芙妲在吗", False), transcripts)
        self.assertEqual(transcripts[-1], ("普拉芙妲在炼金工房吗", True))
        self.assertFalse(provider.is_active)

    async def test_13_local_offline_provider_stdlib_vad_wav_formdata_and_zero_banned_imports(self) -> None:
        fake_http = _FakeAiohttpSession(
            post_payload={"text": "<|zh|><|HAPPY|>苏菲今天调合了炎烧"}
        )
        transcripts: list[tuple[str, bool]] = []
        provider = LocalOfflineSTTProvider(
            {
                "stt": {
                    "enabled": True,
                    "proxy_url": "http://127.0.0.1:7890",
                    "local_offline": {
                        "base_url": "http://127.0.0.1:9890",
                        "endpoint": "/api/v1/asr",
                        "model": "sensevoice-small",
                        "energy_threshold": 420.0,
                        "silence_duration_ms": 650,
                        "max_segment_sec": 18.0,
                    },
                }
            },
            http_session=fake_http,
        )
        provider.on_transcript(lambda t, fin: transcripts.append((t, fin)))

        await provider.start_session(mode="auto", sample_rate=16000)
        silent_100ms = b"\x00" * 3200
        voiced_100ms = _make_sine_pcm16(amplitude=4200, duration_ms=100, sample_rate=16000)
        self.assertEqual(pcm16_rms(silent_100ms), 0.0)
        self.assertGreater(pcm16_rms(voiced_100ms), 420.0)

        # Pre-roll silence -> 300ms voiced speech -> 700ms (>= 650ms) silence triggers flush:
        await provider.push_pcm(silent_100ms)
        for _ in range(3):
            await provider.push_pcm(voiced_100ms)
        self.assertEqual(len(fake_http.posts), 0)

        for _ in range(6):  # 600ms < 650ms: should NOT flush yet
            await provider.push_pcm(silent_100ms)
        self.assertEqual(len(fake_http.posts), 0)

        await provider.push_pcm(silent_100ms)  # 700ms >= 650ms: flushes WAV FormData!
        self.assertEqual(len(fake_http.posts), 1)
        req = fake_http.posts[0]
        self.assertEqual(req["url"], "http://127.0.0.1:9890/api/v1/asr")
        self.assertIsNone(req["proxy"])  # Mandatory loopback proxy bypass!
        self.assertIsInstance(req["data"], aiohttp.FormData)

        sink = _BufMultipartSink()
        mp_writer = req["data"]()
        await mp_writer.write(sink)
        body_bytes = bytes(sink.buf)
        self.assertIn(b'filename="audio.wav"', body_bytes)
        self.assertIn(b"sensevoice-small", body_bytes)
        riff_idx = body_bytes.find(b"RIFF")
        self.assertGreaterEqual(riff_idx, 0)
        with wave.open(io.BytesIO(body_bytes[riff_idx:]), "rb") as wf:
            self.assertEqual(wf.getnchannels(), 1)
            self.assertEqual(wf.getsampwidth(), 2)
            self.assertEqual(wf.getframerate(), 16000)
            self.assertGreater(wf.getnframes(), 0)

        self.assertEqual(transcripts, [("苏菲今天调合了炎烧", True)])
        await provider.stop_session()

        # Verify ZERO banned third-party imports exist in companion_core/stt/*.py source or sys.modules:
        stt_dir = _PROJECT_ROOT / "companion_core" / "stt"
        banned = ("import numpy", "from numpy", "import httpx", "from httpx", "import websockets", "from websockets", "import fastapi", "from fastapi", "import pydantic", "from pydantic")
        for py_file in stt_dir.glob("*.py"):
            src = py_file.read_text(encoding="utf-8")
            for token in banned:
                self.assertNotIn(token, src, f"Banned dependency {token!r} found in {py_file.name}")

    async def test_14_bailian_http_region_probe_offline(self) -> None:
        fake_http = _FakeAiohttpSession(
            get_delays_sec={
                "https://dashscope.aliyuncs.com": 0.05,
                "https://dashscope-intl.aliyuncs.com": 0.005,
            }
        )
        res = await probe_bailian_region(
            {"stt": {"proxy_url": "http://127.0.0.1:7890"}},
            http_session=fake_http,
        )
        self.assertEqual(res["best_region"], "singapore")
        self.assertIsNotNone(res["latencies_ms"]["beijing"])
        self.assertIsNotNone(res["latencies_ms"]["singapore"])
        self.assertTrue(all(g["proxy"] == "http://127.0.0.1:7890" for g in fake_http.gets))


if __name__ == "__main__":
    unittest.main()
