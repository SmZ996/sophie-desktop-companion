# -*- coding: utf-8 -*-
"""
Official Built-in Plugin 1 · `affection_system` (MaiBot `feyumy.affection-system` Dual-Source Port).

Implements Design §3.2 exclusively through the standard `PluginContext v1` 5-socket API:
- 6 Atelier-themed relationship tiers `[-20, 100]` (initial `10.0`), with optional `"warm_bestie"` vs `"open_romance"` cap.
- Pre-reply pure attitude hint injection (`ctx.add_prompt_block`, ZERO `<function_calls>` leakage).
- Post-reply async JSON scoring via `Slot A` (`ctx.llm_generate(slot="fast_gate")`) scaled by era multiplier (`1.2x` vs `0.9x`).
- Dual relationship damping:
  1) High-tier damping (`score > 40` -> negative delta `× 0.5`).
  2) Negative spiral damping (after 3 consecutive negatives in one day, each negative delta `× 0.5`), plus 60s eval cooldown & daily cap.
  3) Moral-policing immunity: complaining about work/game devs/memes NEVER deducts affection; sincere apology at low affection breaks ice normally.
- Desktop physical touch linkage: daily first greeting (`+0.5`), gentle headpat/touch (`+0.2` up to daily `+1.5` cap), deliberate spam shake/poke (`-0.3`).
- Full UI panel inspection, manual score override, and `Locked` freeze toggle.
"""

from __future__ import annotations

import json
import re
import time
from typing import Any

PLUGIN_META = {
    "name": "六级搭档好感度系统 (MaiBot feyumy Port)",
    "version": "1.0.0",
    "description": "回复前纯态度注入 + 回复后 Slot A 异步 JSON 打分 + 双重阻尼 + 桌面物理触摸联动 + 锁定管理",
}

TIERS: list[dict[str, Any]] = [
    {
        "min": -20.0,
        "max": 0.0,
        "id": "guarded",
        "name": "戒备疏远",
        "badge": "Lv.0 戒备疏远",
        "hint": "你目前对搭档还有些戒备和委屈，说话保持礼貌但拘谨的距离感，句子简短克制，不主动撒娇或凑近。",
    },
    {
        "min": 0.0,
        "max": 10.0,
        "id": "acquaintance",
        "name": "隔屏初识",
        "badge": "Lv.1 隔屏初识",
        "hint": "你刚透过共鸣水晶认识搭档不久，态度友善客气又带一点生疏的小心翼翼，怕打扰对方忙正事。",
    },
    {
        "min": 10.0,
        "max": 20.0,
        "id": "partner",
        "name": "共鸣搭档",
        "badge": "Lv.2 共鸣搭档",
        "hint": "你们已经自然熟络起来啦！你会开朗地分享基尔亨·贝尔工坊里的调合日常，对玻璃板这边的世界大方发问。",
    },
    {
        "min": 20.0,
        "max": 40.0,
        "id": "bestie",
        "name": "工坊挚友",
        "badge": "Lv.3 工坊挚友",
        "hint": "你们是非常默契信任的挚友！语气温暖活泼，常做叉腰、摇药水瓶等俏皮小动作，会主动关心他的作息与心情。",
    },
    {
        "min": 40.0,
        "max": 70.0,
        "id": "close_reliance",
        "name": "亲密依赖",
        "badge": "Lv.4 亲密依赖",
        "hint": "你已经把搭档的桌面当成第二个家了，毫无防备地依赖他，偶尔会软软地撒娇、护短或小声吐槽，满心都是陪伴的欢喜。",
    },
    {
        "min": 70.0,
        "max": 100.1,
        "id": "special_bond",
        "name": "特别羁绊",
        "badge": "Lv.5 特别羁绊",
        "hint_romance": "他对你是独一无二、最特别的人！语气里带着藏不住的偏心、温柔依恋与一点害羞的微甜思慕（但依然自然纯净不油腻）。",
        "hint_bestie": "你们拥有跨越两个世界最深厚的灵魂挚友羁绊！彼此无条件信任、默契满分，像家人与一辈子的头号搭档一样温暖守护。",
    },
]

_JSON_OBJ_RE = re.compile(r"\{[^{}]*\}", re.DOTALL)


