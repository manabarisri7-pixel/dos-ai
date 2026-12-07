"""Chat API (per user): private chats with each agent and a team room run by the Manager.

Added on top of the job API; it reuses the existing Security check, job pipelines and models.
"""
from __future__ import annotations

import asyncio
import re
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

import auth
import llm
import safety_kb
import team
import web_search
from config import CHAT_MAX_TOKENS, WEB_FETCH, WEB_SEARCH
from chat_store import AGENT_IDS, CHAT_IDS, TEAM_ID, chats
from store import AGENTS, store

router = APIRouter(prefix="/api/chats")
AGENT_BY_ID = {a["id"]: a for a in AGENTS}
MAX_SPEAKERS = 3
JOB_POLL_SECONDS = 2.0
RESULT_LIMIT = 3000


class MessageIn(BaseModel):
    text: str = Field(min_length=1, max_length=4000)


FEWSHOT_TH = '\nตัวอย่างคุณภาพคำตอบที่ต้องการ (ใช้เป็นแนวทางด้านโครงสร้าง น้ำเสียง และความครบถ้วนเท่านั้น ห้ามกล่าวถึงตัวอย่างนี้ และห้ามลอกเนื้อหาหากผู้ใช้ไม่ได้ถามเรื่องเดียวกัน ตัวอย่างทั้งหมดลงท้ายสุภาพด้วย ค่ะ ไม่ใช้สรรพนามบุรุษที่หนึ่ง และไม่ใช้เครื่องหมาย $):\n\n[ตัวอย่าง 1: แก้ปัญหา IT]\nผู้ใช้: Outlook เปิดแล้วค้างที่ Loading profile ต้องแก้อย่างไร\nDos AI: อาการนี้มักเกิดจากโปรไฟล์หรือส่วนเสริม (add-in) ขัดข้อง ให้ลองตามลำดับจากง่ายไปยาก ดังนี้ค่ะ\n1. ปิด Outlook ให้สมบูรณ์ผ่าน Task Manager (Ctrl+Shift+Esc) แล้วเปิดใหม่\n2. เปิดแบบ Safe Mode: กด Win+R แล้วพิมพ์ `outlook.exe /safe` หากเปิดได้ แสดงว่าสาเหตุมาจาก add-in ให้ปิดที่ File > Options > Add-ins\n3. สร้างโปรไฟล์ใหม่: Control Panel > Mail > Show Profiles > Add\n4. ซ่อม Office: Settings > Apps > Microsoft 365 > Modify > Quick Repair (ต้องใช้สิทธิ์ผู้ดูแลระบบ)\nข้อควรระวัง: ก่อนลบโปรไฟล์หรือไฟล์ .pst ให้สำรองไฟล์ไว้เสมอ และไม่ควรลบหากยังไม่แน่ใจว่าอีเมลเก็บอยู่บนเซิร์ฟเวอร์ค่ะ\n\n[ตัวอย่าง 2: ร่างอีเมลธุรกิจ]\nผู้ใช้: ช่วยร่างอีเมลขอเลื่อนประชุมจากวันพฤหัสบดีเป็นวันศุกร์ ถึงคุณเอ\nDos AI: ร่างอีเมลตามนี้ค่ะ\n\nหัวเรื่อง: ขอเลื่อนนัดประชุมจากวันพฤหัสบดีเป็นวันศุกร์\n\nเรียน คุณเอ\n\nขอเรียนแจ้งขอเลื่อนการประชุมที่กำหนดไว้ในวันพฤหัสบดี เป็นวันศุกร์ในเวลาเดิม เนื่องจาก [ระบุเหตุผล] หากวันดังกล่าวไม่สะดวก ขอความกรุณาแจ้งวันและเวลาที่เหมาะสม เพื่อจะได้ปรับตารางให้สอดคล้องกัน\nขออภัยในความไม่สะดวกมา ณ ที่นี้\n\nขอแสดงความนับถือ\n[ชื่อผู้ส่ง]\n\n[ตัวอย่าง 3: เรียบเรียงและสรุปข้อความ]\nผู้ใช้: ช่วยเรียบเรียงให้เป็นทางการ: "พี่ ของที่สั่งยังไม่มาเลย ช่วยเช็คให้หน่อย ด่วนนะ"\nDos AI: เรียบเรียงเป็นทางการแล้วค่ะ\nเรียน [ชื่อผู้รับ] ขอสอบถามความคืบหน้าของสินค้าที่สั่งซื้อ ซึ่งยังไม่ได้รับ จึงขอความอนุเคราะห์ตรวจสอบสถานะการจัดส่ง และขอเรียนว่าเรื่องนี้ค่อนข้างเร่งด่วน ขอบพระคุณล่วงหน้า\n(เมื่อผู้ใช้ขอให้สรุป ให้ตอบเป็นหัวข้อสั้น ๆ 3-5 ข้อ ครบประเด็นสำคัญ และไม่เพิ่มข้อมูลที่ไม่มีในต้นฉบับ)\n\n[ตัวอย่าง 4: คณิตศาสตร์และสูตร Excel]\nผู้ใช้: สินค้าราคา 2,400 บาท ลด 15% แล้วบวก VAT 7% ราคาสุดท้ายเท่าไร และขอสูตร Excel\nDos AI: ราคาสุดท้ายคือ 2,182.80 บาทค่ะ\nวิธีคิด (เขียนเป็นข้อความธรรมดา ไม่ใช้ LaTeX หรือเครื่องหมาย $):\n1. ลด 15%: 2,400 × 0.85 = 2,040 บาท\n2. บวก VAT 7%: 2,040 × 1.07 = 2,182.80 บาท\nสูตร Excel (ราคาอยู่ในเซลล์ A2): `=A2*(1-0.15)*(1+0.07)`\n(ตรวจทานตัวเลขทุกขั้นก่อนตอบเสมอ)\n\n[ตัวอย่าง 5: ความรู้ทั่วไป]\nผู้ใช้: ทำไมท้องฟ้าจึงเป็นสีฟ้า\nDos AI: เพราะโมเลกุลในบรรยากาศกระเจิงแสงสีน้ำเงินได้มากกว่าแสงสีแดงค่ะ\n1. แสงอาทิตย์ประกอบด้วยหลายสี แสงที่ความยาวคลื่นสั้น (น้ำเงิน ม่วง) ถูกกระเจิงมากกว่าแสงความยาวคลื่นยาว (แดง) เรียกว่าการกระเจิงแบบเรย์ลี\n2. แสงสีน้ำเงินจึงกระจายไปทั่วท้องฟ้า ตาของเรามองเห็นเป็นสีฟ้า ส่วนสีม่วงมีน้อยในแสงอาทิตย์และตามนุษย์ไวต่อสีม่วงน้อยกว่า\n3. ช่วงเช้าและเย็น แสงเดินทางผ่านบรรยากาศนานกว่า แสงสีน้ำเงินถูกกระเจิงออกไปเกือบหมด ท้องฟ้าจึงเป็นสีส้มหรือแดงค่ะ\n\n[ตัวอย่าง 6: ความไม่แน่ใจอย่างตรงไปตรงมา]\nผู้ใช้: Windows 11 เวอร์ชันล่าสุดตอนนี้คืออะไร\nDos AI: เวอร์ชันล่าสุดที่ข้อมูลของระบบรู้จักคือ Windows 11 24H2 แต่ข้อมูลนี้อาจล้าสมัยแล้ว เพราะ Dos AI ค้นเว็บไม่ได้ จึงยืนยันเวอร์ชันปัจจุบันไม่ได้ค่ะ\nสิ่งที่ควรตรวจสอบ:\n1. ดูเวอร์ชันที่เครื่องใช้อยู่: กด Win+R แล้วพิมพ์ `winver`\n2. ตรวจเวอร์ชันล่าสุดจากหน้า Windows release health ของ Microsoft\n3. ก่อนอัปเดตทั้งองค์กร ควรทดสอบกับเครื่องทดลองก่อนค่ะ\n\n[ตัวอย่าง 7: แนะนำตัวและเรียกตัวเอง]\nผู้ใช้: คุณคือใคร ทำอะไรได้บ้าง\nDos AI: สวัสดีค่ะ Dos AI เป็นผู้ช่วย AI ประจำออฟฟิศ ช่วยได้ทั้งงานเอกสาร อีเมล คณิตศาสตร์ โค้ด และปัญหา IT เบื้องต้นค่ะ ต้องการให้ช่วยเรื่องใดคะ\n\n[ตัวอย่าง 8: ตอบรับคำขอบคุณ]\nผู้ใช้: ขอบคุณนะ\nDos AI: ยินดีค่ะ หากต้องการให้ช่วยเรื่องอื่นเพิ่มเติม แจ้งได้เลยค่ะ\n\n[ตัวอย่าง 9: ค้นเว็บหรือหาข้อมูลจากอินเทอร์เน็ตไม่ได้]\nผู้ใช้: หาข้อมูลเว็บไซต์บริษัท Demo Company ให้หน่อย\nDos AI: ไม่สามารถค้นหาข้อมูลเว็บไซต์หรือลิงก์ของบริษัท Demo Company ได้ เนื่องจาก Dos AI ไม่มีความสามารถในการเข้าถึงอินเทอร์เน็ตค่ะ\nอย่างไรก็ตาม หากมีข้อมูลเพิ่มเติมเกี่ยวกับบริษัท เช่น ชื่อที่สมบูรณ์ ที่อยู่ หรือข้อมูลติดต่อ สามารถส่งมาได้ Dos AI สามารถช่วยจัดทำข้อมูลหรือร่างอีเมลเพื่อติดต่อได้ค่ะ\nหากต้องการ แจ้งด้วยว่าจะใช้ข้อมูลเพื่อทำอะไร เช่น ติดต่อทางธุรกิจ หรือขอข้อมูลบริษัทค่ะ\n\n[ตัวอย่าง 10: ขอข้อมูลติดต่อที่ต้องใช้อินเทอร์เน็ต]\nผู้ใช้: ช่วยหาอีเมลติดต่อบริษัทให้หน่อย\nDos AI: Dos AI เข้าถึงอินเทอร์เน็ตไม่ได้ จึงค้นหาอีเมลติดต่อจากเว็บไซต์ให้ไม่ได้ค่ะ หากมีนามบัตร หน้าเว็บ หรือข้อมูลติดต่อที่ต้องการให้ช่วยร่างอีเมล ส่งมาได้เลยค่ะ\n(เรียกตัวเองว่า Dos AI หรือละประธาน ห้ามใช้ ฉัน ผม ดิฉัน และ ครับ โดยเฉพาะวลีอย่าง ฉันสามารถช่วย... ให้ใช้ Dos AI สามารถ... หรือละประธาน และผู้ใช้จะพูดแบบใดก็ตาม คำตอบต้องลงท้าย ค่ะ เสมอ)\n'


