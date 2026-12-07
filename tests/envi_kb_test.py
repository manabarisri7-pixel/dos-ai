"""Checks the factory-environment (สิ่งแวดล้อม / Envi) knowledge base, its routing next to the safety KB,
the environment-law web search and the privacy screen / link guard, with a fake LLM.

    python tests/envi_kb_test.py
"""
from __future__ import annotations

import asyncio
import os
import re
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.update(DATA_DIR=tempfile.mkdtemp(prefix="dos-envi-test-"), LLM_BACKEND="openai", SAFETY_KB="on", ENVI_KB="on",
                  WEB_SEARCH="on", WEB_FETCH="off", LLM_BASE_URL="http://127.0.0.1:9/v1", LLM_API_KEY="x")

import chat_api  # noqa: E402
import safety_kb  # noqa: E402
import team  # noqa: E402
import web_search  # noqa: E402
from chat_store import chats  # noqa: E402

CAPTURED: list[dict] = []
OFFICIAL = "http://law.industry.go.th/laws/file/61272"  # effluent-standard announcement, cited in the knowledge
ENVI_HEAD = "คลังความรู้สิ่งแวดล้อมโรงงาน"
SAFETY_HEAD = "คลังความรู้ความปลอดภัยในการทำงาน"


async def fake_chat(agent, system, user, **options):
    if options.get("json_mode"):
        return "not json"
    CAPTURED.append({"system": system, "prompt": user})
    return f"ตามประกาศกระทรวงอุตสาหกรรม 2560 ดู {OFFICIAL} และ https://made-up.example.org/x ค่ะ"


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


def kb_files() -> list[Path]:
    return sorted((ROOT / "knowledge").glob("envi_th_*.md"))


