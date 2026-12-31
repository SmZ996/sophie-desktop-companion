# -*- coding: utf-8 -*-
"""
Streaming `[exp:...][posture:...][motion:...][ja:...]` tag parser, sentence chunker & Japanese kana gatekeeper.

Guarantees:
1. Partial tags split across arbitrary SSE chunks NEVER leak into the Chinese subtitle bubble.
2. Stage-direction parentheticals `（轻笑）` stay visible in the bubble but are stripped before TTS.
3. Hard Japanese kana gatekeeper prevents Chinese characters from accidentally entering Japanese TTS.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
import re

from companion_core.config import SOPHIE_EXPRESSIONS, SOPHIE_MOTIONS, SOPHIE_POSTURES

_EXPR_MAP: dict[str, str] = {name.lower(): name for name in SOPHIE_EXPRESSIONS}
_EXPR_ALIASES: dict[str, str] = {
    "smile": "happy",
    "joy": "happy",
    "starry": "excited",
    "starry_excited": "excited",
    "curious": "thinking",
    "think": "thinking",
    "blush": "shy",
    "embarrassed": "shy",
    "sad": "pout",
    "angry": "pout",
    "smug": "proud",
    "cat": "proud",
    "sleepy": "calm",
    "gentle": "soft",
    "warm": "soft",
}
_POSTURE_MAP: dict[str, str] = {name.lower(): name for name in SOPHIE_POSTURES}
_MOTION_MAP: dict[str, str] = {name.lower(): name for name in SOPHIE_MOTIONS}
_MOTION_ALIASES: dict[str, str] = {
    "wave": "greet",
    "hello": "greet",
    "pat": "headpat",
    "jump": "bounce",
    "hop": "bounce",
    "lean": "curious_lean",
    "sway": "lean_sway",
    "hum": "humming",
    "shock": "startle",
    "eureka": "bounce",
}

_VALID_PREFIXES = ("exp:", "posture:", "pose:", "motion:", "ja:", "jp:")
_MAX_TAG_LEN = 56
_MAX_SPOKEN_TAG_LEN = 520
_SENTENCE_DELIMS = frozenset("。！？!?；;\n")
_CLAUSE_DELIMS = frozenset("，,、")
_OPEN_PARENS = frozenset("（(【")
_CLOSE_PARENS = frozenset("）)】")
_CLOSERS = frozenset("」』）)】\"'”’~～")

STAGE_DIRECTION_RE = re.compile(r"(?:（[^（）]{1,28}）|\([^()\n]{1,28}\)|【[^【】]{1,28}】)")


def clean_spoken_text(raw_text: str) -> str:
    """Strip parenthetical stage directions such as `（轻笑）` so TTS never reads them out loud."""
    cleaned = STAGE_DIRECTION_RE.sub("", raw_text or "").strip()
    if not cleaned or not any(ch.isalnum() for ch in cleaned):
        return ""
    return cleaned


def is_valid_japanese_voice_line(text: str, *, allow_ascii_only: bool = False) -> bool:
    """Hard Japanese kana gatekeeper: blocks Chinese lines without real Hiragana/Katakana from Japanese TTS."""
    cleaned = clean_spoken_text(text)
    if not cleaned:
        return False
    has_kana = any(
        ("\u3041" <= ch <= "\u3096") or ("\u30a1" <= ch <= "\u30fa")
        for ch in cleaned
    )
    if has_kana:
        return True
    if not allow_ascii_only:
        return False
    has_cjk = any("\u4e00" <= ch <= "\u9fff" for ch in cleaned)
    return not has_cjk


def speakable_unit_count(raw_text: str) -> int:
    cleaned = clean_spoken_text(raw_text)
    if not cleaned:
        return 0
    units = 0
    in_ascii = False
    for ch in cleaned:
        if ch.isascii() and ch.isalnum():
            if not in_ascii:
                units += 2
                in_ascii = True
        elif in_ascii and ch in ("'", "’"):
            continue
        else:
            in_ascii = False
            if ch.isalnum():
                units += 1
    return units


def is_duplicate_fallback_ja(candidate_ja: str, prior_explicit_ja: str) -> bool:
    def _chars(t: str) -> str:
        return "".join(
            c
            for c in clean_spoken_text(t)
            if ("\u3041" <= c <= "\u3096") or ("\u30a1" <= c <= "\u30fa") or ("\u4e00" <= c <= "\u9fff")
        )

    cand = _chars(candidate_ja)
    prior = _chars(prior_explicit_ja)
    if len(cand) < 4 or len(prior) < 6:
        return False
    win = min(len(prior), max(len(cand) + 6, int(len(cand) * 1.4)))
    tail = prior[-win:]
    if cand in tail or tail in cand:
        return True
    c_cnt = Counter(cand)
    t_cnt = Counter(tail)
    shared = sum(min(cnt, t_cnt[ch]) for ch, cnt in c_cnt.items())
    return (shared / len(cand)) >= 0.74


def normalize_expression(raw: str | None) -> str | None:
    if not raw:
        return None
    key = raw.strip().lower()
    return _EXPR_MAP.get(key) or _EXPR_ALIASES.get(key)


def normalize_posture(raw: str | None) -> str | None:
    if not raw:
        return None
    key = raw.strip().lower()
    if key in _POSTURE_MAP:
        return _POSTURE_MAP[key]
    return None


def normalize_motion(raw: str | None) -> str | None:
    if not raw:
        return None
    key = raw.strip().lower()
    return _MOTION_MAP.get(key) or _MOTION_ALIASES.get(key)


def _is_potential_tag_prefix(candidate: str) -> bool:
    low = candidate.lower()
    if not low:
        return True
    for prefix in _VALID_PREFIXES:
        if prefix.startswith(low) or low.startswith(prefix):
            return True
    return False


def _max_buf_for(candidate: str) -> int:
    low = candidate.lower()
    if low.startswith("ja:") or low.startswith("jp:"):
        return _MAX_SPOKEN_TAG_LEN
    return _MAX_TAG_LEN


def _parse_tag_inner(inner: str) -> tuple[str | None, str | None, str | None, str | None] | None:
    low = inner.lower()
    if low.startswith("exp:"):
        return (normalize_expression(inner[4:]), None, None, None)
    if low.startswith("posture:"):
        val = inner[8:].strip()
        pos = normalize_posture(val)
        mot = None if pos else normalize_motion(val)
        return (None, pos, mot, None)
    if low.startswith("pose:"):
        val = inner[5:].strip()
        pos = normalize_posture(val)
        mot = None if pos else normalize_motion(val)
        return (None, pos, mot, None)
    if low.startswith("motion:"):
        val = inner[7:].strip()
        mot = normalize_motion(val)
        pos = None if mot else normalize_posture(val)
        return (None, pos, mot, None)
    if low.startswith("ja:") or low.startswith("jp:"):
        spk = inner[3:].strip()
        return (None, None, None, spk or None)
    return None


def _split_spoken_sentences(spoken: str) -> list[str]:
    raw = (spoken or "").strip()
    if not raw:
        return []
    parts: list[str] = []
    buf: list[str] = []
    n = len(raw)
    i = 0
    while i < n:
        ch = raw[i]
        buf.append(ch)
        if ch in _SENTENCE_DELIMS:
            while i + 1 < n and (raw[i + 1] in _SENTENCE_DELIMS or raw[i + 1] in _CLOSERS):
                i += 1
                buf.append(raw[i])
            piece = "".join(buf).strip()
            if piece:
                parts.append(piece)
            buf = []
        i += 1
    tail = "".join(buf).strip()
    if tail:
        parts.append(tail)
    return parts


def _should_hold_for_ja_continuation(chunk_text: str, pending_spoken: list[str], soft_max: int) -> bool:
    if len(pending_spoken) != 1 or len(chunk_text) >= soft_max:
        return False
    sub_units = speakable_unit_count(chunk_text)
    if sub_units == 0:
        return False
    ja_line = pending_spoken[0]
    ja_units = speakable_unit_count(ja_line)
    if sub_units <= 4 and ja_units >= sub_units + 6:
        return True
    has_pause = any(c in ja_line for c in ("、", "，", ",", "…", "‥", "―", "—", "　", " "))
    if has_pause and ja_units >= sub_units + 8 and ja_units >= int(sub_units * 1.8):
        return True
    return False


@dataclass
class ParsedSegment:
    text: str = ""
    expression: str | None = None
    posture: str | None = None
    motion: str | None = None
    spoken_text: str | None = None


@dataclass
class EmittedBubbleChunk:
    text: str
    expression: str | None = None
    posture: str | None = None
    motion: str | None = None
    spoken_text: str | None = None


class StreamingTagStripper:
    """Zero-leak incremental bracket tag stripper across arbitrary SSE token boundaries."""

    def __init__(self) -> None:
        self._buf: str = ""
        self._in_tag: bool = False
        self._trim_leading_space: bool = False

    def feed_segments(self, chunk: str) -> list[ParsedSegment]:
        segments: list[ParsedSegment] = []
        out_chars: list[str] = []
        expression: str | None = None
        posture: str | None = None
        motion: str | None = None
        spoken_parts: list[str] = []

        def _flush() -> None:
            nonlocal out_chars, expression, posture, motion, spoken_parts
            txt = "".join(out_chars)
            spk = " ".join(spoken_parts).strip() or None
            if txt or expression is not None or posture is not None or motion is not None or spk is not None:
                segments.append(
                    ParsedSegment(
                        text=txt,
                        expression=expression,
                        posture=posture,
                        motion=motion,
                        spoken_text=spk,
                    )
                )
            out_chars = []
            expression = None
            posture = None
            motion = None
            spoken_parts = []

        for ch in chunk:
            if not self._in_tag:
                if ch == "[":
                    self._in_tag = True
                    self._buf = ""
                else:
                    if self._trim_leading_space and ch in (" ", "\t"):
                        continue
                    self._trim_leading_space = False
                    out_chars.append(ch)
                continue

            if ch == "]":
                parsed = _parse_tag_inner(self._buf)
                self._in_tag = False
                if parsed is not None:
                    if out_chars:
                        _flush()
                    expr, pos, mot, spk = parsed
                    if expr is not None:
                        expression = expr
                    if pos is not None:
                        posture = pos
                    if mot is not None:
                        motion = mot
                    if spk is not None:
                        spoken_parts.append(spk)
                    if not out_chars:
                        self._trim_leading_space = True
                else:
                    out_chars.extend(["[", self._buf, "]"])
                    self._trim_leading_space = False
                self._buf = ""
                continue

            if ch == "[":
                out_chars.extend(["[", self._buf])
                self._buf = ""
                self._trim_leading_space = False
                continue

            self._buf += ch
            if not _is_potential_tag_prefix(self._buf) or len(self._buf) > _max_buf_for(self._buf):
                out_chars.extend(["[", self._buf])
                self._buf = ""
                self._in_tag = False
                self._trim_leading_space = False

        _flush()
        return segments

    def flush(self) -> ParsedSegment:
        if not self._in_tag:
            return ParsedSegment()
        raw = self._buf
        self._buf = ""
        self._in_tag = False
        low = raw.lower()
        if any(low.startswith(p) or p.startswith(low) for p in _VALID_PREFIXES) and raw:
            return ParsedSegment()
        return ParsedSegment(text="[" + raw)


class StreamingBubbleChunker:
    """Pairs `[exp][posture][motion][ja]` tags with Chinese subtitle sentences in streaming fashion."""

    def __init__(self, *, soft_max_chars: int = 88) -> None:
        self._stripper = StreamingTagStripper()
        self._soft_max = soft_max_chars
        self._text_buf: str = ""
        self._pending_expr: str | None = None
        self._pending_posture: str | None = None
        self._pending_motion: str | None = None
        self._pending_spoken: list[str] = []
        self._paren_depth: int = 0
        self._flush_on_paren_close: bool = False

    def _consume_seg(
        self,
        seg: ParsedSegment,
        batch_out: list[EmittedBubbleChunk] | None = None,
    ) -> list[EmittedBubbleChunk]:
        emitted: list[EmittedBubbleChunk] = []
        if seg.spoken_text and (self._pending_spoken or self._text_buf.strip()):
            leftover = " ".join(self._pending_spoken).strip() or None
            if self._text_buf.strip():
                chunk_text = self._text_buf.strip()
                self._text_buf = ""
                self._paren_depth = 0
                self._flush_on_paren_close = False
                speakable = speakable_unit_count(chunk_text) > 0
                emitted.append(
                    EmittedBubbleChunk(
                        text=chunk_text,
                        expression=self._pending_expr,
                        posture=self._pending_posture,
                        motion=self._pending_motion,
                        spoken_text=leftover if speakable else None,
                    )
                )
                if speakable:
                    self._pending_spoken = []
                    leftover = None
                self._pending_expr = None
                self._pending_posture = None
                self._pending_motion = None

            if leftover:
                prev = emitted[-1] if emitted else (batch_out[-1] if batch_out else None)
                if prev is not None:
                    prev.spoken_text = f"{prev.spoken_text} {leftover}".strip() if prev.spoken_text else leftover
                else:
                    emitted.append(
                        EmittedBubbleChunk(
                            text="",
                            expression=self._pending_expr,
                            posture=self._pending_posture,
                            motion=self._pending_motion,
                            spoken_text=leftover,
                        )
                    )
                    self._pending_expr = None
                    self._pending_posture = None
                    self._pending_motion = None
                self._pending_spoken = []

        if seg.expression is not None:
            self._pending_expr = seg.expression
        if seg.posture is not None:
            self._pending_posture = seg.posture
        if seg.motion is not None:
            self._pending_motion = seg.motion
        if seg.spoken_text:
            self._pending_spoken.extend(_split_spoken_sentences(seg.spoken_text))

        text = seg.text
        n = len(text)
        i = 0
        while i < n:
            ch = text[i]
            self._text_buf += ch
            if ch in _OPEN_PARENS:
                self._paren_depth += 1
            elif ch in _CLOSE_PARENS and self._paren_depth > 0:
                self._paren_depth -= 1

            is_delim = ch in _SENTENCE_DELIMS or (
                ch in _CLAUSE_DELIMS and len(self._text_buf) >= self._soft_max
            )
            if is_delim:
                while i + 1 < n and (text[i + 1] in _SENTENCE_DELIMS or text[i + 1] in _CLOSERS):
                    i += 1
                    nxt = text[i]
                    self._text_buf += nxt
                    if nxt in _CLOSE_PARENS and self._paren_depth > 0:
                        self._paren_depth -= 1

            if is_delim and self._paren_depth > 0 and len(self._text_buf) < self._soft_max:
                self._flush_on_paren_close = True
            else:
                should_flush = is_delim or (self._flush_on_paren_close and self._paren_depth == 0)
                if should_flush and not _should_hold_for_ja_continuation(
                    self._text_buf, self._pending_spoken, self._soft_max
                ):
                    self._flush_on_paren_close = False
                    self._paren_depth = 0
                    chunk_text = self._text_buf.strip()
                    self._text_buf = ""
                    if chunk_text:
                        speakable = speakable_unit_count(chunk_text) > 0
                        spoken_one = self._pending_spoken.pop(0) if (speakable and self._pending_spoken) else None
                        emitted.append(
                            EmittedBubbleChunk(
                                text=chunk_text,
                                expression=self._pending_expr,
                                posture=self._pending_posture,
                                motion=self._pending_motion,
                                spoken_text=spoken_one,
                            )
                        )
                        self._pending_expr = None
                        self._pending_posture = None
                        self._pending_motion = None
            i += 1
        return emitted

    def feed(self, token_chunk: str) -> list[EmittedBubbleChunk]:
        out: list[EmittedBubbleChunk] = []
        for seg in self._stripper.feed_segments(token_chunk):
            out.extend(self._consume_seg(seg, out))
        return out

    def finish(self) -> list[EmittedBubbleChunk]:
        emitted = self._consume_seg(self._stripper.flush())
        tail = self._text_buf.strip()
        self._text_buf = ""
        spoken_joined = " ".join(self._pending_spoken).strip() or None
        if (
            tail
            or self._pending_expr is not None
            or self._pending_posture is not None
            or self._pending_motion is not None
            or spoken_joined is not None
        ):
            emitted.append(
                EmittedBubbleChunk(
                    text=tail,
                    expression=self._pending_expr,
                    posture=self._pending_posture,
                    motion=self._pending_motion,
                    spoken_text=spoken_joined,
                )
            )
            self._pending_expr = None
            self._pending_posture = None
            self._pending_motion = None
            self._pending_spoken = []
        return emitted


def strip_all_tags_to_plain(raw: str) -> str:
    """Utility to extract clean Chinese display text from any tagged string."""
    chunker = StreamingBubbleChunker(soft_max_chars=5000)
    parts = chunker.feed(raw or "") + chunker.finish()
    return "".join(p.text for p in parts).strip()
