"""Accounts, signed session cookie and login pages. Standard library only.

There is no default account or password. The admin comes from the ADMIN_USERNAME / ADMIN_PASSWORD
environment variables (created on start when that account is missing) or from manage_users.py. More accounts are made
from EXTRA_USERS / USER_PASSWORD_<NAME> (created on start when missing), by the admin with manage_users.py, or by visitors on /signup only when SIGNUP=on (off by default). Passwords are stored as salted
PBKDF2 hashes in data/users.json. The session cookie is HttpOnly and HMAC-signed with a secret
key generated once in data/session_secret.key.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import html
import json
import logging
import os
import re
import secrets
import threading
import time
from typing import Any
from urllib.parse import parse_qs, quote

from fastapi import HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from config import (ADMIN_PASSWORD, ADMIN_USERNAME, COOKIE_SECURE, EXTRA_USERS, SECRET_FILE,
                    SESSION_HOURS, SIGNUP, USERS_FILE, extra_user_password_var)

COOKIE = "po_session"
SESSION_TTL = int(SESSION_HOURS * 3600)
ITERATIONS = 240_000
MIN_PASSWORD = 8
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_.-]{1,31}$")
_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnpqrstuvwxyz23456789"
_lock = threading.Lock()
_cache: tuple[int | None, dict[str, Any]] = (None, {})
_secret_cache: bytes | None = None
_fails: dict[tuple[str, str], list[float]] = {}
FAIL_LIMIT, FAIL_WINDOW = 5, 300.0
MAX_USERS = int(os.getenv("MAX_USERS", "200"))


# ---------- password hashing ----------
def _hash(password: str, salt_hex: str, iterations: int) -> str:
    return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(salt_hex), iterations).hex()


def _new_secret_password() -> str:
    return "".join(secrets.choice(_ALPHABET) for _ in range(12))


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def _set_hash(rec: dict[str, Any], password: str) -> None:
    rec["salt"] = secrets.token_hex(16)
    rec["iterations"] = ITERATIONS
    rec["hash"] = _hash(password, rec["salt"], ITERATIONS)
    rec["epoch"] = int(rec.get("epoch", 0)) + 1  # old sessions stop working
    rec["password_changed_at"] = _now()
    rec["updated_at"] = rec["password_changed_at"]


_DUMMY = {"salt": secrets.token_hex(16), "iterations": ITERATIONS}


def _check_password(rec: dict[str, Any] | None, password: str) -> bool:
    src = rec or _DUMMY  # unknown users cost the same time as known ones
    digest = _hash(password, src["salt"], int(src["iterations"]))
    return bool(rec) and hmac.compare_digest(digest, rec["hash"])


# ---------- user store (data/users.json) ----------
def _load() -> dict[str, Any]:
    global _cache
    try:
        mtime = USERS_FILE.stat().st_mtime_ns
    except FileNotFoundError:
        return {}
    if _cache[0] == mtime:
        return _cache[1]
    users = json.loads(USERS_FILE.read_text(encoding="utf-8")).get("users", {})
    _cache = (mtime, users)
    return users


def _save(users: dict[str, Any]) -> None:
    global _cache
    USERS_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = USERS_FILE.with_name(f"{USERS_FILE.name}.{os.getpid()}.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(json.dumps({"users": users}, ensure_ascii=False, indent=2))
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, USERS_FILE)
    _cache = (None, {})


def _copy() -> dict[str, Any]:
    return json.loads(json.dumps(_load()))


def valid_name(name: str) -> bool:
    return bool(NAME_RE.match(name))


def create_user(name: str, *, admin: bool = False, password: str | None = None,
                must_change: bool = True) -> str:
    """Add a user and return the temporary password (shown only by the CLI)."""
    name = name.strip().lower()
    if not valid_name(name):
        raise ValueError("ชื่อผู้ใช้ใช้ได้เฉพาะ a-z 0-9 _ . - ยาว 2-32 ตัว")
    with _lock:
        users = _copy()
        if name in users:
            raise ValueError(f"มีผู้ใช้ {name} อยู่แล้ว")
        pw = password or _new_secret_password()
        rec: dict[str, Any] = {"role": "admin" if admin else "user", "disabled": False,
                               "must_change": must_change, "created": time.strftime("%Y-%m-%dT%H:%M:%S")}
        _set_hash(rec, pw)
        users[name] = rec
        _save(users)
    return pw


def bootstrap_admin() -> None:
    """Create the admin from ADMIN_USERNAME / ADMIN_PASSWORD when that account is missing.

    Other existing users do not block this (admin is always bootstrapped first). If the admin
    already exists, leave it alone. No env and no users = nobody can log in until an admin is
    made with manage_users.py (there is never a built-in password).
    """
    log = logging.getLogger(__name__)
    with _lock:
        users = _copy()
        admin_exists = bool(ADMIN_USERNAME) and ADMIN_USERNAME in users
        any_users = bool(users)
    if admin_exists:
        return
    if not (ADMIN_USERNAME and ADMIN_PASSWORD):
        if not any_users:
            log.warning("No users yet. Set ADMIN_USERNAME and ADMIN_PASSWORD, or run: python manage_users.py add NAME --admin")
        return
    if len(ADMIN_PASSWORD) < MIN_PASSWORD:
        log.error("ADMIN_PASSWORD must have at least %d characters; no admin was created", MIN_PASSWORD)
        return
    try:
        create_user(ADMIN_USERNAME, admin=True, password=ADMIN_PASSWORD, must_change=False)
        log.warning("Admin account '%s' created from the environment", ADMIN_USERNAME)
    except ValueError as exc:
        log.error("Admin was not created: %s", exc)


def bootstrap_extra_users() -> None:
    """Create each EXTRA_USERS account when it is missing. Role is user, must_change is False.

    Password comes from USER_PASSWORD_<NAME_UPPER> ('.' and '-' become '_'). Skip with a log
    error if the name is invalid, the password is missing, or the password is shorter than
    MIN_PASSWORD. Never log a password. If the user already exists, leave it alone.
    """
    log = logging.getLogger(__name__)
    for raw in EXTRA_USERS:
        name = raw.strip().lower()
        if not valid_name(name):
            log.error("EXTRA_USERS: skipped invalid username %r", raw)
            continue
        env_name = extra_user_password_var(name)
        password = os.getenv(env_name, "")
        if not password:
            log.error("EXTRA_USERS: skipped %s because %s is missing", name, env_name)
            continue
        if len(password) < MIN_PASSWORD:
            log.error("EXTRA_USERS: skipped %s because the password is shorter than %d characters", name, MIN_PASSWORD)
            continue
        with _lock:
            if name in _copy():
                continue
        try:
            create_user(name, admin=False, password=password, must_change=False)
            log.warning("User account '%s' created from the environment", name)
        except ValueError as exc:
            if name in _load():
                continue
            log.error("EXTRA_USERS: skipped %s: %s", name, exc)


def reset_password(name: str, password: str | None = None) -> str:
    name = name.strip().lower()
    with _lock:
        users = _copy()
        if name not in users:
            raise ValueError(f"ไม่พบผู้ใช้ {name}")
        pw = password or _new_secret_password()
        _set_hash(users[name], pw)
        users[name]["must_change"] = True
        _save(users)
    return pw


def set_disabled(name: str, disabled: bool) -> None:
    name = name.strip().lower()
    with _lock:
        users = _copy()
        if name not in users:
            raise ValueError(f"ไม่พบผู้ใช้ {name}")
        if disabled and users[name]["role"] == "admin":
            others = [n for n, r in users.items() if n != name and r["role"] == "admin" and not r["disabled"]]
            if not others:
                raise ValueError("ปิดแอดมินคนสุดท้ายไม่ได้")
        users[name]["disabled"] = disabled
        users[name]["epoch"] = int(users[name].get("epoch", 0)) + 1
        users[name]["updated_at"] = _now()
        _save(users)


def list_users() -> list[dict[str, Any]]:
    return [{"name": n, "role": r["role"], "disabled": r["disabled"], "must_change": r.get("must_change", False),
             "created": r.get("created", "")} for n, r in sorted(_load().items())]


# ---------- session cookie ----------
def _secret() -> bytes:
    global _secret_cache
    if _secret_cache is None:
        SECRET_FILE.parent.mkdir(parents=True, exist_ok=True)
        try:
            with open(SECRET_FILE, "x", encoding="utf-8") as f:  # only the first start creates it
                f.write(secrets.token_hex(32))
        except FileExistsError:
            pass
        _secret_cache = bytes.fromhex(SECRET_FILE.read_text(encoding="utf-8").strip())
    return _secret_cache


def _sign(payload: str) -> str:
    return hmac.new(_secret(), payload.encode("ascii"), hashlib.sha256).hexdigest()


def make_token(name: str, epoch: int) -> str:
    raw = json.dumps({"u": name, "e": epoch, "x": int(time.time()) + SESSION_TTL}, separators=(",", ":"))
    payload = base64.urlsafe_b64encode(raw.encode("utf-8")).decode("ascii")
    return f"{payload}.{_sign(payload)}"


def user_from_token(token: str | None) -> dict[str, Any] | None:
    if not token or "." not in token:
        return None
    payload, _, sig = token.partition(".")
    try:
        if not hmac.compare_digest(sig, _sign(payload)):
            return None
        data = json.loads(base64.urlsafe_b64decode(payload.encode("ascii")))
        if int(data["x"]) < time.time():
            return None
        rec = _load().get(data["u"])
    except Exception:
        return None
    if not rec or rec["disabled"] or int(rec.get("epoch", 0)) != int(data["e"]):
        return None  # disabled, or password was reset or changed
    return {"name": data["u"], "role": rec["role"], "must_change": bool(rec.get("must_change"))}


def _secure(request: Request) -> bool:
    if COOKIE_SECURE != "auto":
        return COOKIE_SECURE == "on"
    return request.url.scheme == "https" or request.headers.get("x-forwarded-proto", "").split(",")[0].strip() == "https"


def _set_cookie(resp, name: str, request: Request) -> None:
    rec = _load()[name]
    resp.set_cookie(COOKIE, make_token(name, int(rec["epoch"])), max_age=SESSION_TTL,
                    httponly=True, samesite="lax", path="/", secure=_secure(request))  # Secure on https


def current_user(request: Request) -> dict[str, Any]:
    user = getattr(request.state, "user", None)
    if user is None:
        raise HTTPException(401, "ต้องเข้าสู่ระบบก่อน")
    return user


# ---------- login throttle ----------
def _throttled(key: tuple[str, str]) -> bool:
    now = time.time()
    _fails[key] = [t for t in _fails.get(key, []) if now - t < FAIL_WINDOW]
    return len(_fails[key]) >= FAIL_LIMIT


# ---------- pages ----------
_CSS = (":root{color-scheme:dark;--bg:#0b0b0c;--card:#161618;--line:#2a2a2e;--text:#ececed;--muted:#8e8e95;"
        "--btn:#ececed;--btnfg:#0b0b0c;--field:#0f0f11;--err:#fca5a5;--ok:#86efac;--ring:rgba(255,255,255,.12)}"
        "html[data-theme=light]{color-scheme:light;--bg:#fff;--card:#f6f6f7;--line:#e4e4e7;--text:#18181b;--muted:#71717a;"
        "--btn:#18181b;--btnfg:#fff;--field:#fff;--err:#b91c1c;--ok:#15803d;--ring:rgba(0,0,0,.08)}"
        "*{box-sizing:border-box}"
        "body{margin:0;min-height:100vh;display:flex;align-items:center;justify-content:center;background:var(--bg);"
        "font-family:'Segoe UI','Leelawadee UI','Noto Sans Thai',Sarabun,Tahoma,system-ui,sans-serif;color:var(--text);"
        "transition:background .2s,color .2s}"
        ".card{width:min(380px,92vw);background:var(--card);border:1px solid var(--line);border-radius:24px;"
        "padding:32px 28px;box-shadow:0 10px 40px rgba(0,0,0,.25)}"
        ".logo{width:44px;height:44px;border-radius:50%;background:var(--btn);color:var(--btnfg);display:flex;"
        "align-items:center;justify-content:center;font-weight:700;font-size:20px;margin:0 auto 14px}"
        "h1{margin:0 0 20px;font-size:20px;text-align:center;font-weight:600}"
        "label{display:block;margin:14px 0 6px;font-size:13px;color:var(--muted)}"
        "input{width:100%;padding:12px 14px;border-radius:14px;border:1px solid var(--line);background:var(--field);"
        "color:var(--text);font-size:15px;font-family:inherit;outline:none;transition:border-color .15s,box-shadow .15s}"
        "input:focus{border-color:var(--muted);box-shadow:0 0 0 4px var(--ring)}"
        "button[type=submit]{width:100%;margin-top:22px;padding:12px;border:0;border-radius:999px;background:var(--btn);"
        "color:var(--btnfg);font-size:15px;font-weight:600;font-family:inherit;cursor:pointer;transition:opacity .15s}"
        "button[type=submit]:hover{opacity:.85}"
        ".err{margin-top:14px;color:var(--err);font-size:14px;text-align:center}.ok{color:var(--ok)}"
        "a{color:var(--muted);font-size:13px}p{text-align:center}"
        ".tg{position:fixed;top:14px;right:14px;width:38px;height:38px;border-radius:50%;border:1px solid var(--line);"
        "background:var(--card);color:var(--muted);cursor:pointer;display:flex;align-items:center;justify-content:center;padding:0}"
        ".tg:hover{color:var(--text)}.tg svg{width:18px;height:18px;fill:none;stroke:currentColor;stroke-width:1.8;"
        "stroke-linecap:round;stroke-linejoin:round}html[data-theme=light] .moon{display:none}"
        "html:not([data-theme=light]) .sun{display:none}"
        "body{flex-direction:column;gap:18px;padding:48px 16px 40px}"" .credit{margin:0;font-size:11.5px;color:var(--muted);text-align:center;letter-spacing:.02em;opacity:.85}"
        '.blob{display:block;overflow:visible;filter:drop-shadow(0 1px 1.5px rgba(0,0,0,.28))}.blob .eye{transform-box:fill-box;transform-origin:center;animation:blink 5s infinite}@keyframes blink{0%,90%,100%{transform:scaleY(1)}94%{transform:scaleY(.08)}}.mascots{display:flex;justify-content:center;gap:10px;margin:0 auto 18px}.mascots svg{width:38px;height:38px;animation:hop 2.8s ease-in-out infinite}@keyframes hop{0%,60%,100%{transform:translateY(0)}30%{transform:translateY(-7px)}}@media (prefers-reduced-motion:reduce){.blob .eye,.mascots svg{animation:none!important}}')

_THEME_HEAD = ("<script>(function(){var t='dark';try{var s=localStorage.getItem('dosai-theme');"
               "if(s==='light'||s==='dark')t=s;}catch(e){}document.documentElement.setAttribute('data-theme',t);})();</script>")
_THEME_BTN = ('<button class="tg" type="button" id="tg" title="สลับโหมดมืด/สว่าง" aria-label="สลับโหมดมืดหรือสว่าง">'
              '<svg class="moon" viewBox="0 0 24 24"><path d="M21 12.8A9 9 0 1 1 11.2 3a7 7 0 0 0 9.8 9.8z"/></svg>'
              '<svg class="sun" viewBox="0 0 24 24"><circle cx="12" cy="12" r="4"/>'
              '<path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"/></svg></button>'
              "<script>document.getElementById('tg').onclick=function(){var d=document.documentElement,"
              "n=d.getAttribute('data-theme')==='light'?'dark':'light';d.setAttribute('data-theme',n);"
              "try{localStorage.setItem('dosai-theme',n)}catch(e){}};</script>")


# the 6 icons on the login (and password) page are the desk-drink avatars from static/solo.html
# (same art, same 6 colours as before; shape indices 0,1,2,4,5,6). Form markup is unchanged.
_MASCOTS = '<div class="mascots"><svg class="blob" viewBox="0 0 64 64" aria-hidden="true" style="animation-delay:0.00s"><path d="M24 14 C21 11 27 8.5 24 4.5 M33 14 C30 11 36 8.5 33 4.5" fill="none" stroke="#D4D4D8" stroke-width="2.2" stroke-linecap="round"/><path d="M45 30 C55 30 55 47 45 47" fill="none" stroke="#241826" stroke-width="8" stroke-linecap="round"/><path d="M45 30 C55 30 55 47 45 47" fill="none" stroke="#f4f4f5" stroke-width="3.4" stroke-linecap="round"/><rect x="12" y="18" width="34" height="40" rx="8" fill="#f4f4f5" stroke="#241826" stroke-width="2.4" stroke-linejoin="round"/><ellipse cx="29" cy="20.5" rx="14" ry="3.4" fill="#6B4423" stroke="#241826" stroke-width="1.6"/><path d="M17 27 L17 50" fill="none" stroke="#fff" stroke-opacity=".45" stroke-width="2.6" stroke-linecap="round"/><ellipse cx="18.9" cy="42.7" rx="3" ry="1.9" fill="#ff7aa8" fill-opacity=".55"/><ellipse cx="39.1" cy="42.7" rx="3" ry="1.9" fill="#ff7aa8" fill-opacity=".55"/><g class="eye"><circle cx="23.5" cy="38.5" r="3" fill="#241826"/><circle cx="24.58" cy="37.3" r="1.08" fill="#fff"/></g><g class="eye"><circle cx="34.5" cy="38.5" r="3" fill="#241826"/><circle cx="35.58" cy="37.3" r="1.08" fill="#fff"/></g><path d="M26.6 42.9 Q29 45.3 31.4 42.9" fill="none" stroke="#241826" stroke-width="1.9" stroke-linecap="round"/></svg><svg class="blob" viewBox="0 0 64 64" aria-hidden="true" style="animation-delay:0.22s"><rect x="33" y="1.5" width="4.6" height="24" rx="2" transform="rotate(10 35 12)" fill="#F9A8D4" stroke="#241826" stroke-width="2"/><path d="M15 17 L49 17 L45.5 57 Q45 60 42 60 L22 60 Q19 60 18.5 57 Z" fill="#60a5fa" stroke="#241826" stroke-width="2.4" stroke-linejoin="round"/><g fill="#fff" fill-opacity=".7"><circle cx="22" cy="27" r="1.8"/><circle cx="41" cy="24" r="1.4"/><circle cx="39" cy="52" r="1.6"/><circle cx="25" cy="54" r="1.2"/></g><circle cx="46" cy="17.5" r="7" fill="#FDE047" stroke="#241826" stroke-width="2"/><path d="M46 12 L46 23 M41 17.5 L51 17.5 M42.5 14 L49.5 21 M49.5 14 L42.5 21" stroke="#CA8A04" stroke-width="1" stroke-linecap="round"/><path d="M21.5 30 L23 52" fill="none" stroke="#fff" stroke-opacity=".45" stroke-width="2.6" stroke-linecap="round"/><ellipse cx="21.9" cy="43.7" rx="3" ry="1.9" fill="#ff7aa8" fill-opacity=".55"/><ellipse cx="42.1" cy="43.7" rx="3" ry="1.9" fill="#ff7aa8" fill-opacity=".55"/><g class="eye"><circle cx="26.5" cy="39.5" r="3" fill="#241826"/><circle cx="27.58" cy="38.3" r="1.08" fill="#fff"/></g><g class="eye"><circle cx="37.5" cy="39.5" r="3" fill="#241826"/><circle cx="38.58" cy="38.3" r="1.08" fill="#fff"/></g><path d="M29.6 43.9 Q32 46.3 34.4 43.9" fill="none" stroke="#241826" stroke-width="1.9" stroke-linecap="round"/></svg><svg class="blob" viewBox="0 0 64 64" aria-hidden="true" style="animation-delay:0.44s"><rect x="34.5" y="1.5" width="5" height="22" rx="2.2" transform="rotate(14 37 12)" fill="#FDE68A" stroke="#241826" stroke-width="2"/><path d="M15 23 Q32 6.5 49 23 Z" fill="#fff" fill-opacity=".88" stroke="#241826" stroke-width="2.2" stroke-linejoin="round"/><path d="M16 25 L48 25 L44.5 57 Q44 60 41 60 L23 60 Q20 60 19.5 57 Z" fill="#a78bfa" stroke="#241826" stroke-width="2.4" stroke-linejoin="round"/><path d="M16.7 26.2 L47.3 26.2 L46.6 32 L17.4 32 Z" fill="rgb(237,232,254)"/><rect x="13" y="21.5" width="38" height="4.5" rx="2.2" fill="#fff" stroke="#241826" stroke-width="2"/><path d="M21.5 35 L23 53" fill="none" stroke="#fff" stroke-opacity=".45" stroke-width="2.6" stroke-linecap="round"/><ellipse cx="21.9" cy="45.7" rx="3" ry="1.9" fill="#ff7aa8" fill-opacity=".55"/><ellipse cx="42.1" cy="45.7" rx="3" ry="1.9" fill="#ff7aa8" fill-opacity=".55"/><g class="eye"><circle cx="26.5" cy="41.5" r="3" fill="#241826"/><circle cx="27.58" cy="40.3" r="1.08" fill="#fff"/></g><g class="eye"><circle cx="37.5" cy="41.5" r="3" fill="#241826"/><circle cx="38.58" cy="40.3" r="1.08" fill="#fff"/></g><path d="M29.6 45.9 Q32 48.3 34.4 45.9" fill="none" stroke="#241826" stroke-width="1.9" stroke-linecap="round"/></svg><svg class="blob" viewBox="0 0 64 64" aria-hidden="true" style="animation-delay:0.66s"><rect x="23.5" y="5.5" width="17" height="9" rx="2.6" fill="rgb(163,95,39)" stroke="#241826" stroke-width="2.2"/><path d="M25 14 L39 14 L39 18 C39 21.5 47 23 47 30 L47 55 Q47 60 42 60 L22 60 Q17 60 17 55 L17 30 C17 23 25 21.5 25 18 Z" fill="#fb923c" stroke="#241826" stroke-width="2.4" stroke-linejoin="round"/><path d="M26.5 17.5 L37.5 17.5" stroke="#fff" stroke-opacity=".55" stroke-width="2" stroke-linecap="round"/><path d="M21.5 31 L21.5 51" fill="none" stroke="#fff" stroke-opacity=".45" stroke-width="2.6" stroke-linecap="round"/><ellipse cx="21.9" cy="43.7" rx="3" ry="1.9" fill="#ff7aa8" fill-opacity=".55"/><ellipse cx="42.1" cy="43.7" rx="3" ry="1.9" fill="#ff7aa8" fill-opacity=".55"/><g class="eye"><circle cx="26.5" cy="39.5" r="3" fill="#241826"/><circle cx="27.58" cy="38.3" r="1.08" fill="#fff"/></g><g class="eye"><circle cx="37.5" cy="39.5" r="3" fill="#241826"/><circle cx="38.58" cy="38.3" r="1.08" fill="#fff"/></g><path d="M29.6 43.9 Q32 46.3 34.4 43.9" fill="none" stroke="#241826" stroke-width="1.9" stroke-linecap="round"/></svg><svg class="blob" viewBox="0 0 64 64" aria-hidden="true" style="animation-delay:0.88s"><path d="M40.5 17 L41.5 5.5 L47.5 2.5" fill="none" stroke="#241826" stroke-width="5.2" stroke-linecap="round" stroke-linejoin="round"/><path d="M40.5 17 L41.5 5.5 L47.5 2.5" fill="none" stroke="#fff" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"/><rect x="15" y="15" width="34" height="45" rx="4.5" fill="#2dd4bf" stroke="#241826" stroke-width="2.4" stroke-linejoin="round"/><path d="M16.2 16.2 L47.8 16.2 L47.8 22.5 L16.2 22.5 Z" fill="rgb(150,234,223)"/><path d="M15 22.5 L49 22.5" stroke="#241826" stroke-width="1.6"/><path d="M20 28 L20 53" fill="none" stroke="#fff" stroke-opacity=".45" stroke-width="2.6" stroke-linecap="round"/><ellipse cx="21.9" cy="43.7" rx="3" ry="1.9" fill="#ff7aa8" fill-opacity=".55"/><ellipse cx="42.1" cy="43.7" rx="3" ry="1.9" fill="#ff7aa8" fill-opacity=".55"/><g class="eye"><circle cx="26.5" cy="39.5" r="3" fill="#241826"/><circle cx="27.58" cy="38.3" r="1.08" fill="#fff"/></g><g class="eye"><circle cx="37.5" cy="39.5" r="3" fill="#241826"/><circle cx="38.58" cy="38.3" r="1.08" fill="#fff"/></g><path d="M29.6 43.9 Q32 46.3 34.4 43.9" fill="none" stroke="#241826" stroke-width="1.9" stroke-linecap="round"/></svg><svg class="blob" viewBox="0 0 64 64" aria-hidden="true" style="animation-delay:1.10s"><path d="M38 9.5 C35.5 7 40 5 37.5 1.5" fill="none" stroke="#D4D4D8" stroke-width="2.2" stroke-linecap="round"/><path d="M16 23 L48 23 L44.5 58 Q44 60.5 41.5 60.5 L22.5 60.5 Q20 60.5 19.5 58 Z" fill="#f87171" stroke="#241826" stroke-width="2.4" stroke-linejoin="round"/><path d="M18.3 44 L45.7 44 L44.8 53.5 L19.2 53.5 Z" fill="#C8A27A" stroke="#241826" stroke-width="1.8" stroke-linejoin="round"/><path d="M15 19.5 L49 19.5 L47 13.5 Q46.4 11.5 44.4 11.5 L19.6 11.5 Q17.6 11.5 17 13.5 Z" fill="#fff" stroke="#241826" stroke-width="2.2" stroke-linejoin="round"/><rect x="13" y="19" width="38" height="4.5" rx="2.2" fill="#fff" stroke="#241826" stroke-width="2"/><ellipse cx="39" cy="14.8" rx="2.4" ry="1.1" fill="#241826"/><path d="M21.5 27 L22.6 40" fill="none" stroke="#fff" stroke-opacity=".45" stroke-width="2.6" stroke-linecap="round"/><ellipse cx="21.9" cy="37.2" rx="3" ry="1.9" fill="#ff7aa8" fill-opacity=".55"/><ellipse cx="42.1" cy="37.2" rx="3" ry="1.9" fill="#ff7aa8" fill-opacity=".55"/><g class="eye"><circle cx="26.5" cy="33" r="3" fill="#241826"/><circle cx="27.58" cy="31.8" r="1.08" fill="#fff"/></g><g class="eye"><circle cx="37.5" cy="33" r="3" fill="#241826"/><circle cx="38.58" cy="31.8" r="1.08" fill="#fff"/></g><path d="M29.6 37.4 Q32 39.8 34.4 37.4" fill="none" stroke="#241826" stroke-width="1.9" stroke-linecap="round"/></svg></div>'


def _page(title: str, body: str, status: int = 200) -> HTMLResponse:
    doc = (f'<!doctype html><html lang="th"><head><meta charset="utf-8"><meta name="viewport" '
           f'content="width=device-width,initial-scale=1"><title>{title}</title>{_THEME_HEAD}<style>{_CSS}</style></head>'
           f'<body>{_THEME_BTN}<div class="card">{_MASCOTS}{body}</div><p class="credit">พัฒนาโดย Mana Barisri · manariq</p></body></html>')
    return HTMLResponse(doc, status_code=status, headers={"Cache-Control": "no-store"})


def _safe_next(value: str | None) -> str:
    return value if value and value.startswith("/") and not value.startswith("//") and "\\" not in value else "/"


def _login_page(error: str = "", nxt: str = "/", status: int = 200) -> HTMLResponse:
    err = f'<div class="err">{html.escape(error)}</div>' if error else ""
    return _page("เข้าสู่ระบบ Dos AI", (
        '<h1>เข้าสู่ระบบ Dos AI</h1><form method="post" action="/login">'
        f'<input type="hidden" name="next" value="{html.escape(nxt, quote=True)}">'
        '<label>ชื่อผู้ใช้</label><input name="username" autocomplete="username" autofocus required>'
        '<label>รหัสผ่าน</label><input name="password" type="password" autocomplete="current-password" required>'
        f'<button type="submit">เข้าสู่ระบบ</button></form>{err}'
        '<p style="font-size:12px;color:var(--muted);margin:16px 0 0">'
        + ('<a href="/signup">สมัครใช้งาน</a>' if SIGNUP else "ยังไม่มีบัญชี? ติดต่อผู้ดูแลระบบ") + '</p>'), status)


def _signup_page(error: str = "", status: int = 200) -> HTMLResponse:
    err = f'<div class="err">{html.escape(error)}</div>' if error else ""
    return _page("สมัครใช้งาน · Dos AI", (
        '<h1>สมัครใช้งาน Dos AI</h1><form method="post" action="/signup">'
        '<label>ชื่อผู้ใช้ (a-z 0-9 _ . -)</label><input name="username" autocomplete="username" autofocus required>'
        f'<label>รหัสผ่าน (อย่างน้อย {MIN_PASSWORD} ตัว)</label><input name="password" type="password" autocomplete="new-password" required>'
        '<label>ยืนยันรหัสผ่าน</label><input name="again" type="password" autocomplete="new-password" required>'
        f'<button type="submit">สมัคร</button></form>{err}<p><a href="/login">มีบัญชีแล้ว? เข้าสู่ระบบ</a></p>'), status)


def _password_page(error: str = "", status: int = 200) -> HTMLResponse:
    err = f'<div class="err">{html.escape(error)}</div>' if error else ""
    return _page("เปลี่ยนรหัสผ่าน · Dos AI", (
        '<h1>เปลี่ยนรหัสผ่าน</h1><form method="post" action="/password">'
        '<label>รหัสผ่านเดิม (หรือรหัสชั่วคราว)</label><input name="old" type="password" autocomplete="current-password" required>'
        f'<label>รหัสผ่านใหม่ (อย่างน้อย {MIN_PASSWORD} ตัว)</label><input name="new" type="password" autocomplete="new-password" required>'
        '<label>ยืนยันรหัสผ่านใหม่</label><input name="again" type="password" autocomplete="new-password" required>'
        f'<button type="submit">บันทึก</button></form>{err}<p><a href="/logout">ออกจากระบบ</a></p>'), status)


async def _form(request: Request) -> dict[str, str]:
    raw = await request.body()
    if len(raw) > 4096:
        return {}
    return {k: v[0] for k, v in parse_qs(raw.decode("utf-8", "replace")).items()}


# ---------- access rules ----------
_USER_API = ("/api/chats", "/api/me", "/api/health", "/api/password")


def _user_may_use(path: str) -> bool:
    return path in ("/", "/password", "/logout") or any(path == p or path.startswith(p + "/") for p in _USER_API)


# ---------- avatars (cartoon character per user, stored apart from passwords) ----------
AVATAR_FILE = USERS_FILE.with_name("avatars.json")
USER_SHAPES = (0, 1, 3, 4, 5, 6, 7)
AI_SHAPES = tuple(range(8))
AVATAR_COLORS = 8
_av_lock = threading.Lock()


def _av_load() -> dict[str, Any]:
    try:
        data = json.loads(AVATAR_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _av_save(data: dict[str, Any]) -> None:
    AVATAR_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = AVATAR_FILE.with_name(f"{AVATAR_FILE.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, AVATAR_FILE)


def _av_clean(rec: Any, shapes: tuple[int, ...]) -> dict[str, int] | None:
    if not isinstance(rec, dict):
        return None
    shape, color = rec.get("shape"), rec.get("color")
    if type(shape) is int and type(color) is int and shape in shapes and 0 <= color < AVATAR_COLORS:
        return {"shape": shape, "color": color}
    return None


def avatar_of(name: str) -> dict[str, int] | None:
    return _av_clean(_av_load().get(name), USER_SHAPES)


def ai_avatar() -> dict[str, int] | None:
    return _av_clean(_av_load().get("_ai"), AI_SHAPES)


async def _avatar_update(request: Request, key: str, shapes: tuple[int, ...]):
    if "application/json" not in request.headers.get("content-type", ""):
        return JSONResponse({"detail": "รูปแบบคำขอไม่ถูกต้อง"}, status_code=415)
    raw = await request.body()
    try:
        body = json.loads(raw) if len(raw) <= 512 else None
    except ValueError:
        body = None
    if not isinstance(body, dict):
        return JSONResponse({"detail": "คำขอไม่ถูกต้อง"}, status_code=400)
    with _av_lock:
        data = _av_load()
        if body.get("reset") is True:
            data.pop(key, None)
            rec = None
        else:
            rec = _av_clean(body, shapes)
            if rec is None:
                return JSONResponse({"detail": "ตัวการ์ตูนหรือสีไม่ถูกต้อง"}, status_code=400)
            data[key] = rec
        _av_save(data)
    return {"shape": rec["shape"] if rec else None, "color": rec["color"] if rec else None}


def install(app) -> None:
    """Register the login gate and the account routes on the FastAPI app."""
    bootstrap_admin()
    bootstrap_extra_users()

    @app.middleware("http")
    async def gate(request: Request, call_next):
        path = request.url.path
        if path == "/login" or (SIGNUP and path == "/signup"):
            return await call_next(request)
        user = user_from_token(request.cookies.get(COOKIE))
        is_api = path.startswith("/api/")
        if user is None:
            if is_api:
                return JSONResponse({"detail": "ต้องเข้าสู่ระบบก่อน"}, status_code=401)
            nxt = "" if path in ("/", "/logout") else "?next=" + quote(path)
            return RedirectResponse("/login" + nxt, status_code=303)
        request.state.user = user
        if user["must_change"] and path not in ("/password", "/logout", "/api/password"):
            if is_api:
                return JSONResponse({"detail": "ต้องเปลี่ยนรหัสผ่านก่อน"}, status_code=403)
            return RedirectResponse("/password", status_code=303)
        if user["role"] != "admin" and not _user_may_use(path):  # /team, jobs, outputs: admin only
            if is_api:
                return JSONResponse({"detail": "ไม่มีสิทธิ์ใช้งานส่วนนี้"}, status_code=403)
            return RedirectResponse("/", status_code=303)
        return await call_next(request)

    @app.get("/login")
    async def login_page(request: Request, next: str = "/"):
        user = user_from_token(request.cookies.get(COOKIE))
        if user and not user["must_change"]:
            return RedirectResponse(_safe_next(next), status_code=303)
        return _login_page(nxt=_safe_next(next))

    @app.post("/login")
    async def login(request: Request):
        form = await _form(request)
        name = form.get("username", "").strip().lower()
        nxt = _safe_next(form.get("next"))
        key = (request.client.host if request.client else "?", name)
        if _throttled(key):
            return _login_page("ใส่รหัสผิดหลายครั้ง กรุณารอ 5 นาทีแล้วลองใหม่", nxt, 429)
        rec = _load().get(name)
        ok = _check_password(rec, form.get("password", ""))
        if not ok or rec["disabled"]:
            _fails.setdefault(key, []).append(time.time())
            return _login_page("ชื่อผู้ใช้หรือรหัสผ่านไม่ถูกต้อง หรือบัญชีถูกปิดใช้งาน", nxt, 401)
        _fails.pop(key, None)
        resp = RedirectResponse("/password" if rec.get("must_change") else nxt, status_code=303)
        _set_cookie(resp, name, request)
        return resp

    if SIGNUP:
        @app.get("/signup")
        async def signup_page():
            return _signup_page()

        @app.post("/signup")
        async def signup(request: Request):
            form = await _form(request)
            name, pw = form.get("username", "").strip().lower(), form.get("password", "")
            if len(_load()) >= MAX_USERS:
                return _signup_page("ระบบรับสมาชิกเต็มแล้ว", 403)
            if not valid_name(name):
                return _signup_page("ชื่อผู้ใช้ใช้ได้เฉพาะ a-z 0-9 _ . - ยาว 2-32 ตัว", 400)
            if len(pw) < MIN_PASSWORD:
                return _signup_page(f"รหัสผ่านต้องยาวอย่างน้อย {MIN_PASSWORD} ตัว", 400)
            if pw != form.get("again"):
                return _signup_page("รหัสผ่านไม่ตรงกัน", 400)
            try:
                create_user(name, password=pw, must_change=False)
            except ValueError:
                return _signup_page("ชื่อผู้ใช้นี้ถูกใช้แล้ว", 409)
            resp = RedirectResponse("/", status_code=303)
            _set_cookie(resp, name, request)
            return resp

    @app.api_route("/logout", methods=["GET", "POST"])
    async def logout():
        resp = RedirectResponse("/login", status_code=303)
        resp.delete_cookie(COOKIE, path="/")
        return resp

    @app.get("/password")
    async def password_page():
        return _password_page()

    @app.post("/password")
    async def password_change(request: Request):
        user = request.state.user
        form = await _form(request)
        key = (request.client.host if request.client else "?", user["name"])
        if _throttled(key):
            return _password_page("ใส่รหัสผิดหลายครั้ง กรุณารอ 5 นาทีแล้วลองใหม่", 429)
        with _lock:
            users = _copy()
            rec = users[user["name"]]
            if not _check_password(rec, form.get("old", "")):
                _fails.setdefault(key, []).append(time.time())
                return _password_page("รหัสผ่านเดิมไม่ถูกต้อง", 400)
            new = form.get("new", "")
            if len(new) < MIN_PASSWORD:
                return _password_page(f"รหัสผ่านใหม่ต้องยาวอย่างน้อย {MIN_PASSWORD} ตัว", 400)
            if new != form.get("again"):
                return _password_page("รหัสผ่านใหม่ไม่ตรงกัน", 400)
            if new == form.get("old"):
                return _password_page("รหัสผ่านใหม่ต้องไม่ซ้ำรหัสเดิม", 400)
            _set_hash(rec, new)
            rec["must_change"] = False
            _save(users)
        resp = RedirectResponse("/", status_code=303)
        _set_cookie(resp, user["name"], request)
        return resp

    @app.get("/api/me")
    async def me(request: Request) -> dict:
        return {"name": request.state.user["name"], "role": request.state.user["role"],
                "avatar": avatar_of(request.state.user["name"]), "ai_avatar": ai_avatar()}

    @app.get("/api/me/avatar")
    async def my_avatar(request: Request) -> dict:
        return avatar_of(request.state.user["name"]) or {"shape": None, "color": None}

    @app.post("/api/me/avatar")
    async def set_my_avatar(request: Request):
        return await _avatar_update(request, request.state.user["name"], USER_SHAPES)

    @app.post("/api/me/ai-avatar")
    async def set_ai_avatar(request: Request):
        if request.state.user["role"] != "admin":  # only the admin may change the AI's own character
            return JSONResponse({"detail": "เฉพาะผู้ดูแลระบบเท่านั้น"}, status_code=403)
        return await _avatar_update(request, "_ai", AI_SHAPES)
