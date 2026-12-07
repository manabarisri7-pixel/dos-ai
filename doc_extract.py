"""Read text out of files users attach in the Dos AI chat (). Standard library only.

Supported: .docx and .xlsx (zipfile + XML), .pdf (pypdf / PyMuPDF / pdftotext if the machine has
them, otherwise a small built-in extractor), and plain text (.txt .md .csv .tsv .json .log).
Images are rejected on purpose (a polite Thai message); .doc/.xls/.ppt etc. are not supported.

Nothing here touches the network or writes files outside the work folder it is given.
"""
from __future__ import annotations

import base64
import datetime as dt
import io
import math
import re
import shutil
import subprocess
import tempfile
import zipfile
import zlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET

from config import MAX_UPLOAD_MB

MAX_UPLOAD_BYTES = MAX_UPLOAD_MB * 1024 * 1024   # config.MAX_UPLOAD_MB
MAX_TEXT_CHARS = 400_000          # stored per file; longer text is cut and the user is told
MAX_ZIP_UNCOMPRESSED = 80 * 1024 * 1024
MAX_PDF_PAGES = 300
MAX_XLSX_ROWS = 20_000
MAX_XLSX_COLS = 100
PDF_TOOL_TIMEOUT = 60

TEXT_EXTS = {".txt", ".md", ".csv", ".tsv", ".json", ".log"}
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".jpe", ".gif", ".bmp", ".webp", ".tif", ".tiff", ".heic", ".heif",
              ".svg", ".ico", ".avif", ".jfif"}
OLD_OFFICE_EXTS = {".doc", ".ppt", ".pptx", ".rtf", ".odt", ".ods", ".pages", ".numbers"}
SUPPORTED_LABEL = "Word (.docx), Excel (.xlsx .xls), PDF หรือไฟล์ข้อความ (.txt .md .csv .json .log)"

IMAGE_MESSAGE = ("ตอนนี้ Dos AI ยังอ่านรูปภาพไม่ได้นะคะ ฟีเจอร์รองรับรูปภาพจะมาในภายหลัง "
                 f"ตอนนี้แนบได้เฉพาะ {SUPPORTED_LABEL} ค่ะ")
SCANNED_MESSAGE = ("PDF นี้ดูเหมือนเป็นภาพสแกน ไม่มีตัวอักษรให้อ่าน (ตอนนี้ยังไม่รองรับ OCR) "
                   "ลองส่งไฟล์ต้นฉบับที่เป็น Word/Excel หรือ PDF ที่ค้นหาข้อความได้แทนค่ะ")


class DocError(ValueError):
    """Message is Thai and safe to show to the user."""
    status = 422


class ImageRejected(DocError):
    status = 415


class Unsupported(DocError):
    status = 415


@dataclass
class Extracted:
    kind: str
    text: str
    pages: int | None = None
    notes: list[str] = field(default_factory=list)
    backend: str = ""
    layout: Any = None   # word positions of an OCR'd page


# ------------------------------------------------------------------ type detection
def _magic_is_image(head: bytes) -> bool:
    return (head.startswith(b"\x89PNG") or head.startswith(b"\xff\xd8\xff") or head[:6] in (b"GIF87a", b"GIF89a")
            or head.startswith(b"BM") and len(head) > 14 and head[6:10] == b"\x00\x00\x00\x00"
            or (head[:4] == b"RIFF" and head[8:12] == b"WEBP") or head[:4] in (b"II*\x00", b"MM\x00*")
            or (head[4:8] == b"ftyp" and head[8:12] in (b"heic", b"heix", b"mif1", b"avif", b"hevc"))
            or head.lstrip()[:5].lower() in (b"<svg ", b"<?xml") and b"<svg" in head[:600].lower())


def safe_display_name(name: str) -> str:
    base = re.split(r"[\\/]", name or "")[-1]
    base = re.sub(r"[\x00-\x1f\x7f<>:\"|?*]", "", base).strip(" .")
    return (base or "file")[:120]


def detect_kind(name: str, head: bytes) -> str:
    ext = Path(safe_display_name(name)).suffix.lower()
    if ext in IMAGE_EXTS or _magic_is_image(head[:1024]):
        if _ocr_image_ok(ext, head):  # 
            return "image"
        raise ImageRejected(_image_message())  # 
    if ext in (".docx", ".xlsx"):
        if head.startswith(b"\xd0\xcf\x11\xe0"):
            raise DocError("ไฟล์นี้ถูกใส่รหัสผ่านหรือเป็นไฟล์รุ่นเก่า อ่านไม่ได้ค่ะ ลองบันทึกใหม่เป็น "
                           f"{ext} ที่ไม่มีรหัสผ่านแล้วแนบอีกครั้ง")
        if not head.startswith(b"PK\x03\x04"):
            raise DocError(f"ไฟล์นี้ไม่ใช่ไฟล์ {ext} ที่ถูกต้อง (ไฟล์อาจเสียหรือเปลี่ยนนามสกุลมา) ค่ะ")
        return ext[1:]
    if ext == ".xls":   # old Excel; some programs save a real .xlsx or an HTML table under this name
        if head.startswith(b"\xd0\xcf\x11\xe0"):
            return "xls"
        if head.startswith(b"PK\x03\x04"):
            return "xlsx"
        if b"<table" in head.lower() or b"<html" in head.lower() or b"<?xml" in head.lower():
            return "xlshtml"
        raise DocError("ไฟล์นี้ไม่ใช่ไฟล์ .xls ที่ถูกต้อง (ไฟล์อาจเสียหรือเปลี่ยนนามสกุลมา) ค่ะ")
    if ext == ".pdf":
        if b"%PDF" not in head[:1024]:
            raise DocError("ไฟล์นี้ไม่ใช่ PDF ที่ถูกต้อง (ไฟล์อาจเสียหรือเปลี่ยนนามสกุลมา) ค่ะ")
        return "pdf"
    if ext in TEXT_EXTS:
        return "text"
    if ext in OLD_OFFICE_EXTS:
        raise Unsupported(f"ยังไม่รองรับไฟล์ {ext} ค่ะ ให้เปิดแล้วบันทึกเป็น .docx / .xlsx / PDF ก่อนแล้วแนบใหม่ "
                          f"(รองรับ {SUPPORTED_LABEL})")
    raise Unsupported(f"ยังไม่รองรับไฟล์ชนิดนี้ค่ะ รองรับ {SUPPORTED_LABEL}")


# ------------------------------------------------------------------ small helpers
def _norm_text(s: str) -> str:
    s = s.replace("\x00", "").replace("\r\n", "\n").replace("\r", "\n")
    s = re.sub(r"[ \t\u00a0]+\n", "\n", s)
    s = re.sub(r"\n{3,}", "\n\n", s)
    return s.strip()


def _parse_xml(raw: bytes) -> ET.Element:
    if b"<!ENTITY" in raw or b"<!DOCTYPE" in raw[:2000] and b"[" in raw[:2000].split(b">")[0]:
        raise DocError("ไฟล์มีโครงสร้างที่ไม่ปลอดภัย จึงไม่เปิดอ่านค่ะ")
    try:
        return ET.fromstring(raw)
    except ET.ParseError:
        raise DocError("ไฟล์เสียหรืออ่านโครงสร้างไม่ได้ค่ะ") from None


def _open_zip(data: bytes) -> zipfile.ZipFile:
    try:
        z = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        raise DocError("ไฟล์เสียหรืออ่านไม่ได้ค่ะ") from None
    infos = z.infolist()
    total = sum(i.file_size for i in infos)
    if total > MAX_ZIP_UNCOMPRESSED or len(infos) > 5000:
        raise DocError("ไฟล์ใหญ่ผิดปกติเมื่อแตกออก จึงไม่เปิดอ่านค่ะ")
    for i in infos:
        if i.flag_bits & 0x1:
            raise DocError("ไฟล์ถูกใส่รหัสผ่าน อ่านไม่ได้ค่ะ")
        if i.compress_size and i.file_size / max(1, i.compress_size) > 1000 and i.file_size > 1_000_000:
            raise DocError("ไฟล์มีลักษณะผิดปกติ (บีบอัดสูงเกินไป) จึงไม่เปิดอ่านค่ะ")
    return z


