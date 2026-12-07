"""LLM client. Two backends behind the same functions: Ollama (local) or any OpenAI-compatible API (LLM_BACKEND=openai).

Every caller keeps using chat(); the Ollama-style payload built in _chat_once is translated for the OpenAI backend
in _post / _stream, so queueing, retries, thinking-tag cleaning and JSON mode work the same on both."""
from __future__ import annotations

import asyncio
import contextvars
import itertools
import json
import logging
import os
import re
import time
from collections import deque
from dataclasses import dataclass
from typing import Any

import httpx
from fastapi import HTTPException

from email.utils import parsedate_to_datetime

from config import (LLM_API_KEY, LLM_BACKEND, LLM_BASE_URL, LLM_FALLBACK_MODELS, LLM_KEEP_ALIVE, LLM_NUM_CTX,
                    LLM_TIMEOUT, OLLAMA_MODEL, OLLAMA_URL, THINK_MAX_TOKENS, THINK_MODE)

log = logging.getLogger("uvicorn.error")

_THINK_BLOCK = re.compile(r"<think>.*?</think>", re.S | re.I)
_THINK_STRAY_CLOSE = re.compile(r"\A.*?</think>", re.S | re.I)  # reply that lost its opening tag
_THINK_UNCLOSED = re.compile(r"<think>.*\Z", re.S | re.I)       # reply cut off while still thinking
# gpt-oss (harmony format): Ollama normally puts the reasoning in message.thinking; if the raw channel
# markup ever reaches the content, keep only the final channel.
_HARMONY_FINAL = re.compile(r"<\|channel\|>\s*final\s*<\|message\|>", re.I)
_HARMONY_TOKEN = re.compile(r"<\|(?:start|end|channel|message|return|call|constrain)\|>", re.I)
_HARMONY_ANALYSIS = re.compile(r"<\|channel\|>\s*(?:analysis|commentary)\b.*?(?=<\|start\|>|<\|channel\|>|\Z)", re.S | re.I)

# Details of the most recent call (think on/off, seconds, tokens). Read by tests and the log.
LAST: dict[str, Any] = {}

# ---- smart thinking: reason first only for harder questions --------------------------------
THINK_LONG_CHARS = 300
_HARD_TH = (
    "ทำไม", "เพราะอะไร", "อย่างไร", "ยังไง", "วิเคราะห์", "เปรียบเทียบ", "ข้อดีข้อเสีย", "ข้อดี", "ข้อเสีย",
    "แตกต่าง", "ต่างกัน", "วางแผน", "แผนงาน", "คำนวณ", "คิดเลข", "สูตร", "โค้ด", "เขียนโปรแกรม",
    "สคริปต์", "บั๊ก", "ดีบัก", "ตรรกะ", "พิสูจน์", "เหตุผล", "ประเมิน", "ออกแบบ", "กลยุทธ์",
    "ตัดสินใจ", "ร้อยละ", "เปอร์เซ็นต์", "สมการ", "ความน่าจะเป็น", "โจทย์", "แก้ปัญหา", "หาสาเหตุ",
    "ค่าเฉลี่ย", "ดอกเบี้ย", "วิธีคิด", "ทีละขั้น", "สาเหตุ", "แก้ไขข้อผิดพลาด", "บวก", "คูณ",
)
_HARD_EN = re.compile(
    r"\b(why|how|compare|comparison|analy[sz]e|analysis|plan|planning|debug|bug|code|script|function|"
    r"algorithm|calculate|formula|prove|proof|logic|optimi[sz]e|design|strategy|trade-?offs?|"
    r"pros and cons|regex|sql|explain|step by step)\b", re.I)
_MATH = re.compile(r"\d\s*[+\-*/×÷^=]\s*\d|\d\s*%")
_NUMBER = re.compile(r"\d[\d,.]*")  # three or more numbers usually means a word problem


def _plain_sum(text: str) -> bool:
    try:
        import fast_path
        return fast_path.arithmetic(text) is not None
    except Exception:
        return False


