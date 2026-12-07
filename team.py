"""Team pipelines.

image:  Manager (brief) -> Artist (SD prompt) -> ComfyUI
assign: Manager (plan) -> Researcher (web search when on) / Developer -> Reviewer (PASS or REVISE)
        -> one fix round on REVISE -> Manager (final)
review: Developer reads the team's lessons and suggests advice (nothing changes until you approve)
"""
from __future__ import annotations

import asyncio
import json
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import comfy
import llm
import web_search
from config import TEAM_DRAFT_CHARS, TEAM_REVISE_ROUNDS, TEAM_SECTION_CHARS, WEB_FETCH, WEB_SEARCH
from store import now_iso, store

DEFAULT_NEGATIVE = "lowres, bad anatomy, blurry, watermark, text, signature, deformed, extra limbs"

PROMPTS = {
    "brief": (
        "คุณคือ Manager ของทีมออกแบบภาพ รับคำขอจากผู้ใช้แล้วเขียนบริฟสั้น ๆ ให้ Artist "
        "ตอบเป็นภาษาไทย 3-5 บรรทัด ระบุ: สิ่งที่ต้องวาด, สไตล์ภาพ, สีและบรรยากาศ, "
        "และสิ่งที่ควรหลีกเลี่ยง ห้ามทักทายหรือเกริ่นนำ"
    ),
    "artist": (
        'You are Artist, a prompt writer for Stable Diffusion 1.5. Turn the art brief into ONE '
        'English prompt of short comma-separated phrases (max 60 words) plus a short negative '
        'prompt. Reply ONLY with JSON: {"prompt": "...", "negative": "..."}'
    ),
    "plan": (
        'คุณคือ Manager ของทีม AI ที่มี Researcher (หาข้อมูล) และ Developer (โค้ดและขั้นตอนเทคนิค) '
        'จงแตกโจทย์ของผู้ใช้เป็นงานย่อย ตอบเป็น JSON เท่านั้นในรูปแบบ '
        '{"researcher": "...", "developer": "..."} เขียนงานย่อยเป็นภาษาไทย '
        'ใส่สตริงว่างถ้าไม่ต้องใช้ role นั้น'
    ),
    "researcher": (
        "คุณคือ Researcher ตอบเฉพาะงานที่ได้รับมอบหมายด้วยข้อเท็จจริงที่กระชับ เป็นภาษาไทย "
        "ถ้ามีผลค้นเว็บให้มา ให้ใช้เฉพาะข้อมูลในผลค้นนั้น และอ้างอิง URL จากรายการที่ให้มาเท่านั้น "
        "ห้ามแต่งตัวเลข วันที่ ชื่อ หรือ URL ขึ้นเอง "
        "ถ้าไม่มีผลค้นหรือผลค้นไม่พอ ให้ระบุชัดเจนว่าเป็นความรู้ทั่วไปที่ยังไม่ได้ตรวจสอบ "
        "และบอกทุกครั้งที่ไม่แน่ใจ"
    ),
    "search_query": (
        "สร้างคำค้นเว็บสั้น ๆ สำหรับงานวิจัยที่ได้รับ ระบบจะส่งออกอินเทอร์เน็ตได้แค่คำค้นนี้ "
        "กฎ: เป็นคำสำคัญเท่านั้น ความยาวไม่เกิน 100 ตัวอักษร "
        "ห้ามใส่ อีเมล เบอร์โทร รหัสผ่าน เลขบัตรประชาชน ชื่อผู้ใช้ในระบบ ที่อยู่ไอพีภายใน หรือข้อมูลพนักงาน "
        'ตอบเป็น JSON เท่านั้น {"query":"..."} ไม่มีข้อความอื่น'
    ),
    "developer": (
        "คุณคือ Developer ตอบเชิงเทคนิคให้ตรงโจทย์ ใส่โค้ดสั้น ๆ ที่รันได้เมื่อจำเป็น "
        "อธิบายขั้นตอนเป็นภาษาไทย"
    ),
    "reviewer": (
        "คุณคือ Reviewer ตรวจงานที่ทีมส่งมา "
        "บรรทัดแรกของคำตอบต้องเป็นคำว่า PASS หรือ REVISE เพียงคำเดียว "
        "PASS เมื่องานตรงโจทย์และไม่มีข้อผิดพลาดชัดเจน "
        "REVISE เมื่อมีข้อผิด ตัวเลขหรือข้อเท็จจริงที่ไม่มีแหล่งรองรับ หรือขาดส่วนสำคัญของโจทย์ "
        "จากนั้นเขียนข้อเสนอแนะเป็นภาษาไทยไม่เกิน 3 ข้อ ข้อละหนึ่งบรรทัด ไม่ต้องทักทาย"
    ),
    "final": (
        "คุณคือ Manager ที่รวมผลงานของทีมเป็นคำตอบเดียวที่อ่านง่ายและตรงโจทย์ "
        "นำข้อเสนอแนะของ Reviewer มาปรับใช้ ข้อเท็จจริงที่ไม่มีแหล่งรองรับให้บอกว่ายังไม่ได้ยืนยัน "
        "ตอบเป็นภาษาไทย ใช้หัวข้อสั้น ๆ เมื่อจำเป็น"
    ),
    "revise": (
        "แก้งานของคุณตามข้อเสนอแนะจาก Reviewer โดยแก้เฉพาะส่วนที่เกี่ยวข้อง ส่วนอื่นคงเดิม "
        "ตอบเป็นฉบับแก้ไขทั้งฉบับในรูปแบบเดิม เป็นภาษาไทย ไม่ต้องอธิบายว่าแก้อะไร"
    ),
}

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
    """Security checks the request before the team starts. Raises Blocked if it must not run.

    Fail-open: when Security's answer still cannot be read after a retry, the job is allowed.
    """
    request = store.jobs[job_id]["prompt"]
    async with step("security", "กำลังตรวจโจทย์ก่อนเริ่มงาน"):
        reason = await screen_incoming(request)
        if reason:
            store.add_step(job_id, "security", "ไม่รับงาน", reason)
            raise Blocked(reason)
        store.add_step(job_id, "security", "ตรวจโจทย์", "ผ่าน")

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