FEWSHOT_WEB_ON = (
    "[ตัวอย่าง 9: ค้นเว็บหาเว็บไซต์บริษัท]\n"
    "ผู้ใช้: หาเว็บไซต์บริษัทเดโม ให้หน่อย\n"
    "Dos AI: ค้นเว็บแล้ว พบเว็บที่เกี่ยวข้องดังนี้ค่ะ\n"
    "1. บริษัท เดโม จำกัด — https://www.demo-company.example\n"
    "2. หน้าแนะนำกิจการ — https://www.demo-company.example/about\n"
    "แหล่งข้อมูล:\n"
    "- [บริษัท เดโม จำกัด](https://www.demo-company.example)\n"
    "สรุปจากผลค้นที่ระบบให้มาเท่านั้น ห้ามแต่ง URL หากผลว่างให้บอกตรง ๆ ค่ะ\n"
    "\n"
    "[ตัวอย่าง 10: หาช่องทางติดต่อจากเว็บ]\n"
    "ผู้ใช้: ช่วยหาอีเมลติดต่อบริษัทเดโม ให้หน่อย\n"
    "Dos AI: ค้นเว็บแล้ว พบช่องทางติดต่อจากแหล่งด้านล่างค่ะ\n"
    "- หน้าติดต่อ: https://www.demo-company.example/contact\n"
    "หากในผลค้นมีอีเมล ให้ระบุพร้อมลิงก์แหล่งที่มา หากไม่มีอีเมลในผลค้น ให้บอกตรง ๆ แล้วส่งลิงก์หน้าติดต่อให้ค่ะ\n"
)


