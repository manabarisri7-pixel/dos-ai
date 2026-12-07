"""send short, simple Dos AI chat questions to a smaller model that is ALREADY installed in Ollama.

Setting (optional file next to this one, read again when it changes; no restart needed):
    fast_model.json   {"fast_model": "auto", "max_chars": 120, "security_model": ""}

  fast_model  "auto" (default) = use the first installed model from PREFERRED, only when the PC has enough
              memory to keep it loaded next to the main model (otherwise Ollama would swap = slower);
              "off" = never; or an exact installed name such as "qwen3:4b".
  max_chars   longer questions always go to the main model.
  security_model  "" (default) = the Security check stays on its own model (unchanged).
              A name = try that installed model first for the Security check; if its verdict cannot be
              read, the normal check runs as before (never fail-open on the small model).
Never downloads anything. Files, web results and hard questions stay on the main model.
"""
from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path
from typing import Any

import httpx

from config import LLM_BACKEND, OLLAMA_MODEL, OLLAMA_URL

CONFIG_FILE = Path(__file__).resolve().parent / "fast_model.json"
DEFAULTS: dict[str, Any] = {"fast_model": "auto", "max_chars": 120, "security_model": ""}
# fast models with usable Thai, best first (any tag that starts with these names counts, e.g. qwen3:4b-q4_K_M)
PREFERRED = ["qwen3:4b", "gemma3:4b", "qwen2.5:3b", "qwen3:8b", "qwen2.5:7b"]
FALLBACK = {"qwen3:4b": "qwen3:8b"}   # a named fast model that is not installed -> this one
SPARE_BYTES = 4 * 1024 ** 3     # keep 4 GB free for Windows + the app when both models are loaded
TAGS_TTL = 300.0

_cfg_cache: tuple[float, dict[str, Any]] = (-1.0, dict(DEFAULTS))
_tags_cache: tuple[float, list[dict[str, Any]]] = (0.0, [])


def config() -> dict[str, Any]:
    global _cfg_cache
    try:
        mtime = CONFIG_FILE.stat().st_mtime
    except OSError:
        mtime = 0.0
    if mtime != _cfg_cache[0]:
        cfg = dict(DEFAULTS)
        if mtime:
            try:
                raw = json.loads(CONFIG_FILE.read_text(encoding="utf-8-sig"))
                if isinstance(raw, dict):
                    cfg.update({k: raw[k] for k in DEFAULTS if k in raw})
            except Exception:
                cfg["fast_model"] = "off"   # a broken setting file never routes anything
        env = os.getenv("DOS_FAST_MODEL")
        if env is not None:
            cfg["fast_model"] = env
        _cfg_cache = (mtime, cfg)
    return _cfg_cache[1]


async def installed() -> list[dict[str, Any]]:
    """[{name, size}] from Ollama /api/tags (read-only), cached 5 minutes. [] when Ollama cannot be reached."""
    global _tags_cache
    if LLM_BACKEND != "ollama":
        return []   # a hosted API has one chosen model: no small/fast routing
    if time.monotonic() - _tags_cache[0] < TAGS_TTL and _tags_cache[1]:
        return _tags_cache[1]
    try:
        async with httpx.AsyncClient(timeout=5) as client:
            resp = await client.get(f"{OLLAMA_URL}/api/tags")
            resp.raise_for_status()
        tags = [{"name": m["name"], "size": int(m.get("size") or 0)} for m in resp.json().get("models", []) if m.get("name")]
    except Exception:
        tags = []
    _tags_cache = (time.monotonic(), tags)
    return tags


def total_ram() -> int:
    """Physical memory in bytes (0 = unknown)."""
    try:
        if os.name == "nt":
            import ctypes

            class MS(ctypes.Structure):
                _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                            ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                            ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                            ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                            ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]
            st = MS()
            st.dwLength = ctypes.sizeof(MS)
            ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(st))
            return int(st.ullTotalPhys)
        return int(os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES"))
    except Exception:
        return 0


def _find(tags: list[dict[str, Any]], name: str) -> dict[str, Any] | None:
    for t in tags:
        if t["name"] == name or t["name"] == name + ":latest":
            return t
    return None


def choose(tags: list[dict[str, Any]], setting: str, main: str, ram: int) -> tuple[str | None, str]:
    """(model or None, reason). Pure function: easy to test."""
    setting = str(setting or "").strip()
    if setting.lower() in ("", "off", "none", "0", "false"):
        return None, "off in the setting"
    if setting.lower() != "auto":
        t = _find(tags, setting)
        if t:
            return t["name"], "set by name"
        alt = _find(tags, FALLBACK.get(setting.split("-")[0], "")) if setting.split("-")[0] in FALLBACK else None
        if alt and alt["name"] != main:   # the named small model is missing -> the next one that is installed
            return alt["name"], f"{setting} is not installed, using {alt['name']}"
        return None, f"{setting} is not installed"
    main_t = _find(tags, main)
    for want in PREFERRED:
        for t in tags:
            if t["name"] == main or not (t["name"] == want or t["name"].startswith(want + "-") or t["name"] == want + ":latest"):
                continue
            if ram and main_t and t["size"] and main_t["size"] + t["size"] + SPARE_BYTES > ram:
                return None, f"{t['name']} is installed but the PC memory is too small to keep it next to {main}"
            return t["name"], "auto"
    return None, "no small model installed (suggested: qwen3:4b, about 2.5 GB)"


async def pick(main: str | None = None) -> str | None:
    model, _ = choose(await installed(), config().get("fast_model"), main or OLLAMA_MODEL, total_ram())
    return model


async def security_model() -> str | None:
    name = str(config().get("security_model") or "").strip()
    if not name or name.lower() in ("off", "none"):
        return None
    t = _find(await installed(), name)
    return t["name"] if t else None


_URL = re.compile(r"https?://", re.I)


def is_simple(text: str) -> bool:
    """A short general question without files, links, code or anything that needs reasoning."""
    t = (text or "").strip()
    if not t or len(t) > int(config().get("max_chars") or 120) or t.count("\n") > 2:
        return False
    if "(แนบ:" in t or _URL.search(t) or "```" in t:
        return False
    try:
        import llm
        if llm.should_think(t):
            return False
    except Exception:
        return False
    return True


async def describe(main: str | None = None) -> str:
    """One line for the deploy log."""
    tags = await installed()
    main = main or OLLAMA_MODEL
    model, why = choose(tags, config().get("fast_model"), main, total_ram())
    names = ", ".join(f"{t['name']} ({t['size'] / 1024 ** 3:.1f} GB)" for t in tags) or "(Ollama not reachable or no models)"
    ram = total_ram()
    return (f"installed: {names} | RAM {ram / 1024 ** 3:.1f} GB | main {main} | fast model: "
            f"{model or 'none'} ({why}) | security model: {config().get('security_model') or 'unchanged'}")
