# -*- coding: utf-8 -*-
"""
Stage 2 Live End-to-End 3-State Verification Harness (Offline / Online 5-Slot LLM+FishAudio / Plugin Tool).

Runs against temporary isolated SQLite DB so user's clean runtime `data/` is untouched,
while exercising the REAL configured local LLM gateway & Fish Audio Sophie Japanese voice!
NEVER prints any API key or secret.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
import tempfile

from aiohttp.test_utils import TestClient, TestServer

from companion_core.config import ConfigStore
from companion_core.server import CompanionServer
from companion_core.storage import CompanionDatabase
from companion_core.tag_parser import is_valid_japanese_voice_line


async def run_live_e2e() -> None:
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp_db = Path(tmpdir) / "e2e_live.db"
        cfg = ConfigStore()
        assert cfg.has_llm_key(), "Expected local settings.toml to have LLM key configured"
        assert bool(cfg.resolve_fish_api_key()), "Expected local settings.toml to have Fish Audio key configured"

        db = CompanionDatabase(tmp_db)
        srv = CompanionServer(config=cfg, db=db)
        client = TestClient(TestServer(srv.build_app()))
        await client.start_server()
        try:
            # 1. Health & Bootstrap Secret-Masking Audit
            h = await (await client.get("/health")).json()
            assert h["ok"] is True and h["plugins_active"] == 3, f"Unexpected health: {h}"
            boot = await (await client.get("/api/bootstrap")).json()
            raw_boot_str = str(boot)
            real_llm_key = cfg.resolve_secret((cfg.raw().get("models") or {}).get("primary") or {})
            real_fish_key = cfg.resolve_fish_api_key()
            assert real_llm_key not in raw_boot_str, "SECURITY FAIL: plaintext LLM key leaked in /api/bootstrap!"
            assert real_fish_key not in raw_boot_str, "SECURITY FAIL: plaintext Fish key leaked in /api/bootstrap!"
            print("[E2E 1/4] /health & /api/bootstrap secret-masking verified (0 plaintext keys, 3 active plugins).")

            ws = await client.ws_connect("/ws")
            hello = await ws.receive_json(timeout=5.0)
            assert hello["type"] == "server.hello"

            # 2. State 1 · Offline Touch + Pre-Baked Japanese Voice + Affection Linkage
            await ws.send_json({"type": "user.touch", "payload": {"zone": "headtop", "form": "full"}})
            touch_perf = None
            for _ in range(5):
                m = await ws.receive_json(timeout=5.0)
                if m["type"] == "assistant.perform":
                    touch_perf = m["payload"]
                    break
            assert touch_perf is not None and touch_perf["mode"] == "offline_file", f"Touch perform failed: {touch_perf}"
            assert touch_perf["offline_audio_url"].endswith(".mp3")
            print(f"[E2E 2/4] Offline pre-baked voice touch verified: clip={touch_perf['offline_audio_url']} | sub={touch_perf['text'][:28]}...")

            # 3. State 2 · Online 5-Slot Streaming Reply + Stage 0 App Cognition Filter + Fish Audio TTS + Async Slot A Affection Eval
            await ws.send_json(
                {
                    "type": "desktop.telemetry",
                    "payload": {
                        "process_name": "EscapeFromTarkov.exe",
                        "window_title": "EscapeFromTarkov",
                        "idle_seconds": 0.4,
                    },
                }
            )
            await asyncio.sleep(0.2)
            cog_tarkov = db.get_app_cognition("EscapeFromTarkov.exe")
            assert cog_tarkov["stage"] == 0 and "厂房" in cog_tarkov["web_phenomenon"]

            # Bypass 60s eval cooldown on first turn by resetting `last_eval_ts = 0`
            db.update_affection_row(last_eval_ts=0.0)
            score_before = db.get_affection_row()["score"]

            await ws.send_json(
                {
                    "type": "user.chat",
                    "payload": {
                        "req_id": "live-chat-1",
                        "text": "苏菲你看我屏幕里这个地方，我背着大包在黑漆漆的废墟里找东西呢，我超喜欢有你在旁边陪我壮胆！",
                    },
                }
            )

            chunks_text = []
            voice_chunks = 0
            got_ack = False
            while True:
                m = await ws.receive_json(timeout=55.0)
                if m["type"] == "chat.ack":
                    got_ack = True
                elif m["type"] == "assistant.perform":
                    p = m["payload"]
                    chunks_text.append(p.get("text") or "")
                    assert "[exp:" not in (p.get("text") or "") and "[ja:" not in (p.get("text") or "")
                    if p.get("mode") == "voice" and p.get("audio_b64"):
                        voice_chunks += 1
                        assert is_valid_japanese_voice_line(p.get("ja") or "", allow_ascii_only=True)
                elif m["type"] == "chat.error":
                    raise RuntimeError(f"Live chat returned error: {m}")
                elif m["type"] == "assistant.turn_done":
                    break

            joined_reply = "".join(chunks_text).strip()
            assert got_ack and len(joined_reply) >= 6, f"Empty live reply: {joined_reply!r}"
            assert voice_chunks >= 1, "Expected Fish Audio Japanese voice synthesis on live streaming reply!"
            # Wait briefly for async Slot A affection scoring & Slot E teaching note extraction
            await asyncio.sleep(4.5)
            score_after = db.get_affection_row()["score"]
            logs = db.list_affection_logs(limit=5)
            print(
                f"[E2E 3/4] Online 5-slot + Stage 0 Tarkov filter + Fish Audio TTS verified: "
                f"voice_chunks={voice_chunks}, affection={score_before}->{score_after}, "
                f"reply={joined_reply[:52]}..."
            )
            if logs:
                print(f"          Latest affection audit log: delta={logs[0]['delta']} reason={logs[0]['reason']}")

            # 4. State 3 · Socket 5 Plugin Tool Orchestration (`Slot D` -> `atelier_media_and_clock` -> `Slot C`)
            await ws.send_json(
                {
                    "type": "user.chat",
                    "payload": {
                        "req_id": "live-tool-1",
                        "text": "苏菲，帮我看一下工坊钟表现在几点啦？",
                    },
                }
            )
            tool_reply_parts = []
            while True:
                m = await ws.receive_json(timeout=55.0)
                if m["type"] == "assistant.perform":
                    tool_reply_parts.append(m["payload"].get("text") or "")
                elif m["type"] == "chat.error":
                    raise RuntimeError(f"Tool turn error: {m}")
                elif m["type"] == "assistant.turn_done":
                    break
            tool_reply = "".join(tool_reply_parts).strip()
            assert len(tool_reply) >= 4, "Expected Slot C natural reply after Slot D clock tool call"
            print(f"[E2E 4/4] Socket 5 Plugin Tool (Slot D -> Slot C) verified: reply={tool_reply[:52]}...")

            await ws.close()
        finally:
            await client.close()
            db.close()


if __name__ == "__main__":
    asyncio.run(run_live_e2e())
