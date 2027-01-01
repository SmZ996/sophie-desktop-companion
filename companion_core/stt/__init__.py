# -*- coding: utf-8 -*-
"""Sophie Desktop Companion 3-channel full-duplex anti-echo STT package (`Stage 4` Module `05`)."""

from __future__ import annotations

from companion_core.stt.base import (
    DEFAULT_STT_CONFIG,
    SOPHIE_HOTWORDS,
    DisabledSTTProvider,
    STTProvider,
    StatusCallback,
    TranscriptCallback,
    WakeWordCallback,
    get_stt_config,
    mask_stt_config,
    resolve_stt_api_key,
    resolve_stt_proxy_url,
)
from companion_core.stt.echo_guard import (
    SemanticEchoGuard,
    compute_overlap_ratio,
    normalize_for_echo,
    strip_inline_voice_tags,
)
from companion_core.stt.providers import (
    BAILIAN_HTTP_PROBE_ENDPOINTS,
    BAILIAN_WS_ENDPOINTS,
    DEFAULT_BAILIAN_STT_MODEL,
    DEFAULT_SONIOX_STT_MODEL,
    SONIOX_WS_ENDPOINT,
    BailianRealtimeSTTProvider,
    LocalOfflineSTTProvider,
    SonioxRealtimeSTTProvider,
    build_bailian_parameters,
    build_bailian_vocabulary,
    normalize_bailian_region,
    pcm16_rms,
    probe_bailian_region,
)
from companion_core.stt.service import AudioWSClient, STTManager
from companion_core.stt.turn_taking import ActiveTurnState, TurnTakingController

__all__ = [
    "ActiveTurnState",
    "AudioWSClient",
    "BAILIAN_HTTP_PROBE_ENDPOINTS",
    "BAILIAN_WS_ENDPOINTS",
    "BailianRealtimeSTTProvider",
    "DEFAULT_BAILIAN_STT_MODEL",
    "DEFAULT_SONIOX_STT_MODEL",
    "DEFAULT_STT_CONFIG",
    "DisabledSTTProvider",
    "LocalOfflineSTTProvider",
    "SONIOX_WS_ENDPOINT",
    "SOPHIE_HOTWORDS",
    "STTManager",
    "STTProvider",
    "SemanticEchoGuard",
    "SonioxRealtimeSTTProvider",
    "StatusCallback",
    "TranscriptCallback",
    "TurnTakingController",
    "WakeWordCallback",
    "build_bailian_parameters",
    "build_bailian_vocabulary",
    "compute_overlap_ratio",
    "get_stt_config",
    "mask_stt_config",
    "normalize_bailian_region",
    "normalize_for_echo",
    "pcm16_rms",
    "probe_bailian_region",
    "resolve_stt_api_key",
    "resolve_stt_proxy_url",
    "strip_inline_voice_tags",
]
