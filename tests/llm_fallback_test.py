"""Checks that a 429 (and similar failures) retries the same model, then falls back.

    python tests/llm_fallback_test.py
    Uses httpx.MockTransport only: no real LLM and no internet.
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
from pathlib import Path
from typing import Any

import httpx

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

os.environ.update(
    DATA_DIR=tempfile.mkdtemp(prefix="dos-fallback-test-"),
    LLM_BACKEND="openai",
    LLM_BASE_URL="https://openrouter.ai/api/v1",
    LLM_API_KEY="test-key",
    LLM_MODEL="primary:free",
    LLM_FALLBACK_MODELS="fallback-a:free,fallback-b:free",
    LLM_TIMEOUT="8",
)

import llm  # noqa: E402

BUSY_JSON = '{"error":{"message":"Provider returned error","code":429,"metadata":{"raw":"primary:free is temporarily rate-limited upstream"}}}'
ok_calls = 0
failures: list[str] = []


def check(name: str, cond: bool, extra: str = "") -> None:
    if cond:
        print("PASS", name)
    else:
        failures.append(name)
        print("FAIL", name + (f"  {extra}" if extra else ""))


def _ok(text: str, model: str | None = None) -> dict[str, Any]:
    body: dict[str, Any] = {
        "choices": [{"message": {"role": "assistant", "content": text}}],
        "usage": {"completion_tokens": 3},
    }
    if model:
        body["model"] = model
    return body


def _sse(text: str) -> bytes:
    first = "data: " + json.dumps({"choices": [{"delta": {"content": text}}]}) + "\n\n"
    return (first + "data: [DONE]\n\n").encode()


class Recorder:
    def __init__(self) -> None:
        self.calls: list[tuple[str, bool]] = []  # (model, stream)
        self.slept: list[float] = []

    async def fake_sleep(self, seconds: float) -> None:
        self.slept.append(float(seconds))


def _body(request: httpx.Request) -> dict[str, Any]:
    return json.loads(request.content or b"{}")


def install(handler) -> Recorder:
    rec = Recorder()
    llm.TRANSPORT = httpx.MockTransport(handler)
    rec._orig_sleep = llm.asyncio.sleep
    llm.asyncio.sleep = rec.fake_sleep  # type: ignore[method-assign]
    return rec


def restore(rec: Recorder) -> None:
    llm.asyncio.sleep = rec._orig_sleep  # type: ignore[method-assign]
    llm.TRANSPORT = None


async def test_retry_same_model_then_success() -> None:
    state = {"n": 0}
    rec = Recorder()

    def handler(request: httpx.Request) -> httpx.Response:
        model = _body(request)["model"]
        rec.calls.append((model, False))
        state["n"] += 1
        if state["n"] == 1:
            return httpx.Response(429, content=BUSY_JSON, headers={"Content-Type": "application/json", "Retry-After": "3"})
        return httpx.Response(200, json=_ok("ok after retry", model))

    llm.TRANSPORT = httpx.MockTransport(handler)
    orig = llm.asyncio.sleep
    llm.asyncio.sleep = rec.fake_sleep  # type: ignore[method-assign]
    try:
        out = await llm.chat("sys", "hello")
        check("retry same model succeeds", out == "ok after retry", out)
        check("retried primary only", rec.calls == [("primary:free", False), ("primary:free", False)], str(rec.calls))
        check("honored Retry-After of 3s", rec.slept == [3.0], str(rec.slept))
    finally:
        llm.asyncio.sleep = orig  # type: ignore[method-assign]
        llm.TRANSPORT = None


async def test_fallback_after_429() -> None:
    rec = Recorder()

    def handler(request: httpx.Request) -> httpx.Response:
        model = _body(request)["model"]
        rec.calls.append(model)
        if model == "primary:free":
            return httpx.Response(429, content=BUSY_JSON, headers={"Content-Type": "application/json"})
        if model == "fallback-a:free":
            return httpx.Response(200, json=_ok("hello from fallback-a", model))
        return httpx.Response(503, json={"error": "busy"})

    llm.TRANSPORT = httpx.MockTransport(handler)
    orig = llm.asyncio.sleep
    llm.asyncio.sleep = rec.fake_sleep  # type: ignore[method-assign]
    try:
        out = await llm.chat("sys", "hello")
        check("429 falls back to next model", out == "hello from fallback-a", out)
        # primary is tried 3 times (initial + 2 retries), then fallback-a once
        check("primary retried twice before fallback", rec.calls.count("primary:free") == 3, str(rec.calls))
        check("then used fallback-a", rec.calls[-1] == "fallback-a:free" and "fallback-b:free" not in rec.calls, str(rec.calls))
        check("backoff used when Retry-After is absent", rec.slept == [0.5, 1.0], str(rec.slept))
    finally:
        llm.asyncio.sleep = orig  # type: ignore[method-assign]
        llm.TRANSPORT = None


async def test_all_fail_friendly_thai() -> None:
    rec = Recorder()

    def handler(request: httpx.Request) -> httpx.Response:
        rec.calls.append(_body(request)["model"])
        return httpx.Response(429, content=BUSY_JSON, headers={"Content-Type": "application/json", "Retry-After": "99"})

    llm.TRANSPORT = httpx.MockTransport(handler)
    orig = llm.asyncio.sleep
    llm.asyncio.sleep = rec.fake_sleep  # type: ignore[method-assign]
    try:
        try:
            await llm.chat("sys", "hello")
        except llm.LLMUnavailable as exc:
            msg = str(exc)
            check("exhaustion raises LLMUnavailable", True)
            check("user message is the friendly Thai text", msg == llm.BUSY_MSG, msg)
            check("user message has no provider JSON", "rate-limited" not in msg and "{" not in msg and "429" not in msg, msg)
            check("raw provider JSON kept in detail for the log", "rate-limited" in exc.detail, exc.detail)
        else:
            check("exhaustion raises LLMUnavailable", False, "no exception")
        # primary 3 attempts + fallback-a 2 + fallback-b 2
        check("tried primary and both fallbacks", rec.calls.count("primary:free") == 3
              and rec.calls.count("fallback-a:free") == 2
              and rec.calls.count("fallback-b:free") == 2, str(rec.calls))
        check("Retry-After cap is 8s", rec.slept and all(s == 8.0 for s in rec.slept), str(rec.slept))
    finally:
        llm.asyncio.sleep = orig  # type: ignore[method-assign]
        llm.TRANSPORT = None


async def test_timeout_then_fallback() -> None:
    rec = Recorder()

    def handler(request: httpx.Request) -> httpx.Response:
        model = _body(request)["model"]
        rec.calls.append(model)
        if model == "primary:free":
            raise httpx.ConnectError("simulated connection failure")
        return httpx.Response(200, json=_ok("ok after connect error", model))

    llm.TRANSPORT = httpx.MockTransport(handler)
    orig = llm.asyncio.sleep
    llm.asyncio.sleep = rec.fake_sleep  # type: ignore[method-assign]
    try:
        out = await llm.chat("sys", "hello")
        check("connection error falls back", out == "ok after connect error", out)
        check("connection error retried on primary first", rec.calls[0:3] == ["primary:free"] * 3, str(rec.calls))
    finally:
        llm.asyncio.sleep = orig  # type: ignore[method-assign]
        llm.TRANSPORT = None


async def test_401_does_not_fallback() -> None:
    rec = Recorder()

    def handler(request: httpx.Request) -> httpx.Response:
        rec.calls.append(_body(request)["model"])
        return httpx.Response(401, json={"error": "bad key"})

    llm.TRANSPORT = httpx.MockTransport(handler)
    orig = llm.asyncio.sleep
    llm.asyncio.sleep = rec.fake_sleep  # type: ignore[method-assign]
    try:
        try:
            await llm.chat("sys", "hello")
        except RuntimeError as exc:
            check("401 does not become LLMUnavailable", not isinstance(exc, llm.LLMUnavailable), type(exc).__name__)
            check("401 error is not raw JSON only", "401" in str(exc), str(exc))
        else:
            check("401 raises", False)
        check("401 is not retried or fallen back", rec.calls == ["primary:free"], str(rec.calls))
        check("401 does not sleep", rec.slept == [], str(rec.slept))
    finally:
        llm.asyncio.sleep = orig  # type: ignore[method-assign]
        llm.TRANSPORT = None


async def test_stream_429_falls_back_before_tokens() -> None:
    rec = Recorder()
    tokens: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = _body(request)
        model = body["model"]
        rec.calls.append((model, bool(body.get("stream"))))
        if model == "primary:free":
            return httpx.Response(429, content=BUSY_JSON, headers={"Content-Type": "application/json"})
        return httpx.Response(200, content=_sse("streamed from fallback"),
                              headers={"Content-Type": "text/event-stream"})

    llm.TRANSPORT = httpx.MockTransport(handler)
    orig = llm.asyncio.sleep
    llm.asyncio.sleep = rec.fake_sleep  # type: ignore[method-assign]
    try:
        out = await llm.chat("sys", "hello", on_token=lambda text, phase: tokens.append((phase, text)))
        check("stream 429 before tokens falls back", out == "streamed from fallback", out)
        check("stream retried primary then used fallback", rec.calls.count(("primary:free", True)) == 3
              and rec.calls[-1] == ("fallback-a:free", True), str(rec.calls))
        check("stream emitted writing tokens from the fallback only",
              any(phase == "writing" and "fallback" in text for phase, text in tokens), str(tokens))
    finally:
        llm.asyncio.sleep = orig  # type: ignore[method-assign]
        llm.TRANSPORT = None


async def test_stream_does_not_fallback_after_tokens() -> None:
    rec = Recorder()

    def handler(request: httpx.Request) -> httpx.Response:
        body = _body(request)
        model = body["model"]
        rec.calls.append(model)
        # 200 stream that then errors after a content token — must not switch models
        chunk = "data: " + json.dumps({"choices": [{"delta": {"content": "partial"}}]}) + "\n\n"
        err = "data: " + json.dumps({"error": "rate-limited 429 upstream"}) + "\n\n"
        return httpx.Response(200, content=(chunk + err).encode(), headers={"Content-Type": "text/event-stream"})

    llm.TRANSPORT = httpx.MockTransport(handler)
    orig = llm.asyncio.sleep
    llm.asyncio.sleep = rec.fake_sleep  # type: ignore[method-assign]
    try:
        try:
            await llm.chat("sys", "hello", on_token=lambda *_: None)
        except llm.LLMUnavailable:
            check("mid-stream 429 after tokens is LLMUnavailable", True)
        except Exception as exc:
            check("mid-stream 429 after tokens is LLMUnavailable", False, f"{type(exc).__name__}: {exc}")
        else:
            check("mid-stream 429 after tokens is LLMUnavailable", False, "no exception")
        check("did not switch models after tokens were sent", rec.calls == ["primary:free"], str(rec.calls))
    finally:
        llm.asyncio.sleep = orig  # type: ignore[method-assign]
        llm.TRANSPORT = None


async def test_retry_wait_cap() -> None:
    check("Retry-After 3 stays 3", llm._retry_wait_seconds("3", 0) == 3.0, str(llm._retry_wait_seconds("3", 0)))
    check("Retry-After 99 is capped at 8", llm._retry_wait_seconds("99", 0) == 8.0, str(llm._retry_wait_seconds("99", 0)))
    check("missing header uses 0.5s then 1s", llm._retry_wait_seconds(None, 0) == 0.5 and llm._retry_wait_seconds(None, 1) == 1.0)


async def main() -> int:
    await test_retry_wait_cap()
    await test_retry_same_model_then_success()
    await test_fallback_after_429()
    await test_all_fail_friendly_thai()
    await test_timeout_then_fallback()
    await test_401_does_not_fallback()
    await test_stream_429_falls_back_before_tokens()
    await test_stream_does_not_fallback_after_tokens()
    if failures:
        print(f"\n{len(failures)} failed:", ", ".join(failures))
        return 1
    print("\nPASS llm fallback: retry, fallback, friendly Thai, stream")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
