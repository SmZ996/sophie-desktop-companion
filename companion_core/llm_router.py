# -*- coding: utf-8 -*-
"""
5-Slot Multi-Model Collaborative Brain (`Slot A..E`) using `aiohttp`.

Supports:
- Effortless Single-Interface Mode (`[models.primary]` handles all 5 slots automatically).
- Advanced Per-Slot Override Mode (`[models.slot_overrides.*]` + `[models.secondary]` / providers pool)
  with automatic timeout & error fallback back to `[models.primary]`.
- Both `openai_compatible` (`/chat/completions` SSE + Function Calling) and native `gemini` (`v1beta`).
- Zero-overhead Tool Gate: when no plugin registers tools (or daily chat doesn't match tool intent),
  `tools` is completely omitted from requests (0 extra tool schema tokens).
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
import json
import logging
import time
from typing import Any
from urllib.parse import urlparse
import uuid

import aiohttp

from companion_core.config import SLOT_NAMES, ConfigStore

logger = logging.getLogger("sophie.llm")


class LLMProviderError(RuntimeError):
    """Raised when an upstream LLM endpoint returns an error or empty stream."""


@dataclass
class ImageAttachment:
    mime_type: str
    data_b64: str


@dataclass
class ToolCallSpec:
    id: str
    name: str
    arguments: dict[str, Any]


@dataclass
class ToolSchema:
    name: str
    description: str
    parameters: dict[str, Any]
    handler: Callable[[dict[str, Any]], Awaitable[Any]]
    trigger_keywords: tuple[str, ...] = ()
    plugin_id: str = ""


@dataclass
class ChatMsg:
    role: str  # "system" | "user" | "assistant" | "tool"
    content: str = ""
    images: list[ImageAttachment] = field(default_factory=list)
    tool_calls: list[ToolCallSpec] = field(default_factory=list)
    tool_call_id: str | None = None
    name: str | None = None


@dataclass
class SlotTarget:
    slot: str
    source_name: str
    kind: str  # "openai_compatible" | "gemini"
    base_url: str
    api_key: str
    model: str
    temperature: float
    max_tokens: int
    timeout_sec: float


@dataclass
class CompletionOutput:
    text: str
    tool_calls: list[ToolCallSpec]
    model: str
    source_name: str


def _is_loopback(url: str) -> bool:
    host = (urlparse(url or "").hostname or "").strip().lower()
    return host in ("127.0.0.1", "localhost", "::1")


def _strip_additional_props(node: Any) -> Any:
    if isinstance(node, dict):
        return {k: _strip_additional_props(v) for k, v in node.items() if k != "additionalProperties"}
    if isinstance(node, list):
        return [_strip_additional_props(x) for x in node]
    return node


def _build_openai_messages(messages: list[ChatMsg]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for m in messages:
        if m.role == "tool":
            out.append(
                {
                    "role": "tool",
                    "tool_call_id": m.tool_call_id or "call_0",
                    "content": m.content,
                }
            )
            continue
        if m.role == "assistant" and m.tool_calls:
            out.append(
                {
                    "role": "assistant",
                    "content": m.content or None,
                    "tool_calls": [
                        {
                            "id": tc.id,
                            "type": "function",
                            "function": {
                                "name": tc.name,
                                "arguments": json.dumps(tc.arguments, ensure_ascii=False),
                            },
                        }
                        for tc in m.tool_calls
                    ],
                }
            )
            continue
        if m.images:
            parts: list[dict[str, Any]] = []
            if m.content:
                parts.append({"type": "text", "text": m.content})
            for img in m.images:
                parts.append(
                    {
                        "type": "image_url",
                        "image_url": {"url": f"data:{img.mime_type};base64,{img.data_b64}"},
                    }
                )
            out.append({"role": m.role, "content": parts})
        else:
            out.append({"role": m.role, "content": m.content})
    return out


def _build_gemini_payload(
    target: SlotTarget,
    messages: list[ChatMsg],
    tools: list[ToolSchema] | None = None,
) -> dict[str, Any]:
    sys_texts: list[str] = []
    contents: list[dict[str, Any]] = []
    for m in messages:
        if m.role == "system":
            if m.content.strip():
                sys_texts.append(m.content.strip())
            continue
        if m.role == "tool":
            try:
                parsed = json.loads(m.content)
                resp_obj = parsed if isinstance(parsed, dict) else {"result": parsed}
            except Exception:
                resp_obj = {"result": m.content}
            contents.append(
                {
                    "role": "user",
                    "parts": [{"functionResponse": {"name": m.name or "tool", "response": resp_obj}}],
                }
            )
            continue
        if m.role == "assistant":
            parts: list[dict[str, Any]] = []
            if m.content:
                parts.append({"text": m.content})
            for tc in m.tool_calls:
                parts.append({"functionCall": {"name": tc.name, "args": tc.arguments}})
            if parts:
                contents.append({"role": "model", "parts": parts})
            continue
        parts = []
        if m.content:
            parts.append({"text": m.content})
        for img in m.images:
            parts.append({"inlineData": {"mimeType": img.mime_type, "data": img.data_b64}})
        if not parts:
            parts.append({"text": ""})
        contents.append({"role": "user", "parts": parts})

    body: dict[str, Any] = {
        "contents": contents,
        "generationConfig": {
            "temperature": target.temperature,
            "maxOutputTokens": target.max_tokens,
        },
    }
    if sys_texts:
        body["systemInstruction"] = {"parts": [{"text": "\n\n".join(sys_texts)}]}
    if tools:
        body["tools"] = [
            {
                "functionDeclarations": [
                    {
                        "name": t.name,
                        "description": t.description,
                        "parameters": _strip_additional_props(t.parameters),
                    }
                    for t in tools
                ]
            }
        ]
    return body


class FiveSlotRouter:
    """Resolves `Slot A..E` targets with automatic fallback chain and executes streaming/tool calls."""

    def __init__(self, config: ConfigStore) -> None:
        self.config = config

    def resolve_targets(self, slot: str) -> list[SlotTarget]:
        if slot not in SLOT_NAMES:
            raise ValueError(f"Unknown slot: {slot!r}")
        raw = self.config.raw()
        models_sec = raw.get("models") or {}
        primary = models_sec.get("primary") or {}
        secondary = models_sec.get("secondary") or {}
        overrides = (models_sec.get("slot_overrides") or {}).get(slot) or {}
        slot_cfg = (models_sec.get("slots") or {}).get(slot) or {}

        temp = float(slot_cfg.get("temperature", 0.7))
        max_toks = int(slot_cfg.get("max_tokens", 1536))
        timeout_sec = max(15.0, float(slot_cfg.get("timeout_sec", 55.0)))

        targets: list[SlotTarget] = []

        def _push(source_name: str, block: dict[str, Any], override_model: str = "") -> None:
            api_key = self.config.resolve_secret(block)
            base_url = str(block.get("base_url") or "").strip().rstrip("/")
            model = (override_model or str(block.get("model") or "")).strip()
            kind = str(block.get("kind") or "openai_compatible").strip()
            if not api_key or not base_url or not model:
                return
            cand = SlotTarget(
                slot=slot,
                source_name=source_name,
                kind=kind,
                base_url=base_url,
                api_key=api_key,
                model=model,
                temperature=temp,
                max_tokens=max_toks,
                timeout_sec=timeout_sec,
            )
            if not any(t.base_url == cand.base_url and t.model == cand.model for t in targets):
                targets.append(cand)

        ov_source = str(overrides.get("source") or "primary").strip()
        ov_model = str(overrides.get("model") or "").strip()
        ov_base_url = str(overrides.get("base_url") or "").strip().rstrip("/")
        ov_api_key = self.config.resolve_secret(overrides)
        ov_kind = str(overrides.get("kind") or "").strip()
        ov_enabled = bool(overrides.get("enabled", False) or ov_base_url or ov_model or ov_api_key)

        if ov_source == "secondary" and secondary.get("enabled"):
            _push("secondary", secondary, ov_model)
        elif ov_enabled:
            merged_slot_block = {
                "kind": ov_kind if ov_kind in ("openai_compatible", "gemini") else str(primary.get("kind") or "openai_compatible"),
                "base_url": ov_base_url or str(primary.get("base_url") or "").strip(),
                "api_key": ov_api_key or self.config.resolve_secret(primary),
                "model": ov_model or str(primary.get("model") or "").strip(),
            }
            _push(f"slot_{slot}", merged_slot_block)

        # Primary interface always serves as the main workhorse / automatic fallback anchor
        _push("primary", primary)

        if secondary.get("enabled"):
            _push("secondary_fallback", secondary)

        return targets

    async def complete(
        self,
        slot: str,
        messages: list[ChatMsg],
        *,
        tools: list[ToolSchema] | None = None,
        temperature: float | None = None,
    ) -> CompletionOutput:
        targets = self.resolve_targets(slot)
        if not targets:
            raise LLMProviderError("未配置可用的大模型 API Key")

        last_err: Exception | None = None
        for idx, target in enumerate(targets):
            eff_target = (
                SlotTarget(**{**target.__dict__, "temperature": float(temperature)})
                if temperature is not None
                else target
            )
            try:
                if eff_target.kind == "gemini":
                    return await self._complete_gemini(eff_target, messages, tools=tools)
                return await self._complete_openai(eff_target, messages, tools=tools)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                last_err = exc
                logger.warning(
                    "Slot %s target %s (%s) failed (attempt %d/%d): %s",
                    slot,
                    eff_target.source_name,
                    eff_target.model,
                    idx + 1,
                    len(targets),
                    exc,
                )
        raise LLMProviderError(f"所有模型线路均调用失败：{last_err}")

    async def stream_text(
        self,
        slot: str,
        messages: list[ChatMsg],
    ) -> AsyncIterator[str]:
        targets = self.resolve_targets(slot)
        if not targets:
            raise LLMProviderError("未配置可用的大模型 API Key")

        last_err: Exception | None = None
        for idx, target in enumerate(targets):
            emitted_any = False
            try:
                gen = (
                    self._stream_gemini(target, messages)
                    if target.kind == "gemini"
                    else self._stream_openai(target, messages)
                )
                async for tok in gen:
                    emitted_any = True
                    yield tok
                return
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                last_err = exc
                logger.warning(
                    "Slot %s stream target %s (%s) failed (idx=%d, emitted=%s): %s",
                    slot,
                    target.source_name,
                    target.model,
                    idx,
                    emitted_any,
                    exc,
                )
                if emitted_any:
                    # Do not replay from scratch on fallback if tokens already streamed to user bubble
                    return
        raise LLMProviderError(f"所有模型流式线路均不可用：{last_err}")

    async def _complete_openai(
        self,
        target: SlotTarget,
        messages: list[ChatMsg],
        *,
        tools: list[ToolSchema] | None = None,
    ) -> CompletionOutput:
        url = (
            target.base_url
            if target.base_url.endswith("/chat/completions")
            else f"{target.base_url}/chat/completions"
        )
        body: dict[str, Any] = {
            "model": target.model,
            "messages": _build_openai_messages(messages),
            "temperature": target.temperature,
            "max_tokens": target.max_tokens,
            "stream": False,
        }
        if tools:
            body["tools"] = [
                {
                    "type": "function",
                    "function": {
                        "name": t.name,
                        "description": t.description,
                        "parameters": t.parameters,
                    },
                }
                for t in tools
            ]
            body["tool_choice"] = "auto"

        headers = {
            "Authorization": f"Bearer {target.api_key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        loopback = _is_loopback(target.base_url)
        timeout = aiohttp.ClientTimeout(total=target.timeout_sec, connect=10)
        async with aiohttp.ClientSession(timeout=timeout, trust_env=not loopback) as sess:
            async with sess.post(url, headers=headers, json=body) as resp:
                raw_txt = await resp.text()
                if resp.status >= 400:
                    raise LLMProviderError(f"HTTP {resp.status}: {raw_txt[:240]}")
                data = json.loads(raw_txt)
                choices = data.get("choices") or []
                if not choices:
                    raise LLMProviderError("Empty choices returned")
                msg = choices[0].get("message") or {}
                content = str(msg.get("content") or "")
                tcalls: list[ToolCallSpec] = []
                for tc in msg.get("tool_calls") or []:
                    fn = tc.get("function") or {}
                    raw_args = fn.get("arguments") or "{}"
                    try:
                        parsed_args = json.loads(raw_args) if isinstance(raw_args, str) else raw_args
                    except Exception:
                        parsed_args = {}
                    if not isinstance(parsed_args, dict):
                        parsed_args = {}
                    tcalls.append(
                        ToolCallSpec(
                            id=str(tc.get("id") or f"call_{uuid.uuid4().hex[:8]}"),
                            name=str(fn.get("name") or ""),
                            arguments=parsed_args,
                        )
                    )
                return CompletionOutput(
                    text=content,
                    tool_calls=tcalls,
                    model=target.model,
                    source_name=target.source_name,
                )

    async def _stream_openai(
        self,
        target: SlotTarget,
        messages: list[ChatMsg],
    ) -> AsyncIterator[str]:
        url = (
            target.base_url
            if target.base_url.endswith("/chat/completions")
            else f"{target.base_url}/chat/completions"
        )
        body = {
            "model": target.model,
            "messages": _build_openai_messages(messages),
            "temperature": target.temperature,
            "max_tokens": target.max_tokens,
            "stream": True,
        }
        headers = {
            "Authorization": f"Bearer {target.api_key}",
            "Content-Type": "application/json",
            "Accept": "text/event-stream",
        }
        loopback = _is_loopback(target.base_url)
        timeout = aiohttp.ClientTimeout(total=target.timeout_sec + 25, sock_read=target.timeout_sec, connect=10)
        async with aiohttp.ClientSession(timeout=timeout, trust_env=not loopback) as sess:
            async with sess.post(url, headers=headers, json=body) as resp:
                if resp.status >= 400:
                    err_txt = (await resp.read()).decode("utf-8", errors="replace")[:240]
                    raise LLMProviderError(f"HTTP {resp.status}: {err_txt}")
                buf = b""
                async for chunk in resp.content.iter_any():
                    buf += chunk
                    while b"\n" in buf:
                        raw_line, buf = buf.split(b"\n", 1)
                        line = raw_line.decode("utf-8", errors="replace").strip()
                        if not line or not line.startswith("data:"):
                            continue
                        payload = line[5:].strip()
                        if not payload:
                            continue
                        if payload == "[DONE]":
                            return
                        try:
                            obj = json.loads(payload)
                        except Exception:
                            continue
                        choices = obj.get("choices") or []
                        if not choices:
                            continue
                        delta = choices[0].get("delta") or {}
                        txt = delta.get("content")
                        if isinstance(txt, str) and txt:
                            yield txt

    async def _complete_gemini(
        self,
        target: SlotTarget,
        messages: list[ChatMsg],
        *,
        tools: list[ToolSchema] | None = None,
    ) -> CompletionOutput:
        url = f"{target.base_url}/models/{target.model}:generateContent"
        body = _build_gemini_payload(target, messages, tools=tools)
        headers = {
            "x-goog-api-key": target.api_key,
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        loopback = _is_loopback(target.base_url)
        timeout = aiohttp.ClientTimeout(total=target.timeout_sec, connect=10)
        async with aiohttp.ClientSession(timeout=timeout, trust_env=not loopback) as sess:
            async with sess.post(url, headers=headers, json=body) as resp:
                raw_txt = await resp.text()
                if resp.status >= 400:
                    raise LLMProviderError(f"Gemini HTTP {resp.status}: {raw_txt[:240]}")
                data = json.loads(raw_txt)
                cands = data.get("candidates") or []
                if not cands:
                    raise LLMProviderError("Gemini returned empty candidates")
                parts = ((cands[0].get("content") or {}).get("parts")) or []
                texts: list[str] = []
                tcalls: list[ToolCallSpec] = []
                for p in parts:
                    if isinstance(p.get("text"), str):
                        texts.append(p["text"])
                    fc = p.get("functionCall")
                    if isinstance(fc, dict) and fc.get("name"):
                        args = fc.get("args")
                        tcalls.append(
                            ToolCallSpec(
                                id=f"call_{uuid.uuid4().hex[:8]}",
                                name=str(fc["name"]),
                                arguments=args if isinstance(args, dict) else {},
                            )
                        )
                return CompletionOutput(
                    text="".join(texts),
                    tool_calls=tcalls,
                    model=target.model,
                    source_name=target.source_name,
                )

    async def _stream_gemini(
        self,
        target: SlotTarget,
        messages: list[ChatMsg],
    ) -> AsyncIterator[str]:
        url = f"{target.base_url}/models/{target.model}:streamGenerateContent?alt=sse"
        body = _build_gemini_payload(target, messages)
        headers = {
            "x-goog-api-key": target.api_key,
            "Content-Type": "application/json",
            "Accept": "text/event-stream",
        }
        loopback = _is_loopback(target.base_url)
        timeout = aiohttp.ClientTimeout(total=target.timeout_sec + 25, sock_read=target.timeout_sec, connect=10)
        async with aiohttp.ClientSession(timeout=timeout, trust_env=not loopback) as sess:
            async with sess.post(url, headers=headers, json=body) as resp:
                if resp.status >= 400:
                    err_txt = (await resp.read()).decode("utf-8", errors="replace")[:240]
                    raise LLMProviderError(f"Gemini HTTP {resp.status}: {err_txt}")
                buf = b""
                async for chunk in resp.content.iter_any():
                    buf += chunk
                    while b"\n" in buf:
                        raw_line, buf = buf.split(b"\n", 1)
                        line = raw_line.decode("utf-8", errors="replace").strip()
                        if not line or not line.startswith("data:"):
                            continue
                        payload = line[5:].strip()
                        if not payload or payload == "[DONE]":
                            continue
                        try:
                            obj = json.loads(payload)
                        except Exception:
                            continue
                        cands = obj.get("candidates") or []
                        if not cands:
                            continue
                        parts = ((cands[0].get("content") or {}).get("parts")) or []
                        for p in parts:
                            txt = p.get("text")
                            if isinstance(txt, str) and txt:
                                yield txt


async def probe_llm_connection(config: ConfigStore, body: dict[str, Any]) -> dict[str, Any]:
    """1-turn connectivity test for Wizard Step 1, Primary Model & Per-Slot Independent Config."""
    raw = config.raw().get("models") or {}
    primary = raw.get("primary") or {}
    slot_name = str(body.get("slot") or "").strip()
    source = str(body.get("source") or "primary").strip()

    if slot_name and slot_name in SLOT_NAMES:
        ov = (raw.get("slot_overrides") or {}).get(slot_name) or {}
        kind = str(body.get("kind") or ov.get("kind") or primary.get("kind") or "openai_compatible").strip()
        base_url = str(body.get("base_url") or ov.get("base_url") or primary.get("base_url") or "").strip().rstrip("/")
        model = str(body.get("model") or ov.get("model") or primary.get("model") or "").strip()
        api_key = (
            str(body.get("api_key") or "").strip()
            or config.resolve_secret(ov)
            or config.resolve_secret(primary)
        )
        source = f"slot_{slot_name}"
    else:
        saved = raw.get("secondary" if source == "secondary" else "primary") or {}
        kind = str(body.get("kind") or saved.get("kind") or "openai_compatible").strip()
        base_url = str(body.get("base_url") or saved.get("base_url") or "").strip().rstrip("/")
        model = str(body.get("model") or saved.get("model") or "").strip()
        api_key = str(body.get("api_key") or "").strip() or config.resolve_secret(saved)

    if not base_url:
        return {"ok": False, "error": "请先填写接口地址（Base URL）"}
    if not api_key:
        return {"ok": False, "error": "请先填写 API Key"}
    if not model:
        return {"ok": False, "error": "请先填写模型名称"}

    router = FiveSlotRouter(config)
    target = SlotTarget(
        slot="fast_gate",
        source_name=source,
        kind=kind,
        base_url=base_url,
        api_key=api_key,
        model=model,
        temperature=0.1,
        max_tokens=128,
        timeout_sec=30.0,
    )
    t0 = time.perf_counter()
    try:
        msgs = [ChatMsg(role="user", content="请只回复四个字：共鸣成功")]
        if kind == "gemini":
            res = await router._complete_gemini(target, msgs)
        else:
            res = await router._complete_openai(target, msgs)
        dt_ms = round((time.perf_counter() - t0) * 1000, 1)
        return {
            "ok": True,
            "latency_ms": dt_ms,
            "model": model,
            "reply_preview": res.text.strip().replace("\n", " ")[:48] or "共鸣成功",
        }
    except Exception as exc:
        return {"ok": False, "error": str(exc)[:240]}