def should_think(text: str, json_mode: bool = False) -> bool:
    """THINK_MODE=off never thinks, on always thinks (except JSON calls), auto thinks for harder questions."""
    if json_mode or THINK_MODE == "off":
        return False
    if THINK_MODE == "on":
        return True
    text = text or ""
    if len(text) <= 80 and _plain_sum(text):
        return False  # '2-2 =' needs no hidden reasoning (normally answered before the model)
    if len(text) >= THINK_LONG_CHARS or "```" in text or _MATH.search(text) or _HARD_EN.search(text) \
            or len(_NUMBER.findall(text)) >= 3:
        return True
    return any(word in text for word in _HARD_TH)


def clean_reply(content: str) -> str:
    """Drop any visible reasoning so users only see the answer."""
    content = _THINK_BLOCK.sub("", content)
    if "</think>" in content.lower():
        content = _THINK_STRAY_CLOSE.sub("", content)
    content = _THINK_UNCLOSED.sub("", content)
    if "<|" in content:   # harmony markup leaked into the answer
        finals = _HARMONY_FINAL.split(content)
        content = finals[-1] if len(finals) > 1 else _HARMONY_ANALYSIS.sub("", content)
        content = _HARMONY_TOKEN.sub("", re.sub(r"<\|start\|>\s*assistant", "", content, flags=re.I))
    return content.strip()


OPENAI = LLM_BACKEND == "openai"
TRANSPORT: httpx.AsyncBaseTransport | None = None   # tests answer with httpx.MockTransport; None = the real network


def _openai_headers() -> dict[str, str]:
    h = {"Content-Type": "application/json"}
    if LLM_API_KEY:
        h["Authorization"] = f"Bearer {LLM_API_KEY}"
    return h


def _openai_body(payload: dict[str, Any], stream: bool) -> dict[str, Any]:
    """Ollama-style payload -> OpenAI chat/completions body (no think / keep_alive / num_ctx: providers ignore them)."""
    opts = payload.get("options") or {}
    body: dict[str, Any] = {"model": payload["model"], "messages": payload["messages"], "stream": stream}
    if "temperature" in opts:
        body["temperature"] = opts["temperature"]
    if opts.get("num_predict"):
        body["max_tokens"] = int(opts["num_predict"])
    if payload.get("format"):
        body["response_format"] = {"type": "json_object"}
    return body


def _openai_error(status: int, text: str) -> RuntimeError:
    return RuntimeError(f"LLM API ตอบกลับผิดปกติ ({status}): {text[:200]}")   # never includes the key


RETRYABLE_STATUS = frozenset({429, 502, 503, 504})
MAX_RETRY_WAIT = 8.0
PRIMARY_RETRIES = 2   # two retries of the configured model (three attempts in total)
FALLBACK_RETRIES = 1  # one retry of each fallback model
BUSY_MSG = "ตอนนี้โมเดล AI ฟรีมีผู้ใช้งานมาก กรุณารอสักครู่แล้วลองส่งใหม่ค่ะ"
_TRANSIENT_EXC = (httpx.TimeoutException, httpx.NetworkError, httpx.RemoteProtocolError)


class LLMUnavailable(RuntimeError):
    """Every model failed with a transient error. str() is a user-safe Thai message (no provider JSON)."""

    def __init__(self, detail: str = "") -> None:
        super().__init__(BUSY_MSG)
        self.detail = detail


class _Transient(Exception):
    """A rate-limit, gateway, timeout or connection failure that may be retried or fallen back."""

    def __init__(self, reason: str, retry_after: float | None = None, tokens_sent: bool = False) -> None:
        super().__init__(reason)
        self.reason = reason
        self.retry_after = retry_after
        self.tokens_sent = tokens_sent


def _retry_wait_seconds(retry_after_header: str | None, attempt: int) -> float:
    """Backoff for this retry. Honor Retry-After when present, but never wait more than MAX_RETRY_WAIT."""
    wait = 0.5 * (2 ** max(0, attempt))
    raw = (retry_after_header or "").strip()
    if raw:
        parsed: float | None = None
        try:
            parsed = float(raw)
        except ValueError:
            try:
                parsed = max(0.0, parsedate_to_datetime(raw).timestamp() - time.time())
            except Exception:
                parsed = None
        if parsed is not None:
            wait = parsed
    return min(max(wait, 0.0), MAX_RETRY_WAIT)


def _model_chain(primary: str) -> list[str]:
    """Primary model first, then unique fallbacks (the primary is not repeated)."""
    chain = [primary]
    for name in LLM_FALLBACK_MODELS:
        if name and name not in chain:
            chain.append(name)
    return chain