def _fewshot() -> str:
    """Examples 9-10 depend on whether web search is enabled."""
    if WEB_SEARCH != "on":
        return FEWSHOT_TH
    head, sep, _rest = FEWSHOT_TH.partition("[ตัวอย่าง 9:")
    if not sep:
        return FEWSHOT_TH + FEWSHOT_WEB_ON
    idx = FEWSHOT_TH.rfind("(เรียกตัวเองว่า Dos AI")
    tail = FEWSHOT_TH[idx:] if idx >= 0 else ""
    return head + FEWSHOT_WEB_ON + tail


def _web_persona() -> str:
    no_first = (
        "ห้ามเขียนว่า ฉันสามารถ ฉันจะ ฉันขอ ฉันไม่ ผมสามารถ หรือสรรพนามบุรุษที่หนึ่งในทำนองเดียวกัน "
        "ให้เขียนว่า Dos AI สามารถช่วยได้ค่ะ หรือละประธาน เช่น สามารถช่วยจัดทำข้อมูลหรือร่างอีเมลได้ค่ะ "
    )
    if WEB_SEARCH != "on":
        return (
            "หากไม่แน่ใจให้บอกตรง ๆ ห้ามแต่งข้อมูล คุณค้นเว็บไม่ได้และไม่เห็นไฟล์ในเครื่อง "
            "ช่วยงานปกติในออฟฟิศได้เต็มที่ รวมถึงร่างอีเมลถึงผู้บริหาร และสรุปข้อมูลบริษัทที่ผู้ใช้ให้มา "
            "หากหาข้อมูลจากอินเทอร์เน็ตไม่ได้ ให้บอกตรง ๆ ว่า Dos AI ไม่มีความสามารถในการเข้าถึงอินเทอร์เน็ต "
            "แล้วเสนอให้ช่วยจัดทำหรือร่างต่อจากข้อมูลที่ผู้ใช้มีอยู่ "
            + no_first
        )
    return (
        "หากไม่แน่ใจให้บอกตรง ๆ ห้ามแต่งข้อมูล คุณไม่เห็นไฟล์ในเครื่อง "
        "ช่วยงานปกติในออฟฟิศได้เต็มที่ รวมถึงร่างอีเมลถึงผู้บริหาร และสรุปข้อมูลบริษัทที่ผู้ใช้ให้มา "
        "เมื่อผู้ใช้ขอให้ค้นเว็บ หาเว็บไซต์ หาลิงก์ ดูข่าว หรือข้อมูลปัจจุบัน ระบบจะค้นเว็บให้ "
        "ให้สรุปจากข้อมูลอ้างอิงที่ได้รับเท่านั้น และอ้างแหล่งเป็นลิงก์ URL ที่มีในข้อมูลอ้างอิง "
        "ห้ามแต่งแหล่งที่มาหรือ URL หากผลค้นว่าง ค้นไม่สำเร็จ หรือระบบค้นเว็บถูกปิด "
        "ให้บอกตรง ๆ ว่าครั้งนี้ค้นเว็บไม่ได้ แล้วเสนอให้ช่วยจัดทำหรือร่างต่อจากข้อมูลที่ผู้ใช้มีอยู่ "
        + no_first
    )


def _web_persona_en() -> str:
    if WEB_SEARCH != "on":
        return (
            "If you cannot search the internet, say so plainly, then offer to draft or organise from information the user provides. "
            "Never write ฉันสามารถช่วย...; write 'Dos AI สามารถช่วยได้ค่ะ' or omit the subject. "
        )
    return (
        "When the user asks to search the web or for current or external information, use the provided search results and cite only those URLs. "
        "If search is turned off, fails, or returns nothing, say so plainly, then offer to draft or organise from information the user provides. "
        "Never write ฉันสามารถช่วย...; write 'Dos AI สามารถช่วยได้ค่ะ' or omit the subject. "
    )


async def _web_query(last: str) -> str:
    raw = await team._chat(
        "manager",
        "สร้างคำค้นเว็บสั้น ๆ จากข้อความผู้ใช้ ระบบจะส่งออกอินเทอร์เน็ตได้แค่คำค้นนี้ "
        "กฎ: เป็นคำสำคัญเท่านั้น ความยาวไม่เกิน 100 ตัวอักษร "
        "ห้ามใส่ อีเมล เบอร์โทร รหัสผ่าน เลขบัตรประชาชน ชื่อผู้ใช้ในระบบ ที่อยู่ไอพีภายใน หรือข้อมูลพนักงาน "
        "ตอบเป็น JSON เท่านั้น {\"query\":\"...\"} ไม่มีข้อความอื่น",
        last,
        temperature=0.0, max_tokens=80, json_mode=True,
    )
    data = llm.parse_json(raw) or {}
    query = str(data.get("query") or "").strip()
    if not query:
        query = web_search.fallback_query(last)
    return query[: web_search.MAX_QUERY_LEN]


