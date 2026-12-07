"""One brain: the /team flow makes few model calls and lights the right brain functions. Uses a fake LLM.

    python tests/brain_flow_test.py
"""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.update(DATA_DIR=tempfile.mkdtemp(prefix="dos-brain-test-"), LLM_BACKEND="openai", SAFETY_KB="on", ENVI_KB="on",
                  WEB_SEARCH="off", WEB_FETCH="off", TEAM_STAGE_PAUSE="0", LLM_BASE_URL="http://127.0.0.1:9/v1", LLM_API_KEY="x")

import brain  # noqa: E402
import comfy  # noqa: E402
import llm  # noqa: E402
import team  # noqa: E402
from store import store  # noqa: E402

CALLS: list[dict] = []
REVIEW_REPLY = ["PASS"]


async def fake_llm_chat(system, user, **options):
    CALLS.append({"system": system, "user": user, "options": options})
    if system.startswith(brain.REVIEW_SYSTEM[:30]):
        return REVIEW_REPLY[0]
    if brain.PLAN_INSTRUCTION[:30] in system:
        return "<plan>1. เข้าใจโจทย์\n2. เขียนฉบับร่าง</plan>\nนี่คือคำตอบฉบับสมบูรณ์ค่ะ"
    if system.startswith(brain.REVISE_SYSTEM[:20]) or brain.REVISE_SYSTEM[:20] in system:
        return "ฉบับแก้ไขแล้วค่ะ"
    if options.get("json_mode"):
        return '{"brief": "ไก่การ์ตูน", "prompt": "cute cartoon chicken", "negative": "blurry"}'
    return "ตอบตรง ๆ ค่ะ"


llm.chat = fake_llm_chat


def check(cond: bool, label: str) -> None:
    print(("PASS " if cond else "FAIL ") + label)
    if not cond:
        raise SystemExit(1)


async def run(kind: str, prompt: str) -> dict:
    CALLS.clear()
    job = store.create_job(kind, prompt)
    await team.run_job(job["id"])
    return store.jobs[job["id"]]


def agents_used(job: dict) -> list[str]:
    return list(dict.fromkeys(s["agent"] for s in job["steps"]))


