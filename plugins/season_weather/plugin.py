# -*- coding: utf-8 -*-
"""
Seasonal Solar Terms, Birthday/Anniversary & Low-Frequency Weather Plugin (`plugins/season_weather/plugin.py`).

Implements `PluginContext v1` (`PLUGIN_META` + `setup(ctx)`) and exposes `SeasonWeatherService`
for direct unit testing. Zero external dependencies beyond `aiohttp` and Python 3.14 stdlib.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from datetime import date, datetime
import re
import time
from typing import Any
from urllib.parse import quote

import aiohttp

PLUGIN_META = {
    "name": "节气纪念日与天气感知插件",
    "version": "1.0.0",
    "description": "纯标准库二十四节气/生日/节日检测与免定位低频天气感知（常态晴天 0 Token 开销）",
}

# 21st-century (2000-2099) Shouxing solar-term constants:
# month -> ((name_a, c_a, {year: delta}), (name_b, c_b, {year: delta}))
_SOLAR_TERMS_21C: dict[int, tuple[tuple[str, float, dict[int, int]], tuple[str, float, dict[int, int]]]] = {
    1: (("小寒", 5.4055, {2019: -1}), ("大寒", 20.12, {2082: 1})),
    2: (("立春", 3.87, {}), ("雨水", 18.73, {2026: -1})),
    3: (("惊蛰", 5.63, {}), ("春分", 20.646, {2084: 1})),
    4: (("清明", 4.81, {}), ("谷雨", 20.1, {})),
    5: (("立夏", 5.52, {}), ("小满", 21.04, {2008: 1})),
    6: (("芒种", 5.678, {}), ("夏至", 21.37, {})),
    7: (("小暑", 7.108, {2016: 1}), ("大暑", 22.83, {2022: 1})),
    8: (("立秋", 7.5, {2002: 1}), ("处暑", 23.13, {})),
    9: (("白露", 7.646, {2027: 1}), ("秋分", 23.042, {2042: 1})),
    10: (("寒露", 8.318, {}), ("霜降", 23.438, {2089: 1})),
    11: (("立冬", 7.438, {2089: 1}), ("小雪", 22.36, {})),
    12: (("大雪", 7.18, {}), ("冬至", 21.94, {2021: -1})),
}

_SPRING_TERMS = frozenset({"立春", "雨水", "惊蛰", "春分", "清明", "谷雨"})
_SUMMER_TERMS = frozenset({"立夏", "小满", "芒种", "夏至", "小暑", "大暑"})
_AUTUMN_TERMS = frozenset({"立秋", "处暑", "白露", "秋分", "寒露", "霜降"})
_WINTER_TERMS = frozenset({"立冬", "小雪", "大雪", "冬至", "小寒", "大寒"})

_WEATHER_PARTICLE_MAP = {
    "rain": "raindrops",
    "storm": "raindrops",
    "snow": "snowflakes",
    "cold_wave": "snowflakes",
}

_NOTABLE_WEATHER_KINDS = frozenset({"rain", "snow", "storm", "cold_wave", "heat_wave"})

_OCCASION_SOPHIE_CUES = {
    "birthday": "今天是搭档的生日！若 is_first_today=true，请带着满满的惊喜与星屑礼花感向搭档送上最真挚的生日祝福（可以提想亲手为搭档调合生日甜点或护身符）！",
    "holiday": "今天是辞旧迎新的特别节日！若 is_first_today=true，请用炼金工房温暖欢快的口吻向搭档道一声节日快乐。",
    "anniversary": "今天是值得纪念的特别日子！若 is_first_today=true，请自然流露珍惜彼此陪伴的心意。",
    "solar_term": "今天恰逢现实节气更替！若 is_first_today=true，可在问候里顺带提半句基尔亨·贝尔应季草药、炉火或换季添衣的小叮嘱。",
}

_WEATHER_SOPHIE_CUES = {
    "rain": "搭档窗外正在下雨，说话时可自然带出听雨煮热茶、提醒出门带伞的温柔关怀（严禁生硬播报英文状态码）。",
    "storm": "搭档窗外有雷雨风声，可贴心提醒关好窗户、安心待在屋里陪他。",
    "snow": "搭档窗外正在飘雪或天寒地冻，可像围在工坊炼金釜炉火旁一样叮嘱搭档保暖暖手。",
    "cold_wave": "搭档那边气温骤降很冷，可顺口提醒披件外套或喝杯热乎饮品别着凉。",
    "heat_wave": "搭档那边天气炎热，可提议用冰凉井水镇一壶薄荷茶解暑补水。",
}


def compute_solar_term(d: date) -> str | None:
    """Compute the Chinese 24 solar term for `d` (2000-2099) using pure stdlib math."""
    if not (2000 <= d.year <= 2099):
        return None
    pair = _SOLAR_TERMS_21C.get(d.month)
    if pair is None:
        return None
    y = d.year % 100
    leap_adj = (y - 1) // 4
    for name, c_val, overrides in pair:
        day = int(y * 0.2422 + c_val) - leap_adj + overrides.get(d.year, 0)
        if d.day == day:
            return name
    return None


def _normalize_mmdd(raw: str) -> str:
    s = (raw or "").strip()
    if not s:
        return ""
    m = re.match(r"^(\d{1,2})[-/](\d{1,2})$", s)
    if not m:
        return ""
    month, day = int(m.group(1)), int(m.group(2))
    if not (1 <= month <= 12 and 1 <= day <= 31):
        return ""
    return f"{month:02d}-{day:02d}"


def _solar_term_particle(term: str) -> str:
    if term in _SPRING_TERMS:
        return "spring_petals"
    if term in _SUMMER_TERMS:
        return "summer_fireflies"
    if term in _AUTUMN_TERMS:
        return "autumn_leaves"
    if term in _WINTER_TERMS:
        return "snowflakes"
    return ""


def detect_special_occasion(
    d: date,
    *,
    user_birthday_mmdd: str = "",
    custom_anniversaries: dict[str, str] | None = None,
) -> dict[str, Any] | None:
    """Detect birthday, New Year's Day, New Year's Eve, custom anniversaries, or solar term."""
    mmdd = f"{d.month:02d}-{d.day:02d}"
    bday = _normalize_mmdd(user_birthday_mmdd)

    if bday and mmdd == bday:
        return {
            "occasion_code": f"birthday:{mmdd}",
            "occasion_name": "玩家生日",
            "category": "birthday",
            "particle_effect": "starlight_fireworks",
        }
    if mmdd == "01-01":
        return {
            "occasion_code": "holiday:new_year",
            "occasion_name": "元旦",
            "category": "holiday",
            "particle_effect": "starlight_fireworks",
        }
    if mmdd == "12-31":
        return {
            "occasion_code": "holiday:new_years_eve",
            "occasion_name": "跨年夜",
            "category": "holiday",
            "particle_effect": "starlight_fireworks",
        }
    if custom_anniversaries:
        for k, label in custom_anniversaries.items():
            if _normalize_mmdd(k) == mmdd:
                return {
                    "occasion_code": f"anniversary:{mmdd}",
                    "occasion_name": str(label).strip() or "纪念日",
                    "category": "anniversary",
                    "particle_effect": "starlight_fireworks",
                }

    term = compute_solar_term(d)
    if term:
        return {
            "occasion_code": f"solar_term:{term}",
            "occasion_name": term,
            "category": "solar_term",
            "particle_effect": _solar_term_particle(term),
        }
    return None


def normalize_weather_kind(desc: str, temp_c: float | None = None) -> str:
    """Normalize raw weather description & temperature into standard `weather_kind` enum."""
    low = (desc or "").lower()
    if any(k in low for k in ("thunder", "storm", "雷", "暴")):
        return "storm"
    if any(k in low for k in ("snow", "blizzard", "sleet", "雪")):
        return "snow"
    if any(k in low for k in ("rain", "drizzle", "shower", "雨")):
        return "rain"
    if any(k in low for k in ("fog", "mist", "haze", "雾", "霾")):
        return "fog"
    if temp_c is not None and temp_c <= 2.0:
        return "cold_wave"
    if temp_c is not None and temp_c >= 35.0:
        return "heat_wave"
    if any(k in low for k in ("cloud", "overcast", "阴", "多云")):
        return "cloudy"
    if any(k in low for k in ("clear", "sun", "晴")):
        return "clear"
    return "unknown"


async def _default_wttr_fetcher(city: str) -> dict[str, Any]:
    url = f"https://wttr.in/{quote(city.strip())}?format=j1"
    timeout = aiohttp.ClientTimeout(total=2.5)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        async with session.get(url) as resp:
            resp.raise_for_status()
            data = await resp.json(content_type=None)
    cur = (data.get("current_condition") or [{}])[0]
    temp_c = float(cur.get("temp_C", 20.0))
    desc_list = cur.get("weatherDesc") or [{}]
    desc = str((desc_list[0] or {}).get("value") or "")
    return {"city": city, "temp_c": temp_c, "description": desc}


class SeasonWeatherService:
    """Core service for daily occasion deduplication, weather caching/circuit-breaking, and prompt blocks."""

    CACHE_TTL_SEC = 2700.0
    BREAKER_TTL_SEC = 900.0

    def __init__(
        self,
        db: Any,
        config: Any,
        *,
        weather_fetcher: Callable[[str], Awaitable[dict[str, Any]]] | None = None,
    ) -> None:
        self.db = db
        self.config = config
        self._weather_fetcher = weather_fetcher or _default_wttr_fetcher
        self._schema_ready = False
        self._enabled_override: bool | None = None
        self._weather_cache: dict[str, tuple[float, dict[str, Any]]] = {}
        self._breaker_until: float = 0.0

    def ensure_schema(self) -> None:
        if self._schema_ready:
            return
        conn = self.db.ensure_open()
        with self.db._lock:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS seasonal_occasion_log (
                    date_str TEXT NOT NULL,
                    occasion_code TEXT NOT NULL,
                    triggered_ts REAL NOT NULL,
                    PRIMARY KEY (date_str, occasion_code)
                );
                """
            )
            conn.commit()
        self._schema_ready = True

    def _cfg(self) -> dict[str, Any]:
        raw = self.config.raw() if hasattr(self.config, "raw") else {}
        return dict(raw.get("season_weather") or {})

    def is_enabled(self) -> bool:
        if self._enabled_override is not None:
            return self._enabled_override
        return bool(self._cfg().get("enabled", True))

    def set_enabled(self, enabled: bool) -> None:
        self._enabled_override = bool(enabled)

    def claim_daily_first_occasion(self, d: date, occasion_code: str, now_ts: float | None = None) -> bool:
        """Return True on first claim for `(date_str, occasion_code)`, False on subsequent calls."""
        self.ensure_schema()
        date_str = d.isoformat()
        ts = float(now_ts if now_ts is not None else time.time())
        conn = self.db.ensure_open()
        with self.db._lock:
            cur = conn.execute(
                """
                INSERT OR IGNORE INTO seasonal_occasion_log (date_str, occasion_code, triggered_ts)
                VALUES (?, ?, ?)
                """,
                (date_str, occasion_code, ts),
            )
            conn.commit()
            return cur.rowcount > 0

    async def get_weather(self, *, now_ts: float | None = None) -> dict[str, Any] | None:
        """Fetch weather with 45-min memory cache and 15-min silent circuit breaker."""
        cfg = self._cfg()
        if not self.is_enabled() or not bool(cfg.get("weather_enabled", False)):
            return None
        city = str(cfg.get("city") or "").strip()
        if not city:
            return None

        now = float(now_ts if now_ts is not None else time.time())
        cached = self._weather_cache.get(city)
        if cached is not None and (now - cached[0]) < self.CACHE_TTL_SEC:
            return cached[1]

        if now < self._breaker_until:
            return cached[1] if cached is not None else None

        try:
            raw = await asyncio.wait_for(self._weather_fetcher(city), timeout=2.5)
            temp_c = float(raw["temp_c"]) if raw.get("temp_c") is not None else None
            desc = str(raw.get("description") or "")
            kind = normalize_weather_kind(desc, temp_c)
            result = {
                "city": city,
                "temp_c": temp_c,
                "description": desc,
                "weather_kind": kind,
                "particle_effect": _WEATHER_PARTICLE_MAP.get(kind, ""),
            }
            self._weather_cache[city] = (now, result)
            return result
        except Exception:
            self._breaker_until = now + self.BREAKER_TTL_SEC
            return cached[1] if cached is not None else None

    async def build_prompt_block(
        self,
        _ctx_payload: dict[str, Any] | None = None,
        *,
        target_date: date | None = None,
        now_ts: float | None = None,
    ) -> str:
        """Return empty string on ordinary clear days (0 Token overhead); structured block otherwise."""
        if not self.is_enabled():
            return ""
        cfg = self._cfg()
        d = target_date or datetime.now().date()
        occasion = detect_special_occasion(
            d,
            user_birthday_mmdd=str(cfg.get("birthday_mmdd") or ""),
            custom_anniversaries=cfg.get("custom_anniversaries") if isinstance(cfg.get("custom_anniversaries"), dict) else None,
        )
        weather = await self.get_weather(now_ts=now_ts)
        notable_weather = weather is not None and weather.get("weather_kind") in _NOTABLE_WEATHER_KINDS

        if occasion is None and not notable_weather:
            return ""

        parts: list[str] = [f"[环境历法状态 date={d.isoformat()}"]
        cues: list[str] = []
        if occasion is not None:
            is_first = self.claim_daily_first_occasion(d, occasion["occasion_code"], now_ts=now_ts)
            parts.append(
                f"occasion={occasion['occasion_name']}({occasion['category']}) "
                f"is_first_today={str(is_first).lower()} particle_effect={occasion['particle_effect']}"
            )
            cue_occ = _OCCASION_SOPHIE_CUES.get(str(occasion.get("category") or ""))
            if cue_occ:
                cues.append(cue_occ)
        if notable_weather and weather is not None:
            parts.append(
                f"weather={weather['weather_kind']} temp_c={weather['temp_c']} "
                f"city={weather['city']} weather_particle={weather['particle_effect']}"
            )
            cue_w = _WEATHER_SOPHIE_CUES.get(str(weather.get("weather_kind") or ""))
            if cue_w:
                cues.append(cue_w)
        header = " | ".join(parts) + "]"
        if cues:
            return header + "\n" + "\n".join(f"- {c}" for c in cues)
        return header

    async def query_calendar_and_weather(
        self,
        *,
        target_date: date | None = None,
        now_ts: float | None = None,
    ) -> dict[str, Any]:
        """Structured payload for `atelier_calendar_and_weather` tool."""
        cfg = self._cfg()
        d = target_date or datetime.now().date()
        occasion = detect_special_occasion(
            d,
            user_birthday_mmdd=str(cfg.get("birthday_mmdd") or ""),
            custom_anniversaries=cfg.get("custom_anniversaries") if isinstance(cfg.get("custom_anniversaries"), dict) else None,
        )
        weather = await self.get_weather(now_ts=now_ts)
        return {
            "date": d.isoformat(),
            "solar_term": compute_solar_term(d),
            "occasion": occasion,
            "weather": weather,
        }


def setup(ctx: Any) -> SeasonWeatherService:
    service = SeasonWeatherService(ctx.db, ctx.config)

    ctx.add_tray_toggle(
        "season_weather_toggle",
        "节气纪念日与天气感知",
        initial=service.is_enabled(),
        on_toggle=service.set_enabled,
    )

    async def _prompt_provider(payload: dict[str, Any]) -> str:
        return await service.build_prompt_block(payload)

    ctx.add_prompt_block(_prompt_provider)

    async def _tool_handler(_args: dict[str, Any]) -> dict[str, Any]:
        return await service.query_calendar_and_weather()

    ctx.register_tool(
        {
            "name": "atelier_calendar_and_weather",
            "description": "查询当前现实日期、二十四节气、玩家生日/纪念日以及城市天气状态。",
            "parameters": {"type": "object", "properties": {}, "required": []},
        },
        _tool_handler,
        trigger_keywords=["今天天气", "外面下雨", "下雪", "今天什么节气", "什么日子", "我的生日"],
    )
    return service