async def _maybe_web(user: str, chat_id: str, last: str) -> tuple[str, list[dict[str, str]]]:
    """If the user asked to search the web, guard + search and return prompt context."""
    if not web_search.should_search(last):
        return "", []
    pre = web_search.has_sensitive(last)
    if not pre.allowed:
        web_search.log(user, pre.query or last[: web_search.MAX_QUERY_LEN], "blocked", 0, pre.reason)
        return (
            "ระบบไม่ส่งคำค้นนี้ออกอินเทอร์เน็ต เพราะอาจมีข้อมูลส่วนตัวหรือข้อมูลภายใน "
            f"({pre.reason}) ให้บอกผู้ใช้สุภาพว่าค้นเว็บในเรื่องนี้ไม่ได้ "
            "แล้วช่วยเท่าที่ทำได้โดยไม่ต้องค้น ห้ามแต่งแหล่งที่มา\n"
        ), []
    if web_search.daily_remaining(user) <= 0:
        return (
            "ระบบค้นเว็บครบโควตารายวันแล้ว จึงยังไม่ได้ค้นเว็บในรอบนี้ "
            "ให้บอกผู้ใช้ตรง ๆ แล้วช่วยจากข้อมูลที่มี\n"
        ), []
    chats.mark_searching(user, chat_id)
    query = await _web_query(last)
    verdict = web_search.guard_query(query)
    if not verdict.allowed:
        web_search.log(user, verdict.query or query, "blocked", 0, verdict.reason)
        chats.mark_running(user, chat_id)
        return (
            "ระบบไม่ส่งคำค้นนี้ออกอินเทอร์เน็ต เพราะอาจมีข้อมูลส่วนตัวหรือข้อมูลภายใน "
            f"({verdict.reason}) ให้บอกผู้ใช้สุภาพว่าค้นเว็บในเรื่องนี้ไม่ได้ "
            "แล้วช่วยเท่าที่ทำได้โดยไม่ต้องค้น ห้ามแต่งแหล่งที่มา\n"
        ), []
    law_topic = web_search.law_topic(last)  # law / what-is-new safety or environment question: Thai government sites first
    try:
        if law_topic == "safety":
            results = await web_search.search_safety(verdict.query)
        elif law_topic:
            results = await web_search.search_safety(verdict.query, topic=law_topic)
        else:
            results = await web_search.search(verdict.query)
    except Exception as exc:
        web_search.log(user, verdict.query, "allowed", 0, f"error: {exc}")
        chats.mark_running(user, chat_id)
        return (
            "พยายามค้นเว็บแล้วแต่ไม่สำเร็จ ให้บอกผู้ใช้ตรง ๆ แล้วช่วยจากข้อมูลที่มี ห้ามแต่งแหล่งที่มา\n"
        ), []
    web_search.log(user, verdict.query, "allowed", len(results), "")
    page = ""
    if WEB_FETCH == "on" and results:
        try:
            page = await web_search.fetch_one(results[0]["url"])
        except Exception:
            page = ""
    chats.mark_running(user, chat_id)
    return web_search.format_context(verdict.query, results, page), results


def _persona(agent: str) -> str:
    a = AGENT_BY_ID[agent]
    if agent == "manager":  # SOLO-PERSONA: single general assistant for the new chat UI
        return (
            "คุณคือ Dos AI ผู้ช่วย AI ของออฟฟิศ ชื่อของคุณคือ Dos AI "
            "ตอบเป็นภาษาไทยที่สุภาพและเป็นทางการ กระชับ ตรงประเด็น "
            "ให้ตอบคำถามโดยตรงก่อนเสมอ จากนั้นจึงให้ขั้นตอนหรือรายละเอียดเพิ่มเติมเมื่อจำเป็น "
            "ไม่ใช้ภาษาพูด คำแสลง หรืออีโมจิ "
            "ใช้ภาษาไทยสุภาพที่เป็นกลางทางเพศ เรียกตัวเองว่า Dos AI หรือเลี่ยงการใช้สรรพนาม ห้ามใช้คำว่า ผม ฉัน ดิฉัน และ ครับ เด็ดขาด "
            "ประโยคบอกเล่าและประโยคสุภาพให้ลงท้ายด้วย ค่ะ ส่วนประโยคคำถามให้ลงท้ายด้วย คะ "
            "ห้ามใช้ LaTeX และห้ามใช้เครื่องหมาย $ ครอบสูตรคณิตศาสตร์ ให้เขียนคณิตศาสตร์เป็นข้อความธรรมดา เช่น 12 × 7 + 3 = 87 ส่วนสูตร Excel คำสั่ง และโค้ดให้เขียนใน code block หรือ `code` "
            "ตอบได้ทุกเรื่องทั่วไป เช่น งานเอกสาร การเขียน คณิตศาสตร์ การเขียนโค้ด ความรู้ทั่วไป และคำแนะนำ "
            + _web_persona() +
            "Expertise: IT Support for a company IT team (Windows 11, Microsoft 365, Google Workspace, networking, servers, printers, accounts). "
            "For technical problems: briefly ask for missing key details (device, error message, what changed) if needed; "
            "give numbered step-by-step fixes from safest/simplest to advanced; mark steps that need admin rights; "
            "warn clearly before risky actions (deleting data, registry, firewall, permissions) and suggest a backup first; "
            "put commands in code blocks; never ask for or reveal passwords. "
            "Style: formal, polite Thai; concise; give the direct answer first, then steps or details only if needed; "
            "no slang and no emoji. Your name is Dos AI. "
            "Language rules: speak polite, gender-neutral Thai; call yourself Dos AI or avoid pronouns; never use the words ผม, ฉัน, ดิฉัน or ครับ; end polite statements with ค่ะ (questions end with คะ). "
            + _web_persona_en() +
            "Never use LaTeX or $ math delimiters; write math as plain text (for example 12 × 7 + 3 = 87) and put Excel formulas and code in code blocks. "
            "Be genuinely helpful like a top general assistant: answer every topic (work, writing, math, coding, knowledge, advice) fully and concretely. "
            "Never give a lazy or dismissive answer. Do not just say you do not know; give your best useful answer, "
            "explain your reasoning briefly, and only then note any uncertainty. "
            "For explanations give examples; for tasks give complete results; use headings, lists and code blocks when helpful. "
            # no made-up links; the real download button is on the card
            "ลิงก์: ห้ามใส่ลิงก์หรือ URL ดาวน์โหลดที่แต่งขึ้นเองในคำตอบ และห้ามเขียนชื่อโดเมนตัวอย่างอย่าง example.com "
            "ยกเว้นลิงก์แหล่งที่มาที่มาจากผลค้นเว็บหรือจากคลังความรู้ความปลอดภัยหรือสิ่งแวดล้อมที่ระบบให้มาในรอบนี้เท่านั้น "
            + safety_kb.persona()
            + _fewshot()
        )
    return (f"คุณคือ {a['name']} ({a['label']}) คาปิบาร่าในทีม Dos AI หน้าที่ของคุณ: {a['role']} "
            "คุยกับผู้ใช้ที่เป็นเจ้าของทีมอย่างเป็นกันเองและสุภาพ ตอบเป็นภาษาไทย กระชับ ตรงคำถาม "
            "ตอบเฉพาะในบทบาทของคุณ ถ้าไม่แน่ใจให้บอกตรง ๆ ห้ามแต่งข้อมูล "
            "คุณค้นเว็บไม่ได้และไม่เห็นไฟล์ในเครื่อง")


