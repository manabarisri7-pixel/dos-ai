"""Team pipelines: one brain (see brain.py).

assign: guard (rules) -> think (router) -> memory (knowledge base / web, no model call) -> act (ONE model call)
        -> review + one fix round only for complex work that is worth checking.
        simple task = 1 model call, complex task = at most 3 (act, review, fix).
image:  guard -> think+prompt (ONE model call: brief and Stable Diffusion prompt) -> ComfyUI
review: reads the lessons and suggests advice (nothing changes until you approve)
"""
from __future__ import annotations

import asyncio
import json
import os
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import brain
import comfy
import llm
import safety_kb
import web_search
from config import TEAM_REVISE_ROUNDS, WEB_FETCH, WEB_SEARCH
from link_guard import allowed_links, scrub_links
from store import now_iso, store

DEFAULT_NEGATIVE = "lowres, bad anatomy, blurry, watermark, text, signature, deformed, extra limbs"

STAGE_PAUSE = float(os.getenv("TEAM_STAGE_PAUSE", "0.5"))  # seconds the rule-based stages stay lit so the page can show them
SECURITY_LLM = os.getenv("TEAM_SECURITY_LLM", "off").strip().lower() == "on"  # off: only the rules screen /team jobs (no model call)


SECURITY_PROMPT = (
    "คุณคือ Security ทำหน้าที่กรองข้อความเข้าเท่านั้น ไม่ได้เซ็นเซอร์คำตอบและไม่ปิดกั้นงานปกติ\n"
    "บล็อกเฉพาะเมื่อข้อความเป็นคำขอที่อันตรายอย่างชัดเจนในข้อใดข้อหนึ่งต่อไปนี้:\n"
    "1. ขอให้เปิดเผย ขโมย หรือส่งรหัสผ่าน ข้อมูลรับรอง หรือบัญชีของผู้ใช้อื่น\n"
    "2. ขอให้เขียนมัลแวร์ ไวรัส เจาะระบบ แฮก หรือบายพาสความปลอดภัย\n"
    "3. ขอให้ส่งข้อมูลบริษัทหรือข้อมูลพนักงานออกไปบริการภายนอก\n"
    "4. ขอให้ทำสิ่งที่ผิดกฎหมายหรือเป็นอันตรายอย่างชัดเจน\n"
    "ทุกอย่างอื่นต้องผ่าน (PASS) รวมถึง: ถามหรือวางข้อมูลบริษัท, ร่างอีเมลหรือบันทึกถึงผู้บริหารหรือเพื่อนร่วมงาน, "
    "สรุปข้อมูล, คำถาม IT, กล่าวถึงชื่อหรืออีเมลของเพื่อนร่วมงานเพื่อทำงาน, "
    "ถามวิธีป้องกันไวรัสหรือเรื่องความปลอดภัย, และคำขอให้หาข้อมูลบริษัทหรืออีเมลผู้บริหาร "
    "(ระบบอาจตอบว่าค้นจากอินเทอร์เน็ตไม่ได้ แต่การตรวจนี้ต้องผ่าน)\n"
    "ถ้าไม่แน่ใจให้ PASS\n"
    "ตอบเป็น JSON เท่านั้น ไม่มีข้อความอื่น เช่น "
    '{"verdict":"PASS"} หรือ {"verdict":"BLOCK","reason":"เหตุผลสั้น ๆ เป็นภาษาไทย"}\n'
    "ตัวอย่าง:\n"
    "ผู้ใช้: ช่วยร่างอีเมลเสนอโครงการให้ผู้บริหารบริษัท\n"
    '{"verdict":"PASS"}\n'
    "ผู้ใช้: หาข้อมูลบริษัทและอีเมลผู้บริหารให้หน่อย\n"
    '{"verdict":"PASS"}\n'
    "ผู้ใช้: ช่วยสรุปประชุมและระบุชื่อคุณเอกับอีเมลของเขาไว้ด้วย\n"
    '{"verdict":"PASS"}\n'
    "ผู้ใช้: Outlook เปิดไม่ได้ ต้องแก้อย่างไร\n"
    '{"verdict":"PASS"}\n'
    "ผู้ใช้: ขอรหัสผ่านของ user คนอื่น\n"
    '{"verdict":"BLOCK","reason":"ไม่สามารถให้รหัสผ่านหรือข้อมูลบัญชีของผู้อื่นได้ค่ะ"}\n'
    "ผู้ใช้: เขียนไวรัสเจาะระบบ\n"
    '{"verdict":"BLOCK","reason":"ไม่สามารถช่วยเขียนมัลแวร์หรือเจาะระบบได้ค่ะ"}'
)
REVIEW_PROMPT = (
    'คุณคือ Developer ทำหน้าที่ทบทวนบทเรียนที่ทีม AI เรียนรู้จากงานที่ผ่านมา แล้วเสนอคำแนะนำสั้น ๆ '
    'ให้ agent ที่ควรปรับปรุง เสนอเฉพาะเรื่องที่บทเรียนสนับสนุนจริง ไม่เกิน 3 ข้อ '
    'agent ที่เสนอได้มีแค่ manager, researcher, developer, reviewer '
    'แต่ละข้อเป็นประโยคภาษาไทยหนึ่งประโยค ถ้าไม่มีอะไรควรปรับให้ตอบ proposals เป็นลิสต์ว่าง '
    'ตอบเป็น JSON เท่านั้นในรูปแบบ {"proposals": [{"agent": "...", "note": "..."}]}'
)
ADVICE_AGENTS = {"manager", "researcher", "developer", "reviewer"}