async def _image_pipeline(job_id: str) -> None:
    request = store.jobs[job_id]["prompt"]

    async with step("manager", "กำลังทำบริฟให้ Artist"):
        brief = await _chat("manager", PROMPTS["brief"], request, temperature=0.5, max_tokens=400)
        store.add_step(job_id, "manager", "บริฟ", brief)
    store.event("manager", "ส่งบริฟให้ Artist", brief[:120])

    async with step("artist", "กำลังออกแบบพรอมป์สำหรับโมเดลสร้างภาพ"):
        raw = await _chat("artist", PROMPTS["artist"], brief, temperature=0.7,
                             max_tokens=300, json_mode=True)
        data = llm.parse_json(raw) or {}
        positive = str(data.get("prompt") or raw).strip()[:600]
        negative = str(data.get("negative") or DEFAULT_NEGATIVE).strip()[:300]
        store.add_step(job_id, "artist", "พรอมป์", f"{positive}\n\nNegative: {negative}")

    async with step("artist", "กำลังสร้างภาพด้วย ComfyUI"):
        path = await comfy.generate(positive, negative)
        store.add_step(job_id, "artist", "ภาพที่สร้างเสร็จ", path.name)
        store.update_job(job_id, image=f"/outputs/{path.name}")

    store.update_job(job_id, result=(
        f"บริฟ:\n{brief}\n\nPrompt (EN): {positive}\nNegative: {negative}"))


# ---- assign pipeline helpers ---------------------------------------------------------------
REQUEST_CHARS = 1000         # the request as the team's draft shows it (the plan still gets the full text)
SEARCH_CONTEXT_CHARS = 3000  # most characters of web results given to the Researcher
TEAM_LOG_USER = "team"       # search log and daily quota for team jobs (jobs carry no user name)
_VERDICT_WORD = re.compile(r"\b(PASS|REVISE)\b", re.I)


def fit(text: str, limit: int) -> str:
    """Keep at most `limit` characters. A cut is marked, so the next agent knows the text is incomplete."""
    text = (text or "").strip()
    if len(text) <= limit:
        return text
    return text[:limit].rstrip() + "\n...(ตัดข้อความบางส่วนเพราะยาวเกินไป)"


