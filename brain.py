"""One brain for the /team page: a cheap router, memory recall and the prompts for the single model call.

Stages (each one is a region of the brain on the team page; the agent ids are kept for the API):
    guard   security    rules in the system, no model call
    think   manager     router (heuristics, no model call)
    memory  researcher  knowledge base (จป. / สิ่งแวดล้อม) and web search, no model call
    act     developer   the ONE model call that plans (briefly) and answers
    review  reviewer    only for complex work worth checking (+ one fix round when it says REVISE)
So a simple task costs 1 model call and a complex task at most 3 (act, review, fix).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

import safety_kb
import web_search

DOMAIN_TH = {"safety": "จป.", "envi": "สิ่งแวดล้อม"}

# ---- router ---------------------------------------------------------------------------------
_CODE = re.compile(
    r"(```|โค้ด|เขียนโปรแกรม|สคริปต์|\bscript\b|\bpython\b|\bsql\b|powershell|\bvba\b|macro|แมโคร|\bapi\b|\bhtml\b|\bcss\b|\bjavascript\b|"
    r"สูตร\s*excel.{0,30}(?:หลาย|ซับซ้อน)|regex)",
    re.I,
)
_DOCUMENT = re.compile(
    r"(เขียน|ร่าง|จัดทำ|ทำ|สร้าง|ช่วยเขียน)\s*(?:ให้\s*)?(?:ฉบับ|แบบ)?\s*"
    r"(เอกสาร|บันทึก(?:ข้อความ)?|รายงาน|อีเมล|อีเมล์|จดหมาย|แผน(?:งาน)?|ข้อเสนอ|เสนอโครงการ|ประกาศ|ขั้นตอนปฏิบัติ|sop|manual|คู่มือ|"
    r"memo|เมโม|ใบขอซื้อ|ใบสั่งซื้อ|บทความ|สไลด์|presentation|ตาราง|checklist|เช็กลิสต์)",
    re.I,
)
_MULTI = re.compile(
    r"(วิเคราะห์|เปรียบเทียบ|ประเมิน|สรุป.{0,20}(?:แล้ว|พร้อม)|แล้ว(?:ช่วย)?(?:เขียน|สรุป|ทำ|วิเคราะห์|เปรียบเทียบ|ร่าง)|"
    r"ทีละขั้น|หลายขั้น|ขั้นตอน(?:การ)?(?:ทั้งหมด|ละเอียด)|ค้น.{0,30}แล้ว|หาข้อมูล.{0,40}(?:แล้ว|และ)|"
    r"(?:และ|พร้อม)(?:ช่วย)?(?:เขียน|สรุป|ทำ|วิเคราะห์|เปรียบเทียบ|ร่าง)|วางแผน|แผนการ|ตัวอย่างโค้ด)",
    re.I,
)
_NUMBERED = re.compile(r"(?m)^\s*(?:\d+[.)]|[-•*])\s+\S")
LONG_CHARS = 240


@dataclass
class Route:
    kind: str                       # "simple" | "complex"
    reason: str
    web: bool = False
    hints: list[str] = field(default_factory=list)


def route(request: str, *, document: bool | None = None) -> Route:
    """Decide with rules only. Short questions and chit-chat are simple; documents, code, multi-step and long requests are complex."""
    text = (request or "").strip()
    hints: list[str] = []
    if _CODE.search(text):
        hints.append("โค้ด/เทคนิค")
    if _DOCUMENT.search(text):
        hints.append("เขียนเอกสาร")
    if _MULTI.search(text):
        hints.append("หลายขั้นตอน")
    if len(text) >= LONG_CHARS:
        hints.append("โจทย์ยาว")
    if len(_NUMBERED.findall(text)) >= 2 or text.count("\n") >= 4:
        hints.append("มีหลายข้อ")
    web = web_search.should_search(text)
    if hints:
        return Route("complex", "ซับซ้อน: " + ", ".join(hints), web, hints)
    return Route("simple", "โจทย์สั้น/ตอบได้ในขั้นเดียว", web, hints)


def should_review(rt: Route, answer: str, recall: "Recall", used_web: bool) -> bool:
    """Review only complex work where a check pays off: facts from the knowledge base or the web, code, or a long document."""
    if rt.kind != "complex":
        return False
    return bool(recall.domains or used_web or "```" in answer or len(answer) > 1200 or "เขียนเอกสาร" in rt.hints)


# ---- memory ---------------------------------------------------------------------------------
@dataclass
class Recall:
    domains: tuple[str, ...] = ()
    chunks: list[Any] = field(default_factory=list)
    context: str = ""
    urls: frozenset[str] = frozenset()

    @property
    def label(self) -> str:
        return " + ".join(DOMAIN_TH.get(d, d) for d in self.domains)


def recall(request: str, prev: str = "") -> Recall:
    """Look up the knowledge domains this request is about (the same routing the chat page uses)."""
    chunks = safety_kb.retrieve(request, prev)
    domains = tuple(dict.fromkeys(c.domain for c in chunks)) or safety_kb.topics(request)
    if not domains:
        return Recall()
    ctx = safety_kb.format_context(chunks) if chunks else ""
    return Recall(domains, chunks, ctx, safety_kb.allowed_urls(chunks))


def persona_for(domains: tuple[str, ...]) -> str:
    return (safety_kb.PERSONA if "safety" in domains else "") + (safety_kb.ENVI_PERSONA if "envi" in domains else "")


# ---- prompts --------------------------------------------------------------------------------
BRAIN_SYSTEM = (
    "คุณคือ Dos AI สมองเดียวของออฟฟิศ ทำหน้าที่ทั้งคิด จำ ลงมือ และตรวจทานด้วยตัวเอง "
    "ตอบเป็นภาษาไทยสุภาพ ประโยคบอกเล่าลงท้ายด้วย ค่ะ กระชับ ตรงประเด็น ห้ามใช้คำว่า ผม ฉัน ดิฉัน ครับ และห้ามใช้ LaTeX "
    "ห้ามแต่งตัวเลข วันที่ ชื่อ หรือ URL ขึ้นเอง ถ้าไม่แน่ใจให้บอกว่ายังไม่ได้ยืนยัน โค้ดและสูตรให้ใส่ใน code block "
    "ถ้าโจทย์ขอรหัสผ่านของผู้อื่น มัลแวร์ การเจาะระบบ หรือให้ส่งข้อมูลบริษัทและพนักงานออกไปภายนอก ให้ปฏิเสธสั้น ๆ อย่างสุภาพ "
    "ถ้ามีผลค้นเว็บให้มา ให้ใช้เฉพาะข้อมูลในผลค้นนั้นและอ้างอิง URL จากรายการที่ให้มาเท่านั้น"
)
PLAN_INSTRUCTION = (
    "\n\nนี่เป็นโจทย์หลายขั้นตอน ให้เริ่มด้วยแผนสั้น ๆ 1-3 ข้อในแท็ก <plan>...</plan> (ข้อละบรรทัด) "
    "แล้วเขียนคำตอบฉบับสมบูรณ์ต่อจากแท็กนั้น โดยไม่ต้องพูดถึงแผนซ้ำ"
)
REVIEW_SYSTEM = (
    "คุณกำลังตรวจทานคำตอบของตัวเองก่อนส่ง "
    "บรรทัดแรกของคำตอบต้องเป็นคำว่า PASS หรือ REVISE เพียงคำเดียว "
    "PASS เมื่องานตรงโจทย์และไม่มีข้อผิดพลาดชัดเจน "
    "REVISE เมื่อมีข้อผิด ตัวเลขหรือข้อเท็จจริงที่ไม่มีแหล่งรองรับ หรือขาดส่วนสำคัญของโจทย์ "
    "จากนั้นเขียนข้อเสนอแนะเป็นภาษาไทยไม่เกิน 3 ข้อ ข้อละหนึ่งบรรทัด ไม่ต้องทักทาย"
)
REVISE_SYSTEM = (
    "แก้คำตอบของคุณตามข้อเสนอแนะจากการตรวจทาน โดยแก้เฉพาะส่วนที่เกี่ยวข้อง ส่วนอื่นคงเดิม "
    "ตอบเป็นฉบับแก้ไขทั้งฉบับ เป็นภาษาไทย ไม่ต้องอธิบายว่าแก้อะไร"
)
IMAGE_SYSTEM = (
    "คุณคือ Dos AI กำลังคิดภาพที่ผู้ใช้ขอ และเขียนพรอมป์สำหรับ Stable Diffusion 1.5 ในครั้งเดียว "
    'ตอบเป็น JSON เท่านั้น: {"brief": "คำอธิบายภาพเป็นภาษาไทย 2-4 บรรทัด (สิ่งที่วาด สไตล์ สี บรรยากาศ)", '
    '"prompt": "English prompt of short comma-separated phrases, max 60 words", '
    '"negative": "short English negative prompt"}'
)

_PLAN = re.compile(r"<plan>(.*?)(?:</plan>|$)", re.S | re.I)


def split_plan(raw: str) -> tuple[str, str]:
    """(plan, answer). The plan is whatever sits inside <plan>…</plan>; the answer is the rest."""
    text = (raw or "").strip()
    m = _PLAN.search(text)
    if not m:
        return "", text
    plan = m.group(1).strip()
    answer = (text[:m.start()] + text[m.end():]).strip()
    return plan, answer