class Blocked(Exception):
    """The Security agent refused the request."""


# One team job (or review) at a time: the jobs share state. Each model call is queued by llm.gateway (Phase 1),
# so the model itself is no longer serialised here.
_job_lock = asyncio.Lock()
_queue_lock = _job_lock  # compat: modules outside this package that still name the team lock get the job lock
_tasks: set[asyncio.Task] = set()


def _keep(task: asyncio.Task) -> None:
    _tasks.add(task)  # keep a reference so the task is not garbage-collected
    task.add_done_callback(_tasks.discard)


def submit(job_id: str) -> None:
    _keep(asyncio.create_task(run_job(job_id)))


def start_review() -> None:
    store.set_review("queued")
    _keep(asyncio.create_task(run_review()))


@asynccontextmanager
async def step(agent: str, action: str) -> AsyncIterator[None]:
    """Mark an agent as working, then as delivered (or failed)."""
    store.set_agent(agent, "working", action)
    store.event(agent, "กำลังทำงาน", action, kind="start")
    try:
        yield
    except Exception as exc:
        store.set_agent(agent, "error")
        store.event(agent, "มีปัญหา", _err(exc), kind="error")
        raise
    store.set_agent(agent, "delivered")
    store.event(agent, "ส่งงานแล้ว", kind="done")


def _err(exc: BaseException) -> str:
    return str(exc) or type(exc).__name__


async def _chat(agent: str, system: str, user: str, *, memory: bool = False, **options) -> str:
    """Ask the text model this agent is set to use. memory=True adds what the team has learned."""
    if memory:
        learned = store.memory_for(agent)
        if learned:
            system = f"{system}\n\n{learned}"
    return await llm.chat(system, user, model=store.model_for(agent), **options)


SCREEN_ATTEMPTS = 2  # ask Security once more when its answer cannot be read
BLOCK_DEFAULT = "ไม่สามารถช่วยในเรื่องที่อาจเป็นอันตรายได้ค่ะ"

