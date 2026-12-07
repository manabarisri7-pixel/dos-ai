"""Checks the workplace-safety knowledge base and the law web-search path with a fake LLM.

    python tests/safety_kb_test.py            (offline parts only)
    LIVE_WEB=1 python tests/safety_kb_test.py (also runs one real web search; needs internet)
"""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.update(DATA_DIR=tempfile.mkdtemp(prefix="dos-kb-test-"), LLM_BACKEND="openai", SAFETY_KB="on", WEB_SEARCH="on",
                  WEB_FETCH="off", LLM_BASE_URL="http://127.0.0.1:9/v1", LLM_API_KEY="x")

import chat_api  # noqa: E402
import safety_kb  # noqa: E402
import team  # noqa: E402
import web_search  # noqa: E402
from chat_store import chats  # noqa: E402

CAPTURED: list[dict] = []
OFFICIAL = "https://area5.labour.go.th/attachments/article/463/463-12.PDF"  # in the annual 12-hour section of the knowledge


async def fake_chat(agent, system, user, **options):
    if options.get("json_mode"):
        return "not json"  # the web-query step then falls back to the user's own words
    CAPTURED.append({"system": system, "prompt": user})
    return f"ตามกฎกระทรวง จป. 2565 ดู {OFFICIAL} และ https://made-up.example.org/x ค่ะ"


team._chat = fake_chat
USER = "tester"


async def ask(text: str) -> tuple[dict, str]:
    CAPTURED.clear()
    chats.add(USER, "manager", "user", text)
    await chat_api._dm_turn(USER, "manager")
    reply = chats.history(USER, "manager")[-1]["text"]
    return (CAPTURED[-1] if CAPTURED else {}), reply


def check(cond: bool, label: str) -> None:
    print(("PASS " if cond else "FAIL ") + label)
    if not cond:
        raise SystemExit(1)


async def run() -> None:
    check(safety_kb.load() >= 20, f"knowledge loaded ({len(safety_kb._CHUNKS)} chunks)")
    check(sum(len(p.read_text(encoding='utf-8').encode()) for p in (ROOT / "knowledge").glob("*.md")) > 30000, "knowledge is over 30 KB")

    # 1. hours question: KB chunk injected, no web search needed
    web_calls: list[str] = []
    real_search, real_safety = web_search.search, web_search.search_safety

    async def spy_search(q):
        web_calls.append(q); return await real_search(q)

    async def spy_safety(q, limit=6):
        web_calls.append("SAFETY:" + q)
        return [{"title": "ประกาศ กสร. (ทดสอบ)", "url": "https://osh.labour.go.th/test-page", "snippet": "ทดสอบ"}]

    web_search.search = spy_search
    web_search.search_safety = spy_safety
    cap, reply = await ask("จป.หัวหน้างาน ต้องอบรมกี่ชั่วโมง")
    check("คลังความรู้ความปลอดภัย" in cap["prompt"] and "12 ชั่วโมง" in cap["prompt"], "KB injected for 'จป.หัวหน้างาน ต้องอบรมกี่ชั่วโมง'")
    check("ผู้ช่วยด้านความปลอดภัยในการทำงาน" in cap["system"], "safety persona line is in the system prompt")
    check(OFFICIAL in reply, "official KB link survives the link guard")
    check("made-up.example.org" not in reply, "made-up link is still removed")
    check(not web_calls, "plain hours question does not hit the web")

    # 2. law / newest: KB + web (government-first search)
    web_calls.clear()
    cap, reply = await ask("กฎหมายความปลอดภัยใหม่ล่าสุด")
    check("ไทม์ไลน์" in cap["prompt"] and "2569" in cap["prompt"], "KB timeline injected for 'กฎหมายความปลอดภัยใหม่ล่าสุด'")
    check(any(c.startswith("SAFETY:") for c in web_calls), "law question runs the safety web search")
    check("ผลค้น" in cap["prompt"] and "https://osh.labour.go.th/test-page" in cap["prompt"] and "มีทั้งคลังความรู้ในระบบและผลค้นเว็บ" in cap["prompt"],
          "web results and the KB are combined in one prompt")

    # 3. privacy screen unchanged: personal data blocks the search
    web_calls.clear()
    cap, reply = await ask("ค้นกฎหมาย จป. ล่าสุดให้ somchai@example.com")
    check(not any("somchai" in c or "@" in c for c in web_calls), "email in the question never reaches the web (masked on save, screened again before search)")
    web_calls.clear()
    cap, reply = await ask("ประกาศความปลอดภัยใหม่ ที่ 192.168.1.20")
    check(not web_calls, "private IP in the question: nothing is sent to the web")

    # 4. IT question is not polluted by the safety KB
    cap, reply = await ask("ช่วยตั้งค่าความปลอดภัยของระบบ wifi ในออฟฟิศ")
    check("คลังความรู้ความปลอดภัย" not in cap["prompt"], "IT-security question gets no safety KB")
    cap, reply = await ask("สูตร Excel VLOOKUP ใช้ยังไง")
    check("คลังความรู้ความปลอดภัย" not in cap["prompt"], "unrelated question gets no safety KB")

    # 5. follow-up borrows the previous safety question
    await ask("จป.บริหาร ต้องอบรมกี่ชั่วโมง")
    cap, reply = await ask("แล้ว คปอ. ล่ะ")
    check("คปอ." in cap["prompt"] and "50 คน" in cap["prompt"], "short follow-up finds the คปอ. section")

    # 6. SAFETY_KB=off removes it
    safety_kb.SAFETY_KB = "off"
    cap, reply = await ask("จป.หัวหน้างาน ต้องอบรมกี่ชั่วโมง")
    check("คลังความรู้ความปลอดภัย" not in cap["prompt"], "SAFETY_KB=off: nothing injected")
    safety_kb.SAFETY_KB = "on"
    web_search.search, web_search.search_safety = real_search, real_safety

    # 7. trigger rules
    check(web_search.should_search("กฎหมาย จป. มีอะไรเปลี่ยนใหม่บ้าง"), "trigger: จป. + เปลี่ยนใหม่")
    check(web_search.should_search("ประกาศกระทรวงแรงงานล่าสุด"), "trigger: ประกาศ + ล่าสุด")
    check(not web_search.should_search("จป.หัวหน้างาน คืออะไร"), "no trigger for a plain definition question")
    check(not web_search.should_search("ช่วยเขียนอีเมลหาลูกค้า"), "no trigger for ordinary work")

    if os.environ.get("LIVE_WEB") == "1":
        results = await real_safety("กฎหมายความปลอดภัย จป. ล่าสุด ราชกิจจานุเบกษา")
        print("live web: source =", web_search.LAST_SOURCE, "| results =", len(results))
        for r in results[:6]:
            print("   ", ("GOV " if web_search._is_gov(r["url"]) else "    ") + r["url"][:100])
        check(len(results) >= 1, "live web search returned results")
    print("ALL PASS")


asyncio.run(run())
