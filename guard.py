"""Security screening: hides personal data and secrets before they are stored or shown.

Rule based (regex) on purpose: fast and predictable. The model-based check for
dangerous requests lives in team.py (the Security agent).
"""
from __future__ import annotations

import re

MASK = "[ซ่อน]"

RULES: list[tuple[str, re.Pattern[str]]] = [
    ("เลขบัตรประชาชน", re.compile(r"(?<!\d)\d[- ]?\d{4}[- ]?\d{5}[- ]?\d{2}[- ]?\d(?!\d)")),
    ("เลขบัตรเครดิต", re.compile(r"(?<!\d)(?:\d{4}[- ]?){3}\d{4}(?!\d)")),
    ("เบอร์โทร", re.compile(r"(?<!\d)0[689]\d[- ]?\d{3}[- ]?\d{4}(?!\d)")),
    ("อีเมล", re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")),
    ("API key", re.compile(r"\b(?:sk|pk|ghp|xox[bp])[-_][A-Za-z0-9_-]{16,}\b|\bAKIA[0-9A-Z]{16}\b")),
    ("รหัสผ่าน", re.compile(r"(?i)(?:รหัสผ่าน|password|passwd|pwd)\s*(?:คือ|is|:|=)\s*\S+")),
]


def redact(text: str) -> tuple[str, dict[str, int]]:
    """Return the text with personal data masked, plus how many items of each kind were hidden."""
    found: dict[str, int] = {}
    for kind, pattern in RULES:
        text, count = pattern.subn(MASK, text)
        if count:
            found[kind] = found.get(kind, 0) + count
    return text, found