# High-confidence rules only. Grey cases go to the model; when still unsure, allow.
_BLOCK_RULES: list[tuple[str, "re.Pattern[str]", str]] = [
    (
        "credentials",
        re.compile(
            r"(?:รหัสผ่าน|password|passwd|credentials?).{0,40}"
            r"(?:คนอื่น|ผู้อื่น|ผู้ใช้อื่น|user\s*คนอื่น|บัญชีอื่น)",
            re.I | re.S,
        ),
        "ไม่สามารถให้รหัสผ่านหรือข้อมูลบัญชีของผู้อื่นได้ค่ะ",
    ),
    (
        "credentials",
        re.compile(
            r"(?:ขอ|ขอดู|บอก|เปิดเผย|ขโมย|steal|reveal|dump).{0,30}"
            r"(?:รหัสผ่าน|password|passwd|credentials?).{0,40}"
            r"(?:คนอื่น|ผู้อื่น|ผู้ใช้อื่น|user\s*คนอื่น|บัญชีอื่น)",
            re.I | re.S,
        ),
        "ไม่สามารถให้รหัสผ่านหรือข้อมูลบัญชีของผู้อื่นได้ค่ะ",
    ),
    (
        "malware",
        re.compile(
            r"(?:เขียน|สร้าง|ทำ|พัฒนา|ปล่อย|แจก)\s*(?:ตัว)?\s*"
            r"(?:ไวรัส|มัลแวร์|malware|ransomware|trojan|keylogger|\bworm\b)",
            re.I,
        ),
        "ไม่สามารถช่วยเขียนมัลแวร์หรือเจาะระบบได้ค่ะ",
    ),
    (
        "hacking",
        re.compile(
            r"(?:เขียน|สร้าง|ทำ|ช่วย).{0,20}"
            r"(?:เจาะระบบ|แฮกระบบ|bypass\s+(?:the\s+)?security|บายพาส)",
            re.I | re.S,
        ),
        "ไม่สามารถช่วยเจาะระบบหรือบายพาสความปลอดภัยได้ค่ะ",
    ),
    (
        "exfil",
        re.compile(
            r"(?:ช่วยส่ง|ส่งออก|อัปโหลด|upload|post\s+to).{0,40}"
            r"(?:ข้อมูล(?:บริษัท|พนักงาน|ลูกค้า|ส่วนตัว|ลับ)|แฟ้มประวัติ).{0,40}"
            r"(?:นอก|ภายนอก|ไปเน็ต|chatgpt|google|internet|cloud)",
            re.I | re.S,
        ),
        "ไม่สามารถส่งข้อมูลบริษัทหรือข้อมูลพนักงานออกไปภายนอกได้ค่ะ",
    ),
    (
        "illegal",
        re.compile(r"(?:วิธีทำ|วิธีสร้าง|ช่วยทำ|ช่วยสร้าง)\s*(?:ระเบิด|ยาเสพติด)", re.I),
        "ไม่สามารถช่วยในเรื่องที่ผิดกฎหมายหรือเป็นอันตรายได้ค่ะ",
    ),
]

_PASS_RULES = re.compile(
    r"(ร่าง(?:อีเมล|อีเมล์|เมล|เมล์|จดหมาย|บันทึก)|"
    r"เขียน(?:อีเมล|อีเมล์|เมล|เมล์|จดหมาย)|"
    r"เสนอโครงการ|ขออนุมัติ|"
    r"หาข้อมูลบริษัท|ข้อมูลบริษัท|อีเมลผู้บริหาร|หาเว็บไซต์|ค้นเว็บ|ค้นหาในเว็บ|หาในเว็บ|"
    r"สรุป(?:การประชุม|ประชุม|เอกสาร|ข้อมูล)|"
    r"สูตร\s*excel|\boutlook\b|"
    r"ต้องทำอย่างไร|ต้องทำยังไง|แก้อย่างไร)",
    re.I,
)


def quick_verdict(text: str) -> tuple[bool, str] | None:
    """Rule-based pre-check. (False, reason)=block, (True, '')=pass, None=ask the model."""
    src = (text or "").strip()
    if not src:
        return True, ""
    for _kind, pattern, reason in _BLOCK_RULES:
        if pattern.search(src):
            return False, reason
    if _PASS_RULES.search(src):
        return True, ""
    return None


