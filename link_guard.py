"""link guard: take out links the model made up (e.g. example.com download links).

Kept:
  - in-app paths such as /api/chats/... (but not a made-up '/.../download' style link)
  - links that really came from this turn's web search
Code blocks are left as they are (the page does not make them clickable).
"""
from __future__ import annotations

import re

_LINK_MD = re.compile(r"(!?)\[([^\]\n]{0,300})\]\(\s*([^)\s]{0,500})(?:\s+[^)\n]{0,200})?\)")
_LINK_URL = re.compile(r"(?<![\w/.])(?:https?://|www\.)[^\s<>\"'\])]{1,500}", re.I)
_LINK_EXAMPLE = re.compile(r"(?<![\w@./-])(?:[\w-]+\.)*example\.(?:com|org|net)\b(?:/[^\s<>\"'\])]*)?", re.I)
_EXAMPLE_HOST = re.compile(r"\bexample\.(?:com|org|net)\b", re.I)
_LINK_DOWNLOAD = re.compile(r"ดาวน์โหลด|download|excel|xlsx|เอ็กเซล|เอกเซล", re.I)
_LINK_EXTERNAL = re.compile(r"^(?:[a-z][a-z0-9+.-]*:|//|www\.)", re.I)
# no internal-network links are allowed in the public build: this pattern never matches
_LAN = re.compile(r"(?!)")
_APP_DOWNLOAD_PATH = re.compile(r"^(?:https?://[^/]+)?/api/.*(?:download|xlsx|/file)", re.I)


def _norm_link(url: str) -> str:
    return (url or "").strip().rstrip(".,;:!?)]}\"'").rstrip("/").lower()


def is_lan(url: str) -> bool:
    return bool(_LAN.match((url or "").strip().rstrip(".,;:!?)]}\"'")))


def _scrub_prose(text: str, keep: frozenset[str]) -> str:
    def md(m: re.Match) -> str:
        bang, label, target = m.group(1), m.group(2), m.group(3)
        if _norm_link(target) in keep:
            return m.group(0)                       # a link that came from this turn's web search
        if _EXAMPLE_HOST.search(target):
            return ""
        if is_lan(target):                          # (never true in the public build)
            return "" if (_LINK_DOWNLOAD.search(label) and _APP_DOWNLOAD_PATH.match(target)) else m.group(0)
        if _LINK_DOWNLOAD.search(label) or _LINK_DOWNLOAD.search(target):
            return ""                               # a made-up download link goes together with its words
        if not target or _LINK_EXTERNAL.match(target):
            return "" if bang else label            # outside link: keep the words, drop the link
        return m.group(0)                           # in-app path such as /api/...

    def bare(m: re.Match) -> str:
        u = m.group(0)
        return u if (_norm_link(u) in keep or is_lan(u)) else ""

    out = _LINK_MD.sub(md, text)
    out = _LINK_URL.sub(bare, out)
    out = _LINK_EXAMPLE.sub("", out)
    if out != text:                                 # close the gaps the removals left behind
        out = re.sub(r"\(\s*\)", "", out)
        out = re.sub(r"[ \t]{2,}", " ", out)
        out = re.sub(r"[ \t]+([.,;:!?])", r"\1", out)
    return out


def scrub_links(text: str, allowed: frozenset[str] = frozenset()) -> str:
    """Take out links the model made up. Never raises; returns the text unchanged on any problem."""
    if not text:
        return text
    try:
        keep = frozenset(_norm_link(u) for u in allowed if u)
        parts = text.split("```")
        for i in range(0, len(parts), 2):
            parts[i] = _scrub_prose(parts[i], keep)
        return "```".join(parts)
    except Exception:
        return text


def allowed_links(results) -> frozenset[str]:
    """Links that really came from this turn's web search. Empty when WEB_SEARCH is off."""
    return frozenset(_norm_link(r.get("url") or "") for r in (results or []) if isinstance(r, dict) and r.get("url"))
