# -*- coding: utf-8 -*-
"""
Zero-extra-dependency Local Embedding Service (`Ollama` `/api/embed` + `OpenAI-compatible` `/v1/embeddings`)
with L2 float32 `array('f')` math, LRU query cache, localhost proxy bypass, game-mode CPU switch,
and 30s circuit-breaker graceful fallback to pure SQLite FTS5 BM25 memory mode.
"""

from __future__ import annotations

from array import array
from collections import OrderedDict
import logging
import math
import sys
import time
from typing import Any, Sequence
from urllib.parse import urlparse

import aiohttp

from companion_core.config import ConfigStore

logger = logging.getLogger("sophie.embeddings")

_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1", "[::1]", "0.0.0.0"})


def is_local_or_lan_url(url: str) -> bool:
    try:
        host = (urlparse((url or "").strip()).hostname or "").strip().lower()
    except Exception:
        return True
    if not host or host in _LOOPBACK_HOSTS or host.endswith(".local"):
        return True
    if host.startswith("192.168.") or host.startswith("10."):
        return True
    if host.startswith("172."):
        parts = host.split(".")
        if len(parts) >= 2 and parts[1].isdigit() and 16 <= int(parts[1]) <= 31:
            return True
    return False


def normalize_l2_vector(values: Sequence[float], *, expected_dim: int | None = None) -> array:
    """Validate finite non-zero floats, optionally enforce dimension, and L2-normalize into `array('f')`."""
    raw = array("f", (float(v) for v in values))
    dim = len(raw)
    if dim == 0:
        raise ValueError("Embedding vector is empty")
    if expected_dim is not None and dim != int(expected_dim):
        raise ValueError(f"Embedding dimension mismatch: expected {expected_dim}, got {dim}")
    for val in raw:
        if not math.isfinite(val):
            raise ValueError("Embedding vector contains NaN or Inf")
    norm_sq = math.sumprod(raw, raw)
    if norm_sq <= 1e-24:
        raise ValueError("Embedding vector has zero norm")
    inv_norm = 1.0 / math.sqrt(norm_sq)
    return array("f", (val * inv_norm for val in raw))


def pack_vector_blob(vec: array) -> bytes:
    """Serialize an L2-normalized `array('f')` into little-endian float32 SQLite BLOB bytes."""
    out = array("f", vec)
    if sys.byteorder != "little":
        out.byteswap()
    return out.tobytes()


def unpack_vector_blob(blob: bytes, *, expected_dim: int | None = None) -> array:
    """Deserialize float32 SQLite BLOB bytes into `array('f')`."""
    if not blob or (len(blob) % 4) != 0:
        raise ValueError("Corrupted float32 vector BLOB")
    out = array("f")
    out.frombytes(blob)
    if sys.byteorder != "little":
        out.byteswap()
    if expected_dim is not None and len(out) != int(expected_dim):
        raise ValueError(f"Stored vector dim mismatch: expected {expected_dim}, got {len(out)}")
    return out


def cosine_similarity(v1: array, v2: array) -> float:
    """Compute cosine similarity between two L2-normalized `array('f')` vectors in C speed."""
    if len(v1) == 0 or len(v1) != len(v2):
        return 0.0
    return float(math.sumprod(v1, v2))