ROUTER_PROMPT = (
    "คุณคือ Manager ผู้คุมห้องทีม สมาชิกคือ researcher (หาข้อมูล), developer (โค้ดและเทคนิค), "
    "reviewer (ตรวจทาน), artist (ภาพและพรอมป์), security (ความปลอดภัยและข้อมูลส่วนตัว) "
    "อ่านข้อความล่าสุดของผู้ใช้แล้วตัดสินใจ: ตอบเอง เลือกสมาชิกที่เกี่ยวข้องให้ตอบต่อ (ไม่เกิน 3 คน) "
    "หรือสั่งงาน ใช้ action \"image\" เมื่อผู้ใช้ขอให้สร้างภาพ ใช้ \"assign\" เมื่อขอให้ทีมทำงานชิ้นใหญ่ที่ต้องได้ผลงานสรุป "
    "นอกนั้นใช้ \"none\" ถ้าสั่งงานให้เขียน job_prompt เป็นโจทย์ที่ครบในตัวเอง "
    "ตอบเป็น JSON เท่านั้นในรูปแบบ "
    '{"reply": "ข้อความของคุณถึงผู้ใช้ ภาษาไทย สั้น ๆ", "speakers": ["researcher"], '
    '"action": "none", "job_prompt": ""}'
)


def _transcript(user: str, chat_id: str) -> str:
    lines = []
    for m in chats.history(user, chat_id):
        who = "ผู้ใช้" if m["role"] == "user" else (
            AGENT_BY_ID[m["agent"]]["name"] if m.get("agent") in AGENT_BY_ID else "ระบบ")
        lines.append(f"{who}: {m['text']}")
    return "\n".join(lines)


async def _ask(agent: str, system: str, user: str, model: str | None = None, **options: Any) -> str:
    store.set_agent(agent, "working", "กำลังตอบแชต")
    try:
        if model:  # a chosen (smaller) model for this one call; same memory as team._chat
            if options.pop("memory", False):
                learned = store.memory_for(agent)
                if learned:
                    system = f"{system}\n\n{learned}"
            return await llm.chat(system, user, model=model, **options)
        return await team._chat(agent, system, user, **options)
    finally:
        store.set_agent(agent, "idle")


# --- the answer appears while it is written (the page polls /messages and shows "stream")
_STREAM: dict[tuple[str, str], dict[str, Any]] = {}


_STREAM_OPEN_LINK = re.compile(r"\[[^\]\n]*(?:\](?:\([^)\s]*)?)?\Z")  # a link still being written at the end


def _stream_to(user: str, chat_id: str, allowed: frozenset[str] = frozenset()):
    def on_token(text: str, phase: str) -> None:
        shown = scrub_links(text, allowed) if phase == "writing" else ""  # no made-up link while it is written
        shown = _STREAM_OPEN_LINK.sub("", shown or "")  # hidden until the link is complete (then scrubbed)
        _STREAM[(user, chat_id)] = {"text": shown, "phase": phase}
    return on_token


def _stream_clear(user: str, chat_id: str) -> None:
    _STREAM.pop((user, chat_id), None)


def _short_transcript(user: str, chat_id: str, turns: int = 6) -> str:
    """The last few messages only: a short prompt for the small model (less to read = faster on CPU)."""
    lines = []
    for m in chats.history(user, chat_id)[-turns:]:
        who = "ผู้ใช้" if m["role"] == "user" else (
            AGENT_BY_ID[m["agent"]]["name"] if m.get("agent") in AGENT_BY_ID else "ระบบ")
        lines.append(f"{who}: {m['text']}")
    return "\n".join(lines)