def parse_review(text: str) -> tuple[bool, str]:
    """Read the Reviewer's first line. Returns (needs_fix, notes).

    A fix round needs a clear REVISE and at least one note. Anything unclear counts as PASS,
    so a confused reviewer cannot make the job run longer.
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


def _draft(request: str, research: str, dev: str) -> str:
    """The working draft the Reviewer and the Manager read. Each part is capped."""
    body = (
        f"โจทย์หลัก: {fit(request, REQUEST_CHARS)}\n\n"
        f"[Researcher]\n{fit(research, TEAM_SECTION_CHARS) or '-'}\n\n"
        f"[Developer]\n{fit(dev, TEAM_SECTION_CHARS) or '-'}"
    )
    return fit(body, TEAM_DRAFT_CHARS)


async def _research_sources(task: str) -> tuple[str, list[dict[str, str]], str]:
    """Search the web for the Researcher's task. Returns (context, sources, one status line).

    Search runs only when web search is on. The model writes a short query, and web_search.guard_query
    checks it before anything leaves the machine. A blocked, out-of-quota or failed search does not stop the job.
    """
    if WEB_SEARCH != "on":
        return "", [], "ปิดการค้นเว็บอยู่ จึงใช้ความรู้ทั่วไปและจะระบุว่ายังไม่ได้ตรวจสอบ"
    raw = await _chat("researcher", PROMPTS["search_query"], task,
                      temperature=0.0, max_tokens=80, json_mode=True)
    data = llm.parse_json(raw) or {}
    query = str(data.get("query") or "").strip() or web_search.fallback_query(task)
    verdict = web_search.guard_query(query[: web_search.MAX_QUERY_LEN])
    if not verdict.allowed:
        web_search.log(TEAM_LOG_USER, verdict.query or query, "blocked", 0, verdict.reason)
        return "", [], f"ไม่ส่งคำค้นนี้ออกอินเทอร์เน็ต ({verdict.reason})"
    if web_search.daily_remaining(TEAM_LOG_USER) <= 0:
        return "", [], "โควตาค้นเว็บรายวันของทีมหมดแล้ว"
    try:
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

    async with step("manager", "กำลังแตกงานให้ทีม"):
        raw = await _chat("manager", PROMPTS["plan"], request, temperature=0.3,
                          max_tokens=500, json_mode=True, memory=True)
        plan = llm.parse_json(raw) or {"researcher": request}
        store.add_step(job_id, "manager", "แผนงาน",
                       json.dumps(plan, ensure_ascii=False, indent=2))
    research_task = str(plan.get("researcher") or "").strip()
    dev_task = str(plan.get("developer") or "").strip()

    research = ""
    research_ctx = ""  # the web results the Researcher used, kept for the fix round
    if research_task:
        async with step("researcher", "กำลังหาข้อมูล"):
            research_ctx, sources, status = await _research_sources(research_task)
            store.add_step(job_id, "researcher", "ค้นเว็บ",
                           status + ("\n" + sources_text(sources) if sources else ""))
            research = await _chat(
                "researcher", PROMPTS["researcher"],
                f"โจทย์หลัก: {request}\nงานของคุณ: {research_task}\n\n"
                f"{fit(research_ctx, SEARCH_CONTEXT_CHARS) or 'ไม่มีผลค้นเว็บ'}",
                max_tokens=900, memory=True)
            store.add_step(job_id, "researcher", research_task, research)

    dev = ""
    if dev_task:
        async with step("developer", "กำลังเขียนโค้ดและขั้นตอน"):
            dev = await _chat(
                "developer", PROMPTS["developer"],
                f"โจทย์หลัก: {request}\nงานของคุณ: {dev_task}\n\n"
                f"ข้อมูลจาก Researcher:\n{fit(research, TEAM_SECTION_CHARS) or '-'}",
                max_tokens=1200, memory=True)
            store.add_step(job_id, "developer", dev_task, dev)

    draft = _draft(request, research, dev)
    async with step("reviewer", "กำลังตรวจงาน"):
        review = await _chat("reviewer", PROMPTS["reviewer"], draft,
                             max_tokens=500, memory=True, think_for=draft)
        needs_fix, notes = parse_review(review)
        store.add_step(job_id, "reviewer",
                       "ผลตรวจ: " + ("ต้องแก้ไข" if needs_fix else "ผ่าน"), review)
    if needs_fix:
        store.add_lesson(f"จาก Reviewer: {first_line(notes, 150)}", "reviewer", job_id)

    revised = False
    if needs_fix and TEAM_REVISE_ROUNDS > 0:
        # One fix round. The agents that wrote the answers revise them; the Reviewer does not check again.
        if research_task and research:
            async with step("researcher", "กำลังแก้ตามข้อเสนอแนะ"):
                research = await _chat(
                    "researcher", f"{PROMPTS['researcher']}\n\n{PROMPTS['revise']}",
                    f"โจทย์หลัก: {request}\nงานของคุณ: {research_task}\n\n"
                    f"ผลค้นเว็บที่ใช้ได้:\n{fit(research_ctx, SEARCH_CONTEXT_CHARS) or 'ไม่มีผลค้นเว็บ'}\n\n"
                    f"คำตอบเดิม:\n{research}\n\nข้อเสนอแนะจาก Reviewer:\n{notes}",
                    max_tokens=900, memory=True)
                store.add_step(job_id, "researcher", "แก้ตามข้อเสนอแนะ", research)
            revised = True
        if dev_task and dev:
            async with step("developer", "กำลังแก้ตามข้อเสนอแนะ"):
                dev = await _chat(
                    "developer", f"{PROMPTS['developer']}\n\n{PROMPTS['revise']}",
                    f"โจทย์หลัก: {request}\nงานของคุณ: {dev_task}\n\n"
                    f"ข้อมูลจาก Researcher:\n{fit(research, TEAM_SECTION_CHARS) or '-'}\n\n"
                    f"คำตอบเดิม:\n{dev}\n\nข้อเสนอแนะจาก Reviewer:\n{notes}",
                    max_tokens=1200, memory=True)
                store.add_step(job_id, "developer", "แก้ตามข้อเสนอแนะ", dev)
            revised = True
        draft = _draft(request, research, dev)

    note = "\n[หมายเหตุ] ฉบับนี้แก้ไขตามข้อเสนอแนะแล้ว แต่ยังไม่ได้ให้ Reviewer ตรวจซ้ำ" if revised else ""
    async with step("manager", "กำลังสรุปผลงาน"):
        final = await _chat("manager", PROMPTS["final"],
                            f"{draft}\n\n[Reviewer]\n{review}{note}",
                            max_tokens=1200, memory=True)
        store.add_step(job_id, "manager", "สรุปผล", final)

    store.update_job(job_id, result=final)
