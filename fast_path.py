"""instant answers that never need the model or any document search.

* arithmetic:  '2-2 =', '12*(3+4)?', '10 หาร 4', '2^10 เท่ากับเท่าไหร่'  ->  '2 - 2 = 0 ค่ะ'
  Parsed with ast and a whitelist (numbers, + - * / % ** and parentheses). No eval, no names, no calls.
  Exact maths with fractions.Fraction (0.1 + 0.2 = 0.3), size limits so nothing can hang the server.
* greetings / thanks / 'ok':  a short polite reply.
* other very short small talk: no reply here, but is_small_talk() tells the chat to skip file/web search.
"""
from __future__ import annotations

import ast
import re
from fractions import Fraction

MAX_LEN = 80
MAX_ABS = Fraction(10) ** 15
MAX_EXP = 64

_WORDS = [(r"บวก|เพิ่ม", "+"), (r"ลบ", "-"), (r"คูณ|เอา\s*คูณ", "*"), (r"หาร(?:ด้วย)?", "/"), (r"ยกกำลัง", "^"),
          (r"[x×✕]", "*"), (r"÷", "/"), (r"−|–", "-")]
_TAIL = re.compile(r"(?:\s*(?:=|\?|？|เท่ากับ|เท่ากับเท่าไหร่|เท่ากับเท่าไร|เท่าไหร่|เท่าไร|ได้เท่าไหร่|ได้เท่าไร|ได้|คือ|ครับ|ค่ะ|คะ|จ้า|จ้ะ|นะ|หน่อย))+\s*$")
_HEAD = re.compile(r"^\s*(?:ช่วย)?(?:คิดเลข|คำนวณ|คำนวน|หา(?:ค่า)?|calc(?:ulate)?|what\s+is|what's)?\s*[:：]?\s*", re.I)
_ALLOWED = re.compile(r"^[0-9.\s+\-*/%^()]+$")
_OPS = {ast.Add: "+", ast.Sub: "-", ast.Mult: "×", ast.Div: "÷", ast.Mod: "%", ast.Pow: "^"}


class _Bad(Exception):
    pass


def _num(node: ast.AST) -> Fraction:
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
        return Fraction(str(node.value))
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
        v = _num(node.operand)
        return v if isinstance(node.op, ast.UAdd) else -v
    if isinstance(node, ast.BinOp) and type(node.op) in _OPS:
        a, b = _num(node.left), _num(node.right)
        if isinstance(node.op, ast.Add):
            r = a + b
        elif isinstance(node.op, ast.Sub):
            r = a - b
        elif isinstance(node.op, ast.Mult):
            r = a * b
        elif isinstance(node.op, (ast.Div, ast.Mod)):
            if b == 0:
                raise ZeroDivisionError
            r = a / b if isinstance(node.op, ast.Div) else a % b
        else:
            if b.denominator != 1 or abs(b) > MAX_EXP or (abs(a) > 10 ** 6 and b > 3):
                raise _Bad("power too big")
            r = a ** int(b)
        if abs(r) > MAX_ABS or (r.denominator > 10 ** 12):
            raise _Bad("too big")
        return r
    raise _Bad("not allowed")


_PREC = {ast.Add: 1, ast.Sub: 1, ast.Mult: 2, ast.Div: 2, ast.Mod: 2, ast.Pow: 3}


def _show(node: ast.AST, parent: int = 0, right: bool = False, parent_op: type | None = None) -> str:
    """The expression as people write it: '2 - 2', '12 × (3 + 4)', '2 - 5 × 3'."""
    if isinstance(node, ast.Constant):
        return _fmt(Fraction(str(node.value)), plain=True)
    if isinstance(node, ast.UnaryOp):
        s = ("-" if isinstance(node.op, ast.USub) else "+") + _show(node.operand, 4)
        return f"({s})" if parent >= 3 else s
    if isinstance(node, ast.BinOp):
        p = _PREC[type(node.op)]
        s = f"{_show(node.left, p, False, type(node.op))} {_OPS[type(node.op)]} {_show(node.right, p, True, type(node.op))}"
        need = p < parent or (p == parent and (
            (right and parent_op in (ast.Sub, ast.Div, ast.Mod)) or (not right and parent_op is ast.Pow)))
        return f"({s})" if need else s
    raise _Bad("not allowed")


def _fmt(v: Fraction, plain: bool = False) -> str:
    if v.denominator == 1:
        n = int(v)
        return str(n) if plain or abs(n) < 10000 else f"{n:,}"
    x = round(v.numerator / v.denominator, 6)
    s = f"{x:,.6f}".rstrip("0").rstrip(".") if not plain else f"{x:.6f}".rstrip("0").rstrip(".")
    return s