async def _post_openai_once(payload: dict[str, Any]) -> dict[str, Any]:
    try:
        async with httpx.AsyncClient(timeout=LLM_TIMEOUT, transport=TRANSPORT) as client:
            resp = await client.post(f"{LLM_BASE_URL}/chat/completions", json=_openai_body(payload, False),
                                     headers=_openai_headers())
    except _TRANSIENT_EXC as exc:
        raise _Transient(f"{type(exc).__name__}: {exc}") from exc
    if resp.status_code in RETRYABLE_STATUS:
        header = resp.headers.get("Retry-After") or resp.headers.get("retry-after")
        raise _Transient(f"HTTP {resp.status_code}: {(resp.text or '')[:200]}",
                         retry_after=_retry_wait_seconds(header, 0) if (header or "").strip() else None)
    if resp.status_code != 200:
        raise _openai_error(resp.status_code, resp.text)
    data = resp.json()
    choice = (data.get("choices") or [{}])[0]
    msg = choice.get("message") or {}
    usage = data.get("usage") or {}
    return {"message": {"role": "assistant", "content": msg.get("content") or "",
                        "thinking": msg.get("reasoning_content") or msg.get("reasoning") or ""},
            "eval_count": usage.get("completion_tokens"), "model": payload.get("model")}


async def _stream_openai_once(payload: dict[str, Any], on_token: Any) -> dict[str, Any]:
    content: list[str] = []
    thinking = 0
    try:
        async with httpx.AsyncClient(timeout=LLM_TIMEOUT, transport=TRANSPORT) as client:
            async with client.stream("POST", f"{LLM_BASE_URL}/chat/completions", json=_openai_body(payload, True),
                                     headers=_openai_headers()) as resp:
                if resp.status_code in RETRYABLE_STATUS:
                    body = (await resp.aread()).decode("utf-8", "replace")
                    header = resp.headers.get("Retry-After") or resp.headers.get("retry-after")
                    raise _Transient(f"HTTP {resp.status_code}: {body[:200]}",
                                     retry_after=_retry_wait_seconds(header, 0) if (header or "").strip() else None)
                if resp.status_code != 200:
                    raise _openai_error(resp.status_code, (await resp.aread()).decode("utf-8", "replace"))
                async for line in resp.aiter_lines():
                    line = line.strip()
                    if not line.startswith("data:"):
                        continue
                    chunk = line[5:].strip()
                    if chunk == "[DONE]":
                        break
                    d = json.loads(chunk)
                    if d.get("error"):
                        err = str(d["error"])
                        # A mid-stream provider error is only retryable if no answer tokens were shown.
                        low = err.lower()
                        if any(code in low for code in ("429", "502", "503", "504", "rate-limited", "rate_limited", "rate limit")):
                            raise _Transient(f"stream error: {err[:200]}", tokens_sent=bool(content))
                        raise RuntimeError(f"LLM API: {err[:200]}")
                    delta = ((d.get("choices") or [{}])[0].get("delta")) or {}
                    if delta.get("reasoning_content") or delta.get("reasoning"):
                        thinking += len(delta.get("reasoning_content") or delta.get("reasoning") or "")
                        if not content:
                            _emit(on_token, "", "thinking")
                    if delta.get("content"):
                        content.append(delta["content"])
                        _emit(on_token, clean_reply("".join(content)), "writing")
    except _Transient:
        raise
    except _TRANSIENT_EXC as exc:
        raise _Transient(f"{type(exc).__name__}: {exc}", tokens_sent=bool(content)) from exc
    if not content:
        raise RuntimeError("LLM API stream ended without text")
    return {"message": {"role": "assistant", "content": "".join(content), "thinking": "x" * thinking},
            "eval_count": None, "model": payload.get("model")}