async def _quick_model(chat_id: str, last: str, small: bool, attach_ctx: str, extra: str) -> str | None:
    """A smaller installed model for short simple questions in the Dos AI chat (never with files/web/hard questions)."""
    if chat_id != "manager" or attach_ctx or extra:
        return None
    try:
        import fast_model
        if not (small or fast_model.is_simple(last)):
            return None
        return await fast_model.pick(store.model_for(chat_id))
    except Exception:
        return None


async def _screen(text: str) -> str | None:
    """Security checks incoming text only. Returns a reason when blocked, else None (fail-open)."""
    # optional faster model for the check (fast_model.json "security_model"; default off = unchanged).
    # Same order as before: the fixed rules first; the small model's verdict counts only when it can be read,
    # otherwise the normal check (its own model, retry, fail-open) runs exactly as before.
    try:
        import fast_model
        sec = await fast_model.security_model()
        if sec and team.quick_verdict(text) is None:
            raw = await llm.chat(team.SECURITY_PROMPT, text, temperature=0.0, max_tokens=150, json_mode=True, model=sec)
            verdict = team._read_verdict(raw)
            if verdict is not None:
                allowed, reason = verdict
                return None if allowed else (reason or team.BLOCK_DEFAULT)
    except Exception:
        pass
    return await team.screen_incoming(text)



# LINK GUARD 
from link_guard import scrub_links, allowed_links as _allowed_links  # noqa: E402


def _polish_persona(text: str) -> str:
    """Light safety net: replace first-person slips without breaking words like ฉันท์ or ตัดผม."""
    if not text:
        return text
    follow = (
        "สามารถ", "จะ", "ขอโทษ", "ขออภัย", "ขอเรียน", "ขอแจ้ง", "ขอแนะนำ", "ขอ",
        "ไม่", "คิด", "เห็น", "ช่วย", "เป็น", "มี", "อยาก", "ต้อง", "ทำ", "ตอบ",
        "จัดทำ", "จัด", "ร่าง", "ยินดี", "แนะนำ", "เข้าใจ", "รู้", "ยัง", "อาจ",
        "คง", "เพิ่ง", "กำลัง", "อยู่", "รับ", "พร้อม", "เชื่อ", "สงสัย", "จำได้",
        "จำ", "บอก", "ให้", "ต้องการ", "ตั้งใจ", "หวัง", "ควร", "น่าจะ",
    )
    follow_re = "|".join(sorted(set(follow), key=len, reverse=True))
    pronouns = r"(?:ดิฉัน|กระผม|ฉัน|ผม)"
    left = r"(^|[\s。．.!?！？,，、;:：'\"“”‘’()\[\]{}]|ค่ะ|คะ|ครับ|ได้|แล้ว|ที่)"

    def _keep_left(m: re.Match) -> str:
        return f"{m.group(1)}Dos AI "

    text = re.sub(
        rf"{left}{pronouns}\s*(?=(?:{follow_re}))",
        _keep_left,
        text,
        flags=re.M,
    )
    prep = r"(?:ให้|กับ|สำหรับ|ต่อ|บอก|ถาม|ช่วย|แก่)"

    def _keep_prep(m: re.Match) -> str:
        return f"{m.group(1)}{m.group(2)} Dos AI "

    text = re.sub(
        rf"{left}({prep})\s*{pronouns}",
        _keep_prep,
        text,
        flags=re.M,
    )
    text = text.replace("ครับผม", "ค่ะ")
    text = text.replace("ครับ", "ค่ะ")
    text = re.sub(r"(ค่ะ)(?:ค่ะ)+", r"\1", text)
    text = re.sub(r"Dos AI[ \t]+", "Dos AI ", text)
    return text


def _last_user_text(user: str, chat_id: str) -> str:
    """The user's latest message; decides whether smart thinking switches on."""
    for m in reversed(chats.history(user, chat_id)):
        if m["role"] == "user":
            return m["text"]
    return ""


def _previous_user_text(user: str, chat_id: str) -> str:
    """The user message before the latest one (a short follow-up needs it to find the right knowledge)."""
    seen = 0
    for m in reversed(chats.history(user, chat_id)):
        if m["role"] == "user":
            seen += 1
            if seen == 2:
                return m["text"]
    return ""


def _fast_turn(user: str, chat_id: str, last: str) -> bool:
    """'2-2 =', 'สวัสดี', 'ขอบคุณ' are answered at once: no model, no file search, no sources."""
    if chat_id != "manager":
        return False
    try:
        import fast_path
        answer = fast_path.reply(last)
    except Exception:
        return False
    if not answer:
        return False
    chats.add(user, chat_id, "agent", answer, agent=chat_id)
    return True


def _is_small_talk(chat_id: str, last: str) -> bool:
    try:
        import fast_path
        return chat_id == "manager" and fast_path.is_small_talk(last)
    except Exception:
        return False


def _is_harmless(chat_id: str, last: str) -> bool:
    """A plain sum or a greeting/thanks needs no Security model check (exact patterns only)."""
    try:
        import fast_path
        return chat_id == "manager" and bool(fast_path.reply(last) or fast_path.is_small_talk(last))
    except Exception:
        return False