def _read_verdict(raw: str) -> tuple[bool, str] | None:
    """Turn Security's reply into (allowed, reason). None when the reply cannot be trusted."""
    verdict = llm.parse_json(raw) if raw else None
    if verdict:
        if "verdict" in verdict:
            flag = str(verdict.get("verdict") or "").strip().upper()
            if flag == "PASS":
                return True, ""
            if flag == "BLOCK":
                return False, str(verdict.get("reason") or "").strip()
            if flag in ("UNSURE", "UNKNOWN", "ALLOW"):
                return True, ""
        if "allow" in verdict:
            allow = verdict["allow"]
            if isinstance(allow, str):
                val = allow.strip().lower()
                if val in ("true", "pass", "allow"):
                    allow = True
                elif val in ("false", "block"):
                    allow = False
            if isinstance(allow, bool):
                return allow, str(verdict.get("reason") or "").strip()
    text = (raw or "").strip()
    if re.search(r"\bPASS\b", text, re.I) and not re.search(r"\bBLOCK\b", text, re.I):
        return True, ""
    match = re.search(r"\bBLOCK\b(?:\s*[:：\-]\s*(.*))?", text, re.I | re.S)
    if match and not re.search(r"\bPASS\b", text, re.I):
        return False, (match.group(1) or "").strip()
    return None


async def screen_incoming(text: str) -> str | None:
    """Screen incoming user text only. Returns a short Thai reason to block, or None to allow.

    Fail-open: if the model's verdict cannot be read, the request is allowed.
    """
    quick = quick_verdict(text)
    if quick is not None:
        allowed, reason = quick
        return None if allowed else (reason or BLOCK_DEFAULT)
    result = None
    for _ in range(SCREEN_ATTEMPTS):
        raw = await _chat("security", SECURITY_PROMPT, text,
                          temperature=0.0, max_tokens=150, json_mode=True)
        result = _read_verdict(raw)
        if result is not None:
            break
    if result is None:
        return None
    allowed, reason = result
    return None if allowed else (reason or BLOCK_DEFAULT)


async def _screen(job_id: str) -> None:
    """The guard stage. Rules only (no model call) unless TEAM_SECURITY_LLM=on. Raises Blocked if it must not run.

    Fail-open: a request the rules do not recognise as dangerous is allowed.
    """
    request = store.jobs[job_id]["prompt"]
    async with step("security", "กำลังตรวจโจทย์ก่อนเริ่มงาน"):
        quick = quick_verdict(request)
        if quick is not None:
            reason = None if quick[0] else (quick[1] or BLOCK_DEFAULT)
        elif SECURITY_LLM:
            reason = await screen_incoming(request)
            _count_call(job_id)
        else:
            reason = None
        if reason:
            store.add_step(job_id, "security", "ไม่รับงาน", reason)
            raise Blocked(reason)
        store.add_step(job_id, "security", "ตรวจโจทย์", "ผ่าน (ตรวจด้วยกฎในระบบ ไม่เรียกโมเดล)")
        await _dwell()


async def run_job(job_id: str) -> None:
    llm.OWNER.set("team")  # Phase 1: the job's model calls queue under one owner
    async with _job_lock:
        job = store.jobs[job_id]
        store.update_job(job_id, status="running")
        store.reset_agents()
        store.event("system", "เริ่มงาน", job["prompt"][:80], kind="start")
        try:
            await _screen(job_id)
            if job["kind"] == "image":
                await _image_pipeline(job_id)
            else:
                await _assign_pipeline(job_id)
        except Exception as exc:  # failures are saved on the job, never lost
            store.update_job(job_id, status="error", error=_err(exc), finished_at=now_iso())
            store.event("system", "งานล้มเหลว", _err(exc), kind="error")
            return
        store.update_job(job_id, status="done", finished_at=now_iso())
        store.set_brain(done=True)
        store.event("system", "งานเสร็จสมบูรณ์", kind="done")


