"""Smoke test: starts a fake OpenAI-compatible LLM and the app, then checks login and one chat round trip.

    python tests/smoke_test.py          (needs the packages in requirements.txt; no real LLM, no internet)
"""
from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
REPLY = "สวัสดีครับ นี่คือคำตอบจาก LLM จำลอง"


class FakeLLM(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _json(self, obj, code=200):
        raw = json.dumps(obj).encode()
        self.send_response(code); self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw))); self.end_headers(); self.wfile.write(raw)

    def do_GET(self):
        self._json({"data": [{"id": "fake-model"}]})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
        if self.headers.get("Authorization") != "Bearer test-key":
            return self._json({"error": "bad key"}, 401)
        text = REPLY
        if body.get("stream"):
            self.send_response(200); self.send_header("Content-Type", "text/event-stream"); self.end_headers()
            for piece in (text[:10], text[10:]):
                self.wfile.write(("data: " + json.dumps({"choices": [{"delta": {"content": piece}}]}) + "\n\n").encode())
            self.wfile.write(b"data: [DONE]\n\n")
        else:
            self._json({"choices": [{"message": {"role": "assistant", "content": text}}], "usage": {"completion_tokens": 9}})


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0)); return s.getsockname()[1]


def main() -> int:
    llm_port, app_port = free_port(), free_port()
    srv = ThreadingHTTPServer(("127.0.0.1", llm_port), FakeLLM)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    data = tempfile.mkdtemp(prefix="dos-smoke-")
    env = {**os.environ, "DATA_DIR": data, "LLM_BACKEND": "openai", "LLM_BASE_URL": f"http://127.0.0.1:{llm_port}/v1",
           "LLM_API_KEY": "test-key", "LLM_MODEL": "fake-model", "ADMIN_USERNAME": "demoadmin",
           "ADMIN_PASSWORD": "demo-pass-1234", "PORT": str(app_port), "TRUST_PROXY": "0"}
    proc = subprocess.Popen([sys.executable, "-m", "uvicorn", "main:app", "--host", "127.0.0.1", "--port", str(app_port)],
                            cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    base, ok = f"http://127.0.0.1:{app_port}", True

    def check(name: str, cond: bool, extra: str = "") -> None:
        nonlocal ok
        ok &= bool(cond)
        print(("PASS " if cond else "FAIL ") + name + (f"  {extra}" if extra and not cond else ""))

    try:
        for _ in range(60):
            try:
                httpx.get(base + "/login", timeout=1); break
            except Exception:
                time.sleep(0.5)
        c = httpx.Client(base_url=base, follow_redirects=False, timeout=30)
        r = c.get("/login"); check("GET /login = 200", r.status_code == 200, str(r.status_code))
        check("/ without login redirects to /login", c.get("/").status_code == 303)
        check("API without login = 401", c.get("/api/chats").status_code == 401)
        r = c.post("/login", data={"username": "demoadmin", "password": "wrong"}); check("wrong password = 401", r.status_code == 401)
        r = c.post("/login", data={"username": "admin", "password": "admin"}); check("no default admin/admin", r.status_code == 401)
        r = c.post("/login", data={"username": "demoadmin", "password": "demo-pass-1234"})
        check("demo admin login = 303 to /", r.status_code == 303 and r.headers["location"] == "/", str(r.status_code))
        check("home page = 200", c.get("/").status_code == 200)
        check("admin can open /team page", c.get("/team").status_code == 200)
        check("security headers set", c.get("/").headers.get("x-content-type-options") == "nosniff")
        check("no API docs", c.get("/docs").status_code == 404)
        check("signup is closed by default", c.get("/signup").status_code in (404, 405))
        r = c.post("/api/chats/manager/messages", json={"text": "สวัสดี ช่วยอธิบายว่าคุณทำอะไรได้บ้าง"})
        check("chat message accepted", r.status_code in (200, 202), f"{r.status_code} {r.text[:200]}")
        answer = ""
        for _ in range(60):
            msgs = c.get("/api/chats/manager/messages").json()
            msgs = msgs.get("messages", msgs) if isinstance(msgs, dict) else msgs
            bot = [m for m in msgs if m.get("role") == "agent"]
            if bot:
                answer = bot[-1].get("text", ""); break
            time.sleep(0.5)
        check("chat round trip: reply from the (fake) LLM", "คำตอบจาก LLM จำลอง" in answer, answer[:120])
        r = c.put("/api/chats/manager/messages", json={"messages": [
            {"id": "a1", "role": "user", "text": "ข้อความเก่า", "time": "2026-01-01T00:00:00"},
            {"id": "a2", "role": "agent", "text": "คำตอบเก่า", "time": "2026-01-01T00:00:05"}]})
        check("restore a past conversation (PUT) = 200", r.status_code == 200 and r.json().get("count") == 2, f"{r.status_code} {r.text[:120]}")
        msgs = c.get("/api/chats/manager/messages").json()["messages"]
        check("room now holds exactly that conversation", [m["id"] for m in msgs] == ["a1", "a2"], str(msgs)[:200])
        check("empty list starts a new chat", c.put("/api/chats/manager/messages", json={"messages": []}).status_code == 200
              and c.get("/api/chats/manager/messages").json()["messages"] == [])
        check("team room cannot be overwritten", c.put("/api/chats/team/messages", json={"messages": []}).status_code == 400)
        check("old clear-all route is gone", c.delete("/api/chats/manager/messages").status_code == 405)
        check("home page has no clear-chat button", "ล้างแชต" not in c.get("/").text and 'id="newchat"' in c.get("/").text)
        big = c.post("/api/chats/uploads?name=x.txt", content=b"x" * (11 * 1024 * 1024), headers={"Content-Type": "application/octet-stream"})
        check("upload over 10 MB rejected", big.status_code in (400, 413), str(big.status_code))
        codes = [httpx.post(base + "/login", data={"username": "nobody", "password": "x"}).status_code for _ in range(14)]
        check("login rate limit kicks in (429)", 429 in codes, str(codes))
    finally:
        proc.terminate()
        try:
            out = proc.communicate(timeout=10)[0].decode("utf-8", "replace")
        except Exception:
            proc.kill(); out = ""
        srv.shutdown()
        if not ok:
            print("---- server log ----\n" + out[-3000:])
    print("RESULT:", "ALL PASS" if ok else "FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
