# -*- coding: utf-8 -*-
"""
Sophie Desktop Companion · Local Secret-Safe Config Bootstrapper & Offline Voice Baker.

1. `--sync-local-config`: Safely reads LLM & Fish Audio credentials/proxies from local
   `E:\\Makise Kurisu\\config\\settings.toml` (if present) into git-ignored `config/settings.toml`
   while binding Sophie's Japanese voice `4b0ce1a9f71f4551a8923b69a112705a` (`s2.1-pro-free`).
   NEVER prints any secret or API key to stdout/stderr!
2. `--bake`: Incrementally synthesizes 30+ authentic Japanese offline voice clips defined in
   `eras/a17_novice/builtin_clips.json` via Fish Audio (`s2.1-pro-free`), caching by SHA-256 of
   `(reference_id, model, ja_text)` into `web_25d/assets/voices/a17_novice/` + `manifest.json`.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
from pathlib import Path
import sys
import time
import tomllib
from typing import Any

import aiohttp

REPO_ROOT = Path(__file__).resolve().parents[1]
EXAMPLE_TOML = REPO_ROOT / "config" / "settings.example.toml"
LOCAL_TOML = REPO_ROOT / "config" / "settings.toml"
KURISU_TOML = Path(r"E:\Makise Kurisu\config\settings.toml")

SOPHIE_FISH_REF_ID = "4b0ce1a9f71f4551a8923b69a112705a"
SOPHIE_FISH_MODEL = "s2.1-pro-free"

_BARE_KEY_CHARS = set("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_-")


def _fmt_key(k: str) -> str:
    return k if k and all(c in _BARE_KEY_CHARS for c in k) else json.dumps(k, ensure_ascii=False)


def _fmt_val(val: Any) -> str:
    if isinstance(val, bool):
        return "true" if val else "false"
    if isinstance(val, int):
        return str(val)
    if isinstance(val, float):
        return repr(val)
    if isinstance(val, str):
        return json.dumps(val, ensure_ascii=False)
    if isinstance(val, list):
        if not val:
            return "[]"
        if all(isinstance(x, dict) for x in val):
            lines = ["["]
            for item in val:
                pairs = ", ".join(
                    f"{_fmt_key(str(ik))} = {_fmt_val(iv)}"
                    for ik, iv in item.items()
                    if iv is not None
                )
                lines.append(f"  {{ {pairs} }},")
            lines.append("]")
            return "\n".join(lines)
        return "[" + ", ".join(_fmt_val(x) for x in val) + "]"
    if isinstance(val, dict):
        pairs = ", ".join(
            f"{_fmt_key(str(ik))} = {_fmt_val(iv)}"
            for ik, iv in val.items()
            if iv is not None
        )
        return f"{{ {pairs} }}" if pairs else "{}"
    raise TypeError(f"Unsupported TOML value: {type(val)!r}")


def dump_toml(data: dict[str, Any], header: str = "") -> str:
    lines: list[str] = []
    if header.strip():
        for hline in header.strip().splitlines():
            lines.append(hline if hline.startswith("#") else f"# {hline}")
        lines.append("")

    def _emit(prefix: list[str], table: dict[str, Any]) -> None:
        scalars: list[tuple[str, Any]] = []
        subtables: list[tuple[str, dict[str, Any]]] = []
        for k, v in table.items():
            if v is None:
                continue
            if isinstance(v, dict):
                subtables.append((str(k), v))
            else:
                scalars.append((str(k), v))
        if prefix and (scalars or not subtables):
            lines.append("[" + ".".join(_fmt_key(p) for p in prefix) + "]")
            for k, v in scalars:
                lines.append(f"{_fmt_key(k)} = {_fmt_val(v)}")
            lines.append("")
        elif not prefix and scalars:
            for k, v in scalars:
                lines.append(f"{_fmt_key(k)} = {_fmt_val(v)}")
            lines.append("")
        for sk, sv in subtables:
            _emit([*prefix, sk], sv)

    _emit([], data)
    rendered = "\n".join(lines).rstrip() + "\n"
    tomllib.loads(rendered)
    return rendered


def deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    out = json.loads(json.dumps(base))
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = json.loads(json.dumps(v))
    return out


def sync_local_settings() -> dict[str, Any]:
    base_cfg = tomllib.loads(EXAMPLE_TOML.read_text(encoding="utf-8"))
    if LOCAL_TOML.is_file():
        existing = tomllib.loads(LOCAL_TOML.read_text(encoding="utf-8"))
        cfg = deep_merge(base_cfg, existing)
    else:
        cfg = base_cfg

    reused_llm = False
    reused_fish = False

    if KURISU_TOML.is_file():
        k_cfg = tomllib.loads(KURISU_TOML.read_text(encoding="utf-8"))
        km = k_cfg.get("models") or {}
        kp = km.get("primary") or {}
        ks = km.get("secondary") or {}
        k_provs = km.get("providers") or {}

        sp = cfg.setdefault("models", {}).setdefault("primary", {})
        if kp.get("api_key") and not sp.get("api_key"):
            sp["kind"] = str(kp.get("kind") or "openai_compatible")
            sp["base_url"] = str(kp.get("base_url") or "")
            sp["api_key"] = str(kp.get("api_key") or "")
            sp["model"] = str(kp.get("model") or "")
            reused_llm = True
        elif sp.get("api_key"):
            reused_llm = True

        ss = cfg["models"].setdefault("secondary", {})
        if ks.get("api_key") and not ss.get("api_key"):
            ss["enabled"] = bool(ks.get("enabled", False))
            ss["kind"] = str(ks.get("kind") or "gemini")
            ss["base_url"] = str(ks.get("base_url") or "")
            ss["api_key"] = str(ks.get("api_key") or "")

        s_provs = cfg["models"].setdefault("providers", {})
        for pname, pdict in k_provs.items():
            if isinstance(pdict, dict) and pdict.get("api_key"):
                dst = s_provs.setdefault(pname, {})
                if not dst.get("api_key"):
                    dst["kind"] = str(pdict.get("kind") or "openai_compatible")
                    dst["base_url"] = str(pdict.get("base_url") or "")
                    dst["api_key"] = str(pdict.get("api_key") or "")

        k_tts = k_cfg.get("tts") or {}
        k_fish = k_tts.get("fish_audio") or {}
        s_tts = cfg.setdefault("tts", {})
        s_fish = s_tts.setdefault("fish_audio", {})
        if k_fish.get("api_key") and not s_fish.get("api_key"):
            s_fish["api_key"] = str(k_fish.get("api_key") or "")
            reused_fish = True
        elif s_fish.get("api_key"):
            reused_fish = True

        if k_fish.get("proxy_url") and not s_fish.get("proxy_url"):
            s_fish["proxy_url"] = str(k_fish.get("proxy_url") or "")

        # Always lock Sophie's confirmed voice reference_id and free-tier model guard
        s_fish["reference_id"] = SOPHIE_FISH_REF_ID
        s_fish["model"] = SOPHIE_FISH_MODEL
        s_tts["mode"] = "fish_audio" if s_fish.get("api_key") else "bubble_only"
        s_tts["preferred_engine"] = "fish_audio"

        k_tools = k_cfg.get("tools") or {}
        s_search = cfg.setdefault("search", {})
        if k_tools.get("proxy_url") and not s_search.get("proxy_url"):
            s_search["proxy_url"] = str(k_tools.get("proxy_url") or "")
        elif s_fish.get("proxy_url") and not s_search.get("proxy_url"):
            s_search["proxy_url"] = str(s_fish["proxy_url"])
        if k_tools.get("bocha_api_key") and not s_search.get("bocha_api_key"):
            s_search["bocha_api_key"] = str(k_tools.get("bocha_api_key") or "")
        if k_tools.get("tavily_api_key") and not s_search.get("tavily_api_key"):
            s_search["tavily_api_key"] = str(k_tools.get("tavily_api_key") or "")

        # Since local development already has keys ready, mark first-run wizard ready while keeping wizard testable via UI/flag
        cfg.setdefault("app", {})["first_run_completed"] = bool(reused_llm)

    header = (
        "# 苏菲桌面陪伴 (Sophie Desktop Companion) · 本地私有运行配置\n"
        "# 已列入 .gitignore 保护：严禁提交至 Git 仓库或随发行包分发！"
    )
    rendered = dump_toml(cfg, header=header)
    LOCAL_TOML.parent.mkdir(parents=True, exist_ok=True)
    tmp = LOCAL_TOML.with_suffix(".toml.tmp")
    tmp.write_text(rendered, encoding="utf-8")
    os.replace(tmp, LOCAL_TOML)

    print(
        f"[config] Synced local settings.toml (llm_key_present={reused_llm}, "
        f"fish_key_present={reused_fish}, voice_ref={SOPHIE_FISH_REF_ID}, model={SOPHIE_FISH_MODEL})"
    )
    return cfg


def compute_clip_hash(reference_id: str, model: str, ja_text: str) -> str:
    raw = f"{reference_id.strip()}|{model.strip()}|{ja_text.strip()}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


async def bake_era_voices(cfg: dict[str, Any], era_id: str = "a17_novice", *, force: bool = False) -> int:
    clips_path = REPO_ROOT / "eras" / era_id / "builtin_clips.json"
    if not clips_path.is_file():
        raise FileNotFoundError(f"builtin_clips.json not found: {clips_path}")

    spec = json.loads(clips_path.read_text(encoding="utf-8"))
    rel_voice_dir = str(spec.get("voice_dir") or f"assets/voices/{era_id}")
    out_dir = REPO_ROOT / "web_25d" / rel_voice_dir
    out_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = out_dir / "manifest.json"

    existing_manifest: dict[str, Any] = {}
    if manifest_path.is_file():
        try:
            existing_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except Exception:
            existing_manifest = {}
    prev_items: dict[str, dict[str, Any]] = {
        item["id"]: item
        for item in (existing_manifest.get("clips") or [])
        if isinstance(item, dict) and item.get("id")
    }

    fish_cfg = (cfg.get("tts") or {}).get("fish_audio") or {}
    base_url = str(fish_cfg.get("base_url") or "https://api.fish.audio/v1/tts").strip()
    api_key = str(fish_cfg.get("api_key") or os.environ.get("FISH_AUDIO_API_KEY") or "").strip()
    if not api_key:
        raise RuntimeError("Missing Fish Audio API key in config/settings.toml or FISH_AUDIO_API_KEY")

    ref_id = str(spec.get("reference_id") or fish_cfg.get("reference_id") or SOPHIE_FISH_REF_ID).strip()
    model = str(spec.get("model") or fish_cfg.get("model") or SOPHIE_FISH_MODEL).strip()
    proxy_url = str(fish_cfg.get("proxy_url") or "").strip() or None
    audio_fmt = str(fish_cfg.get("format") or "mp3").strip().lower()
    if audio_fmt not in ("mp3", "wav", "ogg"):
        audio_fmt = "mp3"

    clips: list[dict[str, Any]] = spec.get("clips") or []
    baked_entries: list[dict[str, Any]] = []
    newly_baked = 0
    reused_cached = 0

    headers = {
        "Authorization": f"Bearer {api_key}",
        "model": model,
        "Content-Type": "application/json",
        "Accept": "*/*",
    }

    timeout = aiohttp.ClientTimeout(total=35, connect=10)
    connector = aiohttp.TCPConnector(limit=3)
    async with aiohttp.ClientSession(timeout=timeout, connector=connector, trust_env=(proxy_url is None)) as session:
        for idx, clip in enumerate(clips, start=1):
            clip_id = str(clip["id"]).strip()
            ja_text = str(clip["ja"]).strip()
            text_hash = compute_clip_hash(ref_id, model, ja_text)
            filename = f"{clip_id}.{audio_fmt}"
            file_path = out_dir / filename

            prev = prev_items.get(clip_id)
            if (
                not force
                and prev
                and prev.get("hash") == text_hash
                and file_path.is_file()
                and file_path.stat().st_size > 512
            ):
                reused_cached += 1
                baked_entries.append(
                    {
                        **clip,
                        "file": f"{rel_voice_dir}/{filename}",
                        "hash": text_hash,
                        "bytes": file_path.stat().st_size,
                    }
                )
                continue

            payload = {
                "text": ja_text,
                "reference_id": ref_id,
                "format": audio_fmt,
                "latency": "normal",
            }

            audio_bytes = b""
            last_err = ""
            for attempt in range(1, 4):
                t0 = time.perf_counter()
                try:
                    async with session.post(base_url, headers=headers, json=payload, proxy=proxy_url) as resp:
                        body = await resp.read()
                        dt_ms = round((time.perf_counter() - t0) * 1000)
                        if resp.status == 200 and len(body) > 512:
                            audio_bytes = body
                            print(
                                f"[{idx:02d}/{len(clips):02d}] Baked {clip_id} "
                                f"({len(body)} bytes, {dt_ms}ms)"
                            )
                            break
                        last_err = f"HTTP {resp.status}: {body[:160].decode('utf-8', errors='replace')}"
                except Exception as exc:
                    last_err = f"{type(exc).__name__}: {exc}"
                print(f"  -> retry {attempt}/3 for {clip_id} ({last_err})")
                await asyncio.sleep(1.2 * attempt)

            if not audio_bytes:
                raise RuntimeError(f"Failed to bake clip {clip_id!r}: {last_err}")

            tmp_audio = file_path.with_suffix(f".{audio_fmt}.tmp")
            tmp_audio.write_bytes(audio_bytes)
            os.replace(tmp_audio, file_path)
            newly_baked += 1
            baked_entries.append(
                {
                    **clip,
                    "file": f"{rel_voice_dir}/{filename}",
                    "hash": text_hash,
                    "bytes": len(audio_bytes),
                }
            )
            # Gentle pacing so free-tier Fish Audio endpoint isn't rate-limited
            await asyncio.sleep(0.35)

    out_manifest = {
        "era_id": era_id,
        "reference_id": ref_id,
        "model": model,
        "format": audio_fmt,
        "total_clips": len(baked_entries),
        "updated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "clips": baked_entries,
    }
    manifest_path.write_text(
        json.dumps(out_manifest, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    print(
        f"[bake] Completed {era_id}: total={len(baked_entries)} clips "
        f"(newly_baked={newly_baked}, cached={reused_cached}) -> {manifest_path}"
    )
    return len(baked_entries)


def main() -> None:
    parser = argparse.ArgumentParser(description="Sophie local config sync & builtin Japanese voice baker")
    parser.add_argument("--sync-local-config", action="store_true", help="Sync keys safely from local Kurisu settings.toml")
    parser.add_argument("--bake", action="store_true", help="Bake offline Japanese voice pack via Fish Audio")
    parser.add_argument("--era", default="a17_novice", help="Target era ID to bake (default: a17_novice)")
    parser.add_argument("--force", action="store_true", help="Re-synthesize all clips even if hash matches")
    args = parser.parse_args()

    if not args.sync_local_config and not args.bake:
        parser.print_help()
        sys.exit(0)

    if args.sync_local_config or not LOCAL_TOML.is_file():
        cfg = sync_local_settings()
    else:
        base_cfg = tomllib.loads(EXAMPLE_TOML.read_text(encoding="utf-8"))
        local_cfg = tomllib.loads(LOCAL_TOML.read_text(encoding="utf-8"))
        cfg = deep_merge(base_cfg, local_cfg)

    if args.bake:
        total = asyncio.run(bake_era_voices(cfg, era_id=args.era, force=args.force))
        if total < 30:
            raise SystemExit(f"Expected 30+ baked clips, got {total}")


if __name__ == "__main__":
    main()
