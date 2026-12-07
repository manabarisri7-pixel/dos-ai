"""Public-safety guard (pure ASGI, outermost layer): per-IP rate limits, request size limits, security headers,
and a per-user daily message cap. In-memory and per process; with several workers each one counts for itself.

Behind a proxy (Render, Railway, Fly, Hugging Face, nginx ...) start uvicorn with --proxy-headers so the real client
IP is used (run.sh does this when TRUST_PROXY=1; see README).
"""
from __future__ import annotations

import json
import re
import time
from collections import deque

from config import (CHAT_RATE_PER_MIN, DAILY_MESSAGE_LIMIT, LOGIN_RATE_PER_MIN, MAX_BODY_KB, MAX_UPLOAD_MB,
                    RATE_LIMIT_PER_MIN)

_CHAT_POST = re.compile(r"^/api/chats/[^/]+/messages$")
_WINDOW = 60.0
_hits: dict[tuple[str, str], deque] = {}
_daily: dict[str, tuple[str, int]] = {}
_calls = 0

SECURITY_HEADERS = [(b"x-content-type-options", b"nosniff"), (b"x-frame-options", b"DENY"),
                    (b"referrer-policy", b"same-origin")]


def _allow(bucket: str, ip: str, limit: int, now: float) -> bool:
    """Sliding one-minute window. limit <= 0 means no limit."""
    if limit <= 0:
        return True
    q = _hits.setdefault((bucket, ip), deque())
    while q and now - q[0] > _WINDOW:
        q.popleft()
    if len(q) >= limit:
        return False
    q.append(now)
    return True


def _prune(now: float) -> None:
    for key in [k for k, q in _hits.items() if not q or now - q[-1] > _WINDOW]:
        _hits.pop(key, None)
    today = time.strftime("%Y-%m-%d")
    for user in [u for u, (day, _) in _daily.items() if day != today]:
        _daily.pop(user, None)


def _daily_ok(user: str) -> bool:
    if DAILY_MESSAGE_LIMIT <= 0:
        return True
    today = time.strftime("%Y-%m-%d")
    day, n = _daily.get(user, (today, 0))
    if day != today:
        n = 0
    if n >= DAILY_MESSAGE_LIMIT:
        return False
    _daily[user] = (today, n + 1)
    return True


def _cookie(headers: list[tuple[bytes, bytes]], name: str) -> str | None:
    for k, v in headers:
        if k == b"cookie":
            for part in v.decode("latin-1").split(";"):
                key, _, val = part.strip().partition("=")
                if key == name:
                    return val
    return None


async def _reply(send, status: int, detail: str, retry: int | None = None) -> None:
    body = json.dumps({"detail": detail}, ensure_ascii=False).encode("utf-8")
    headers = [(b"content-type", b"application/json; charset=utf-8"), (b"content-length", str(len(body)).encode())]
    if retry:
        headers.append((b"retry-after", str(retry).encode()))
    await send({"type": "http.response.start", "status": status, "headers": headers + SECURITY_HEADERS})
    await send({"type": "http.response.body", "body": body})


class Guard:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        global _calls
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        now = time.monotonic()
        _calls += 1
        if _calls % 500 == 0:
            _prune(now)
        method, path = scope["method"], scope["path"]
        client = scope.get("client")
        ip = client[0] if client else "?"
        headers = scope.get("headers") or []

        if not _allow("all", ip, RATE_LIMIT_PER_MIN, now):
            return await _reply(send, 429, "ส่งคำขอถี่เกินไป กรุณารอสักครู่แล้วลองใหม่", 30)
        if method == "POST" and path in ("/login", "/signup", "/password"):
            if not _allow("login", ip, LOGIN_RATE_PER_MIN, now):
                return await _reply(send, 429, "ลองเข้าสู่ระบบถี่เกินไป กรุณารอ 1 นาทีแล้วลองใหม่", 60)
        is_upload = method == "POST" and path == "/api/chats/uploads"
        is_message = method == "POST" and bool(_CHAT_POST.match(path))
        if is_upload or is_message or (method == "POST" and path == "/api/jobs"):
            if not _allow("chat", ip, CHAT_RATE_PER_MIN, now):
                return await _reply(send, 429, "ส่งข้อความถี่เกินไป กรุณารอสักครู่แล้วลองใหม่", 30)
        if is_message and DAILY_MESSAGE_LIMIT > 0:
            import auth
            user = auth.user_from_token(_cookie(headers, auth.COOKIE))
            if user and not _daily_ok(user["name"]):
                return await _reply(send, 429, f"ครบโควตาข้อความของวันนี้แล้ว ({DAILY_MESSAGE_LIMIT} ข้อความ) ลองใหม่พรุ่งนี้", 3600)

        if method in ("POST", "PUT", "PATCH"):
            cl = next((v for k, v in headers if k == b"content-length"), None)
            limit = (MAX_UPLOAD_MB * 1024 * 1024 + 4096) if is_upload else MAX_BODY_KB * 1024
            if cl is not None:
                if not cl.isdigit() or int(cl) > limit:
                    return await _reply(send, 413, f"ไฟล์หรือข้อมูลใหญ่เกินกำหนด (ไม่เกิน {MAX_UPLOAD_MB if is_upload else MAX_BODY_KB} {'MB' if is_upload else 'KB'})")
            elif not is_upload:
                return await _reply(send, 411, "ต้องระบุขนาดข้อมูลของคำขอ")   # the upload route counts its own bytes

        async def send_with_headers(message):
            if message["type"] == "http.response.start":
                have = {k.lower() for k, _ in message.get("headers", [])}
                message = {**message, "headers": list(message.get("headers", [])) +
                           [h for h in SECURITY_HEADERS if h[0] not in have]}
            await send(message)

        await self.app(scope, receive, send_with_headers)
