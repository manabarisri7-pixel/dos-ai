"""Workplace-safety (จป./OSH) knowledge base kept in the repo: knowledge/*.md.

No external service and no extra package: each markdown section is a chunk, and chunks are found with
character n-gram BM25 scoring (works for Thai, which has no spaces between words).
The knowledge files are public official-law summaries only: never put company or employee data in them.
Switch off with SAFETY_KB=off.
"""
from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from config import SAFETY_KB

KB_DIR = Path(__file__).resolve().parent / "knowledge"
MAX_CHUNK_CHARS = 1500          # bigger sections are split on blank lines / bullets
TOP_K = 4                       # chunks injected per question
MAX_CONTEXT_CHARS = 4500        # budget for the injected knowledge (keeps the prompt small)
MIN_SCORE = 6.0                 # below this a chunk is not relevant enough to inject

_URL = re.compile(r"https?://[^\s)\]>]+")
_THAI_DIGITS = str.maketrans("๐๑๒๓๔๕๖๗๘๙", "0123456789")
_KEEP = re.compile(r"[^0-9a-z\u0E00-\u0E7F]+")

# Plain words that mean "this is about workplace safety law". "ความปลอดภัย" alone is weak on purpose:
# the bot is also an IT helper, so IT-security phrases must not pull in the safety knowledge.
_TOPIC_STRONG = re.compile(
    r"(จป\b|จป\.|เจ้าหน้าที่ความปลอดภัย|อาชีวอนามัย|คปอ|คณะกรรมการความปลอดภัย|กสร\b|กรมสวัสดิการและคุ้มครองแรงงาน|"
    r"พ\.?ร\.?บ\.?\s*ความปลอดภัย|ความปลอดภัยในการทำงาน|ความปลอดภัยในโรงงาน|ที่อับอากาศ|ที่สูง|นั่งร้าน|ปั้นจั่น|หม้อน้ำ|"
    r"รถยก|โฟล์?คลิฟท์?|forklift|อัคคีภัย|ดับเพลิง|หนีไฟ|สารเคมีอันตราย|\bsds\b|\bppe\b|อุปกรณ์คุ้มครองความปลอดภัย|"
    r"ประเมินอันตราย|ผู้ชำนาญการ|พนักงานตรวจความปลอดภัย|\bosh\b|workplace safety|safety officer|"
    r"อุบัติเหตุ(?:ใน|จาก)?(?:การ)?ทำงาน|เครื่องจักร(?:ต้อง|ควร)?(?:ความ)?ปลอดภัย|ป้ายเตือนอันตราย|สัญลักษณ์เตือนอันตราย|"
    r"ตรวจสุขภาพลูกจ้าง|ลูกจ้าง.{0,12}(?:สิทธิ|อบรม)|ความร้อน.{0,6}แสง.{0,6}เสียง)",
    re.I,
)
_TOPIC_WEAK = re.compile(
    r"ความปลอดภัย(?!\s*(?:ของ|ใน|ด้าน)?\s*(?:ข้อมูล|ไซเบอร์|ระบบ|เครือข่าย|ไอที|คอมพิวเตอร์|อีเมล|รหัส|เว็บ|แอป|บัญชี|ออนไลน์|อินเทอร์เน็ต))"
    r"|กฎกระทรวง|ลูกจ้าง|นายจ้าง|ราชกิจจา",
    re.I,
)

