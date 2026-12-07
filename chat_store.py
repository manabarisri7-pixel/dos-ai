"""Chat rooms kept per user in data/chats.json: one team room plus a private chat with each agent.
A room holds the conversation being continued; the browser keeps all past conversations (see static/solo.html).

File format: {"version": 2, "users": {"<user>": {"<room>": [messages]}}}.
Also tracks who is waiting for the single shared LLM slot, so the page can show 'รอคิว'.
"""
from __future__ import annotations

import json
import os
import threading
import uuid
from typing import Any

from config import DATA_DIR
from guard import redact
from store import AGENTS, now_iso

CHATS_FILE = DATA_DIR / "chats.json"
TEAM_ID = "team"
AGENT_IDS = [a["id"] for a in AGENTS]
CHAT_IDS = [TEAM_ID, *AGENT_IDS]
KEEP_MESSAGES = 200   # saved per room
HISTORY_TURNS = 20    # messages the model sees as conversation memory
MAX_RESTORE_CHARS = 20000   # longest single message accepted when the browser restores a conversation


class ChatStore:
    def __init__(self) -> None:
        self.users: dict[str, dict[str, list[dict[str, Any]]]] = {}
        self._state: dict[tuple[str, str], str] = {}   # (user, room) -> "queued" | "running"
        self._order: list[tuple[str, str]] = []        # arrival order of waiting/running turns
        self._lock = threading.Lock()
        self._load()

    @staticmethod
    def _clean(rooms: Any) -> dict[str, list[dict[str, Any]]]:
        out: dict[str, list[dict[str, Any]]] = {cid: [] for cid in CHAT_IDS}
        if isinstance(rooms, dict):
            for cid in CHAT_IDS:
                if isinstance(rooms.get(cid), list):
                    out[cid] = rooms[cid][-KEEP_MESSAGES:]
        return out

    def _load(self) -> None:
        try:
            data = json.loads(CHATS_FILE.read_text(encoding="utf-8"))
        except (FileNotFoundError, json.JSONDecodeError):
            return
        if not isinstance(data, dict):
            return
        if data.get("version") == 2 and isinstance(data.get("users"), dict):
            self.users = {u: self._clean(r) for u, r in data["users"].items()}

    def _save(self) -> None:
        """Write a temp file, then swap it in; the lock stops two writers at once."""
        with self._lock:
            CHATS_FILE.parent.mkdir(parents=True, exist_ok=True)
            data = json.dumps({"version": 2, "users": self.users}, ensure_ascii=False, indent=2)
            tmp = CHATS_FILE.with_name(f"{CHATS_FILE.name}.{os.getpid()}.tmp")
            with open(tmp, "w", encoding="utf-8") as f:
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, CHATS_FILE)

    def rooms(self, user: str) -> dict[str, list[dict[str, Any]]]:
        if user not in self.users:
            self.users[user] = {cid: [] for cid in CHAT_IDS}
        return self.users[user]

    # ----- messages (always scoped to one user) -----
    def add(self, user: str, chat_id: str, role: str, text: str, *, agent: str | None = None,
            status: str = "done", job: dict[str, Any] | None = None) -> dict[str, Any]:
        text, _ = redact(text)  # personal data is never saved
        msg = {"id": uuid.uuid4().hex[:10], "role": role, "agent": agent, "text": text,
               "time": now_iso(), "status": status, "job": job}
        room = self.rooms(user)[chat_id]
        room.append(msg)
        del room[:-KEEP_MESSAGES]
        self._save()
        return msg

    def messages(self, user: str, chat_id: str, after: str | None = None) -> list[dict[str, Any]]:
        room = self.rooms(user)[chat_id]
        if after:
            for i, msg in enumerate(room):
                if msg["id"] == after:
                    return room[i + 1:]
        return list(room)

    def replace(self, user: str, chat_id: str, items: list[dict[str, Any]]) -> int:
        """Make this room hold exactly these finished messages (the conversation the person just opened).

        The browser keeps every conversation; the server room is only the one being continued, so the model's
        memory is that conversation's history. An empty list starts a new, empty chat. Personal data is hidden
        again on the way in, like every saved message.
        """
        msgs: list[dict[str, Any]] = []
        for it in items[-KEEP_MESSAGES:]:
            role = "user" if it.get("role") == "user" else "agent"
            text, _ = redact(str(it.get("text") or "")[:MAX_RESTORE_CHARS])
            if not text.strip():
                continue
            mid = "".join(ch for ch in str(it.get("id") or "") if ch.isalnum() or ch in "-_")[:40] or uuid.uuid4().hex[:10]
            msgs.append({"id": mid, "role": role, "agent": chat_id if role == "agent" else None, "text": text,
                         "time": str(it.get("time") or now_iso())[:40], "status": "done", "job": None})
        self.rooms(user)[chat_id] = msgs
        self._save()
        return len(msgs)

    def history(self, user: str, chat_id: str) -> list[dict[str, Any]]:
        """Recent finished messages, oldest first, for the model's memory."""
        return [m for m in self.rooms(user)[chat_id] if m["status"] == "done"][-HISTORY_TURNS:]

    # ----- turn state / queue -----
    def enqueue(self, user: str, chat_id: str) -> None:
        self._state[(user, chat_id)] = "queued"
        self._order.append((user, chat_id))

    def mark_running(self, user: str, chat_id: str) -> None:
        if (user, chat_id) in self._state:
            self._state[(user, chat_id)] = "running"

    def mark_searching(self, user: str, chat_id: str) -> None:
        if (user, chat_id) in self._state:
            self._state[(user, chat_id)] = "searching"

    def is_searching(self, user: str, chat_id: str) -> bool:
        return self._state.get((user, chat_id)) == "searching"

    def finish(self, user: str, chat_id: str) -> None:
        self._state.pop((user, chat_id), None)
        if (user, chat_id) in self._order:
            self._order.remove((user, chat_id))

    def is_busy(self, user: str, chat_id: str) -> bool:
        return (user, chat_id) in self._state

    def is_queued(self, user: str, chat_id: str) -> bool:
        return self._state.get((user, chat_id)) == "queued"

    def ahead(self, user: str, chat_id: str) -> int:
        key = (user, chat_id)
        return self._order.index(key) if key in self._order else 0


chats = ChatStore()