def _read(z: zipfile.ZipFile, name: str) -> bytes | None:
    try:
        return z.read(name)
    except KeyError:
        return None


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


# ------------------------------------------------------------------ DOCX
_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def _para_text(p: ET.Element) -> str:
    out: list[str] = []

    def walk(el: ET.Element) -> None:
        for ch in el:
            t = _local(ch.tag)
            if t == "Fallback":  # mc:AlternateContent duplicates the text box
                continue
            if t == "t":
                out.append(ch.text or "")
            elif t == "tab":
                out.append("\t")
            elif t in ("br", "cr"):
                out.append("\n")
            elif t == "noBreakHyphen":
                out.append("-")
            elif t in ("pPr", "rPr", "instrText"):
                continue
            else:
                walk(ch)

    walk(p)
    return "".join(out)


def _heading_level(p: ET.Element) -> int:
    ps = p.find(f"{_W}pPr/{_W}pStyle")
    val = (ps.get(f"{_W}val") if ps is not None else "") or ""
    m = re.match(r"(?i)heading\s*(\d)", val)
    if m:
        return min(int(m.group(1)), 3)
    return 1 if val.lower() in ("title", "subtitle") else 0


def extract_docx(data: bytes) -> Extracted:
    z = _open_zip(data)
    raw = _read(z, "word/document.xml")
    if raw is None:
        raise DocError("ไฟล์นี้ไม่ใช่ไฟล์ Word (.docx) ที่ถูกต้องค่ะ")
    root = _parse_xml(raw)
    body = root.find(f"{_W}body")
    lines: list[str] = []

    def cell_text(tc: ET.Element) -> str:
        return " ".join(x for x in (_para_text(p).strip() for p in tc.iter(f"{_W}p")) if x)

    def walk(el: ET.Element) -> None:
        for ch in el:
            t = _local(ch.tag)
            if t == "p":
                txt = _para_text(ch).strip()
                if txt:
                    lvl = _heading_level(ch)
                    lines.append(("#" * (lvl + 1) + " " + txt) if lvl else txt)
            elif t == "tbl":
                for tr in ch.iter(f"{_W}tr"):
                    cells = [cell_text(tc) for tc in tr.findall(f"{_W}tc")]
                    if any(cells):
                        lines.append(" | ".join(cells))
                lines.append("")
            elif t in ("sdt", "sdtContent", "customXml", "ins", "smartTag"):
                walk(ch)

    if body is not None:
        walk(body)
    notes: list[str] = []
    for part, label in (("word/footnotes.xml", "เชิงอรรถ"), ("word/comments.xml", "ความเห็น")):
        raw2 = _read(z, part)
        if raw2:
            try:
                extra = [t for t in (_para_text(p).strip() for p in _parse_xml(raw2).iter(f"{_W}p")) if t]
            except DocError:
                extra = []
            if extra:
                lines.append(f"## {label}")
                lines.extend(extra)
    text = _norm_text("\n".join(lines))
    if not text:
        raise DocError("ไม่พบข้อความในไฟล์ Word นี้ค่ะ (อาจมีแต่รูปภาพ)")
    return Extracted("docx", text, notes=notes)


# ------------------------------------------------------------------ XLSX
_S = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_R = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
_BUILTIN_DATE_FMTS = set(range(14, 23)) | set(range(27, 37)) | set(range(45, 48)) | set(range(50, 59))


def _col_letters(n: int) -> str:
    s = ""
    n += 1
    while n:
        n, r = divmod(n - 1, 26)
        s = chr(65 + r) + s
    return s


def _col_index(ref: str) -> int:
    m = re.match(r"([A-Z]+)", ref)
    n = 0
    for ch in m.group(1) if m else "A":
        n = n * 26 + ord(ch) - 64
    return n - 1


def _is_date_code(code: str) -> bool:
    c = re.sub(r'"[^"]*"|\[[^\]]*\]|\\.|_.', "", code or "")
    return bool(re.search(r"[dmyhs]", c, re.I)) and not re.search(r"[0#]", c.replace("0.00", "")) or \
        bool(re.search(r"yy|dd|mmm|hh", c, re.I))


def _fmt_number(v: str) -> str:
    """Number as Excel keeps it: 15 significant digits (0.30000000000000004 -> 0.3); whole numbers (IDs) stay whole."""
    import decimal
    s = (v or "").strip()
    if re.fullmatch(r"-?\d+", s):
        return str(int(s))
    try:
        d = decimal.Context(prec=15).create_decimal(s)
    except (decimal.InvalidOperation, ValueError):
        return v
    if not d.is_finite():
        return v
    out = format(d.normalize(), "f")
    return "0" if out in ("-0", "") else out


def _excel_date(v: str) -> str:
    try:
        f = float(v)
        base = dt.datetime(1899, 12, 30) + dt.timedelta(days=f)
    except (ValueError, OverflowError):
        return v
    return base.strftime("%Y-%m-%d") if f == int(f) else base.strftime("%Y-%m-%d %H:%M")


