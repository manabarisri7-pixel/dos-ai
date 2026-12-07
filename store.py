"""Team state, activity journal, saved jobs and the team's lessons (all kept in data/)."""
from __future__ import annotations

import json
import uuid
from collections import deque
from datetime import datetime
from pathlib import Path
from typing import Any

from config import AGENT_MODELS_FILE, JOBS_FILE, LESSONS_FILE, OLLAMA_MODEL, PROPOSALS_FILE
from guard import redact

AGENTS: list[dict[str, str]] = [
    {"id": "manager", "name": "Dos AI", "label": "ผู้จัดการ", "role": "รับโจทย์ แตกงาน และส่งต่อ", "color": "#c98a4b"},
    {"id": "researcher", "name": "Researcher", "label": "นักวิจัย", "role": "หาข้อมูลและสรุปข้อเท็จจริง", "color": "#4f8fb8"},
    {"id": "developer", "name": "Developer", "label": "นักพัฒนา", "role": "เขียนโค้ดและขั้นตอนทางเทคนิค", "color": "#3e9c86"},
    {"id": "reviewer", "name": "Reviewer", "label": "ผู้ตรวจงาน", "role": "ตรวจทานและให้ข้อเสนอแนะ", "color": "#8b6fb8"},
    {"id": "artist", "name": "Artist", "label": "ศิลปิน", "role": "เขียนพรอมป์และสร้างภาพด้วย ComfyUI", "color": "#d46a6a"},
    {"id": "security", "name": "Security", "label": "ฝ่ายความปลอดภัย", "role": "คัดกรองข้อมูลส่วนตัวและความลับ และไม่รับโจทย์ที่อันตราย", "color": "#94a3b8"},
]
# One brain, six functions. The agent ids stay the same (state, journal and chat stay compatible);
# the team page shows these brain names and roles instead.
BRAIN_FN: dict[str, dict[str, str]] = {
    "manager": {"name": "คิด/วางแผน", "label": "กลีบหน้า", "role": "จัดประเภทโจทย์ วางแผน และตัดสินใจว่าต้องใช้ความจำ ค้นเว็บ หรือตรวจทานหรือไม่"},
    "researcher": {"name": "ความจำ/ค้นหา", "label": "กลีบขมับ", "role": "เรียกความรู้ในระบบ (จป. สิ่งแวดล้อม) บทเรียนที่เคยจำไว้ และค้นเว็บเมื่อจำเป็น"},
    "developer": {"name": "ลงมือทำ", "label": "กลีบข้างและมอเตอร์คอร์เท็กซ์", "role": "เขียนคำตอบ เอกสาร หรือโค้ด (เรียกโมเดลครั้งเดียวสำหรับงานนี้)"},
    "reviewer": {"name": "ตรวจทาน", "label": "กลีบท้ายทอย", "role": "ตรวจความถูกต้องของคำตอบ ทำเฉพาะงานซับซ้อนที่คุ้มกับการตรวจ"},
    "artist": {"name": "สร้างภาพ", "label": "สมองน้อย", "role": "แปลงภาพที่คิดไว้เป็นรูปด้วย ComfyUI (ปิดอยู่เมื่อ IMAGE_GEN=off)"},
    "security": {"name": "เฝ้าระวัง", "label": "ก้านสมอง", "role": "กรองโจทย์ที่อันตรายหรือมีข้อมูลลับด้วยกฎในระบบ ไม่ต้องเรียกโมเดล"},
}
STATUS_TEXT = {
    "idle": "พร้อมรับงาน",
    "working": "กำลังทำงาน",
    "delivered": "ส่งงานแล้ว",
    "error": "มีปัญหา",
}

LESSON_LIMIT = 20        # the team keeps only its latest lessons
PROPOSAL_LIMIT = 30
MEMORY_AGENTS = {"manager", "researcher", "developer", "reviewer"}  # prompts that get the lessons


def now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def summary(job: dict[str, Any]) -> dict[str, Any]:
    keys = ("id", "kind", "status", "created_at", "image")
    return {**{k: job[k] for k in keys}, "prompt": job["prompt"][:120], "rating": job.get("rating")}


def _read_list(path: Path) -> list[dict[str, Any]]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return []
    return data if isinstance(data, list) else []