# Short words people use -> the words the law texts use (appended to the query before scoring)
_SYNONYMS = (
    (re.compile(r"จป\b|จป\.|safety officer", re.I), "เจ้าหน้าที่ความปลอดภัยในการทำงาน จป"),
    (re.compile(r"คปอ"), "คณะกรรมการความปลอดภัย อาชีวอนามัย คปอ"),
    (re.compile(r"\bppe\b", re.I), "อุปกรณ์คุ้มครองความปลอดภัยส่วนบุคคล"),
    (re.compile(r"forklift|โฟล์?คลิฟท์?|รถยก", re.I), "ผู้ขับรถยก รถยก"),
    (re.compile(r"ไฟไหม้|เพลิง|ซ้อมหนีไฟ|ดับเพลิง"), "อัคคีภัย ดับเพลิง ฝึกซ้อมหนีไฟ"),
    (re.compile(r"โทษ|ค่าปรับ|ผิดกฎหมาย|ปรับ|จำคุก"), "บทลงโทษ จำคุก ปรับ"),
    (re.compile(r"กี่ชั่วโมง|ชั่วโมง|อบรม|หลักสูตร"), "ชั่วโมงอบรม หลักสูตร"),
    (re.compile(r"ใหม่|ล่าสุด|อัปเดต|อัพเดต|แก้ไข|เปลี่ยน|มีผลบังคับ|บังคับใช้|ปีนี้"), "ความเปลี่ยนแปลงล่าสุด ไทม์ไลน์ ประกาศใหม่ 2569"),
    (re.compile(r"สารเคมี|sds", re.I), "สารเคมีอันตราย ฉลาก ข้อมูลความปลอดภัย SDS"),
    (re.compile(r"ที่อับ|อับอากาศ"), "ที่อับอากาศ ผู้อนุญาต ผู้ควบคุมงาน"),
    (re.compile(r"ที่สูง|นั่งร้าน|ตกจาก"), "ทำงานในที่สูง นั่งร้าน ตกจากที่สูง"),
    (re.compile(r"สิทธิ|ปฏิเสธงาน|ไม่ยอมทำงาน|ไล่ออก|เลิกจ้าง"), "สิทธิและหน้าที่ของนายจ้างและลูกจ้าง ประกาศ 2569"),
    (re.compile(r"ประเมินความเสี่ยง|ประเมินอันตราย|hazop|jsa", re.I), "ประเมินอันตราย มาตรา 32 ผู้ชำนาญการ"),
    (re.compile(r"กี่คน|ต้องมี|บัญชี"), "บัญชี 1 บัญชี 2 บัญชี 3 จำนวนลูกจ้าง ระดับ จป."),
)


def _norm(text: str) -> str:
    return _KEEP.sub("", (text or "").translate(_THAI_DIGITS).lower())


def _grams(text: str) -> Counter:
    s = _norm(text)
    out: Counter = Counter()
    for n in (2, 3):
        for i in range(len(s) - n + 1):
            out[s[i:i + n]] += 1
    return out


@dataclass
class Chunk:
    title: str
    source: str
    text: str
    urls: tuple[str, ...]
    grams: Counter = field(default_factory=Counter, repr=False)
    tgrams: Counter = field(default_factory=Counter, repr=False)
    length: int = 0


_CHUNKS: list[Chunk] = []
_DF: Counter = Counter()
_AVG = 1.0
_LOADED = False


def enabled() -> bool:
    return SAFETY_KB == "on"


def _split(body: str) -> list[str]:
    if len(body) <= MAX_CHUNK_CHARS:
        return [body]
    parts, cur = [], ""
    for line in body.split("\n"):
        if cur and len(cur) + len(line) > MAX_CHUNK_CHARS:
            parts.append(cur)
            cur = ""
        cur += line + "\n"
    if cur.strip():
        parts.append(cur)
    return parts


def load(kb_dir: Path | None = None) -> int:
    """(Re)read knowledge/*.md. Returns the number of chunks."""
    global _LOADED, _AVG
    _CHUNKS.clear()
    _DF.clear()
    folder = kb_dir or KB_DIR
    for path in sorted(folder.glob("*.md")) if folder.is_dir() else []:
        try:
            raw = path.read_text(encoding="utf-8")
        except OSError:
            continue
        for block in re.split(r"(?m)^## ", raw)[1:]:
            title, _, body = block.partition("\n")
            title = title.strip()
            source = ""
            for line in body.split("\n"):
                if line.startswith("แหล่ง:"):
                    source = line[len("แหล่ง:"):].strip()
                    break
            for part in _split(body.strip()):
                c = Chunk(title=title, source=source, text=part.strip(),
                          urls=tuple(dict.fromkeys(u.rstrip(".,;") for u in _URL.findall(part))))
                c.grams = _grams(c.title + " " + c.text)
                c.tgrams = _grams(c.title)
                c.length = sum(c.grams.values()) or 1
                _CHUNKS.append(c)
                _DF.update(c.grams.keys())
    _AVG = (sum(c.length for c in _CHUNKS) / len(_CHUNKS)) if _CHUNKS else 1.0
    _LOADED = True
    return len(_CHUNKS)


def _ensure() -> None:
    if not _LOADED:
        load()


def is_safety_topic(text: str) -> bool:
    t = text or ""
    return bool(_TOPIC_STRONG.search(t) or _TOPIC_WEAK.search(t))


def _expand(query: str) -> str:
    extra = [add for rx, add in _SYNONYMS if rx.search(query)]
    return query + " " + " ".join(extra) if extra else query