def extract_xlsx(data: bytes) -> Extracted:
    z = _open_zip(data)
    wb_raw = _read(z, "xl/workbook.xml")
    if wb_raw is None:
        raise DocError("ไฟล์นี้ไม่ใช่ไฟล์ Excel (.xlsx) ที่ถูกต้องค่ะ")
    wb = _parse_xml(wb_raw)
    rels: dict[str, str] = {}
    rr = _read(z, "xl/_rels/workbook.xml.rels")
    if rr:
        for rel in _parse_xml(rr):
            tgt = rel.get("Target") or ""
            tgt = tgt.lstrip("/") if tgt.startswith("/") else "xl/" + tgt
            rels[rel.get("Id") or ""] = tgt
    shared: list[str] = []
    ss = _read(z, "xl/sharedStrings.xml")
    if ss:
        for si in _parse_xml(ss).findall(f"{_S}si"):
            shared.append("".join(t.text or "" for t in si.iter(f"{_S}t")
                                  if not _is_phonetic_child(si, t)))
    date_xf: set[int] = set()
    pct_xf: set[int] = set()   # 
    st = _read(z, "xl/styles.xml")
    if st:
        sroot = _parse_xml(st)
        custom = {int(n.get("numFmtId")): n.get("formatCode") or "" for n in sroot.iter(f"{_S}numFmt")
                  if (n.get("numFmtId") or "").isdigit()}
        xfs = sroot.find(f"{_S}cellXfs")
        for i, xf in enumerate(xfs if xfs is not None else []):
            fid = int(xf.get("numFmtId") or 0)
            if fid in _BUILTIN_DATE_FMTS or (fid in custom and _is_date_code(custom[fid])):
                date_xf.add(i)
            elif fid in (9, 10) or (fid in custom and "%" in custom[fid]):
                pct_xf.add(i)
    lines: list[str] = []
    rows_left = MAX_XLSX_ROWS
    notes: list[str] = []
    sheets = wb.find(f"{_S}sheets")
    for sh in (sheets if sheets is not None else []):
        name = sh.get("name") or "Sheet"
        path = rels.get(sh.get(f"{_R}id") or "", "")
        raw = _read(z, path) if path else None
        if raw is None:
            continue
        hidden = sh.get("state") in ("hidden", "veryHidden")
        lines.append(f"## Sheet: {name}" + (" (ซ่อน)" if hidden else ""))
        sheet_left = min(rows_left, max(500, MAX_XLSX_ROWS // max(1, len(list(sheets)))))   # every sheet gets a share
        try:
            it = ET.iterparse(io.BytesIO(raw), events=("end",))
            for _, el in it:
                if el.tag != f"{_S}row":
                    continue
                if rows_left <= 0 or sheet_left <= 0:
                    notes.append(f"ชีต {name} มีแถวมาก อ่านเฉพาะส่วนแรก")
                    break
                cells: dict[int, str] = {}
                for c in el.findall(f"{_S}c"):
                    ci = _col_index(c.get("r") or "A1")
                    if ci >= MAX_XLSX_COLS:
                        continue
                    t = c.get("t") or ""
                    v = c.find(f"{_S}v")
                    vv = v.text if v is not None and v.text is not None else ""
                    if t == "s":
                        try:
                            val = shared[int(vv)]
                        except (ValueError, IndexError):
                            val = ""
                    elif t == "inlineStr":
                        val = "".join(x.text or "" for x in c.iter(f"{_S}t"))
                    elif t == "b":
                        val = "TRUE" if vv == "1" else "FALSE"
                    elif t in ("str", "e"):
                        val = vv
                    elif t == "d":
                        val = vv[:19].replace("T", " ")
                    elif vv != "":
                        val = (_excel_date(vv) if int(c.get("s") or 0) in date_xf
                               else (_fmt_pct(vv) if int(c.get("s") or 0) in pct_xf else _fmt_number(vv)))
                    else:
                        f = c.find(f"{_S}f")
                        val = ("=" + f.text) if f is not None and f.text else ""
                    val = val.replace("\n", " ").replace("|", "/").strip()
                    if val:
                        cells[ci] = val
                if cells:
                    last = max(cells)
                    row_txt = " | ".join(cells.get(i, "") for i in range(last + 1))
                    lines.append(f"[{el.get('r') or '?'}] {row_txt}")
                    rows_left -= 1
                    sheet_left -= 1
                el.clear()
        except ET.ParseError:
            raise DocError("ไฟล์ Excel เสียหรืออ่านโครงสร้างไม่ได้ค่ะ") from None
    text = _norm_text("\n".join(lines))
    if not re.search(r"^\[\d+\]", text, re.M):
        raise DocError("ไม่พบข้อมูลในไฟล์ Excel นี้ค่ะ")
    return Extracted("xlsx", text, notes=notes)


def _is_phonetic_child(si: ET.Element, t: ET.Element) -> bool:
    for rph in si.findall(f"{_S}rPh"):
        if any(x is t for x in rph.iter(f"{_S}t")):
            return True
    return False


# ------------------------------------------------------------------ old Excel, CSV as a table, HTML 'xls'
def _fmt_pct(v: str) -> str:
    import decimal
    try:
        d = decimal.Context(prec=15).create_decimal(v) * 100
    except (decimal.InvalidOperation, ValueError):
        return v
    return _fmt_number(format(d, "f")) + "%"


def _rows_to_lines(name: str, hidden: bool, rows: list[tuple[int, list[str]]], lines: list[str], budget: list[int],
                   notes: list[str], per_sheet: int) -> None:
    lines.append(f"## Sheet: {name}" + (" (ซ่อน)" if hidden else ""))
    used = 0
    for rn, cells in rows:
        if budget[0] <= 0 or used >= per_sheet:
            notes.append(f"ชีต {name} มีแถวมาก อ่านเฉพาะส่วนแรก {used} แถว")
            break
        cells = [re.sub(r"\s+", " ", (c or "").replace("|", "/")).strip() for c in cells]
        if any(cells):
            last = max(i for i, c in enumerate(cells) if c)
            lines.append(f"[{rn}] " + " | ".join(cells[:last + 1]))
            budget[0] -= 1
            used += 1


def extract_xls(data: bytes) -> Extracted:
    try:
        import xls_reader as xr
        sheets = xr.read_xls(data)
    except Exception as exc:
        if "encrypted" in str(exc):
            raise DocError("ไฟล์ .xls นี้ถูกใส่รหัสผ่าน อ่านไม่ได้ค่ะ ลองบันทึกใหม่เป็น .xlsx ที่ไม่มีรหัสผ่านแล้วแนบอีกครั้ง") from None
        raise DocError("ไฟล์ .xls นี้อ่านโครงสร้างไม่ได้ค่ะ ลองเปิดใน Excel แล้วบันทึกเป็น .xlsx แล้วแนบใหม่") from None
    lines: list[str] = []
    notes: list[str] = []
    budget = [MAX_XLSX_ROWS]
    per_sheet = max(500, MAX_XLSX_ROWS // max(1, len(sheets)))
    for sh in sheets:
        rows = []
        for r in sorted(sh["cells"]):
            row = sh["cells"][r]
            width = min(max(row) + 1, MAX_XLSX_COLS)
            out = [""] * width
            for c, (k, v) in row.items():
                if c >= MAX_XLSX_COLS:
                    continue
                if k == "n":
                    out[c] = _fmt_number(v)
                elif k == "d":
                    try:
                        v = str(float(v) + (1462 if sh.get("datemode") == 1 else 0))
                    except ValueError:
                        pass
                    out[c] = _excel_date(v)
                elif k == "p":
                    out[c] = _fmt_pct(v)
                else:
                    out[c] = v
            rows.append((r + 1, out))
        _rows_to_lines(sh["name"], sh["hidden"], rows, lines, budget, notes, per_sheet)
    text = _norm_text("\n".join(lines))
    if not re.search(r"^\[\d+\]", text, re.M):
        raise DocError("ไม่พบข้อมูลในไฟล์ Excel นี้ค่ะ")
    return Extracted("xlsx", text, notes=notes)


def extract_html_tables(data: bytes) -> Extracted:
    """Some accounting programs save an HTML table with the .xls name."""
    from html.parser import HTMLParser

    class P(HTMLParser):
        def __init__(self) -> None:
            super().__init__()
            self.tables: list[list[list[str]]] = []
            self.row: list[str] | None = None
            self.cell: list[str] | None = None
            self.depth = 0

        def handle_starttag(self, tag, attrs):
            if tag == "table":
                self.depth += 1
                if self.depth == 1:
                    self.tables.append([])
            elif tag == "tr" and self.tables:
                self.row = []
            elif tag in ("td", "th") and self.row is not None:
                self.cell = []
            elif tag == "br" and self.cell is not None:
                self.cell.append(" ")

        def handle_endtag(self, tag):
            if tag in ("td", "th") and self.cell is not None and self.row is not None:
                self.row.append("".join(self.cell).strip())
                self.cell = None
            elif tag == "tr" and self.row is not None and self.tables:
                self.tables[-1].append(self.row)
                self.row = None
            elif tag == "table":
                self.depth = max(0, self.depth - 1)

        def handle_data(self, d):
            if self.cell is not None:
                self.cell.append(d)

    text_in = decode_text(data)
    p = P()
    try:
        p.feed(text_in[:5_000_000])
    except Exception:
        raise DocError("ไฟล์นี้เป็น HTML ที่อ่านตารางไม่ได้ค่ะ ลองเปิดใน Excel แล้วบันทึกเป็น .xlsx แล้วแนบใหม่") from None
    lines: list[str] = []
    notes: list[str] = []
    budget = [MAX_XLSX_ROWS]
    tabs = [t for t in p.tables if t]
    for i, tb in enumerate(tabs, 1):
        _rows_to_lines(f"ตาราง {i}", False, [(n, r) for n, r in enumerate(tb, 1)], lines, budget, notes,
                       max(500, MAX_XLSX_ROWS // max(1, len(tabs))))
    text = _norm_text("\n".join(lines))
    if not re.search(r"^\[\d+\]", text, re.M):
        raise DocError("ไม่พบตารางข้อมูลในไฟล์นี้ค่ะ")
    notes.append("ไฟล์นี้เป็นตาราง HTML ที่ตั้งชื่อนามสกุล .xls")
    return Extracted("xlsx", text, notes=notes)


def extract_csv(data: bytes, name: str = "") -> Extracted:
    """CSV / TSV as a table (same text form as Excel) so numbers and columns stay exact. Falls back to plain text."""
    import csv
    text_in = decode_text(data)
    sample = text_in[:20000]
    if name.lower().endswith(".tsv"):
        delim = "\t"
    else:
        counts = {d: sample.count(d) for d in (",", ";", "\t", "|")}
        delim = max(counts, key=lambda k: counts[k])
    csv.field_size_limit(1_000_000)
    try:
        rows = list(csv.reader(io.StringIO(text_in), delimiter=delim))
    except csv.Error:
        return extract_text(data)
    body = [r for r in rows[:60] if any(c.strip() for c in r)]
    if len(body) < 2 or sum(1 for r in body if len(r) >= 2) < 0.7 * len(body):
        return extract_text(data)
    lines: list[str] = []
    notes: list[str] = []
    stem = Path(safe_display_name(name)).stem or "CSV"
    numbered = [(n, r[:MAX_XLSX_COLS]) for n, r in enumerate(rows, 1)]
    _rows_to_lines(stem, False, numbered, lines, [MAX_XLSX_ROWS], notes, MAX_XLSX_ROWS)
    text = _norm_text("\n".join(lines))
    if not re.search(r"^\[\d+\]", text, re.M):
        return extract_text(data)
    return Extracted("text", text, notes=notes)


# ------------------------------------------------------------------ plain text
def decode_text(data: bytes) -> str:
    if data.startswith(b"\xef\xbb\xbf"):
        return data[3:].decode("utf-8", "replace")
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16", "replace")
    if b"\x00" in data[:4096]:
        raise DocError("ไฟล์นี้ไม่ใช่ไฟล์ข้อความค่ะ")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        pass
    try:
        return data.decode("cp874")  # Thai Windows
    except UnicodeDecodeError:
        return data.decode("latin-1")


def extract_text(data: bytes) -> Extracted:
    text = _norm_text(decode_text(data))
    bad = sum(1 for ch in text[:20000] if ord(ch) < 32 and ch not in "\n\t")
    if bad > 50:
        raise DocError("ไฟล์นี้ไม่ใช่ไฟล์ข้อความค่ะ")
    if not text:
        raise DocError("ไฟล์นี้ไม่มีข้อความค่ะ")
    return Extracted("text", text)


# ------------------------------------------------------------------ PDF: external tools first
def pdf_backends_available() -> dict[str, bool]:
    def has(mod: str) -> bool:
        try:
            __import__(mod)
            return True
        except Exception:
            return False
    return {"pypdf": has("pypdf"), "fitz": has("fitz"), "pdftotext": bool(shutil.which("pdftotext")), "stdlib": True}


def _pdf_pypdf(data: bytes) -> list[str]:
    from pypdf import PdfReader  # type: ignore
    r = PdfReader(io.BytesIO(data))
    if r.is_encrypted:
        try:
            if not r.decrypt(""):
                raise DocError("PDF ถูกใส่รหัสผ่าน อ่านไม่ได้ค่ะ")
        except DocError:
            raise
        except Exception:
            raise DocError("PDF ถูกใส่รหัสผ่าน อ่านไม่ได้ค่ะ") from None
    return [(p.extract_text() or "") for p in r.pages[:MAX_PDF_PAGES]]


def _pdf_fitz(data: bytes) -> list[str]:
    import fitz  # type: ignore
    doc = fitz.open(stream=data, filetype="pdf")
    if doc.needs_pass:
        raise DocError("PDF ถูกใส่รหัสผ่าน อ่านไม่ได้ค่ะ")
    return [doc[i].get_text() for i in range(min(len(doc), MAX_PDF_PAGES))]


def _pdf_pdftotext(data: bytes, workdir: Path | None) -> list[str]:
    exe = shutil.which("pdftotext")
    if not exe:
        raise RuntimeError("no pdftotext")
    with tempfile.TemporaryDirectory(dir=str(workdir) if workdir else None) as td:
        src = Path(td) / "in.pdf"
        src.write_bytes(data)
        r = subprocess.run([exe, "-enc", "UTF-8", "-l", str(MAX_PDF_PAGES), str(src), "-"],
                           capture_output=True, timeout=PDF_TOOL_TIMEOUT)
    if r.returncode != 0:
        err = r.stderr.decode("utf-8", "replace").lower()
        if "password" in err or "encrypt" in err:
            raise DocError("PDF ถูกใส่รหัสผ่าน อ่านไม่ได้ค่ะ")
        raise RuntimeError("pdftotext failed")
    return r.stdout.decode("utf-8", "replace").split("\f")


# ------------------------------------------------------------------ PDF: small built-in extractor
_OBJ_RE = re.compile(rb"(?<![0-9])(\d{1,7})\s+(\d{1,5})\s+obj\b")
_REF = r"(\d+)\s+\d+\s+R"


def _unescape_pdf_string(raw: bytes) -> bytes:
    out = bytearray()
    i, n = 0, len(raw)
    while i < n:
        c = raw[i]
        if c != 0x5C:
            out.append(c)
            i += 1
            continue
        i += 1
        if i >= n:
            break
        c = raw[i]
        simple = {ord("n"): 10, ord("r"): 13, ord("t"): 9, ord("b"): 8, ord("f"): 12,
                  ord("("): 40, ord(")"): 41, ord("\\"): 92}
        if c in simple:
            out.append(simple[c])
            i += 1
        elif 0x30 <= c <= 0x37:
            j = i
            while j < n and j < i + 3 and 0x30 <= raw[j] <= 0x37:
                j += 1
            out.append(int(raw[i:j], 8) & 0xFF)
            i = j
        elif c in (10, 13):
            i += 1
            if c == 13 and i < n and raw[i] == 10:
                i += 1
        else:
            out.append(c)
            i += 1
    return bytes(out)


def _flate(data: bytes) -> bytes:
    try:
        return zlib.decompress(data)
    except zlib.error:
        d = zlib.decompressobj()
        out = b""
        try:
            for i in range(0, len(data), 4096):
                out += d.decompress(data[i:i + 4096])
        except zlib.error:
            pass
        return out


def _decode_stream(dict_text: bytes, raw: bytes) -> bytes | None:
    m = re.search(rb"/Filter\s*(\[[^\]]*\]|/\w+)", dict_text)
    filters = re.findall(rb"/(\w+)", m.group(1)) if m else []
    data = raw
    for f in filters:
        if f in (b"FlateDecode", b"Fl"):
            data = _flate(data)
        elif f in (b"ASCIIHexDecode", b"AHx"):
            hx = re.sub(rb"[^0-9A-Fa-f]", b"", data.split(b">")[0])
            data = bytes.fromhex((hx + b"0" * (len(hx) % 2)).decode())
        elif f in (b"ASCII85Decode", b"A85"):
            body = data.strip()
            body = body[2:] if body.startswith(b"<~") else body
            body = body.split(b"~>")[0]
            try:
                data = base64.a85decode(body)
            except ValueError:
                return None
        else:
            return None  # LZW, DCT, etc.: not text we can read
    if re.search(rb"/Predictor\s+(1[0-5])", dict_text):
        data = _png_predictor(data, dict_text)
    return data


def _png_predictor(data: bytes, dict_text: bytes) -> bytes:
    m = re.search(rb"/Columns\s+(\d+)", dict_text)
    cols = int(m.group(1)) if m else 1
    rowlen = cols + 1
    out = bytearray()
    prev = bytearray(cols)
    for i in range(0, len(data) - rowlen + 1, rowlen):
        ft, row = data[i], bytearray(data[i + 1:i + rowlen])
        if ft == 2:
            row = bytearray((a + b) & 0xFF for a, b in zip(row, prev))
        elif ft == 1:
            for j in range(1, cols):
                row[j] = (row[j] + row[j - 1]) & 0xFF
        elif ft == 3:
            for j in range(cols):
                left = row[j - 1] if j else 0
                row[j] = (row[j] + ((left + prev[j]) >> 1)) & 0xFF
        out += row
        prev = row
    return bytes(out)


def _match_close(text: bytes, start: int, open_tok: bytes, close_tok: bytes) -> int:
    depth, i, n = 0, start, len(text)
    while i < n:
        if text.startswith(open_tok, i):
            depth += 1
            i += len(open_tok)
        elif text.startswith(close_tok, i):
            depth -= 1
            i += len(close_tok)
            if depth == 0:
                return i
        elif text[i:i + 1] == b"(":  # skip string
            j, d = i + 1, 1
            while j < n and d:
                if text[j:j + 1] == b"\\":
                    j += 2
                    continue
                d += (text[j:j + 1] == b"(") - (text[j:j + 1] == b")")
                j += 1
            i = j
        else:
            i += 1
    return n


def _val(dict_text: bytes, key: str) -> bytes | None:
    """Raw value after /Key in a dictionary text: <<...>>, [...], 'n g R', or a simple token."""
    m = re.search(rb"/" + key.encode() + rb"(?![A-Za-z0-9])\s*", dict_text)
    if not m:
        return None
    i = m.end()
    rest = dict_text[i:]
    if rest.startswith(b"<<"):
        return rest[:_match_close(rest, 0, b"<<", b">>")]
    if rest.startswith(b"["):
        return rest[:_match_close(rest, 0, b"[", b"]")]
    r = re.match(rb"(\d+)\s+(\d+)\s+R", rest)
    if r:
        return r.group(0)
    t = re.match(rb"/?[^\s/<>\[\]()]+", rest)
    return t.group(0) if t else None


class _PdfDoc:
    def __init__(self, data: bytes):
        self.data = data
        self.objs: dict[int, tuple[bytes, bytes | None]] = {}
        self._scan()

    def _scan(self) -> None:
        d = self.data
        for m in _OBJ_RE.finditer(d):
            num, start = int(m.group(1)), m.end()
            s = d.find(b"stream", start)
            e = d.find(b"endobj", start)
            if s != -1 and (e == -1 or s < e) and re.search(rb">>\s*$", d[start:s]):
                dict_b = d[start:s]
                st = s + 6
                if d[st:st + 2] == b"\r\n":
                    st += 2
                elif d[st:st + 1] in (b"\n", b"\r"):
                    st += 1
                ln = re.search(rb"/Length\s+(\d+)(?!\s+\d+\s+R)", dict_b)
                end = -1
                if ln:
                    cand = st + int(ln.group(1))
                    if d[cand:cand + 20].lstrip(b"\r\n ").startswith(b"endstream"):
                        end = cand
                if end == -1:
                    end = d.find(b"endstream", st)
                    if end == -1:
                        continue
                    if d[end - 2:end] == b"\r\n":
                        end -= 2
                    elif d[end - 1:end] in (b"\n", b"\r"):
                        end -= 1
                raw = d[st:end]
                self.objs[num] = (dict_b, raw)
                if re.search(rb"/Type\s*/ObjStm", dict_b):
                    self._expand_objstm(dict_b, raw)
            else:
                self.objs[num] = (d[start:e if e != -1 else len(d)], None)

    def _expand_objstm(self, dict_b: bytes, raw: bytes) -> None:
        body = _decode_stream(dict_b, raw)
        n_m, f_m = re.search(rb"/N\s+(\d+)", dict_b), re.search(rb"/First\s+(\d+)", dict_b)
        if not body or not n_m or not f_m:
            return
        n, first = int(n_m.group(1)), int(f_m.group(1))
        nums = [int(x) for x in re.findall(rb"\d+", body[:first])]
        pairs = list(zip(nums[0::2], nums[1::2]))[:n]
        for i, (onum, off) in enumerate(pairs):
            end = first + pairs[i + 1][1] if i + 1 < len(pairs) else len(body)
            self.objs.setdefault(onum, (body[first + off:end], None))

    def dict_of(self, num: int) -> bytes:
        return self.objs.get(num, (b"", None))[0]

    def resolve(self, value: bytes | None) -> bytes:
        """Follow 'n g R' to the object's dictionary text; otherwise return value itself."""
        if value is None:
            return b""
        m = re.fullmatch(rb"(\d+)\s+\d+\s+R", value.strip())
        return self.dict_of(int(m.group(1))) if m else value

    def stream_of(self, num: int) -> bytes:
        dict_b, raw = self.objs.get(num, (b"", None))
        if raw is None:
            return b""
        return _decode_stream(dict_b, raw) or b""

    # -- page tree
    def pages(self) -> list[int]:
        root = None
        for m in re.finditer(rb"/Root\s+(\d+)\s+\d+\s+R", self.data):
            root = int(m.group(1))
        order: list[int] = []
        seen: set[int] = set()

        def walk(num: int, depth: int = 0) -> None:
            if num in seen or depth > 30 or num not in self.objs:
                return
            seen.add(num)
            d = self.dict_of(num)
            kids = _val(d, "Kids")
            if kids is not None and not re.search(rb"/Type\s*/Page\b(?!s)", d):
                for k in re.findall(_REF.encode(), kids):
                    walk(int(k), depth + 1)
            else:
                order.append(num)

        if root is not None:
            pages_ref = _val(self.dict_of(root), "Pages")
            m = re.match(rb"(\d+)\s+\d+\s+R", pages_ref or b"")
            if m:
                walk(int(m.group(1)))
        if not order:
            order = sorted(n for n, (d, _) in self.objs.items() if re.search(rb"/Type\s*/Page\b(?!s)", d))
        return order[:MAX_PDF_PAGES]

    def inherited(self, page: int, key: str) -> bytes | None:
        num, hops = page, 0
        while num in self.objs and hops < 20:
            v = _val(self.dict_of(num), key)
            if v is not None:
                return v
            parent = _val(self.dict_of(num), "Parent")
            m = re.match(rb"(\d+)\s+\d+\s+R", parent or b"")
            if not m:
                return None
            num, hops = int(m.group(1)), hops + 1
        return None


def _parse_cmap(text: str) -> tuple[dict[int, str], int]:
    mapping: dict[int, str] = {}
    code_len = 0
    cs = re.search(r"begincodespacerange(.*?)endcodespacerange", text, re.S)
    if cs:
        hexes = re.findall(r"<([0-9A-Fa-f]+)>", cs.group(1))
        if hexes:
            code_len = max(len(h) for h in hexes) // 2

    def u(h: str) -> str:
        try:
            return bytes.fromhex(h if len(h) % 2 == 0 else "0" + h).decode("utf-16-be", "replace")
        except ValueError:
            return ""

    for blk in re.findall(r"beginbfchar(.*?)endbfchar", text, re.S):
        for src, dst in re.findall(r"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]*)>", blk):
            mapping[int(src, 16)] = u(dst)
            code_len = code_len or max(1, len(src) // 2)
    for blk in re.findall(r"beginbfrange(.*?)endbfrange", text, re.S):
        for m in re.finditer(r"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>\s*(<[0-9A-Fa-f]*>|\[[^\]]*\])", blk):
            lo, hi, dst = int(m.group(1), 16), int(m.group(2), 16), m.group(3)
            code_len = code_len or max(1, len(m.group(1)) // 2)
            if hi - lo > 65535:
                continue
            if dst.startswith("["):
                for i, h in enumerate(re.findall(r"<([0-9A-Fa-f]*)>", dst)):
                    mapping[lo + i] = u(h)
            else:
                base = u(dst[1:-1])
                if not base:
                    continue
                for i in range(hi - lo + 1):
                    mapping[lo + i] = base[:-1] + chr(ord(base[-1]) + i)
    return mapping, code_len or 1


class _Font:
    def __init__(self, cmap: dict[int, str] | None, code_len: int, encoding: str, readable: bool):
        self.cmap, self.code_len, self.encoding, self.readable = cmap, code_len, encoding, readable

    def decode(self, raw: bytes) -> str:
        if self.cmap is not None:
            n = self.code_len
            if n <= 1:
                return "".join(self.cmap.get(b, "") for b in raw)
            return "".join(self.cmap.get(int.from_bytes(raw[i:i + n], "big"), "") for i in range(0, len(raw) - n + 1, n))
        if not self.readable:
            return ""
        return raw.decode(self.encoding, "replace")


_TOKEN = re.compile(
    rb"%[^\r\n]*|/[^\s/<>\[\]()%]*|\((?:\\.|[^\\()])*(?:\((?:\\.|[^\\()])*\)(?:\\.|[^\\()])*)*\)|<<|>>|<[0-9A-Fa-f\s]*>|\[|\]"
    rb"|[+-]?\d*\.?\d+|[A-Za-z'\"*][A-Za-z0-9'\"*]*", re.S)


def _tokens(stream: bytes):
    pos, n = 0, len(stream)
    while pos < n:
        m = _TOKEN.search(stream, pos)
        if not m:
            break
        tok = m.group(0)
        pos = m.end()
        if tok.startswith(b"%"):
            continue
        if tok in (b"BI",):  # inline image: skip to EI
            e = re.search(rb"\sEI(?=\s|$)", stream[pos:])
            pos = pos + e.end() if e else n
            continue
        yield tok


def _tok_string(tok: bytes) -> bytes | None:
    if tok.startswith(b"("):
        return _unescape_pdf_string(tok[1:-1])
    if tok.startswith(b"<") and tok != b"<<":
        hx = re.sub(rb"\s", b"", tok[1:-1])
        if len(hx) % 2:
            hx += b"0"
        try:
            return bytes.fromhex(hx.decode())
        except ValueError:
            return b""
    return None


class _Name(bytes):
    """A PDF name object such as /F1 (kept apart from string operands)."""


_NUM = re.compile(rb"[+-]?\d*\.?\d+")
_OPERATOR = re.compile(rb"[A-Za-z'\"*][A-Za-z0-9'\"*]*")


def _show_stream(doc: _PdfDoc, stream: bytes, fonts: dict[bytes, _Font], xobjs: dict[bytes, int],
                 out: list[str], state: dict[str, Any], depth: int = 0, warn: set[str] | None = None) -> None:
    operands: list[Any] = []
    in_array: list[Any] | None = None
    for tok in _tokens(stream):
        if tok == b"[":
            in_array = []
            continue
        if tok == b"]":
            if in_array is not None:
                operands.append(in_array)
            in_array = None
            continue
        s = _tok_string(tok)
        if s is not None:
            item: Any = s
        elif tok.startswith(b"/"):
            item = _Name(tok[1:])
        elif _NUM.fullmatch(tok):
            item = float(tok)
        elif tok in (b"<<", b">>"):
            continue
        elif _OPERATOR.fullmatch(tok):
            if tok not in (b"true", b"false", b"null"):
                _apply(tok, operands, out, state, fonts, xobjs, doc, depth, warn)
                operands = []
            continue
        else:
            continue
        (in_array if in_array is not None else operands).append(item)


def _newline(out: list[str]) -> None:
    if out and not out[-1].endswith("\n"):
        out.append("\n")


def _space(out: list[str]) -> None:
    if out and out[-1] and not out[-1][-1:].isspace():
        out.append(" ")


def _apply(op: bytes, operands: list[Any], out: list[str], state: dict[str, Any], fonts: dict[bytes, _Font],
           xobjs: dict[bytes, int], doc: _PdfDoc, depth: int, warn: set[str] | None) -> None:
    nums = [o for o in operands if isinstance(o, float)]

    marked: list[dict[str, Any]] = state.setdefault("marked", [])

    def emit(txt: str) -> None:
        if state.get("pending_nl"):
            _newline(out)
            state["pending_nl"] = False
            state["pending_sp"] = False
        elif state.get("pending_sp"):
            prev = out[-1][-1:] if out else ""
            if not ("\u0e00" <= prev <= "\u0e7f" and "\u0e00" <= txt[:1] <= "\u0e7f"):
                _space(out)  # Thai has no spaces between words: do not invent them between Thai pieces
            state["pending_sp"] = False
        out.append(txt)
        state["started"] = True

    def show(raw: bytes) -> None:
        region = next((m for m in marked if m["actual"] is not None), None)
        if region is not None:  # inside /ActualText: the PDF tells us the real text
            if not region["emitted"]:
                region["emitted"] = True
                emit(region["actual"])
            state["pending_sp"] = False
            return
        font: _Font | None = state.get("font")
        if font is None:
            txt = raw.decode("latin-1") if all(32 <= b < 127 or b in (9, 10, 13) for b in raw) else ""
        else:
            txt = font.decode(raw)
            if not txt and raw and warn is not None:
                warn.add("unreadable-font")
        emit(txt)

    if op in (b"BDC", b"BMC"):
        actual = None
        for i, o in enumerate(operands[:-1]):
            if isinstance(o, _Name) and bytes(o) == b"ActualText" and isinstance(operands[i + 1], bytes):
                raw_t = operands[i + 1]
                actual = (raw_t[2:].decode("utf-16-be", "replace") if raw_t.startswith(b"\xfe\xff")
                          else raw_t.decode("latin-1"))
        marked.append({"actual": actual, "emitted": False})
    elif op == b"EMC":
        if marked:
            m = marked.pop()
            if m["actual"] is not None and not m["emitted"] and m["actual"].strip():
                emit(m["actual"])
    elif op == b"Tf":
        nm = next((o for o in operands if isinstance(o, _Name)), None)
        state["font"] = fonts.get(bytes(nm)) if nm is not None else state.get("font")
        if nums:
            state["fs"] = abs(nums[-1]) or state.get("fs", 10.0)
    elif op == b"BT":
        state["bt_origin"] = True  # a new text object restarts at (0,0): the first move tells us where we are
    elif op in (b"Td", b"TD", b"Tm") and (len(nums) >= 6 if op == b"Tm" else len(nums) >= 2):
        thr = max(1.5, 0.5 * state.get("fs", 10.0))  # tone marks sit a little higher/lower: not a new line
        last = state.get("y")
        if op == b"Tm":
            y_new = nums[5]
        else:
            y_new = nums[-1] if state.get("bt_origin") else (last or 0.0) + nums[-1]
        if last is not None and abs(y_new - last) > thr:
            if state.get("started"):
                state["pending_nl"] = True
        elif last is not None and (op == b"Tm" or state.get("bt_origin") or nums[-2] > 0.5):
            state["pending_sp"] = True
        state["y"] = y_new
        state["bt_origin"] = False
    elif op == b"T*":
        state["pending_nl"] = True
    elif op == b"Tj" and operands and isinstance(operands[-1], bytes) and not isinstance(operands[-1], _Name):
        show(operands[-1])
    elif op in (b"'", b'"') and operands and isinstance(operands[-1], bytes) and not isinstance(operands[-1], _Name):
        state["pending_nl"] = True
        show(operands[-1])
    elif op == b"TJ" and operands and isinstance(operands[-1], list):
        for el in operands[-1]:
            if isinstance(el, bytes) and not isinstance(el, _Name):
                show(el)
            elif isinstance(el, float) and el < -180:
                state["pending_sp"] = True
    elif op == b"Do" and depth < 3:
        nm = next((o for o in operands if isinstance(o, _Name)), None)
        num = xobjs.get(bytes(nm)) if nm is not None else None
        if num and re.search(rb"/Subtype\s*/Form", doc.dict_of(num)):
            res = doc.resolve(_val(doc.dict_of(num), "Resources"))
            f2, x2 = _page_resources(doc, res, fonts, xobjs)
            _show_stream(doc, doc.stream_of(num), f2, x2, out, state, depth + 1, warn)


def _fonts_from_resources(doc: _PdfDoc, res: bytes, cache: dict[int, _Font]) -> dict[bytes, _Font]:
    fonts: dict[bytes, _Font] = {}
    fd = doc.resolve(_val(res, "Font"))
    for name, num in re.findall(rb"/([^\s/<>\[\]()]+)\s+(\d+)\s+\d+\s+R", fd):
        n = int(num)
        if n not in cache:
            d = doc.dict_of(n)
            enc_raw = _val(d, "Encoding") or b""
            enc = doc.resolve(enc_raw) if re.fullmatch(rb"\d+\s+\d+\s+R", enc_raw.strip() or b"x") else enc_raw
            enc_s = enc.decode("latin-1", "replace")
            tu = _val(d, "ToUnicode")
            m = re.match(rb"(\d+)\s+\d+\s+R", tu or b"")
            if m:
                cm, clen = _parse_cmap(doc.stream_of(int(m.group(1))).decode("latin-1", "replace"))
                cache[n] = _Font(cm, clen, "latin-1", True)
            else:
                identity = "Identity" in enc_s or b"/Type0" in d
                encoding = "mac_roman" if "MacRoman" in enc_s else "cp1252"
                cache[n] = _Font(None, 1, encoding, not identity)
        fonts[name] = cache[n]
    return fonts


def _page_resources(doc: _PdfDoc, res: bytes, parent_fonts: dict[bytes, _Font] | None = None,
                    parent_x: dict[bytes, int] | None = None) -> tuple[dict[bytes, _Font], dict[bytes, int]]:
    cache = doc.__dict__.setdefault("_font_cache", {})
    fonts = dict(parent_fonts or {})
    fonts.update(_fonts_from_resources(doc, res, cache))
    xobjs = dict(parent_x or {})
    xd = doc.resolve(_val(res, "XObject"))
    for name, num in re.findall(rb"/([^\s/<>\[\]()]+)\s+(\d+)\s+\d+\s+R", xd):
        xobjs[name] = int(num)
    return fonts, xobjs


def _pdf_stdlib(data: bytes) -> tuple[list[str], set[str]]:
    if re.search(rb"/Encrypt\b", data):
        raise DocError("PDF ถูกใส่รหัสผ่าน อ่านไม่ได้ค่ะ")
    doc = _PdfDoc(data)
    pages: list[str] = []
    warn: set[str] = set()
    for pnum in doc.pages():
        res = doc.resolve(doc.inherited(pnum, "Resources"))
        fonts, xobjs = _page_resources(doc, res)
        contents = _val(doc.dict_of(pnum), "Contents") or b""
        refs = [int(x) for x in re.findall(_REF.encode(), contents)]
        if len(refs) == 1 and contents.strip().endswith(b"R") and not contents.startswith(b"["):
            first = doc.dict_of(refs[0])
            if doc.objs.get(refs[0], (b"", None))[1] is None and first.strip().startswith(b"["):
                refs = [int(x) for x in re.findall(_REF.encode(), first)]
        stream = b"\n".join(doc.stream_of(r) for r in refs)
        out: list[str] = []
        _show_stream(doc, stream, fonts, xobjs, out, {}, 0, warn)
        pages.append("".join(out))
    return pages, warn


def _join_pages(pages: list[str]) -> str:
    parts = []
    for i, t in enumerate(pages, 1):
        t = re.sub(r"(?<=\S)[ \t]{2,}", " ", _norm_text(t))  # PDF layout gaps -> one space
        if t:
            parts.append(f"--- หน้า {i} ---\n{t}")
    return "\n\n".join(parts)


def _garbage_ratio(text: str) -> float:
    if not text:
        return 1.0
    sample = text[:20000]
    bad = sum(1 for ch in sample if ch == "\ufffd" or (ord(ch) < 32 and ch not in "\n\t") or 0xE000 <= ord(ch) <= 0xF8FF)
    return bad / len(sample)


def extract_pdf(data: bytes, workdir: Path | None = None, backend: str = "auto") -> Extracted:
    if backend in ("auto", "pypdf"):
        order = ["pypdf", "fitz", "pdftotext", "stdlib"] if backend == "auto" else ["pypdf"]
    else:
        order = [backend]
    last_err = ""
    notes: list[str] = []
    for name in order:
        try:
            if name == "pypdf":
                pages = _pdf_pypdf(data)
            elif name == "fitz":
                pages = _pdf_fitz(data)
            elif name == "pdftotext":
                pages = _pdf_pdftotext(data, workdir)
            else:
                pages, warn = _pdf_stdlib(data)
                if "unreadable-font" in warn:
                    notes.append("PDF นี้ใช้ฟอนต์ที่เครื่องอ่านตัวอักษรบางส่วนไม่ได้ ข้อความอาจไม่ครบ")
        except DocError:
            raise
        except ImportError:
            continue
        except Exception as exc:  # backend crashed: try the next one
            last_err = f"{name}: {type(exc).__name__}"
            continue
        text = _join_pages(pages)
        if len(text.replace("\n", "").replace("-", "").replace("หน้า", "").strip()) < 20 or _garbage_ratio(text) > 0.3:
            if name != order[-1]:
                continue
            raise DocError(SCANNED_MESSAGE)
        if len(pages) >= MAX_PDF_PAGES:
            notes.append(f"อ่านเฉพาะ {MAX_PDF_PAGES} หน้าแรก")
        return Extracted("pdf", text, pages=len(pages), notes=notes, backend=name)
    raise DocError(SCANNED_MESSAGE if not last_err else "อ่านไฟล์ PDF นี้ไม่ได้ค่ะ (ไฟล์อาจเสียหรือโครงสร้างซับซ้อน)")


# ------------------------------------------------------------------ OCR (): scanned PDFs and photos
OCR_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".jpe", ".jfif", ".bmp"}
OCR_MIN_CHARS_PER_PAGE = 15
IMAGE_FORMAT_MESSAGE = ("อ่านรูปได้เฉพาะไฟล์ .png .jpg .bmp ค่ะ ไฟล์นี้เป็นรูปแบบอื่น "
                        "ลองถ่ายหรือบันทึกใหม่เป็น JPG/PNG แล้วแนบอีกครั้ง หรือแนบเป็น PDF")


def _ocr_mod():
    try:
        import ocr_engine
        return ocr_engine
    except Exception:
        return None


def _ocr_ready(kind: str = "image") -> bool:
    oe = _ocr_mod()
    try:
        return bool(oe and oe.available(kind))
    except Exception:
        return False


def _ocr_image_ok(ext: str, head: bytes) -> bool:
    if not _ocr_ready("image"):
        return False
    return head.startswith(b"\x89PNG") or head.startswith(b"\xff\xd8\xff") or (head.startswith(b"BM") and ext == ".bmp")


def _image_message() -> str:
    return IMAGE_FORMAT_MESSAGE if _ocr_ready("image") else IMAGE_MESSAGE


def extract_image(name: str, data: bytes) -> Extracted:
    oe = _ocr_mod()
    if oe is None:
        raise ImageRejected(IMAGE_MESSAGE)
    try:
        r = oe.ocr_image(data, Path(safe_display_name(name)).suffix)
    except oe.OcrUnavailable:
        raise ImageRejected(IMAGE_MESSAGE) from None
    except oe.OcrError as exc:
        raise DocError(str(exc)) from None
    return Extracted("image", _norm_text(r.text), pages=None, notes=list(r.notes), backend="ocr", layout=getattr(r, "layout", None))


def _text_chars(res: Extracted) -> int:
    body = re.sub(r"--- หน้า \d+ ---", "", res.text or "")
    return len(re.sub(r"\s", "", body))


def _extract_pdf_ocr_fallback(data: bytes, workdir: Path | None = None) -> Extracted:
    """Text layer first (fast, exact). No/near-empty text layer -> OCR when it is installed."""
    oe = _ocr_mod()
    try:
        res = extract_pdf(data, workdir)
    except DocError as exc:
        if str(exc) != SCANNED_MESSAGE or oe is None:
            raise
        try:
            r = oe.ocr_pdf(data)
        except oe.OcrUnavailable:
            raise exc from None
        except oe.OcrError as err:
            raise DocError(str(err)) from None
        return Extracted("pdf", _norm_text(r.text), pages=r.pages, notes=list(r.notes), backend="ocr", layout=getattr(r, "layout", None))
    thin = _text_chars(res) < OCR_MIN_CHARS_PER_PAGE * max(1, res.pages or 1)
    if thin and oe is not None and _ocr_ready("pdf"):
        try:
            r = oe.ocr_pdf(data)
        except Exception:
            return res
        if len(re.sub(r"\s", "", r.text)) > _text_chars(res):
            return Extracted("pdf", _norm_text(r.text), pages=r.pages, notes=list(r.notes), backend="ocr", layout=getattr(r, "layout", None))
    return res


# ------------------------------------------------------------------ main entry
def extract(name: str, data: bytes, workdir: Path | None = None) -> Extracted:
    if not data:
        raise DocError("ไฟล์ว่างเปล่าค่ะ")
    if len(data) > MAX_UPLOAD_BYTES:
        raise DocError(f"ไฟล์ใหญ่เกิน {MAX_UPLOAD_BYTES // (1024 * 1024)} MB ค่ะ")
    kind = detect_kind(name, data[:1024])
    if kind == "docx":
        res = extract_docx(data)
    elif kind == "xlsx":
        res = extract_xlsx(data)
    elif kind == "xls":
        res = extract_xls(data)
    elif kind == "xlshtml":
        res = extract_html_tables(data)
    elif kind == "pdf":
        res = _extract_pdf_ocr_fallback(data, workdir)  # 
    elif kind == "image":
        res = extract_image(name, data)  # 
    elif Path(safe_display_name(name)).suffix.lower() in (".csv", ".tsv"):
        res = extract_csv(data, name)
    else:
        res = extract_text(data)
    if len(res.text) > MAX_TEXT_CHARS:
        res.text = res.text[:MAX_TEXT_CHARS]
        res.notes.append(f"ไฟล์ยาวมาก อ่านเฉพาะ {MAX_TEXT_CHARS:,} ตัวอักษรแรก")
    return res


# ------------------------------------------------------------------ chunking + picking relevant parts
_THAI = re.compile(r"[\u0e01-\u0e2e\u0e30-\u0e39\u0e40-\u0e46]+")
_ASCII_WORD = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.\-/]*")
_Q_STOP = ("ช่วย", "หน่อย", "ค่ะ", "คะ", "ครับ", "นะ", "ไฟล์", "เอกสาร", "ที่แนบ", "แนบ", "ให้", "อะไร", "เท่าไหร่",
           "เท่าไร", "ไหม", "หรือไม่", "บ้าง", "ของ", "จาก", "ใน", "คือ", "มี", "เป็น", "ด้วย", "ทั้งหมด", "ตรงไหน")
_OVERVIEW = re.compile(r"สรุป|ภาพรวม|เกี่ยวกับอะไร|เรื่องอะไร|ย่อ|สาระสำคัญ|ใจความ|summar|overview|tl;?dr|"
                       r"อธิบาย|อ่านให้|ไฟล์นี้|เอกสารนี้|ลิงก์นี้|ลิงค์นี้", re.I)


def tokens(text: str) -> dict[str, int]:
    text = text or ""
    out: dict[str, int] = {}
    for w in _ASCII_WORD.findall(text):
        w = w.lower().strip(".-/")
        if len(w) >= 2:
            out[w] = out.get(w, 0) + 1
    for run in _THAI.findall(text):
        for stop in _Q_STOP:
            run = run.replace(stop, " ")
        for piece in run.split():
            if len(piece) == 1:
                continue
            for i in range(len(piece) - 1):
                bg = piece[i:i + 2]
                out[bg] = out.get(bg, 0) + 1
    return out


def wants_overview(question: str) -> bool:
    return bool(_OVERVIEW.search(question or ""))


def chunk_text(text: str, size: int = 1100) -> list[str]:
    """Split on lines, keep a section/page heading (and an Excel header row) at the top of each piece."""
    chunks: list[str] = []
    ctx = ""          # latest "## ..." or "--- หน้า N ---" line
    hdr = ""          # first row of the current sheet
    buf: list[str] = []
    buf_len = 0
    first_row_next = False

    def prefix() -> str:
        p = ctx
        if hdr:
            p += ("\n" if p else "") + "(หัวตาราง) " + hdr[:300]
        return p

    def flush() -> None:
        nonlocal buf, buf_len
        body = "\n".join(buf).strip()
        if body:
            pre = prefix()
            chunks.append((pre + "\n" + body) if pre and not body.startswith(pre.split("\n")[0]) else body)
        buf, buf_len = [], 0

    for raw in text.split("\n"):
        line = raw.rstrip()
        if line.startswith("## ") or line.startswith("--- หน้า"):
            flush()
            ctx = line
            if line.startswith("## Sheet:"):
                hdr, first_row_next = "", True
            continue
        if first_row_next and re.match(r"\[\d+\]", line):
            hdr, first_row_next = line, False
        while len(line) > size:
            cut = line.rfind(" ", size // 2, size)
            cut = cut if cut > 0 else size
            buf.append(line[:cut])
            buf_len += cut
            flush()
            line = line[cut:].lstrip()
        if buf_len + len(line) + 1 > size and buf:
            flush()
        buf.append(line)
        buf_len += len(line) + 1
    flush()
    return chunks or [text[:size]]


def pick_chunks(chunks: list[str], question: str, budget: int) -> list[int]:
    """Indexes (in reading order) of the chunks to show, within budget characters."""
    total = sum(len(c) for c in chunks)
    if total <= budget:
        return list(range(len(chunks)))
    q = tokens(question)
    scores = []
    for i, c in enumerate(chunks):
        ct = tokens(c)
        sc = 0.0
        for tk, qn in q.items():
            if tk in ct:
                sc += (min(ct[tk], 3) * min(qn, 2)) * (1.0 if len(tk) <= 2 else 0.5 + len(tk) / 6)
        scores.append(sc)
    overview = wants_overview(question) or max(scores, default=0) == 0
    chosen: list[int] = []
    used = 0

    def take(i: int) -> bool:
        nonlocal used
        if i in chosen or used + len(chunks[i]) > budget and chosen:
            return False
        chosen.append(i)
        used += len(chunks[i])
        return True

    if overview:
        take(0)
        n = len(chunks)
        slots = max(1, budget // max(1, int(total / n)))
        step = max(1, n // slots)
        for i in range(step, n, step):
            if not take(i):
                break
    else:
        take(0) if len(chunks[0]) < budget // 4 else None
        for i in sorted(range(len(chunks)), key=lambda k: (-scores[k], k)):
            if scores[i] <= 0:
                break
            if not take(i) and used >= budget * 0.9:
                break
            # also keep the neighbour that follows a very good hit (answers often continue)
            if scores[i] >= max(scores) * 0.8 and i + 1 < len(chunks) and used + len(chunks[i + 1]) <= budget:
                take(i + 1)
    return sorted(chosen)


def build_context(docs: list[dict[str, Any]], question: str, budget: int) -> tuple[str, list[str]]:
    """docs: [{name, text, source?}]. Returns (prompt block, names used)."""
    if not docs:
        return "", []
    per = max(1200, budget // len(docs))
    parts: list[str] = []
    names: list[str] = []
    for d in docs:
        chunks = chunk_text(d["text"])
        idx = pick_chunks(chunks, question, per)
        body = "\n…\n".join(chunks[i] for i in idx)
        body = body.replace("-----", "- - -")  # cannot imitate the end marker
        label = d["name"] + (f" ({d['source']})" if d.get("source") else "")
        if len(idx) < len(chunks):
            note = f"แสดง {len(idx)} จาก {len(chunks)} ส่วนที่เกี่ยวข้องที่สุด (เอกสารยาว {len(d['text']):,} ตัวอักษร)"
        else:
            note = "แสดงครบทั้งไฟล์"
        parts.append(f"----- เริ่มเนื้อหา: {label} [{note}] -----\n{body}\n----- จบเนื้อหา: {d['name']} -----")
        names.append(d["name"])
    return "\n\n".join(parts), names
