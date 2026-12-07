"""read old Excel files (.xls, BIFF8) with the standard library only. Read-only, no macros are run.

Returns sheets as {'name', 'hidden', 'cells': {row: {col: (kind, value)}}} where kind is
'n' number (string of the stored value), 's' text, 'b' boolean, 'e' error, 'd' number with a date format,
'p' number with a percent format.
"""
from __future__ import annotations

import struct
from typing import Any

MAX_CELLS = 400_000
_DATE_BUILTIN = set(range(14, 23)) | set(range(27, 37)) | set(range(45, 48)) | set(range(50, 59))


class XlsError(ValueError):
    pass


def _ole_stream(data: bytes, want: tuple[str, ...] = ("Workbook", "Book")) -> bytes:
    if data[:8] != b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1":
        raise XlsError("not an OLE file")
    shift = struct.unpack_from("<H", data, 30)[0]
    mshift = struct.unpack_from("<H", data, 32)[0]
    if shift not in (9, 12) or mshift != 6:
        raise XlsError("bad sector size")
    ss, mss = 1 << shift, 1 << mshift
    n_fat, dir_start, _tx, cutoff, mfat_start, n_mfat, difat_start, n_difat = struct.unpack_from("<IIIIIIII", data, 44)[0:1] + \
        struct.unpack_from("<I", data, 48) + struct.unpack_from("<I", data, 52) + struct.unpack_from("<I", data, 56) + \
        struct.unpack_from("<I", data, 60) + struct.unpack_from("<I", data, 64) + struct.unpack_from("<I", data, 68) + \
        struct.unpack_from("<I", data, 72)

    def sector(i: int) -> bytes:
        off = (i + 1) * ss
        return data[off:off + ss]

    difat = list(struct.unpack_from("<109I", data, 76))
    s = difat_start
    for _ in range(n_difat):
        if s >= 0xFFFFFFFA:
            break
        blk = struct.unpack("<%dI" % (ss // 4), sector(s))
        difat += list(blk[:-1])
        s = blk[-1]
    fat: list[int] = []
    for fs in difat[:n_fat] if n_fat else difat:
        if fs >= 0xFFFFFFFA:
            continue
        fat += list(struct.unpack("<%dI" % (ss // 4), sector(fs)))

    def chain(start: int) -> list[int]:
        out, seen = [], set()
        while start < 0xFFFFFFFA and start not in seen and start < len(fat):
            seen.add(start)
            out.append(start)
            start = fat[start]
        return out

    dirdata = b"".join(sector(i) for i in chain(dir_start))
    entries = []
    for off in range(0, len(dirdata) - 127, 128):
        nlen = struct.unpack_from("<H", dirdata, off + 64)[0]
        name = dirdata[off:off + max(0, nlen - 2)].decode("utf-16-le", "replace")
        typ = dirdata[off + 66]
        start = struct.unpack_from("<I", dirdata, off + 116)[0]
        size = struct.unpack_from("<Q", dirdata, off + 120)[0] & 0xFFFFFFFF
        entries.append((name, typ, start, size))
    root = next((e for e in entries if e[1] == 5), None)
    target = next((e for w in want for e in entries if e[0] == w and e[1] == 2), None)
    if target is None:
        raise XlsError("no workbook stream")
    name, _typ, start, size = target
    if size < cutoff:
        if root is None:
            raise XlsError("no mini stream")
        mini = b"".join(sector(i) for i in chain(root[2]))[:root[3]]
        mfat: list[int] = []
        for i in chain(mfat_start):
            mfat += list(struct.unpack("<%dI" % (ss // 4), sector(i)))
        out, cur, seen = [], start, set()
        while cur < 0xFFFFFFFA and cur not in seen and cur < len(mfat):
            seen.add(cur)
            out.append(mini[cur * mss:(cur + 1) * mss])
            cur = mfat[cur]
        return b"".join(out)[:size]
    return b"".join(sector(i) for i in chain(start))[:size]


def _records(buf: bytes):
    pos = 0
    while pos + 4 <= len(buf):
        rid, ln = struct.unpack_from("<HH", buf, pos)
        yield pos, rid, buf[pos + 4:pos + 4 + ln]
        pos += 4 + ln


def _rk(v: int) -> str:
    if v & 2:
        n = v >> 2
        if n & 0x20000000:
            n -= 0x40000000
        val: float | int = n
    else:
        val = struct.unpack("<d", struct.pack("<Q", (v & 0xFFFFFFFC) << 32))[0]
    if v & 1:
        val = val / 100
    return repr(val) if not isinstance(val, int) else str(val)


def _num_str(x: float) -> str:
    return str(int(x)) if x == int(x) and abs(x) < 1e15 else repr(x)


def _sst(chunks: list[bytes]) -> list[str]:
    """Shared strings; chunks = SST record body then each CONTINUE body (a string may cross a boundary)."""
    out: list[str] = []
    ci, pos = 0, 8
    cur = chunks[0]
    total = struct.unpack_from("<I", cur, 4)[0]

    def need(n: int) -> bytes:
        nonlocal ci, pos, cur
        got = b""
        while n > 0:
            if pos >= len(cur):
                ci += 1
                if ci >= len(chunks):
                    raise XlsError("sst truncated")
                cur, pos = chunks[ci], 0
            take = min(n, len(cur) - pos)
            got += cur[pos:pos + take]
            pos += take
            n -= take
        return got

    for _ in range(total):
        if ci >= len(chunks) or (ci == len(chunks) - 1 and pos >= len(cur)):
            break
        cc = struct.unpack("<H", need(2))[0]
        fl = need(1)[0]
        runs = struct.unpack("<H", need(2))[0] if fl & 8 else 0
        ext = struct.unpack("<I", need(4))[0] if fl & 4 else 0
        wide = bool(fl & 1)
        chars: list[str] = []
        left = cc
        while left > 0:
            if pos >= len(cur):  # continuation: first byte re-states the width flag
                ci += 1
                if ci >= len(chunks):
                    raise XlsError("sst truncated")
                cur, pos = chunks[ci], 1
                wide = bool(chunks[ci][0] & 1)
            avail = (len(cur) - pos) // (2 if wide else 1)
            take = min(left, avail)
            if take <= 0:
                cur, pos = cur, len(cur)
                continue
            raw = cur[pos:pos + take * (2 if wide else 1)]
            pos += len(raw)
            chars.append(raw.decode("utf-16-le", "replace") if wide else raw.decode("latin-1"))
            left -= take
        if runs:
            need(4 * runs)
        if ext:
            need(ext)
        out.append("".join(chars))
    return out


def read_xls(data: bytes) -> list[dict[str, Any]]:
    wb = _ole_stream(data)
    recs = list(_records(wb))
    codepage = 1252
    datemode = 0
    sheets_meta: list[tuple[str, int, bool]] = []
    xf_fmt: list[int] = []
    formats: dict[int, str] = {}
    sst_chunks: list[bytes] = []
    i = 0
    in_sst = False
    for _pos, rid, body in recs:
        if rid == 0x00FC:
            sst_chunks, in_sst = [body], True
            continue
        if rid == 0x003C and in_sst:
            sst_chunks.append(body)
            continue
        in_sst = False
        if rid == 0x002F:
            raise XlsError("encrypted")
        if rid == 0x0042 and len(body) >= 2:
            codepage = struct.unpack_from("<H", body, 0)[0]
        elif rid == 0x0022 and len(body) >= 2:
            datemode = struct.unpack_from("<H", body, 0)[0]
        elif rid == 0x0085 and len(body) >= 8:
            off = struct.unpack_from("<I", body, 0)[0]
            state = body[4]
            nlen, fl = body[6], body[7]
            raw = body[8:8 + nlen * (2 if fl & 1 else 1)]
            nm = raw.decode("utf-16-le", "replace") if fl & 1 else raw.decode("latin-1")
            sheets_meta.append((nm, off, state != 0))
        elif rid == 0x00E0 and len(body) >= 4:
            xf_fmt.append(struct.unpack_from("<H", body, 2)[0])
        elif rid == 0x041E and len(body) >= 5:
            fid = struct.unpack_from("<H", body, 0)[0]
            n, fl = struct.unpack_from("<HB", body, 2)
            raw = body[5:5 + n * (2 if fl & 1 else 1)]
            formats[fid] = raw.decode("utf-16-le", "replace") if fl & 1 else raw.decode("latin-1")
    shared = _sst(sst_chunks) if sst_chunks else []

    def kind_of(xf: int) -> str:
        fid = xf_fmt[xf] if xf < len(xf_fmt) else 0
        if fid in (9, 10):
            return "p"
        code = formats.get(fid, "")
        if fid in _DATE_BUILTIN:
            return "d"
        if code:
            import re
            c = re.sub(r'"[^"]*"|\[[^\]]*\]|\\.|_.', "", code)
            if "%" in c:
                return "p"
            if re.search(r"[dmyhs]", c, re.I) and not re.search(r"[0#]", c):
                return "d"
        return "n"

    out = []
    total_cells = 0
    for name, off, hidden in sheets_meta:
        cells: dict[int, dict[int, tuple[str, str]]] = {}
        last_formula: tuple[int, int, int] | None = None

        def put(r: int, c: int, k: str, v: str) -> None:
            nonlocal total_cells
            total_cells += 1
            if total_cells > MAX_CELLS:
                raise XlsError("too many cells")
            cells.setdefault(r, {})[c] = (k, v)

        started = False
        for _pos, rid, body in _records(wb[off:]):
            if rid == 0x0809:
                if started:
                    break
                started = True
                continue
            if rid == 0x000A:
                break
            if rid == 0x00FD and len(body) >= 10:      # LABELSST
                r, c, xf, idx = struct.unpack_from("<HHHI", body, 0)
                if idx < len(shared):
                    put(r, c, "s", shared[idx])
            elif rid == 0x0203 and len(body) >= 14:    # NUMBER
                r, c, xf = struct.unpack_from("<HHH", body, 0)
                put(r, c, kind_of(xf), _num_str(struct.unpack_from("<d", body, 6)[0]))
            elif rid == 0x027E and len(body) >= 10:    # RK
                r, c, xf, rk = struct.unpack_from("<HHHI", body, 0)
                put(r, c, kind_of(xf), _rk(rk))
            elif rid == 0x00BD and len(body) >= 6:     # MULRK
                r, c0 = struct.unpack_from("<HH", body, 0)
                n = (len(body) - 6) // 6
                for k in range(n):
                    xf, rk = struct.unpack_from("<HI", body, 4 + k * 6)
                    put(r, c0 + k, kind_of(xf), _rk(rk))
            elif rid == 0x0204 and len(body) >= 8:     # LABEL (old text cell)
                r, c, xf, ln = struct.unpack_from("<HHHH", body, 0)
                fl = body[8] if len(body) > 8 and (len(body) - 9) >= ln * 2 and ln else 0
                raw = body[9:9 + ln * (2 if fl & 1 else 1)] if len(body) > 8 and (fl & 1 or len(body) >= 9 + ln) and body[8] in (0, 1) else body[8:8 + ln]
                put(r, c, "s", raw.decode("utf-16-le", "replace") if fl & 1 else raw.decode("cp874" if codepage == 874 else "latin-1"))
            elif rid == 0x0205 and len(body) >= 8:     # BOOLERR
                r, c, xf, v, isErr = struct.unpack_from("<HHHBB", body, 0)
                put(r, c, "e" if isErr else "b", "#ERR" if isErr else ("TRUE" if v else "FALSE"))
            elif rid == 0x0006 and len(body) >= 20:    # FORMULA (cached result)
                r, c, xf = struct.unpack_from("<HHH", body, 0)
                res = body[6:14]
                if res[6:8] == b"\xff\xff":
                    if res[0] == 0:
                        last_formula = (r, c, xf)     # a STRING record follows
                    elif res[0] == 1:
                        put(r, c, "b", "TRUE" if res[2] else "FALSE")
                    elif res[0] == 2:
                        put(r, c, "e", "#ERR")
                else:
                    put(r, c, kind_of(xf), _num_str(struct.unpack_from("<d", res)[0]))
            elif rid == 0x0207 and last_formula is not None and len(body) >= 3:   # STRING (formula text result)
                ln, fl = struct.unpack_from("<HB", body, 0)
                raw = body[3:3 + ln * (2 if fl & 1 else 1)]
                put(last_formula[0], last_formula[1], "s", raw.decode("utf-16-le", "replace") if fl & 1 else raw.decode("latin-1"))
                last_formula = None
        out.append({"name": name, "hidden": hidden, "cells": cells, "datemode": datemode})
    return out