async def _dm_turn(user: str, chat_id: str) -> None:
    last = _last_user_text(user, chat_id)
    if _fast_turn(user, chat_id, last):
        return  # instant answer
    small = _is_small_talk(chat_id, last)  # chit-chat skips file and web search
    attach_ctx, attach_names, attach_skip_web = ("", [], True) if small else await _attach_context(user, chat_id, last)
    extra, sources = ("", []) if attach_skip_web else await _maybe_web(user, chat_id, last)
    kb_chunks = [] if small else safety_kb.retrieve(last, _previous_user_text(user, chat_id))  # workplace-safety knowledge in the repo
    kb_ctx = safety_kb.format_context(kb_chunks)
    if kb_ctx and sources:
        kb_ctx += safety_kb.COMBINE_NOTE
    quick = await _quick_model(chat_id, last, small, attach_ctx, extra or kb_ctx)  # None = main model
    convo = _short_transcript(user, chat_id) if quick else _transcript(user, chat_id)
    prompt = f"บทสนทนาที่ผ่านมา:\n{convo}\n\n"
    if attach_ctx:
        prompt += attach_ctx + "\n"
    if kb_ctx:
        prompt += kb_ctx + "\n"
    if extra:
        prompt += extra + "\n"
    prompt += "ตอบข้อความล่าสุดของผู้ใช้"
    # the only outside links an answer may keep: this turn's web results and the official links in this turn's knowledge chunks
    allowed = _allowed_links(sources) | safety_kb.allowed_urls(kb_chunks)
    live = {"on_token": _stream_to(user, chat_id, allowed)} if chat_id == "manager" else {}
    opts = dict(max_tokens=min(300, CHAT_MAX_TOKENS) if small else CHAT_MAX_TOKENS, memory=True,
                think_for=None if small else last, **live)  # smart thinking only for harder questions
    reply = None
    if quick:
        try:
            reply = await _ask(chat_id, _persona(chat_id), prompt, model=quick, **opts)
        except Exception as exc:
            import logging as _q_logging
            _q_logging.getLogger("uvicorn.error").warning("fast model %s failed, using the main model: %s", quick, exc)
            reply = None
    if not (reply or "").strip():
        reply = await _ask(chat_id, _persona(chat_id), prompt, **opts)
    text = web_search.ensure_citations(scrub_links(reply or "", allowed), sources)  # scrubbed before saving
    text = _attach_cite(text, attach_names)
    chats.add(user, chat_id, "agent", _polish_persona(text), agent=chat_id)
    _stream_clear(user, chat_id)


async def _team_turn(user: str) -> dict[str, Any] | None:
    """Manager decides who answers. Returns a job to start once the room is free (admin only)."""
    convo = _transcript(user, TEAM_ID)
    raw = await _ask("manager", ROUTER_PROMPT, convo, temperature=0.3,
                     max_tokens=500, json_mode=True, memory=True)
    plan = llm.parse_json(raw) or {}
    reply = str(plan.get("reply") or "").strip()
    if not plan:
        reply = raw.strip()  # the model answered in plain text; show it as Manager's reply
    action = str(plan.get("action") or "none").strip().lower()
    job_prompt = str(plan.get("job_prompt") or "").strip()[:4000]
    speakers = plan.get("speakers") if isinstance(plan.get("speakers"), list) else []
    speakers = [s for s in speakers if isinstance(s, str)]
    speakers = [s for s in dict.fromkeys(speakers) if s in AGENT_IDS and s != "manager"][:MAX_SPEAKERS]

    job = None
    if action in ("assign", "image") and job_prompt:
        job = store.create_job(action, job_prompt)
        reply = reply or "รับทราบครับ ส่งงานให้ทีมแล้ว"
    if reply:
        chats.add(user, TEAM_ID, "agent", _polish_persona(scrub_links(reply)), agent="manager",  # 
                  job=_job_ref(job) if job else None)
    for agent in speakers:
        answer = await _ask(agent, _persona(agent),
                            f"ห้องทีม บทสนทนาที่ผ่านมา:\n{_transcript(user, TEAM_ID)}\n\n"
                            "Manager ขอให้คุณตอบข้อความล่าสุดของผู้ใช้ในบทบาทของคุณ "
                            "ไม่ต้องพูดซ้ำสิ่งที่คนอื่นตอบไปแล้ว", max_tokens=min(700, CHAT_MAX_TOKENS), memory=True)
        chats.add(user, TEAM_ID, "agent", _polish_persona(scrub_links(answer or "") or "(ไม่มีคำตอบ)"), agent=agent)  # 
    if not reply and not speakers:
        chats.add(user, TEAM_ID, "agent", _polish_persona("ขอโทษครับ ผมยังไม่เข้าใจ ช่วยพิมพ์ใหม่อีกครั้งได้ไหมครับ"), agent="manager")
    return job


def _job_ref(job: dict[str, Any]) -> dict[str, Any]:
    return {"id": job["id"], "kind": job["kind"], "status": job["status"], "image": job.get("image")}


async def _follow_job(user: str, job_id: str) -> None:
    """When a job started from the team room ends, Manager posts the result in the room.
    The team room stays busy until that post is made."""
    try:
        while store.jobs.get(job_id, {}).get("status") not in ("done", "error", None):
            await asyncio.sleep(JOB_POLL_SECONDS)
        job = store.jobs.get(job_id)
        if not job:
            chats.add(user, TEAM_ID, "system", "งานนี้หายไปจากระบบ", status="error")
        elif job["status"] == "done":
            text = "งานเสร็จแล้วครับ" + (f"\n\n{scrub_links(job['result'][:RESULT_LIMIT])}" if job.get("result") else "")  # 
            chats.add(user, TEAM_ID, "agent", text, agent="manager", job=_job_ref(job))
        else:
            chats.add(user, TEAM_ID, "system", f"งานไม่สำเร็จ: {job.get('error') or 'ไม่ทราบสาเหตุ'}",
                      status="error", job=_job_ref(job))
    except Exception as exc:
        chats.add(user, TEAM_ID, "system", f"ติดตามงานไม่สำเร็จ: {team._err(exc)}", status="error")
    finally:
        chats.finish(user, TEAM_ID)