async def _openai_with_fallback(payload: dict[str, Any], *, stream: bool, on_token: Any = None) -> dict[str, Any]:
    """Retry the same model, then try LLM_FALLBACK_MODELS. Streaming only switches models before tokens are sent."""
    requested = str(payload.get("model") or "")
    errors: list[str] = []
    for index, model in enumerate(_model_chain(requested)):
        retries = PRIMARY_RETRIES if index == 0 else FALLBACK_RETRIES
        attempt_payload = {**payload, "model": model}
        for attempt in range(retries + 1):
            try:
                if stream:
                    result = await _stream_openai_once(attempt_payload, on_token)
                else:
                    result = await _post_openai_once(attempt_payload)
                if index or attempt:
                    log.info("llm recovered requested=%s used=%s attempt=%s", requested, model, attempt + 1)
                return result
            except _Transient as exc:
                errors.append(f"{model}: {exc.reason}")
                log.warning("llm transient requested=%s model=%s attempt=%s/%s tokens_sent=%s: %s",
                            requested, model, attempt + 1, retries + 1, exc.tokens_sent, exc.reason)
                if exc.tokens_sent:
                    # The user already saw part of an answer: do not switch models or rewrite it.
                    raise LLMUnavailable("; ".join(errors)) from exc
                if attempt < retries:
                    wait = exc.retry_after if exc.retry_after is not None else _retry_wait_seconds(None, attempt)
                    if wait > 0:
                        await asyncio.sleep(wait)
                    continue
                break
    detail = " | ".join(errors)
    log.error("llm all models failed requested=%s: %s", requested, detail)
    raise LLMUnavailable(detail)


async def _post_openai(payload: dict[str, Any]) -> dict[str, Any]:
    return await _openai_with_fallback(payload, stream=False)


async def _stream_openai(payload: dict[str, Any], on_token: Any) -> dict[str, Any]:
    return await _openai_with_fallback(payload, stream=True, on_token=on_token)


async def _post(payload: dict[str, Any]) -> dict[str, Any]:
    if OPENAI:
        return await _post_openai(payload)
    async with httpx.AsyncClient(timeout=LLM_TIMEOUT, transport=TRANSPORT) as client:
        resp = await client.post(f"{OLLAMA_URL}/api/chat", json=payload)
    if resp.status_code != 200:
        raise RuntimeError(f"Ollama ตอบกลับผิดปกติ ({resp.status_code}): {resp.text[:200]}")
    return resp.json()


def _emit(on_token: Any, text: str, phase: str) -> None:
    try:
        on_token(text, phase)
    except Exception:
        pass  # the screen update must never break the answer


async def _stream(payload: dict[str, Any], on_token: Any) -> dict[str, Any]:
    """the same /api/chat call with stream=True; on_token(text_so_far, phase) after every piece."""
    if OPENAI:
        return await _stream_openai(payload, on_token)
    body = {**payload, "stream": True}
    content: list[str] = []
    thinking = 0
    last: dict[str, Any] = {}
    async with httpx.AsyncClient(timeout=LLM_TIMEOUT) as client:
        async with client.stream("POST", f"{OLLAMA_URL}/api/chat", json=body) as resp:
            if resp.status_code != 200:
                text = (await resp.aread()).decode("utf-8", "replace")
                raise RuntimeError(f"Ollama ตอบกลับผิดปกติ ({resp.status_code}): {text[:200]}")
            async for line in resp.aiter_lines():
                if not line.strip():
                    continue
                d = json.loads(line)
                if d.get("error"):
                    raise RuntimeError(f"Ollama: {str(d['error'])[:200]}")
                m = d.get("message") or {}
                if m.get("thinking"):
                    thinking += len(m["thinking"])
                    if not content:
                        _emit(on_token, "", "thinking")
                if m.get("content"):
                    content.append(m["content"])
                    _emit(on_token, clean_reply("".join(content)), "writing")
                if d.get("done"):
                    last = d
                    break
    if not last:
        raise RuntimeError("Ollama stream ended early")
    return {"message": {"role": "assistant", "content": "".join(content), "thinking": "x" * thinking},
            "eval_count": last.get("eval_count")}


async def _call(payload: dict[str, Any], on_token: Any) -> dict[str, Any]:
    """Stream when someone is watching; any stream problem -> the old one-shot call (same answer, just not live)."""
    if on_token is not None and not payload.get("format"):
        try:
            return await _stream(payload, on_token)
        except LLMUnavailable:
            raise  # already retried and tried fallbacks; do not spend another full cycle
        except Exception as exc:
            log.warning("llm stream failed, retrying without stream: %s", exc)
            _emit(on_token, "", "retry")
    return await _post(payload)