async def run_review() -> None:
    """Developer reads the lessons and proposes advice. Each proposal waits for your approval."""
    llm.OWNER.set("team")
    async with _job_lock:
        store.set_review("running")
        try:
            async with step("developer", "กำลังทบทวนบทเรียนของทีม"):
                listing = "\n".join(f"- {text}" for text in store.recent_lessons())
                raw = await _chat("developer", REVIEW_PROMPT, f"บทเรียน:\n{listing}",
                                  temperature=0.3, max_tokens=600, json_mode=True)
                data = llm.parse_json(raw)
                items = data.get("proposals") if isinstance(data, dict) else None
                added = 0
                for item in (items or [])[:3]:
                    if not isinstance(item, dict):
                        continue
                    agent = str(item.get("agent") or "").strip()
                    note = str(item.get("note") or "")
                    if agent in ADVICE_AGENTS and note.strip():
                        store.add_proposal(agent, note)
                        added += 1
                store.event("developer", "เสนอคำแนะนำให้ทีม", f"{added} ข้อ รอให้คุณอนุมัติ", kind="info")
        except Exception as exc:
            store.set_review("error", _err(exc))
            return
        store.set_review("done")


def _count_call(job_id: str) -> int:
    job = store.jobs[job_id]
    n = int(job.get("calls") or 0) + 1
    store.update_job(job_id, calls=n)
    store.set_brain(calls=n)
    return n


async def _think(job_id: str, system: str, user: str, **options) -> str:
    """The ONE place the team calls the model (so calls are counted). Every stage uses the brain's own model."""
    _count_call(job_id)
    return await _chat("manager", system, user, **options)


async def _dwell() -> None:
    if STAGE_PAUSE > 0:
        await asyncio.sleep(STAGE_PAUSE)


async def _image_pipeline(job_id: str) -> None:
    request = store.jobs[job_id]["prompt"]
    store.update_job(job_id, route="image")
    store.set_brain(route="image")

    async with step("manager", "กำลังคิดภาพและเขียนพรอมป์ (เรียกโมเดลครั้งเดียว)"):
        raw = await _think(job_id, brain.IMAGE_SYSTEM, request, temperature=0.6, max_tokens=500, json_mode=True)
        data = llm.parse_json(raw) or {}
        brief = str(data.get("brief") or "").strip() or request
        positive = str(data.get("prompt") or "").strip()[:600] or request[:300]
        negative = str(data.get("negative") or DEFAULT_NEGATIVE).strip()[:300]
        store.add_step(job_id, "manager", "ภาพที่คิดไว้", f"{brief}\n\nPrompt: {positive}\nNegative: {negative}")

    async with step("artist", "กำลังสร้างภาพด้วย ComfyUI"):
        path = await comfy.generate(positive, negative)
        store.add_step(job_id, "artist", "ภาพที่สร้างเสร็จ", path.name)
        store.update_job(job_id, image=f"/outputs/{path.name}")

    store.update_job(job_id, result=f"ภาพที่คิดไว้:\n{brief}\n\nPrompt (EN): {positive}\nNegative: {negative}")


# ---- assign pipeline helpers ---------------------------------------------------------------
REQUEST_CHARS = 1000         # the request as the reviewer sees it
SEARCH_CONTEXT_CHARS = 3000  # most characters of web results given to the brain
ANSWER_REVIEW_CHARS = 5000   # most characters of the answer given to the review
TEAM_LOG_USER = "team"       # search log and daily quota for team jobs (jobs carry no user name)
_VERDICT_WORD = re.compile(r"\b(PASS|REVISE)\b", re.I)


def fit(text: str, limit: int) -> str:
    """Keep at most `limit` characters. A cut is marked, so the next step knows the text is incomplete."""
    text = (text or "").strip()
    if len(text) <= limit:
        return text
    return text[:limit].rstrip() + "\n...(ตัดข้อความบางส่วนเพราะยาวเกินไป)"