async def run() -> None:
    # 0. the knowledge files themselves
    files = kb_files()
    total = sum(len(p.read_bytes()) for p in files)
    check(len(files) >= 3 and total > 40000, f"envi knowledge files: {len(files)} files, {total // 1000} KB")
    text = "\n".join(p.read_text(encoding="utf-8") for p in files)
    urls = [u.rstrip(".,;") for u in safety_kb._URL.findall(text)]
    check(urls and not any(re.search(r"\d{13}", u) for u in urls), "no URL with a 13-digit run (the app masks those as national IDs)")
    check(not any(re.search(r"[\u0E00-\u0E7F]", u) for u in urls), "every URL is followed by a space (no Thai text glued to a link)")
    check("(ยังไม่ยืนยัน)" in text and "แหล่ง:" in text, "unverified marks and source lines are present")
    n = safety_kb.load()
    envi_chunks = [c for c in safety_kb._CHUNKS if c.domain == "envi"]
    safety_chunks = [c for c in safety_kb._CHUNKS if c.domain == "safety"]
    check(len(envi_chunks) >= 25 and len(safety_chunks) >= 20, f"both domains loaded ({len(envi_chunks)} envi + {len(safety_chunks)} safety = {n} chunks)")
    check(all(c.source for c in envi_chunks), "every envi section has a แหล่ง: source line")
    for needle, label in (("พ.ศ. 2561", "NEQA 2561"), ("ผู้ควบคุม", "personnel"), ("กอ.1", "waste กอ.1"), ("รว.1", "รว.1-3"), ("PRTR", "PRTR"),
                          ("ISO 14001", "ISO 14001"), ("TGO", "TGO"), ("วัตถุอันตราย", "hazardous substances"), ("ฟอกย้อม", "dyeing"),
                          ("04 02 21", "textile waste code"), ("อากาศสะอาด", "clean air act"), ("ภูมิอากาศ", "climate act")):
        check(needle in text, f"envi knowledge covers {label}")

    # web spies: record what the law search sends
    web_calls: list[str] = []
    real_search, real_safety = web_search.search, web_search.search_safety
    sent: list[str] = []

    async def spy_search(q):
        sent.append(q)
        return [{"title": "ประกาศ (ทดสอบ)", "url": "https://www.diw.go.th/test-page", "snippet": "ทดสอบ"}]

    async def spy_safety(q, limit=6, topic=None):
        web_calls.append(f"SAFETY[{topic}]:{q}")
        return [{"title": "ประกาศ กรอ. (ทดสอบ)", "url": "https://www.diw.go.th/test-page", "snippet": "ทดสอบ"}]

    web_search.search = spy_search
    web_search.search_safety = spy_safety

    # 1. the three example environment questions get envi chunks (and not safety chunks)
    cap, reply = await ask("น้ำทิ้งโรงงาน BOD มาตรฐานเท่าไร")
    check(ENVI_HEAD in cap["prompt"] and "BOD ไม่เกิน 20" in cap["prompt"], "effluent question: envi chunk with the BOD limit")
    check(SAFETY_HEAD not in cap["prompt"], "effluent question: no safety chunk mixed in")
    check("ผู้ช่วยด้านสิ่งแวดล้อมโรงงาน" in cap["system"] and "ผู้ช่วยด้านความปลอดภัยในการทำงาน" in cap["system"], "both personas are in the system prompt")
    check(OFFICIAL in reply, "official envi KB link survives the link guard")
    check("made-up.example.org" not in reply, "made-up link is still removed")
    check(not web_calls, "plain standard question does not hit the web")

    cap, reply = await ask("กากอุตสาหกรรม ต้องขออนุญาตอะไร")
    check(ENVI_HEAD in cap["prompt"] and "กอ.1" in cap["prompt"] and "2566" in cap["prompt"], "industrial waste question: permit กอ.1 / 2566 announcement")
    check(SAFETY_HEAD not in cap["prompt"], "waste question: no safety chunk mixed in")

    cap, reply = await ask("EIA คืออะไร")
    check(ENVI_HEAD in cap["prompt"] and "EHIA" in cap["prompt"] and "IEE" in cap["prompt"], "EIA question: EIA/IEE/EHIA section")

    cap, reply = await ask("เศษผ้าต้องใช้รหัสกากอะไร")
    check("04 02 21" in cap["prompt"], "fabric scrap question: textile waste code")
    cap, reply = await ask("โรงงานตัดเย็บเสื้อผ้า คนงาน 100 คน เป็นโรงงานจำพวกไหน")
    check("จำพวก" in cap["prompt"] and "75 คน" in cap["prompt"], "garment factory class question: ลำดับ 28 / 75 workers")
    cap, reply = await ask("รว.1 รว.2 รว.3 ส่งเมื่อไหร่")
    check("1 กันยายน" in cap["prompt"] and "1 มีนาคม" in cap["prompt"], "รว. report deadlines")
    cap, reply = await ask("พ.ร.บ.โลกร้อน ประกาศใช้หรือยัง")
    check("ยังเป็นร่าง" in cap["prompt"], "climate act: status is draft")

    # 2. safety questions still get safety chunks (and no envi chunks)
    web_calls.clear()  # the climate-act status question above legitimately searched the web
    cap, reply = await ask("จป.หัวหน้างาน ต้องอบรมกี่ชั่วโมง")
    check(SAFETY_HEAD in cap["prompt"] and "12 ชั่วโมง" in cap["prompt"] and ENVI_HEAD not in cap["prompt"], "safety question still gets safety chunks only")
    check(not web_calls, "safety hours question does not hit the web")
    cap, reply = await ask("ทำงานในที่อับอากาศ ต้องมีใครบ้าง")
    check(SAFETY_HEAD in cap["prompt"] and ENVI_HEAD not in cap["prompt"], "confined-space question: safety only")

    # 3. IT / unrelated questions get nothing
    for q in ("ช่วยตั้งค่าความปลอดภัยของระบบ wifi ในออฟฟิศ", "ระบบ wifi", "environment variable ใน Windows ตั้งยังไง",
              "สูตร Excel VLOOKUP ใช้ยังไง", "ล้างฝุ่นในพัดลมเครื่องคอมพิวเตอร์ยังไง", "ช่วยเขียนอีเมลหาลูกค้า"):
        cap, reply = await ask(q)
        check(ENVI_HEAD not in cap["prompt"] and SAFETY_HEAD not in cap["prompt"], f"no knowledge for '{q}'")

    # 4. short follow-up borrows the previous environment question
    await ask("น้ำทิ้งโรงงานต้องวัดอะไรบ้าง")
    cap, reply = await ask("แล้ว สี ล่ะ")
    check("ADMI" in cap["prompt"], "short follow-up finds the colour (ADMI) limit")

    # 5. environment-law "what is new" questions: KB + environment-agency web search
    web_calls.clear()
    cap, reply = await ask("กฎหมายสิ่งแวดล้อมโรงงานใหม่ล่าสุด")
    check(any(c.startswith("SAFETY[envi]") for c in web_calls), "environment law question runs the web search with topic=envi")
    check(ENVI_HEAD in cap["prompt"] or "คลังความรู้" in cap["prompt"], "KB still injected for the law question")
    check("ผลค้น" in cap["prompt"] and "https://www.diw.go.th/test-page" in cap["prompt"] and "มีทั้งคลังความรู้ในระบบและผลค้นเว็บ" in cap["prompt"],
          "web results and the KB are combined in one prompt")
    web_calls.clear()
    cap, reply = await ask("กฎหมายความปลอดภัยใหม่ล่าสุด")
    check(any(c.startswith("SAFETY[None]") for c in web_calls) or any(c.startswith("SAFETY:") for c in web_calls), "safety law question keeps the safety web search")

    # 6. privacy screen unchanged for environment questions
    web_calls.clear()
    cap, reply = await ask("ค้นกฎหมายสิ่งแวดล้อมล่าสุดให้ somchai@example.com")
    check(not any("somchai" in c or "@" in c for c in web_calls), "email in an environment question never reaches the web")
    web_calls.clear()
    cap, reply = await ask("ประกาศสิ่งแวดล้อมใหม่ ของเครื่อง 192.168.1.20")
    check(not web_calls, "private IP in an environment question: nothing is sent to the web")

    # 7. ENVI_KB / SAFETY_KB are independent switches
    safety_kb.ENVI_KB = "off"
    cap, reply = await ask("น้ำทิ้งโรงงาน BOD มาตรฐานเท่าไร")
    check(ENVI_HEAD not in cap["prompt"] and "ผู้ช่วยด้านสิ่งแวดล้อมโรงงาน" not in cap["system"], "ENVI_KB=off: no envi chunk, no envi persona")
    cap, reply = await ask("จป.หัวหน้างาน ต้องอบรมกี่ชั่วโมง")
    check(SAFETY_HEAD in cap["prompt"] and "ผู้ช่วยด้านความปลอดภัยในการทำงาน" in cap["system"], "ENVI_KB=off: safety KB and persona unchanged")
    safety_kb.ENVI_KB = "on"
    safety_kb.SAFETY_KB = "off"
    cap, reply = await ask("จป.หัวหน้างาน ต้องอบรมกี่ชั่วโมง")
    check(SAFETY_HEAD not in cap["prompt"], "SAFETY_KB=off: safety question gets nothing")
    cap, reply = await ask("น้ำทิ้งโรงงาน BOD มาตรฐานเท่าไร")
    check(ENVI_HEAD in cap["prompt"] and "ผู้ช่วยด้านความปลอดภัยในการทำงาน" not in cap["system"], "SAFETY_KB=off: envi KB still works, no safety persona")
    safety_kb.SAFETY_KB = "on"

    # 8. the real search_safety picks the right government sites (through the same guard_query)
    web_search.search_safety = real_safety
    sent.clear()
    await real_safety("มาตรฐานน้ำทิ้งโรงงานล่าสุด", topic="envi")
    joined = " | ".join(sent)
    check(all(f"site:{h}" in joined for h in ("diw.go.th", "pcd.go.th", "onep.go.th")), "topic=envi searches diw.go.th, pcd.go.th and onep.go.th")
    check("site:labour.go.th" not in joined, "topic=envi does not search labour.go.th")
    sent.clear()
    await real_safety("กฎหมาย จป. ล่าสุด")
    check("site:labour.go.th" in " | ".join(sent) and "site:diw.go.th" not in " | ".join(sent), "default topic keeps the safety site set")
    sent.clear()
    await real_safety("ประกาศสิ่งแวดล้อม ส่งไปที่ somchai@example.com", topic="envi")
    check(not any("somchai" in q or "@" in q for q in sent), "search_safety still masks / blocks an email in the query")
    web_search.search = real_search

    # 9. trigger rules
    check(web_search.should_search("กฎหมายสิ่งแวดล้อมโรงงาน มีอะไรเปลี่ยนใหม่บ้าง"), "trigger: สิ่งแวดล้อม + เปลี่ยนใหม่")
    check(web_search.should_search("ประกาศกรมโรงงานล่าสุดเรื่องกากอุตสาหกรรม"), "trigger: กากอุตสาหกรรม + ล่าสุด")
    check(web_search.law_topic("พ.ร.บ.อากาศสะอาด ล่าสุด") == "envi", "law_topic: clean air act is an environment topic")
    check(web_search.law_topic("กฎหมาย จป. มีอะไรเปลี่ยนใหม่บ้าง") == "safety", "law_topic: จป. stays safety")
    check(not web_search.should_search("EIA คืออะไร"), "no trigger for a plain definition question")
    check(not web_search.should_search("น้ำทิ้งโรงงาน BOD มาตรฐานเท่าไร"), "no trigger for a plain standard question")
    check(not web_search.should_search("ช่วยเขียนอีเมลหาลูกค้า"), "no trigger for ordinary work")
    print("ALL PASS")


if __name__ == "__main__":
    asyncio.run(run())