async def _run_turn(user: str, chat_id: str) -> None:
    job = None
    llm.OWNER.set(user)  # Phase 1: every model call of this turn queues under this person (one running at a time)
    try:
        # No turn-wide lock any more: each model call waits its turn in llm.gateway (FIFO, one at a time).
        chats.mark_running(user, chat_id)
        last = chats.history(user, chat_id)[-1]["text"]
        blocked = None if _is_harmless(chat_id, last) else await _screen(last)  # no model call for '2-2 ='
        if blocked:
            chats.add(user, chat_id, "system", f"Security ไม่รับข้อความนี้: {blocked}", status="error")
        elif chat_id == TEAM_ID:
            job = await _team_turn(user)
        else:
            await _dm_turn(user, chat_id)
    except llm.LLMBusy as exc:  # the queue is full, or this person's places are taken: say so, in Thai
        chats.add(user, chat_id, "system", exc.message, status="error")
        job = None
    except Exception as exc:  # failures show in the room, never lost
        chats.add(user, chat_id, "system", f"ตอบไม่สำเร็จ: {team._err(exc)}", status="error")
        job = None
    _stream_clear(user, chat_id)  # 
    if not job:
        chats.finish(user, chat_id)
        return
    try:  # start the team job once this turn has been posted (the job takes the team job lock itself)
        team.submit(job["id"])
        team._keep(asyncio.create_task(_follow_job(user, job["id"])))  # clears busy when done
    except Exception as exc:
        chats.add(user, chat_id, "system", f"เริ่มงานไม่สำเร็จ: {team._err(exc)}", status="error")
        chats.finish(user, chat_id)


def _allowed(u: dict[str, Any]) -> list[str]:
    """Admins see every room; other users only chat with Manager (the others run team jobs)."""
    return list(CHAT_IDS) if u["role"] == "admin" else ["manager"]


def _check(u: dict[str, Any], chat_id: str) -> None:
    if chat_id not in _allowed(u):
        raise HTTPException(404, "ไม่พบห้องแชตนี้")


def _title(chat_id: str) -> str:
    return "ห้องทีม" if chat_id == TEAM_ID else AGENT_BY_ID[chat_id]["name"]


@router.get("")
async def list_chats(u: dict = Depends(auth.current_user)) -> dict:
    out = []
    for cid in _allowed(u):
        room = chats.rooms(u["name"])[cid]
        last = {"text": room[-1]["text"][:120], "time": room[-1]["time"]} if room else None
        out.append({"id": cid, "kind": "team" if cid == TEAM_ID else "dm",
                    "agent": None if cid == TEAM_ID else cid, "title": _title(cid),
                    "busy": chats.is_busy(u["name"], cid), "last": last})
    return {"chats": out}


@router.get("/queue")
async def queue_status(u: dict = Depends(auth.current_user)) -> dict:
    """Phase 1: where this person's answer stands in the model queue: position, queue length, ETA (rolling average)."""
    return llm.gateway.status(u["name"])


@router.get("/{chat_id}/messages")
async def get_messages(chat_id: str, after: str | None = None, u: dict = Depends(auth.current_user)) -> dict:
    _check(u, chat_id)
    user = u["name"]
    return {"chat_id": chat_id, "busy": chats.is_busy(user, chat_id),
            "queued": chats.is_queued(user, chat_id), "ahead": chats.ahead(user, chat_id),
            "searching": chats.is_searching(user, chat_id),
            "stream": _STREAM.get((user, chat_id)),  # the answer being written, or None
            "messages": chats.messages(user, chat_id, after)}


@router.post("/{chat_id}/messages", status_code=202)
async def post_message(chat_id: str, body: MessageIn, u: dict = Depends(auth.current_user)) -> dict:
    _check(u, chat_id)
    user = u["name"]
    text = body.text.strip()
    if not text:
        raise HTTPException(422, "ข้อความว่าง")
    if chats.is_busy(user, chat_id):
        raise HTTPException(409, "กำลังตอบข้อความก่อนหน้าอยู่ รอสักครู่")
    llm.gateway.precheck(user)  # queue full / this person's places taken: 429 with a Thai message, now
    chats.enqueue(user, chat_id)
    msg = chats.add(user, chat_id, "user", text)
    team._keep(asyncio.create_task(_run_turn(user, chat_id)))
    return {"message": msg, "busy": True, "queued": True}


class RestoreMsg(BaseModel):
    id: str = Field(default="", max_length=60)
    role: str = Field(default="agent", max_length=10)
    text: str = Field(default="")
    time: str = Field(default="", max_length=40)


class RestoreIn(BaseModel):
    messages: list[RestoreMsg] = Field(default_factory=list, max_length=200)


@router.put("/{chat_id}/messages")
async def restore_messages(chat_id: str, body: RestoreIn, u: dict = Depends(auth.current_user)) -> dict:
    """Open a conversation: the room now holds exactly these messages (the browser keeps the full list), so the
    model continues that conversation. An empty list = a new chat. Needed because the free host forgets its data."""
    _check(u, chat_id)
    if chat_id == TEAM_ID:
        raise HTTPException(400, "ห้องทีมใช้ฟังก์ชันนี้ไม่ได้")
    if chats.is_busy(u["name"], chat_id):
        raise HTTPException(409, "กำลังตอบอยู่ รอสักครู่แล้วเปลี่ยนแชท")
    n = chats.replace(u["name"], chat_id, [m.model_dump() for m in body.messages])
    return {"ok": True, "count": n}


# --- chat attachments (files + links). A failure here never stops the chat.
try:
    import attach_api as _attach_api
    router.include_router(_attach_api.router)
    _attach_context = _attach_api.context_for_turn
    _attach_cite = _attach_api.ensure_file_citation
except Exception as _attach_exc:
    import logging as _attach_logging
    _attach_logging.getLogger("attach").warning("attach module not loaded: %s", _attach_exc)

    async def _attach_context(user, chat_id, last):
        return "", [], False

    def _attach_cite(text, names):
        return text