class LocalEmbeddingService:
    """
    Resilient local embedding client with zero-lag circuit-breaker fallback.

    When the local service (e.g. Ollama `127.0.0.1:11434` serving `bge-m3` / `bge-m3:567m`,
    or LM Studio / llama.cpp `/v1/embeddings`) is NOT running:
    - Fails silently in <=0.7s on first check, enters a 30s silent cooldown (`0.000ms` per turn),
      and lets `CompanionDatabase.search_memories` use existing SQLite FTS5 BM25 memory recall.
    - Automatically recovers and upgrades to Hybrid Vector + FTS5 recall once the user starts
      their local embedding service (or clicks `测通本地嵌入` in Settings).
    """

    def __init__(self, config: ConfigStore) -> None:
        self.config = config
        self._local_session: aiohttp.ClientSession | None = None
        self._external_session: aiohttp.ClientSession | None = None
        self._cache: OrderedDict[tuple[str, str], array] = OrderedDict()

        self._game_mode: bool = False
        self._available: bool = False
        self._probed_once: bool = False
        self._resolved_model: str = ""
        self._dimension: int = 0
        self._last_error: str = ""
        self._cooldown_until: float = 0.0
        self._cfg_fingerprint: tuple[Any, ...] = ()
        self._sync_cfg_fingerprint()

    def _emb_cfg(self) -> dict[str, Any]:
        return dict((self.config.raw().get("embedding") or {}))

    def _compute_fingerprint(self, cfg: dict[str, Any]) -> tuple[Any, ...]:
        return (
            bool(cfg.get("enabled", True)),
            str(cfg.get("provider") or "ollama").strip().lower(),
            str(cfg.get("base_url") or "http://127.0.0.1:11434").strip().rstrip("/"),
            str(cfg.get("model") or "bge-m3").strip(),
            self.config.resolve_embedding_api_key(),
        )

    def _sync_cfg_fingerprint(self) -> None:
        fp = self._compute_fingerprint(self._emb_cfg())
        if fp != self._cfg_fingerprint:
            self._cfg_fingerprint = fp
            self._resolved_model = ""
            self._dimension = 0
            self._available = False
            self._probed_once = False
            self._last_error = ""
            self._cooldown_until = 0.0
            self._cache.clear()

    def on_config_updated(self) -> None:
        """Reset circuit-breaker cooldown and model resolution immediately after settings save."""
        self._cfg_fingerprint = ()
        self._sync_cfg_fingerprint()

    def set_game_mode(self, active: bool) -> None:
        """Toggle zero-VRAM CPU-only inference (`num_gpu: 0`) during fullscreen game companion mode."""
        self._game_mode = bool(active)

    @property
    def enabled(self) -> bool:
        return bool(self._emb_cfg().get("enabled", True))

    @property
    def available(self) -> bool:
        self._sync_cfg_fingerprint()
        return bool(self.enabled and self._available and self._dimension > 0)

    @property
    def active_namespace(self) -> str:
        self._sync_cfg_fingerprint()
        if not self.enabled or not self._resolved_model or self._dimension <= 0:
            return ""
        provider = str(self._emb_cfg().get("provider") or "ollama").strip().lower()
        return f"{provider}:{self._resolved_model}:{self._dimension}"

    def weights(self) -> tuple[float, float, float]:
        cfg = self._emb_cfg()
        bm25_w = max(0.0, float(cfg.get("bm25_weight", 0.45)))
        vec_w = max(0.0, float(cfg.get("vector_weight", 0.55)))
        dedup_th = min(0.99, max(0.65, float(cfg.get("dedup_similarity_threshold", 0.90))))
        return bm25_w, vec_w, dedup_th

    async def _get_session(self, base_url: str) -> aiohttp.ClientSession:
        if is_local_or_lan_url(base_url):
            if self._local_session is None or self._local_session.closed:
                conn = aiohttp.TCPConnector(limit=4, keepalive_timeout=45.0)
                # CRITICAL: trust_env=False prevents system HTTP_PROXY (e.g. 7897) from hijacking localhost Ollama!
                self._local_session = aiohttp.ClientSession(connector=conn, trust_env=False)
            return self._local_session
        if self._external_session is None or self._external_session.closed:
            conn = aiohttp.TCPConnector(limit=4, keepalive_timeout=45.0)
            self._external_session = aiohttp.ClientSession(connector=conn, trust_env=True)
        return self._external_session

    async def close(self) -> None:
        for sess_attr in ("_local_session", "_external_session"):
            sess: aiohttp.ClientSession | None = getattr(self, sess_attr, None)
            setattr(self, sess_attr, None)
            if sess is not None and not sess.closed:
                try:
                    await sess.close()
                except Exception:
                    pass

    async def _discover_ollama_model_tag(
        self,
        session: aiohttp.ClientSession,
        base_url: str,
        requested_model: str,
        timeout_sec: float = 0.9,
    ) -> str | None:
        """Auto-match `bge-m3` to installed tags like `bge-m3:567m` or `bge-m3:latest` without downloading."""
        clean_base = base_url.rstrip("/")
        target = requested_model.strip() or "bge-m3"
        to = aiohttp.ClientTimeout(total=timeout_sec, connect=min(0.6, timeout_sec))
        try:
            async with session.get(f"{clean_base}/api/tags", timeout=to) as resp:
                if resp.status != 200:
                    return target
                data = await resp.json()
        except Exception as exc:
            raise ConnectionError(f"无法连接本地 Ollama ({clean_base}): {type(exc).__name__}") from exc

        models = data.get("models") if isinstance(data, dict) else None
        if not isinstance(models, list):
            return target

        installed = [
            str(m.get("name") or "").strip()
            for m in models
            if isinstance(m, dict) and str(m.get("name") or "").strip()
        ]
        if target in installed:
            return target
        base_family = target.split(":", 1)[0].lower()
        for name in installed:
            low = name.lower()
            if low == base_family or low.startswith(f"{base_family}:"):
                return name
        return None

    async def _request_raw_embedding(
        self,
        text: str,
        *,
        provider: str,
        base_url: str,
        model: str,
        api_key: str,
        game_cpu_only: bool,
        connect_timeout: float = 0.75,
        total_timeout: float = 4.0,
    ) -> tuple[list[float], str]:
        clean_base = (base_url or "").strip().rstrip("/")
        if not clean_base:
            raise ValueError("嵌入服务地址为空")
        req_model = (model or "").strip() or "bge-m3"
        session = await self._get_session(clean_base)
        to = aiohttp.ClientTimeout(total=total_timeout, connect=connect_timeout)

        if provider == "ollama":
            target_model = self._resolved_model if (self._resolved_model and self._cfg_fingerprint) else ""
            if not target_model or target_model.split(":", 1)[0].lower() != req_model.split(":", 1)[0].lower():
                discovered = await self._discover_ollama_model_tag(
                    session, clean_base, req_model, timeout_sec=min(1.2, total_timeout)
                )
                if not discovered:
                    raise RuntimeError(f"Ollama 已启动，但未找到已安装的嵌入模型 `{req_model}`")
                target_model = discovered

            payload: dict[str, Any] = {"model": target_model, "input": text}
            if game_cpu_only:
                payload["options"] = {"num_gpu": 0}

            async with session.post(f"{clean_base}/api/embed", json=payload, timeout=to) as resp:
                if resp.status == 404:
                    # Legacy Ollama `/api/embeddings` compatibility
                    legacy_payload: dict[str, Any] = {"model": target_model, "prompt": text}
                    if game_cpu_only:
                        legacy_payload["options"] = {"num_gpu": 0}
                    async with session.post(f"{clean_base}/api/embeddings", json=legacy_payload, timeout=to) as lresp:
                        if lresp.status >= 400:
                            body_txt = (await lresp.text())[:180]
                            raise RuntimeError(f"Ollama HTTP {lresp.status}: {body_txt}")
                        ldata = await lresp.json()
                        vec_raw = ldata.get("embedding") or []
                        if not isinstance(vec_raw, list) or not vec_raw:
                            raise RuntimeError("Ollama /api/embeddings 返回空向量")
                        return vec_raw, target_model
                if resp.status >= 400:
                    body_txt = (await resp.text())[:180]
                    raise RuntimeError(f"Ollama HTTP {resp.status}: {body_txt}")
                data = await resp.json()

            embs = data.get("embeddings")
            if isinstance(embs, list) and embs and isinstance(embs[0], list):
                return embs[0], target_model
            single = data.get("embedding")
            if isinstance(single, list) and single:
                return single, target_model
            raise RuntimeError("Ollama /api/embed 返回空向量")

        # OpenAI-compatible `/v1/embeddings` (LM Studio / llama.cpp / vLLM / local gateway)
        if clean_base.endswith("/embeddings"):
            ep_url = clean_base
        elif clean_base.endswith("/v1") or clean_base.endswith("/openai"):
            ep_url = f"{clean_base}/embeddings"
        else:
            ep_url = f"{clean_base}/v1/embeddings"

        headers: dict[str, str] = {"Content-Type": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        oai_payload = {"model": req_model, "input": text}
        async with session.post(ep_url, headers=headers, json=oai_payload, timeout=to) as resp:
            if resp.status >= 400:
                body_txt = (await resp.text())[:180]
                raise RuntimeError(f"Embeddings HTTP {resp.status}: {body_txt}")
            data = await resp.json()

        arr = data.get("data") if isinstance(data, dict) else None
        if isinstance(arr, list) and arr and isinstance(arr[0], dict) and isinstance(arr[0].get("embedding"), list):
            return arr[0]["embedding"], str(data.get("model") or req_model).strip() or req_model
        raise RuntimeError("OpenAI 兼容嵌入接口返回格式异常（缺少 data[0].embedding）")

    async def embed_or_none(self, text: str, *, bypass_cooldown: bool = False) -> tuple[array | None, str]:
        """
        Embed `text` into an L2-normalized `array('f')` and `(vector, namespace)`.
        Never raises: returns `(None, "")` immediately when disabled or in offline circuit-breaker cooldown.
        """
        self._sync_cfg_fingerprint()
        cfg = self._emb_cfg()
        if not bool(cfg.get("enabled", True)):
            return None, ""

        clean_text = (text or "").strip()
        if not clean_text:
            return None, ""
        clean_text = clean_text[:1800]

        now = time.time()
        if not bypass_cooldown and now < self._cooldown_until:
            return None, ""

        provider = str(cfg.get("provider") or "ollama").strip().lower()
        if provider not in ("ollama", "openai_compatible"):
            provider = "ollama"
        base_url = str(cfg.get("base_url") or "http://127.0.0.1:11434").strip()
        model = str(cfg.get("model") or "bge-m3").strip() or "bge-m3"
        api_key = self.config.resolve_embedding_api_key()
        game_cpu = bool(self._game_mode and cfg.get("game_mode_cpu_only", True))
        cache_limit = max(0, int(cfg.get("lru_cache_size", 256)))

        cur_ns = self.active_namespace
        if self._available and cur_ns and cache_limit > 0:
            ck = (cur_ns, clean_text)
            if ck in self._cache:
                self._cache.move_to_end(ck)
                return self._cache[ck], cur_ns

        # Use short connect timeout so an unstarted local service degrades in <0.7s!
        connect_to = 0.65 if not self._available else 1.2
        total_to = 3.2 if not self._available else 8.0
        try:
            raw_floats, resolved_model = await self._request_raw_embedding(
                clean_text,
                provider=provider,
                base_url=base_url,
                model=model,
                api_key=api_key,
                game_cpu_only=game_cpu,
                connect_timeout=connect_to,
                total_timeout=total_to,
            )
            expected = self._dimension if (self._dimension > 0 and self._resolved_model == resolved_model) else None
            vec = normalize_l2_vector(raw_floats, expected_dim=expected)

            was_unavailable = not self._available
            self._probed_once = True
            self._available = True
            self._resolved_model = resolved_model
            self._dimension = len(vec)
            self._last_error = ""
            self._cooldown_until = 0.0
            ns = f"{provider}:{resolved_model}:{self._dimension}"

            if was_unavailable:
                logger.info(
                    "Local embedding service online: %s @ %s (dim=%d, namespace=%s)",
                    resolved_model,
                    base_url,
                    self._dimension,
                    ns,
                )

            if cache_limit > 0:
                ck = (ns, clean_text)
                self._cache[ck] = vec
                self._cache.move_to_end(ck)
                while len(self._cache) > cache_limit:
                    self._cache.popitem(last=False)
            return vec, ns
        except Exception as exc:
            cooldown = max(5.0, float(cfg.get("offline_cooldown_sec", 30.0)))
            if self._available or not self._probed_once:
                logger.info(
                    "Local embedding unavailable (%s); degrading cleanly to SQLite FTS5 memory mode for %.0fs",
                    exc,
                    cooldown,
                )
            self._probed_once = True
            self._available = False
            self._last_error = str(exc)[:200]
            self._cooldown_until = time.time() + cooldown
            return None, ""

    async def probe(self, override: dict[str, Any] | None = None) -> dict[str, Any]:
        """Interactive connectivity probe for Settings UI (never masks degradation as a hard crash)."""
        self._sync_cfg_fingerprint()
        cfg = self._emb_cfg()
        ov = override if isinstance(override, dict) else {}

        provider = str(ov.get("provider") or cfg.get("provider") or "ollama").strip().lower()
        if provider not in ("ollama", "openai_compatible"):
            provider = "ollama"
        base_url = str(ov.get("base_url") or cfg.get("base_url") or "http://127.0.0.1:11434").strip()
        model = str(ov.get("model") or cfg.get("model") or "bge-m3").strip() or "bge-m3"
        api_key = str(ov.get("api_key") or "").strip() or self.config.resolve_embedding_api_key()
        game_cpu = bool(self._game_mode and cfg.get("game_mode_cpu_only", True))

        t0 = time.perf_counter()
        try:
            raw_floats, resolved_model = await self._request_raw_embedding(
                "苏菲的异界观测手账语义记忆共鸣测试",
                provider=provider,
                base_url=base_url,
                model=model,
                api_key=api_key,
                game_cpu_only=game_cpu,
                connect_timeout=1.5,
                total_timeout=8.0,
            )
            vec = normalize_l2_vector(raw_floats)
            dt_ms = round((time.perf_counter() - t0) * 1000.0, 1)

            # If probing the currently saved config (or matching endpoint), immediately mark live!
            if (
                provider == str(cfg.get("provider") or "ollama").strip().lower()
                and base_url.rstrip("/") == str(cfg.get("base_url") or "http://127.0.0.1:11434").strip().rstrip("/")
                and model == (str(cfg.get("model") or "bge-m3").strip() or "bge-m3")
            ):
                self._probed_once = True
                self._available = True
                self._resolved_model = resolved_model
                self._dimension = len(vec)
                self._last_error = ""
                self._cooldown_until = 0.0

            ns = f"{provider}:{resolved_model}:{len(vec)}"
            return {
                "ok": True,
                "available": True,
                "mode": "hybrid_vector_fts5",
                "provider": provider,
                "base_url": base_url,
                "model": model,
                "resolved_model": resolved_model,
                "dimension": len(vec),
                "namespace": ns,
                "latency_ms": dt_ms,
                "message": f"已连通 {resolved_model}（{len(vec)} 维 · {dt_ms}ms），语义向量 + FTS5 混合记忆已激活",
            }
        except Exception as exc:
            dt_ms = round((time.perf_counter() - t0) * 1000.0, 1)
            err_txt = str(exc)[:180]
            if (
                provider == str(cfg.get("provider") or "ollama").strip().lower()
                and base_url.rstrip("/") == str(cfg.get("base_url") or "http://127.0.0.1:11434").strip().rstrip("/")
            ):
                self._probed_once = True
                self._available = False
                self._last_error = err_txt
                self._cooldown_until = time.time() + max(5.0, float(cfg.get("offline_cooldown_sec", 30.0)))
            return {
                "ok": False,
                "available": False,
                "mode": "fts5_fallback",
                "provider": provider,
                "base_url": base_url,
                "model": model,
                "latency_ms": dt_ms,
                "error": err_txt,
                "message": f"本地嵌入服务暂未开启（{err_txt}），当前已优雅降级并自动复用 FTS5 关键词手账记忆",
            }

    def status_snapshot(
        self,
        *,
        vector_entries_count: int = 0,
        total_entries_count: int = 0,
    ) -> dict[str, Any]:
        self._sync_cfg_fingerprint()
        cfg = self._emb_cfg()
        en = bool(cfg.get("enabled", True))
        provider = str(cfg.get("provider") or "ollama").strip().lower()
        base_url = str(cfg.get("base_url") or "http://127.0.0.1:11434").strip()
        model = str(cfg.get("model") or "bge-m3").strip() or "bge-m3"
        is_live = bool(en and self._available and self._dimension > 0)
        if not en:
            mode = "fts5_disabled"
            label = "FTS5 轻量记忆（已手动关闭本地嵌入）"
        elif is_live:
            dev_tag = "CPU零显存陪玩" if (self._game_mode and cfg.get("game_mode_cpu_only", True)) else "在线"
            mode = "hybrid_vector_fts5"
            label = f"向量混合记忆（{self._resolved_model} · {self._dimension}维 · {dev_tag}）"
        else:
            mode = "fts5_fallback"
            label = "FTS5 手账记忆（本地嵌入未开启，已自动降级）"
        return {
            "enabled": en,
            "available": is_live,
            "probed": self._probed_once,
            "mode": mode,
            "label": label,
            "provider": provider,
            "base_url": base_url,
            "model": model,
            "resolved_model": self._resolved_model if is_live else "",
            "dimension": self._dimension if is_live else 0,
            "namespace": self.active_namespace if is_live else "",
            "game_mode_cpu_active": bool(self._game_mode and cfg.get("game_mode_cpu_only", True)),
            "vector_entries_count": int(vector_entries_count),
            "total_entries_count": int(total_entries_count),
            "fallback_reason": "" if is_live else (self._last_error or ("disabled_by_user" if not en else "service_not_running")),
        }