def resolve_tier(score: float, cap_mode: str = "open_romance") -> dict[str, Any]:
    s = max(-20.0, min(100.0, float(score)))
    chosen = TIERS[2]
    for t in TIERS:
        if t["min"] <= s < t["max"]:
            chosen = t
            break
    if chosen["id"] == "special_bond":
        is_bestie_cap = cap_mode == "warm_bestie"
        return {
            "id": chosen["id"],
            "name": "生死挚友" if is_bestie_cap else "特别羁绊 · 思慕",
            "badge": "Lv.5 生死挚友" if is_bestie_cap else "Lv.5 特别羁绊",
            "min": 70.0,
            "max": 100.0,
            "hint": chosen["hint_bestie"] if is_bestie_cap else chosen["hint_romance"],
        }
    return {
        "id": chosen["id"],
        "name": chosen["name"],
        "badge": chosen["badge"],
        "min": chosen["min"],
        "max": min(100.0, chosen["max"]),
        "hint": chosen["hint"],
    }


class AffectionSystemPlugin:
    def __init__(self, ctx) -> None:
        self.ctx = ctx
        self._recent_taps: list[float] = []

    def _cfg(self) -> dict[str, Any]:
        return self.ctx.config.raw().get("affection") or {}

    def get_snapshot(self) -> dict[str, Any]:
        row = self.ctx.db.get_affection_row()
        cfg = self._cfg()
        cap_mode = str(cfg.get("relationship_cap_mode") or "open_romance")
        locked = bool(row.get("locked")) or bool(cfg.get("locked", False))
        score = round(max(-20.0, min(100.0, float(row.get("score", 10.0)))), 2)
        tier = resolve_tier(score, cap_mode)
        span = max(1.0, tier["max"] - tier["min"])
        tier_progress = round(max(0.0, min(1.0, (score - tier["min"]) / span)), 3)
        return {
            "score": score,
            "min_score": -20.0,
            "max_score": 100.0,
            "locked": locked,
            "relationship_cap_mode": cap_mode,
            "tier": tier,
            "tier_progress": tier_progress,
            "consecutive_negatives": int(row.get("consecutive_negatives", 0)),
            "daily_eval_count": int(row.get("daily_eval_count", 0)),
            "logs": self.ctx.db.list_affection_logs(limit=15),
        }

    def build_prompt_block(self, _prompt_ctx: dict[str, Any]) -> str:
        snap = self.get_snapshot()
        tier = snap["tier"]
        return (
            f"【当前搭档羁绊状态：{tier['badge']}（好感度 {snap['score']:.1f} / 100）】\n"
            f"- 回应态度指引：{tier['hint']}\n"
            "- 注意：只需把这份亲疏分寸自然融进语气与小动作里，绝不在台词里报出具体好感度数字。"
        )

    async def set_manual_state(
        self,
        *,
        score: float | None = None,
        locked: bool | None = None,
        reason: str = "设置面板手动调整",
    ) -> dict[str, Any]:
        row = self.ctx.db.get_affection_row()
        updates: dict[str, Any] = {}
        old_score = float(row.get("score", 10.0))
        if locked is not None:
            updates["locked"] = 1 if locked else 0
            self.ctx.config.save_patch(lambda c: c.setdefault("affection", {}).update({"locked": bool(locked)}))
        if score is not None:
            clamped = round(max(-20.0, min(100.0, float(score))), 2)
            updates["score"] = clamped
            updates["consecutive_negatives"] = 0
        if updates:
            self.ctx.db.update_affection_row(**updates)
            if score is not None and abs(updates["score"] - old_score) >= 0.01:
                self.ctx.db.append_affection_log(
                    delta=round(updates["score"] - old_score, 2),
                    score_after=updates["score"],
                    source="manual",
                    reason=reason,
                )
        snap = self.get_snapshot()
        await self.ctx.emit_ui_event("affection.updated", snap)
        return snap

    async def on_startup_greeting(self, _payload: dict[str, Any]) -> None:
        snap = self.get_snapshot()
        if snap["locked"]:
            return
        today = time.strftime("%Y-%m-%d")
        row = self.ctx.db.get_affection_row()
        if row.get("daily_greeted_date") == today:
            return
        new_score = round(min(100.0, float(row.get("score", 10.0)) + 0.5), 2)
        self.ctx.db.update_affection_row(
            score=new_score,
            daily_greeted_date=today,
            daily_touch_gain=0.0,
        )
        self.ctx.db.append_affection_log(
            delta=0.5,
            score_after=new_score,
            source="daily_greet",
            reason="每日首次共鸣唤醒问候",
        )
        await self.ctx.emit_ui_event("affection.updated", self.get_snapshot())

    async def on_desktop_touch(self, payload: dict[str, Any]) -> None:
        snap = self.get_snapshot()
        if snap["locked"]:
            return
        now = time.time()
        self._recent_taps = [t for t in self._recent_taps if now - t <= 4.2]
        self._recent_taps.append(now)

        row = self.ctx.db.get_affection_row()
        today = time.strftime("%Y-%m-%d")
        touch_gain = float(row.get("daily_touch_gain", 0.0)) if row.get("daily_date") == today else 0.0
        cur_score = float(row.get("score", 10.0))
        zone = str(payload.get("zone") or "body")
        is_spam = bool(payload.get("is_spam")) or len(self._recent_taps) >= 7

        if is_spam:
            self._recent_taps.clear()
            raw_delta = -0.3
            if cur_score > float(self._cfg().get("high_tier_damping_threshold", 40.0)):
                raw_delta *= float(self._cfg().get("high_tier_negative_multiplier", 0.5))
            delta = round(raw_delta, 2)
            new_score = round(max(-20.0, cur_score + delta), 2)
            self.ctx.db.update_affection_row(score=new_score, daily_date=today, daily_touch_gain=touch_gain)
            self.ctx.db.append_affection_log(
                delta=delta,
                score_after=new_score,
                source="touch",
                reason="连续猛戳/狂甩把苏菲晃晕抗议",
            )
            await self.ctx.emit_ui_event("affection.updated", self.get_snapshot())
            return

        if zone in ("chest", "thighs") and cur_score < 18.0:
            last_shy = getattr(self, "_last_shy_touch_ts", 0.0)
            if now - last_shy >= 12.0:
                self._last_shy_touch_ts = now
                new_score = round(max(-20.0, cur_score - 0.1), 2)
                self.ctx.db.update_affection_row(score=new_score, daily_date=today, daily_touch_gain=touch_gain)
                self.ctx.db.append_affection_log(
                    delta=-0.1,
                    score_after=new_score,
                    source="touch",
                    reason="初识阶段突然触碰敏感部位害羞抗议",
                )
                await self.ctx.emit_ui_event("affection.updated", self.get_snapshot())
            return

        warm_zones = ("headtop", "face", "hand", "pendant", "feet")
        intimate_zones = ("chest", "thighs") if cur_score >= 45.0 else ()
        if zone in (*warm_zones, *intimate_zones) and touch_gain < 1.5:
            gain = 0.25 if zone == "headtop" else 0.15
            gain = round(min(gain, 1.5 - touch_gain), 2)
            if gain > 0:
                new_score = round(min(100.0, cur_score + gain), 2)
                self.ctx.db.update_affection_row(
                    score=new_score,
                    daily_date=today,
                    daily_touch_gain=round(touch_gain + gain, 2),
                )
                reason_label = (
                    "温柔摸头顺毛互动"
                    if zone == "headtop"
                    else ("亲密阶段害羞贴近互动" if zone in ("chest", "thighs") else "桌面亲近轻触互动")
                )
                self.ctx.db.append_affection_log(
                    delta=gain,
                    score_after=new_score,
                    source="touch",
                    reason=reason_label,
                )
                await self.ctx.emit_ui_event("affection.updated", self.get_snapshot())

    async def on_dialog_turn_completed(self, payload: dict[str, Any]) -> None:
        """Async background Slot A JSON evaluation after Slot C finishes streaming (0ms blocking!)."""
        snap = self.get_snapshot()
        if snap["locked"] or not self.ctx.config.has_llm_key():
            return

        cfg = self._cfg()
        now = time.time()
        today = time.strftime("%Y-%m-%d")
        row = self.ctx.db.get_affection_row()

        cooldown = max(5.0, float(cfg.get("eval_cooldown_seconds", 60)))
        if not payload.get("bypass_cooldown") and (now - float(row.get("last_eval_ts", 0.0))) < cooldown:
            return

        daily_count = int(row.get("daily_eval_count", 0)) if row.get("daily_date") == today else 0
        if daily_count >= int(cfg.get("daily_eval_limit", 45)):
            return

        recent_turns: list[dict[str, str]] = payload.get("recent_turns") or []
        if not recent_turns:
            return

        era_mult = float(payload.get("era_affection_multiplier", 1.0))
        era_name = str(payload.get("era_name") or "初代新手期苏菲")
        transcript_lines: list[str] = []
        for turn in recent_turns[-8:]:
            u = str(turn.get("user") or "").strip()
            a = str(turn.get("assistant") or "").strip()
            if u:
                transcript_lines.append(f"搭档：{u[:180]}")
            if a:
                transcript_lines.append(f"苏菲：{a[:180]}")
        transcript = "\n".join(transcript_lines)

        sys_prompt = (
            "你是角色羁绊好感度后台评估器（温度0.2，只输出纯 JSON 对象，严禁输出任何多余解释或 Markdown 代码块）。\n"
            f"当前角色：{era_name}（当前好感度：{snap['score']:.1f}/100，阶段：{snap['tier']['name']}）。\n"
            "请评估【最后一轮】搭档对苏菲的态度，给出 `delta`（范围 `-2.5` 到 `+2.0` 的浮点数，平淡普通日常给 `0.0` ~ `+0.3`，真诚关心/耐心教苏菲新知识/夸奖给 `+0.5` ~ `+1.6`，恶意辱骂或故意冷暴力苏菲给负数）与简短中文理由 `reason`（18字以内）。\n"
            "【三条防误伤铁律】：\n"
            "1. 搭档吐槽游戏坐牢、骂游戏策划、抱怨上班/写代码累、或者玩无恶意网络梗时，绝对不是在骂苏菲！严禁扣分（应给 `0.0` 或因信任倾诉给 `+0.2`）；\n"
            "2. 即使当前好感度偏低，只要搭档诚恳道歉或温柔示好，必须允许正常加分破冰；\n"
            '3. 严格只返回一行 JSON，格式示例：{"delta": 0.6, "reason": "耐心向苏菲解释了画面里的器物"}'
        )

        try:
            raw_reply = await self.ctx.llm_generate(
                f"最近对话记录：\n{transcript}\n\n请输出本轮好感度评估 JSON：",
                system_prompt=sys_prompt,
                slot="fast_gate",
                temperature=0.2,
            )
        except Exception as exc:
            self.ctx.logger.debug("Affection Slot A eval skipped: %s", exc)
            return

        m = _JSON_OBJ_RE.search(raw_reply or "")
        if not m:
            return
        try:
            parsed = json.loads(m.group(0))
            raw_delta = float(parsed.get("delta", 0.0))
            reason = str(parsed.get("reason") or "日常对话共鸣").strip()[:60]
        except Exception:
            return

        raw_delta = max(-2.5, min(2.0, raw_delta)) * era_mult
        cur_row = self.ctx.db.get_affection_row()
        if bool(cur_row.get("locked")) or bool(self._cfg().get("locked", False)):
            return

        cur_score = float(cur_row.get("score", 10.0))
        consec_neg = int(cur_row.get("consecutive_negatives", 0)) if cur_row.get("daily_date") == today else 0

        damping_notes: list[str] = []
        if raw_delta < -0.01:
            consec_neg += 1
            if cur_score > float(cfg.get("high_tier_damping_threshold", 40.0)):
                raw_delta *= float(cfg.get("high_tier_negative_multiplier", 0.5))
                damping_notes.append("高位羁绊阻尼×0.5")
            neg_thresh = int(cfg.get("consecutive_negative_threshold", 3))
            if consec_neg > neg_thresh:
                steps = min(4, consec_neg - neg_thresh)
                mult = float(cfg.get("consecutive_negative_multiplier", 0.5)) ** steps
                raw_delta *= mult
                damping_notes.append(f"连续负面保护×{mult:.2f}")
        elif raw_delta > 0.05:
            consec_neg = 0

        final_delta = round(raw_delta, 2)
        if abs(final_delta) < 0.04:
            self.ctx.db.update_affection_row(
                last_eval_ts=now,
                daily_date=today,
                daily_eval_count=daily_count + 1,
                consecutive_negatives=consec_neg,
            )
            return

        new_score = round(max(-20.0, min(100.0, cur_score + final_delta)), 2)
        if damping_notes:
            reason = f"{reason}（{'/'.join(damping_notes)}）"

        self.ctx.db.update_affection_row(
            score=new_score,
            last_eval_ts=now,
            daily_date=today,
            daily_eval_count=daily_count + 1,
            consecutive_negatives=consec_neg,
        )
        self.ctx.db.append_affection_log(
            delta=round(new_score - cur_score, 2),
            score_after=new_score,
            source="dialog_eval",
            reason=reason,
        )
        await self.ctx.emit_ui_event("affection.updated", self.get_snapshot())


def setup(ctx):
    plugin = AffectionSystemPlugin(ctx)
    ctx.add_prompt_block(plugin.build_prompt_block)
    ctx.on("companion.startup", plugin.on_startup_greeting)
    ctx.on("desktop.touch", plugin.on_desktop_touch)
    ctx.on("chat.turn_completed", plugin.on_dialog_turn_completed)
    ctx.add_tray_toggle(
        "lock_affection",
        "锁定当前搭档好感度（Locked）",
        initial=bool((ctx.config.raw().get("affection") or {}).get("locked", False)),
        on_toggle=lambda checked: plugin.set_manual_state(locked=checked, reason="托盘/面板切换好感度锁定"),
    )
    return plugin