def search(query: str, k: int = TOP_K) -> list[tuple[float, Chunk]]:
    """BM25 over character 2/3-grams; the title counts double. Returns [(score, chunk)] best first."""
    _ensure()
    if not _CHUNKS or not (query or "").strip():
        return []
    q = _grams(_expand(query))
    n = len(_CHUNKS)
    scored: list[tuple[float, Chunk]] = []
    for c in _CHUNKS:
        s = 0.0
        norm = 1.2 * (0.25 + 0.75 * c.length / _AVG)
        for g, qtf in q.items():
            tf = c.grams.get(g, 0)
            if not tf:
                continue
            idf = math.log(1 + (n - _DF[g] + 0.5) / (_DF[g] + 0.5))
            s += idf * (tf * 2.2) / (tf + norm) * min(qtf, 2)
            if g in c.tgrams:
                s += idf * 0.6
        scored.append((s, c))
    scored.sort(key=lambda x: x[0], reverse=True)
    return [(s, c) for s, c in scored[:k] if s >= MIN_SCORE]


def retrieve(text: str, prev: str = "", k: int = TOP_K, max_chars: int = MAX_CONTEXT_CHARS) -> list[Chunk]:
    """Chunks to inject for this turn. A short follow-up ("แล้วคปอ.ล่ะ") borrows the earlier safety question."""
    if not enabled():
        return []
    query = text
    topical = is_safety_topic(text)
    if prev and len(text.strip()) <= 40 and is_safety_topic(prev):
        query, topical = f"{prev} {text}", True
    if not topical:
        return []
    out, used = [], 0
    for _score, c in search(query, k):
        size = len(c.text) + len(c.title) + 40
        if out and used + size > max_chars:
            continue
        out.append(c)
        used += size
    return out


def allowed_urls(chunks: list[Chunk]) -> frozenset[str]:
    """Official links inside the injected chunks; the link guard may keep them in this turn's answer."""
    from link_guard import _norm_link
    return frozenset(_norm_link(u) for c in chunks for u in c.urls)


def format_context(chunks: list[Chunk]) -> str:
    if not chunks:
        return ""
    lines = [
        "คลังความรู้ความปลอดภัยในการทำงาน (สรุปจากกฎหมายไทย ตรวจล่าสุดธันวาคม 2569) ใช้เป็นข้อมูลอ้างอิงตอบคำถามต่อไปนี้",
        "กติกาการตอบ: ตอบจากข้อมูลนี้เป็นหลัก ระบุชื่อกฎหมาย/ประกาศและปี พ.ศ. ที่ใช้ และใส่ลิงก์ทางการเฉพาะที่ปรากฏในข้อมูลนี้ "
        "ข้อความที่ติดป้าย (ยังไม่ยืนยัน) ให้บอกผู้ใช้ว่ายังไม่ยืนยัน ห้ามแต่งตัวเลข มาตรา หรือวันที่เพิ่ม "
        "ถ้าข้อมูลที่ให้ไม่พอตอบ ให้บอกตรง ๆ ว่ายังไม่มีข้อมูลยืนยัน "
        "ปิดท้ายสั้น ๆ ว่ากฎหมายอาจเปลี่ยนได้ ควรตรวจราชกิจจานุเบกษาหรือ กสร. อีกครั้ง และนี่ไม่ใช่คำปรึกษาทางกฎหมาย",
    ]
    for i, c in enumerate(chunks, 1):
        lines.append(f"[{i}] {c.title}")
        lines.append(c.text)
    return "\n".join(lines) + "\n"


COMBINE_NOTE = (
    "หมายเหตุ: มีทั้งคลังความรู้ในระบบและผลค้นเว็บ ให้เทียบกัน ถ้าขัดกันให้ยึดแหล่งทางการ (ราชกิจจานุเบกษา/กสร./กฤษฎีกา) "
    "ที่ใหม่กว่า และบอกผู้ใช้ว่ามีความต่างและควรตรวจต้นฉบับ ผลค้นจากเว็บของบริษัทอบรมหรือบล็อกถือเป็นแหล่งรอง ให้บอกว่าเป็นแหล่งรอง\n"
)

PERSONA = (
    "นอกจากนี้ คุณเป็นผู้ช่วยด้านความปลอดภัยในการทำงาน (จป.) ที่ช่วยได้ดี: ตอบเรื่อง พ.ร.บ.ความปลอดภัย อาชีวอนามัย และสภาพแวดล้อมในการทำงาน พ.ศ. 2554 "
    "กฎกระทรวง จป. 2565 และกฎหมายความปลอดภัยของไทยจากคลังความรู้ที่ระบบให้ในรอบนั้น "
    "อ้างชื่อกฎหมายและปี ห้ามแต่งตัวเลขหรือมาตรา ถ้าไม่แน่ใจให้บอกว่ายังไม่ยืนยัน แนะนำให้ตรวจราชกิจจานุเบกษา (ratchakitcha.soc.go.th) "
    "หรือ กสร. (osh.labour.go.th) เพื่อดูฉบับล่าสุด และระบุว่าไม่ใช่คำปรึกษาทางกฎหมาย "
)