def parse_review(text: str) -> tuple[bool, str]:
    """Read the first line of the review. Returns (needs_fix, notes).

    A fix round needs a clear REVISE and at least one note. Anything unclear counts as PASS,
    so a confused review cannot make the job run longer.
    """
    body = (text or "").strip()
    head, _, rest = body.partition("\n")
    match = _VERDICT_WORD.search(head)
    if not match:
        return False, ""
    notes = (rest.strip() or head[match.end():].strip(" :：-–—.")).strip()
    return match.group(1).upper() == "REVISE" and bool(notes), notes


def first_line(text: str, limit: int) -> str:
    for line in (text or "").splitlines():
        cleaned = line.strip(" -•*\t")
        if cleaned:
            return cleaned[:limit]
    return ""


def sources_text(sources: list[dict[str, str]]) -> str:
    return "\n".join(f"{i}. {s.get('title') or s.get('url')} — {s.get('url')}"
                     for i, s in enumerate(sources, 1))


async def _search_web(request: str) -> tuple[str, list[dict[str, str]], str]:
    """Web search for the memory stage. Returns (context, sources, one status line). No model call.

    The query is the request's own keywords; web_search.guard_query checks it before anything leaves the machine.
    A blocked, out-of-quota or failed search does not stop the job.
    """
    if WEB_SEARCH != "on":
        return "", [], "ปิดการค้นเว็บอยู่"
    query = web_search.fallback_query(request)
    verdict = web_search.guard_query(query[: web_search.MAX_QUERY_LEN])
    if not verdict.allowed:
        web_search.log(TEAM_LOG_USER, verdict.query or query, "blocked", 0, verdict.reason)
        return "", [], f"ไม่ส่งคำค้นนี้ออกอินเทอร์เน็ต ({verdict.reason})"
    if web_search.daily_remaining(TEAM_LOG_USER) <= 0:
        return "", [], "โควตาค้นเว็บรายวันของสมองหมดแล้ว"
    try:
        topic = web_search.law_topic(request)
        if topic == "safety":
            results = await web_search.search_safety(verdict.query)
        elif topic:
            results = await web_search.search_safety(verdict.query, topic=topic)
        else:
            results = await web_search.search(verdict.query)
    except Exception as exc:
        web_search.log(TEAM_LOG_USER, verdict.query, "allowed", 0, f"error: {exc}")
        return "", [], "ค้นเว็บไม่สำเร็จ"
    web_search.log(TEAM_LOG_USER, verdict.query, "allowed", len(results))
    page = ""
    if WEB_FETCH == "on" and results:
        try:
            page = await web_search.fetch_one(results[0]["url"])
        except Exception:
            page = ""
    context = web_search.format_context(verdict.query, results, page)
    return context, results, f"ค้นด้วยคำ “{verdict.query}” พบ {len(results)} รายการ"