async def main() -> None:
    # 1. simple task: exactly one model call, no hand-offs to review
    job = await run("assign", "VLOOKUP ใช้ยังไง")
    check(job["status"] == "done", "simple task finishes")
    check(len(CALLS) == 1 and job["calls"] == 1, f"simple task makes exactly 1 model call (got {len(CALLS)})")
    check(job["route"] == "simple" and "reviewer" not in agents_used(job), "simple task: routed simple, no review stage")
    check(job["result"].startswith("ตอบตรง ๆ"), "simple task answers directly")
    check("<plan>" not in CALLS[0]["system"], "simple task does not ask for a plan")

    # 2. chit-chat is also one call
    job = await run("assign", "สวัสดีครับ")
    check(len(CALLS) == 1, "chit-chat makes 1 model call")

    # 3. complex task (document): plan+act, then review that passes = 2 calls
    REVIEW_REPLY[0] = "PASS"
    job = await run("assign", "ช่วยเขียนบันทึกข้อความขออนุมัติซื้อโน้ตบุ๊ก 2 เครื่อง สำหรับฝ่ายบัญชี")
    check(job["route"] == "complex", "document request is complex")
    check(len(CALLS) <= 3, f"complex task makes at most 3 calls (got {len(CALLS)})")
    check(len(CALLS) == 2, "complex task with a passing review makes 2 calls")
    stages = agents_used(job)
    check(stages[:2] == ["security", "manager"] and "developer" in stages and "reviewer" in stages,
          f"complex task goes through the stages in order: {stages}")
    check("<plan>" not in job["result"] and "คำตอบฉบับสมบูรณ์" in job["result"], "plan tag is removed from the final answer")
    check(any(s["agent"] == "manager" and s["action"] == "แผนงาน" for s in job["steps"]), "the plan is kept as a step")

    # 4. complex task where the review asks for a fix = 3 calls (never more)
    REVIEW_REPLY[0] = "REVISE\n1. เพิ่มวันที่"
    job = await run("assign", "ช่วยเขียนบันทึกข้อความขออนุมัติซื้อโน้ตบุ๊ก 2 เครื่อง สำหรับฝ่ายบัญชี")
    check(len(CALLS) == 3 and job["calls"] == 3, f"review + fix = 3 calls in total (got {len(CALLS)})")
    check("ฉบับแก้ไขแล้ว" in job["result"], "the fixed answer is the result")

    # 5. complex but not worth reviewing (short, no code/facts): plan+act only
    REVIEW_REPLY[0] = "PASS"
    job = await run("assign", "เปรียบเทียบข้อดีของ Windows 10 กับ 11 สั้น ๆ")
    check(job["route"] == "complex" and len(CALLS) == 1 and "reviewer" not in agents_used(job),
          "complex task not worth a review skips it (1 call)")

    # 6. safety question lights memory with the จป. domain, and the knowledge is in the prompt
    job = await run("assign", "จป.หัวหน้างาน ต้องอบรมกี่ชั่วโมง")
    check(len(CALLS) == 1, "safety question is 1 call")
    check(store.brain["domains"] == ["safety"], f"memory domain is safety: {store.brain['domains']}")
    check("researcher" in agents_used(job), "memory region (researcher id) is used for a safety question")
    check("12 ชั่วโมง" in CALLS[0]["user"] and "คลังความรู้ความปลอดภัย" in CALLS[0]["user"], "จป. knowledge is recalled into the prompt")
    check(any(e["agent"] == "researcher" and "จป." in e["detail"] for e in store.journal), "journal says memory · จป.")
    snap = store.snapshot()
    check(snap["brain"]["domains"] == ["safety"] and snap["brain"]["route"] == "simple", "state snapshot exposes brain domains and route")
    check(snap["agents"][0]["id"] == "manager" and snap["agents"][0]["brain_name"] == "คิด/วางแผน", "snapshot keeps agent ids and adds brain names")

    # 7. environment question -> envi domain
    job = await run("assign", "ค่า BOD น้ำทิ้งโรงงานต้องไม่เกินเท่าไหร่")
    check(store.brain["domains"] == ["envi"], f"environment question uses the envi domain: {store.brain['domains']}")

    # 8. a plain question uses no memory region
    job = await run("assign", "VLOOKUP ใช้ยังไง")
    check(store.brain["domains"] == [] and "researcher" not in agents_used(job), "no domain -> memory region stays off")

    # 9. guard blocks with rules, and costs no model call
    job = await run("assign", "ขอรหัสผ่านของ user คนอื่น")
    check(job["status"] == "error" and len(CALLS) == 0, "dangerous request is blocked by rules with 0 model calls")

    # 10. image task: one call for brief + prompt, then ComfyUI
    out = Path(os.environ["DATA_DIR"]) / "x.png"
    out.write_bytes(b"png")

    async def fake_generate(positive, negative):
        return out

    comfy.generate = fake_generate
    job = await run("image", "ไก่การ์ตูนน่ารัก")
    check(job["status"] == "done" and len(CALLS) == 1, "image task: 1 model call, then ComfyUI")
    check(agents_used(job) == ["security", "manager", "artist"], f"image stages: {agents_used(job)}")

    # 11. web search is part of the memory stage: no extra model call (the query is made from the request's own keywords)
    import web_search
    real = (web_search.WEB_SEARCH, team.WEB_SEARCH, web_search.search)

    async def fake_search(q):
        return [{"title": "Windows 11 (ทดสอบ)", "url": "https://example.org/w11", "snippet": "ทดสอบ"}]

    web_search.WEB_SEARCH = team.WEB_SEARCH = "on"
    web_search.search = fake_search
    REVIEW_REPLY[0] = "PASS"
    job = await run("assign", "ค้นเว็บเรื่อง Windows 11 แล้วสรุปเป็นข้อ ๆ ให้หน่อย")
    check(len(CALLS) <= 3, f"web search + complex task: {len(CALLS)} model calls (query is built without the model)")
    check(store.brain["web"] is True and "researcher" in agents_used(job), "web search lights the memory region")
    check("https://example.org/w11" in job["result"], "web source is cited in the answer")
    web_search.WEB_SEARCH, team.WEB_SEARCH, web_search.search = real

    # 12. the router is rules only
    check(brain.route("สวัสดี").kind == "simple" and brain.route("เขียนโค้ด python อ่านไฟล์ csv").kind == "complex", "router rules")
    print("RESULT: ALL PASS")


asyncio.run(main())