def _expr(text: str) -> str | None:
    t = (text or "").strip()
    if not t or len(t) > MAX_LEN or "\n" in t:
        return None
    t = _HEAD.sub("", t, count=1)
    t = _TAIL.sub("", t)
    for pat, op in _WORDS:
        t = re.sub(pat, f" {op} ", t)
    t = re.sub(r"(?<=\d),(?=\d{3}(?!\d))", "", t)          # 1,000 -> 1000
    t = t.strip()
    if not t or not _ALLOWED.match(t) or not re.search(r"\d", t):
        return None
    if not re.search(r"\d\s*[)]*\s*[+\-*/%^]", t) and not re.search(r"[+\-*/%^]\s*[(]*\s*\d", t[1:] if t[:1] == "-" else t):
        return None                                          # a plain number or a date like 2026 is not a sum
    if (re.fullmatch(r"\d+(?:-\d+){2,}", t) and re.search(r"(?:^|-)(?:0\d|\d{3,})", t)) or re.fullmatch(r"\d+(?:\.\d+){2,}", t):
        return None                                          # dates, phone numbers and version numbers are not sums
    if re.search(r"\d\s*/\s*\d+\s*/\s*\d", t) and not re.search(r"[+\-*%^()]", t):
        return None                                          # 29/11/2026 is a date
    return t.replace("^", "**")


def arithmetic(text: str) -> str | None:
    """'2 - 2 = 0 ค่ะ' or None when the message is not a plain calculation."""
    e = _expr(text)
    if e is None:
        return None
    try:
        tree = ast.parse(e, mode="eval").body
        shown = _show(tree)
        value = _num(tree)
    except ZeroDivisionError:
        return "หารด้วยศูนย์ไม่ได้ค่ะ"
    except (SyntaxError, _Bad, ValueError, OverflowError, RecursionError, MemoryError):
        return None
    return f"{shown} = {_fmt(value)} ค่ะ"


_CLEAN = re.compile(r"[\s!！.。~^_\-]+|[ๆ]+")
_PARTICLES = re.compile(r"(?:ครับผม|ครับ|คับ|ค่ะ|คะ|ค่า|จ้า|จ้ะ|จ๊ะ|นะ|น้า|เลย|มาก|มากๆ|มากมาก|ๆ)+$")
_GREET = re.compile(r"^(?:สวัสดี|หวัดดี|ดีจ้า|ดีครับ|ดีค่ะ|hello|hi|hey|good\s*morning|อรุณสวัสดิ์|สวัสดีตอนเช้า|สวัสดีตอนบ่าย)$", re.I)
_THANKS = re.compile(r"^(?:ขอบคุณ|ขอบใจ|ขอบคุณมาก|ขอบคุณค่ะ|thank(?:s|you|\s*you)?|thx|ty|แต๊งกิ้ว|แต้งกิ้ว)$", re.I)
_OK = re.compile(r"^(?:ok|okay|โอเค|โอเค้|โอเคร|ได้|ได้เลย|รับทราบ|เข้าใจแล้ว|เรียบร้อย|ตกลง|👍)$", re.I)
_TALK = re.compile(r"^(?:ทำอะไรอยู่|เป็นไงบ้าง|สบายดีไหม|สบายดีมั้ย|ว่างไหม|อยู่ไหม|อยู่มั้ย|ฝันดี|บาย|ลาก่อน|ไปก่อนนะ|555+|ฮ่าๆ+|haha|lol|เก่งมาก|เยี่ยม|ดีมาก|ใครสร้าง(?:คุณ|เธอ)|คุณชื่ออะไร|เธอชื่ออะไร|ชื่ออะไร)$", re.I)


def _core(text: str) -> str:
    t = (text or "").strip().lower()
    t = _CLEAN.sub("", t)
    t = _PARTICLES.sub("", t)
    return t


def canned(text: str) -> str | None:
    """Greeting / thanks / 'ok' -> a short reply without the model."""
    t = (text or "").strip()
    if not t or len(t) > 30:
        return None
    c = _core(t)
    if _GREET.match(c):
        return "สวัสดีค่ะ มีอะไรให้ช่วยบอกได้เลยนะคะ"
    if _THANKS.match(c):
        return "ยินดีค่ะ มีอะไรให้ช่วยอีกบอกได้เลยนะคะ"
    if _OK.match(c):
        return "รับทราบค่ะ"
    return None


def is_small_talk(text: str) -> bool:
    """Very short chit-chat: answer with the model but without searching files or the web."""
    t = (text or "").strip()
    if not t or len(t) > 30 or "(แนบ:" in t or "http" in t.lower():
        return False
    c = _core(t)
    return bool(_GREET.match(c) or _THANKS.match(c) or _OK.match(c) or _TALK.match(c))


def reply(text: str) -> str | None:
    """The instant answer for this message, or None (then the normal chat flow runs)."""
    t = (text or "").strip()
    if not t or "(แนบ:" in t:
        return None
    return arithmetic(t) or canned(t)