async def _chat_once(system: str, user: str, *, temperature: float = 0.6,
               max_tokens: int = 700, json_mode: bool = False,
               model: str | None = None, think_for: str | None = None, on_token: Any = None) -> str:
    """think_for: the user's latest question. When given, smart thinking may turn on for this call
    (chat replies only; JSON calls and team routing never think)."""
    name = str(model or OLLAMA_MODEL)
    use_think = (not OPENAI) and think_for is not None and name.startswith("qwen3") and should_think(think_for, json_mode)
    budget = max(max_tokens, THINK_MAX_TOKENS) if use_think else max_tokens
    payload: dict[str, Any] = {
        "model": name,
        "stream": False,
        "think": use_think,  # False = skip hidden reasoning for speed (qwen3.x)
        "keep_alive": LLM_KEEP_ALIVE,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        "options": {"temperature": temperature, "num_predict": budget, "num_ctx": LLM_NUM_CTX},
    }
    if name.startswith("gpt-oss") and not OPENAI:
        # gpt-oss ignores think=False and spends num_predict on reasoning; keep it short and leave room for the answer
        payload["think"] = "low"
        payload["options"]["num_predict"] = max_tokens + 600
    if json_mode:
        payload["format"] = "json"
    started = time.monotonic()
    data = await _call(payload, on_token)  # live text when on_token is given
    message = data.get("message") or {}
    reply = clean_reply(message.get("content") or "")
    thinking_chars = len(message.get("thinking") or "")
    fell_back = False
    if not reply and name.startswith("gpt-oss") and not OPENAI and not json_mode:
        # gpt-oss spent the whole budget on reasoning: once more with more room (reasoning never shown)
        fell_back = True
        payload["options"]["num_predict"] = max_tokens + 1600
        data = await _call(payload, on_token)
        reply = clean_reply((data.get("message") or {}).get("content") or "")
    if use_think and not reply:
        # ran out of tokens while thinking: answer again quickly without thinking
        fell_back = True
        payload["think"] = False
        payload["options"]["num_predict"] = max_tokens
        data = await _call(payload, on_token)
        reply = clean_reply((data.get("message") or {}).get("content") or "")
    LAST.clear()
    LAST.update(think=use_think, fell_back=fell_back, secs=round(time.monotonic() - started, 1),
                eval_count=data.get("eval_count"), thinking_chars=thinking_chars,
                reply_chars=len(reply), budget=budget)
    if think_for is not None:
        log.info("llm chat model=%s think=%s fell_back=%s secs=%s tokens=%s stream=%s", name, use_think, fell_back,
                 LAST["secs"], LAST["eval_count"], on_token is not None)
    return reply


# ---- Phase 1: one FIFO gateway for every model call ------------------------------------------------
# Every llm.chat() call (chat, team jobs, Security) takes a place here.
# LLM_CONCURRENCY calls run at a time (default 1: CPU-only Ollama). One user has at most one call running:
# that user's other calls wait behind other people's. At most LLM_MAX_QUEUE calls wait; one user may have at
# most LLM_PER_USER_QUEUED waiting. Only generation counts against LLM_TIMEOUT, not time spent in the queue.
# A caller that goes away leaves the queue, or frees its running slot.
LLM_CONCURRENCY = max(1, int(os.getenv("LLM_CONCURRENCY", "1")))
LLM_MAX_QUEUE = max(1, int(os.getenv("LLM_MAX_QUEUE", "15")))
LLM_PER_USER_QUEUED = max(1, int(os.getenv("LLM_PER_USER_QUEUED", "3")))
LLM_ETA_DEFAULT = float(os.getenv("LLM_ETA_DEFAULT", "45"))     # seconds per call until real timings exist
LLM_GATEWAY_TIMEOUT = LLM_TIMEOUT * 3 + 10                      # ceiling for one chat() incl. its retries

# Who is asking. chat_api sets it per request or turn; team jobs set "team". None = anonymous.
OWNER: contextvars.ContextVar[str | None] = contextvars.ContextVar("llm_owner", default=None)
_anon = itertools.count(1)

QUEUE_FULL_TH = "ตอนนี้คิวการตอบเต็มแล้วค่ะ (รอได้สูงสุด {n} คำขอ) กรุณาลองส่งข้อความอีกครั้งในอีกสักครู่นะคะ"
USER_BUSY_TH = "คำขอของคุณกำลังรอคิวอยู่หลายรายการแล้วค่ะ กรุณารอให้คำตอบก่อนหน้าเสร็จก่อนนะคะ"