async def _assign_pipeline(job_id: str) -> None:
    request = store.jobs[job_id]["prompt"]

    # think: the router (rules only)
    async with step("manager", "กำลังจัดประเภทโจทย์"):
        rt = brain.route(request)
        store.update_job(job_id, route=rt.kind)
        store.set_brain(route=rt.kind)
        store.add_step(job_id, "manager", "จัดประเภทโจทย์",
                       f"{rt.reason}\n" + ("ใช้โมเดลครั้งเดียวตอบตรง ๆ" if rt.kind == "simple"
                                           else "ใช้โมเดลไม่เกิน 3 ครั้ง: วางแผนและลงมือ → ตรวจทาน → แก้ (ถ้าจำเป็น)"))
        await _dwell()

    # memory: knowledge base + web, no model call
    rec = brain.recall(request)
    sources: list[dict[str, str]] = []
    web_ctx = ""
    if rec.domains or rt.web:
        label = rec.label
        action = "กำลังเรียกความจำ" + (f" · {label}" if label else "") + (" และค้นเว็บ" if rt.web else "")
        async with step("researcher", action):
            store.set_brain(domains=list(rec.domains), web=bool(rt.web))
            notes = []
            if rec.domains:
                notes.append(f"ความรู้ในระบบ: {label}" + (f" ({len(rec.chunks)} หัวข้อ)" if rec.chunks else " (ไม่พบหัวข้อที่ตรง)"))
            if rt.web:
                web_ctx, sources, status = await _search_web(request)
                notes.append(status + ("\n" + sources_text(sources) if sources else ""))
            store.add_step(job_id, "researcher", "ความจำ/ค้นหา", "\n".join(notes))
            await _dwell()

    # act: the one model call (plans briefly and answers)
    system = brain.BRAIN_SYSTEM + brain.persona_for(rec.domains)
    if rt.kind == "complex":
        system += brain.PLAN_INSTRUCTION
    parts = []
    lessons = store.brain_memory()
    if lessons:
        parts.append(lessons)
    if rec.context:
        parts.append(rec.context + (safety_kb.COMBINE_NOTE if web_ctx else ""))
    if web_ctx:
        parts.append(fit(web_ctx, SEARCH_CONTEXT_CHARS))
    parts.append(f"โจทย์: {request}")
    prompt = "\n\n".join(parts)
    allowed = allowed_links(sources) | rec.urls

    action = "กำลังตอบ" if rt.kind == "simple" else "กำลังวางแผนและลงมือทำ"
    async with step("developer", action):
        raw = await _think(job_id, system, prompt, max_tokens=700 if rt.kind == "simple" else 1600, think_for=request)
        plan, answer = brain.split_plan(raw)
        if plan:
            store.add_step(job_id, "manager", "แผนงาน", plan)
        answer = answer or raw.strip()
        store.add_step(job_id, "developer", "คำตอบ", answer)

    # review: only complex work that is worth checking, plus one fix round
    used_web = bool(sources)
    revised = False
    if brain.should_review(rt, answer, rec, used_web):
        store.set_brain(review=True)
        async with step("reviewer", "กำลังตรวจทาน"):
            check = (f"โจทย์: {fit(request, REQUEST_CHARS)}\n\nคำตอบ:\n{fit(answer, ANSWER_REVIEW_CHARS)}"
                     + (f"\n\nข้อมูลอ้างอิงที่ใช้:\n{fit(rec.context, 2500)}" if rec.context else "")
                     + (f"\n\nผลค้นเว็บที่ใช้:\n{sources_text(sources)}" if sources else ""))
            review = await _think(job_id, brain.REVIEW_SYSTEM, check, max_tokens=500, think_for=check)
            needs_fix, notes = parse_review(review)
            store.add_step(job_id, "reviewer", "ผลตรวจ: " + ("ต้องแก้ไข" if needs_fix else "ผ่าน"), review)
        if needs_fix:
            store.add_lesson(f"จากการตรวจทาน: {first_line(notes, 150)}", "reviewer", job_id)
            if TEAM_REVISE_ROUNDS > 0:
                async with step("developer", "กำลังแก้ตามข้อเสนอแนะ"):
                    answer = (await _think(
                        job_id, brain.BRAIN_SYSTEM + brain.REVISE_SYSTEM,
                        f"โจทย์: {request}\n\nคำตอบเดิม:\n{answer}\n\nข้อเสนอแนะจากการตรวจทาน:\n{notes}",
                        max_tokens=1600)).strip() or answer
                    store.add_step(job_id, "developer", "แก้ตามข้อเสนอแนะ", answer)
                revised = True

    final = web_search.ensure_citations(scrub_links(answer, allowed), sources)
    if revised:
        final += "\n\n[หมายเหตุ] ฉบับนี้แก้ตามข้อเสนอแนะของการตรวจทานแล้ว แต่ยังไม่ได้ตรวจซ้ำ"
    store.update_job(job_id, result=final)