def _write_list(path: Path, data: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


class Store:
    def __init__(self) -> None:
        self.brain: dict[str, Any] = self._blank_brain()
        self.agent_state: dict[str, dict[str, str]] = {
            a["id"]: {"status": "idle", "task": ""} for a in AGENTS
        }
        self.journal: deque[dict[str, Any]] = deque(maxlen=300)
        self.jobs: dict[str, dict[str, Any]] = {}
        self._seq = 0
        self.agent_models = self._load_agent_models()
        self.lessons: list[dict[str, Any]] = _read_list(LESSONS_FILE)
        self.proposals: list[dict[str, Any]] = _read_list(PROPOSALS_FILE)
        self.review: dict[str, str] = {"status": "idle", "error": ""}
        self._load()

    # ---- per-agent text model ---------------------------------------
    def _load_agent_models(self) -> dict[str, str]:
        try:
            raw = json.loads(AGENT_MODELS_FILE.read_text(encoding="utf-8"))
        except (FileNotFoundError, json.JSONDecodeError):
            return {}
        known = {a["id"] for a in AGENTS}
        return {k: v for k, v in raw.items() if k in known and isinstance(v, str) and v}

    def set_agent_model(self, agent: str, model: str) -> None:
        """Empty model means: go back to the default model."""
        if model:
            self.agent_models[agent] = model
        else:
            self.agent_models.pop(agent, None)
        AGENT_MODELS_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = AGENT_MODELS_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.agent_models, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(AGENT_MODELS_FILE)

    def model_for(self, agent: str) -> str:
        return self.agent_models.get(agent) or OLLAMA_MODEL

    # ---- persistence -------------------------------------------------
    def _load(self) -> None:
        try:
            raw = json.loads(JOBS_FILE.read_text(encoding="utf-8"))
        except (FileNotFoundError, json.JSONDecodeError):
            return
        for job in raw:
            if job.get("status") in ("queued", "running"):  # server stopped mid-job
                job["status"] = "error"
                job["error"] = "ระบบปิดตัวระหว่างทำงาน"
            self.jobs[job["id"]] = job

    def _save(self) -> None:
        JOBS_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = JOBS_FILE.with_suffix(".tmp")
        data = json.dumps(list(self.jobs.values()), ensure_ascii=False, indent=2)
        tmp.write_text(data, encoding="utf-8")
        tmp.replace(JOBS_FILE)

    # ---- journal & agents --------------------------------------------
    def event(self, agent: str, action: str, detail: str = "", kind: str = "info") -> None:
        self._seq += 1
        detail, _ = redact(detail)  # the journal is shown on screen, so keep it clean too
        self.journal.appendleft({
            "id": self._seq,
            "time": datetime.now().strftime("%H:%M:%S"),
            "agent": agent,
            "action": action,
            "detail": detail[:300],
            "kind": kind,
        })

    def set_agent(self, agent: str, status: str, task: str = "") -> None:
        self.agent_state[agent] = {"status": status, "task": task}

    def reset_agents(self) -> None:
        for agent in self.agent_state:
            self.set_agent(agent, "idle")
        self.brain = self._blank_brain()

    @staticmethod
    def _blank_brain() -> dict[str, Any]:
        """What the brain is doing right now: route (simple|complex|image), memory domains, web use, model calls."""
        return {"route": "", "domains": [], "web": False, "calls": 0, "review": False, "done": False}

    def set_brain(self, **fields: Any) -> None:
        self.brain = {**self.brain, **fields}

    # ---- jobs --------------------------------------------------------
    def create_job(self, kind: str, prompt: str) -> dict[str, Any]:
        job: dict[str, Any] = {
            "id": uuid.uuid4().hex[:8],
            "kind": kind,
            "prompt": prompt,
            "status": "queued",
            "created_at": now_iso(),
            "finished_at": None,
            "steps": [],
            "result": "",
            "image": None,
            "error": None,
            "rating": None,
        }
        self.jobs[job["id"]] = job
        self._save()
        return job

    def update_job(self, job_id: str, **fields: Any) -> None:
        if isinstance(fields.get("result"), str):
            fields["result"], _ = redact(fields["result"])
        self.jobs[job_id].update(fields)
        self._save()

    def add_step(self, job_id: str, agent: str, action: str, output: str = "") -> None:
        output, found = redact(output)
        if found:
            hidden = ", ".join(f"{kind} {n} รายการ" for kind, n in found.items())
            self.event("security", "ซ่อนข้อมูลส่วนตัวในผลงาน", hidden, kind="info")
        step = {"agent": agent, "action": action, "output": output[:4000], "time": now_iso()}
        self.jobs[job_id]["steps"].append(step)
        self._save()

    def rate_job(self, job_id: str, rating: str, note: str = "") -> None:
        """Save a 👍 / 👎 on a finished job. Useful feedback becomes a lesson for the team."""
        job = self.jobs[job_id]
        self.update_job(job_id, rating=rating)
        self.event("system", "รับคะแนนจากผู้ใช้", "👍 ดี" if rating == "up" else "👎 ควรปรับ", kind="info")
        if job["kind"] != "assign":
            return
        if rating == "up":
            example = (job.get("result") or "")[:150]
            self.add_lesson(f"ผู้ใช้พอใจกับผลงานแบบนี้ เช่น: {example}", "user-up", job_id)
        elif note.strip():
            self.add_lesson(f"ผู้ใช้อยากให้ปรับ: {note.strip()}", "user-down", job_id)

    # ---- what the team has learned -----------------------------------
    def add_lesson(self, text: str, source: str, job_id: str | None = None) -> None:
        clean, _ = redact(" ".join(text.split()))
        clean = clean[:200].strip()
        if len(clean) < 10 or any(item["text"] == clean for item in self.lessons):
            return
        self.lessons.insert(0, {
            "id": uuid.uuid4().hex[:8],
            "text": clean,
            "source": source,
            "job_id": job_id,
            "created_at": now_iso(),
        })
        del self.lessons[LESSON_LIMIT:]
        _write_list(LESSONS_FILE, self.lessons)

    def delete_lesson(self, lesson_id: str) -> bool:
        kept = [item for item in self.lessons if item["id"] != lesson_id]
        if len(kept) == len(self.lessons):
            return False
        self.lessons = kept
        _write_list(LESSONS_FILE, self.lessons)
        return True

    def recent_lessons(self) -> list[str]:
        return [item["text"] for item in self.lessons]

    def add_proposal(self, agent: str, note: str) -> None:
        clean, _ = redact(" ".join(note.split()))
        clean = clean[:300].strip()
        if not clean or any(p["agent"] == agent and p["note"] == clean for p in self.proposals):
            return
        self.proposals.insert(0, {
            "id": uuid.uuid4().hex[:8],
            "agent": agent,
            "note": clean,
            "status": "pending",
            "created_at": now_iso(),
        })
        del self.proposals[PROPOSAL_LIMIT:]
        _write_list(PROPOSALS_FILE, self.proposals)

    def decide_proposal(self, proposal_id: str, status: str) -> dict[str, Any] | None:
        for item in self.proposals:
            if item["id"] == proposal_id:
                item["status"] = status
                _write_list(PROPOSALS_FILE, self.proposals)
                return item
        return None

    def delete_proposal(self, proposal_id: str) -> bool:
        kept = [item for item in self.proposals if item["id"] != proposal_id]
        if len(kept) == len(self.proposals):
            return False
        self.proposals = kept
        _write_list(PROPOSALS_FILE, self.proposals)
        return True

    def memory_for(self, agent: str) -> str:
        """Lessons and approved advice this agent keeps in mind. Empty when there is none."""
        if agent not in MEMORY_AGENTS:
            return ""
        parts = []
        lessons = [item["text"] for item in self.lessons[:5]]
        if lessons:
            parts.append("บทเรียนจากงานที่ผ่านมา (ใช้เป็นแนวทาง ถ้าไม่เกี่ยวกับโจทย์นี้ให้ข้ามไป):\n"
                         + "\n".join(f"- {text}" for text in lessons))
        advice = [p["note"] for p in self.proposals if p["agent"] == agent and p["status"] == "approved"][:3]
        if advice:
            parts.append("คำแนะนำที่ผู้ใช้อนุมัติแล้ว:\n" + "\n".join(f"- {text}" for text in advice))
        return "\n\n".join(parts)

    def brain_memory(self) -> str:
        """Lessons and approved advice, for the single brain (advice written for any older agent still applies)."""
        parts = []
        lessons = [item["text"] for item in self.lessons[:5]]
        if lessons:
            parts.append("บทเรียนจากงานที่ผ่านมา (ใช้เป็นแนวทาง ถ้าไม่เกี่ยวกับโจทย์นี้ให้ข้ามไป):\n"
                         + "\n".join(f"- {text}" for text in lessons))
        advice = [p["note"] for p in self.proposals if p["status"] == "approved"][:5]
        if advice:
            parts.append("คำแนะนำที่ผู้ใช้อนุมัติแล้ว:\n" + "\n".join(f"- {text}" for text in advice))
        return "\n\n".join(parts)

    def set_review(self, status: str, error: str = "") -> None:
        self.review = {"status": status, "error": error}

    # ---- read model --------------------------------------------------
    def snapshot(self) -> dict[str, Any]:
        agents = []
        for a in AGENTS:
            st = self.agent_state[a["id"]]
            fn = BRAIN_FN[a["id"]]
            agents.append({**a, "brain_name": fn["name"], "brain_label": fn["label"], "brain_role": fn["role"],
                           "status": st["status"],
                           "status_text": STATUS_TEXT[st["status"]], "task": st["task"],
                           "model": self.model_for(a["id"]),
                           "custom_model": a["id"] in self.agent_models})
        jobs = sorted(self.jobs.values(), key=lambda j: j["created_at"], reverse=True)
        return {
            "default_model": OLLAMA_MODEL,
            "agents": agents,
            "brain": self.brain,
            "journal": list(self.journal),
            "jobs": [summary(j) for j in jobs[:50]],
            "queued": sum(1 for j in jobs if j["status"] == "queued"),
            "lessons": self.lessons,
            "proposals": self.proposals,
            "review": self.review,
        }


store = Store()