class LLMBusy(HTTPException):
    """The gateway will not take this call now. It is an HTTPException (429), so a route that does not catch it
    still answers with this Thai text."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(status_code=429, detail=message)
        self.code = code
        self.message = message


class QueueFull(LLMBusy):
    def __init__(self) -> None:
        super().__init__("queue_full", QUEUE_FULL_TH.format(n=LLM_MAX_QUEUE))


class UserBusy(LLMBusy):
    def __init__(self) -> None:
        super().__init__("user_busy", USER_BUSY_TH)


@dataclass(eq=False)
class _Ticket:
    owner: str
    ready: asyncio.Future
    state: str = "waiting"   # waiting -> running -> done
    started: float = 0.0


class Gateway:
    def __init__(self, *, concurrency: int, max_queue: int, per_user_queued: int, eta_default: float,
                 clock=time.monotonic, history: int = 20) -> None:
        self.concurrency = concurrency
        self.max_queue = max_queue
        self.per_user_queued = per_user_queued
        self.eta_default = eta_default
        self._clock = clock
        self._waiting: list[_Ticket] = []   # FIFO
        self._running: list[_Ticket] = []
        self._durations: deque[float] = deque(maxlen=history)   # rolling average for the ETA

    def busy(self) -> bool:
        """True while a call runs or waits (the background embedder waits for this)."""
        return bool(self._running or self._waiting)

    def average_seconds(self) -> float:
        d = self._durations
        return sum(d) / len(d) if d else self.eta_default

    def _would_wait(self, owner: str) -> bool:
        return bool(self._waiting) or len(self._running) >= self.concurrency \
            or any(t.owner == owner for t in self._running)

    def precheck(self, owner: str) -> None:
        """Raise LLMBusy now if this owner's next call would be refused, so the caller can answer at once."""
        if not self._would_wait(owner):
            return
        if len(self._waiting) >= self.max_queue:
            raise QueueFull()
        if sum(1 for t in self._waiting if t.owner == owner) >= self.per_user_queued:
            raise UserBusy()

    def status(self, owner: str) -> dict[str, Any]:
        avg = round(self.average_seconds(), 1)
        base = {"queue_length": len(self._waiting), "max_queue": self.max_queue,
                "full": len(self._waiting) >= self.max_queue, "average_seconds": avg}
        idx = next((i for i, t in enumerate(self._waiting) if t.owner == owner), None)
        if idx is None:
            running = any(t.owner == owner for t in self._running)
            return {**base, "state": "running" if running else "idle", "position": 0 if running else None,
                    "ahead": 0, "eta_seconds": 0 if running else None}
        ahead = idx + len(self._running)
        return {**base, "state": "queued", "position": idx + 1, "ahead": ahead,
                "eta_seconds": round(ahead * avg)}

    def _dispatch(self) -> None:
        for t in list(self._waiting):
            if len(self._running) >= self.concurrency:
                break
            if t.ready.cancelled() or any(r.owner == t.owner for r in self._running):
                continue   # the caller left, or this person already has a call running: next in line
            self._waiting.remove(t)
            t.state = "running"
            t.started = self._clock()
            self._running.append(t)
            if not t.ready.done():
                t.ready.set_result(None)

    def _admit(self, owner: str) -> _Ticket:
        ticket = _Ticket(owner=owner, ready=asyncio.get_running_loop().create_future())
        self._waiting.append(ticket)
        self._dispatch()
        if ticket.state == "waiting":
            others = len(self._waiting) - 1
            mine = sum(1 for t in self._waiting if t.owner == owner) - 1
            if others >= self.max_queue or mine >= self.per_user_queued:
                self._waiting.remove(ticket)
                ticket.state = "done"
                ticket.ready.cancel()
                if others >= self.max_queue:
                    raise QueueFull()
                raise UserBusy()
        return ticket

    def _finish(self, ticket: _Ticket) -> None:
        if ticket.state == "waiting":
            if ticket in self._waiting:
                self._waiting.remove(ticket)
            if not ticket.ready.done():
                ticket.ready.cancel()
        elif ticket.state == "running":
            if ticket in self._running:
                self._running.remove(ticket)
            self._durations.append(max(0.0, self._clock() - ticket.started))
        ticket.state = "done"
        self._dispatch()

    async def run(self, fn, *, owner: str | None = None, gen_timeout: float | None = None):
        """Wait for a place, then await fn(). gen_timeout counts only from the moment the call starts.
        Cancelling the caller removes it from the queue, or frees its slot if it is already running."""
        if owner is None:
            owner = OWNER.get()
        if owner is None:
            owner = f"anon-{next(_anon)}"
        ticket = self._admit(owner)
        try:
            await ticket.ready
            coro = fn()
            return await (asyncio.wait_for(coro, gen_timeout) if gen_timeout else coro)
        finally:
            self._finish(ticket)


gateway = Gateway(concurrency=LLM_CONCURRENCY, max_queue=LLM_MAX_QUEUE,
                  per_user_queued=LLM_PER_USER_QUEUED, eta_default=LLM_ETA_DEFAULT)


async def chat(system: str, user: str, *, temperature: float = 0.6,
               max_tokens: int = 700, json_mode: bool = False,
               model: str | None = None, think_for: str | None = None, on_token: Any = None) -> str:
    """Same signature as before, so every caller works unchanged. The call takes its place in the gateway,
    then _chat_once runs the gpt-oss / qwen logic exactly as before."""
    return await gateway.run(
        lambda: _chat_once(system, user, temperature=temperature, max_tokens=max_tokens, json_mode=json_mode,
                           model=model, think_for=think_for, on_token=on_token),
        gen_timeout=LLM_GATEWAY_TIMEOUT)


async def list_models() -> list[str]:
    """Names of the models the backend offers. Raises if it cannot be reached."""
    if OPENAI:
        async with httpx.AsyncClient(timeout=8, transport=TRANSPORT) as client:
            resp = await client.get(f"{LLM_BASE_URL}/models", headers=_openai_headers())
            resp.raise_for_status()
        names = sorted(str(m.get("id")) for m in resp.json().get("data", []) if m.get("id"))
        return names or [OLLAMA_MODEL]
    async with httpx.AsyncClient(timeout=5, transport=TRANSPORT) as client:
        resp = await client.get(f"{OLLAMA_URL}/api/tags")
        resp.raise_for_status()
    return sorted(m["name"] for m in resp.json().get("models", []) if m.get("name"))


def parse_json(text: str) -> dict[str, Any] | None:
    """Pull the first {...} object out of a model reply."""
    match = re.search(r"\{.*\}", text, re.S)
    if not match:
        return None
    try:
        data = json.loads(match.group(0))
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) else None


async def health() -> dict[str, Any]:
    if OPENAI:
        try:
            async with httpx.AsyncClient(timeout=5, transport=TRANSPORT) as client:
                resp = await client.get(f"{LLM_BASE_URL}/models", headers=_openai_headers())
            ok = resp.status_code < 500 and resp.status_code != 401
            err = None if ok else (f"LLM API ปฏิเสธคีย์ (401)" if resp.status_code == 401 else f"LLM API ตอบ {resp.status_code}")
        except Exception as exc:  # shown in the UI instead of crashing
            return {"ok": False, "model": OLLAMA_MODEL, "backend": "openai", "error": f"เชื่อมต่อ LLM API ไม่ได้: {type(exc).__name__}"}
        return {"ok": ok, "model": OLLAMA_MODEL, "backend": "openai", "error": err}
    try:
        async with httpx.AsyncClient(timeout=3, transport=TRANSPORT) as client:
            resp = await client.get(f"{OLLAMA_URL}/api/tags")
            resp.raise_for_status()
            names = [m.get("name", "") for m in resp.json().get("models", [])]
    except Exception as exc:  # shown in the UI instead of crashing
        return {"ok": False, "model": OLLAMA_MODEL, "backend": "ollama", "error": f"เชื่อมต่อ Ollama ไม่ได้: {exc}"}
    ok = OLLAMA_MODEL in names or f"{OLLAMA_MODEL}:latest" in names
    return {"ok": ok, "model": OLLAMA_MODEL, "backend": "ollama",
            "error": None if ok else f"ไม่พบโมเดล {OLLAMA_MODEL} (รัน ollama pull ก่อน)"}
