"""Excel inspection and legacy Vietnamese encoding conversion tools (Role 2)."""
from __future__ import annotations

from typing import Any

from ..interfaces import BaseTool
from .common import is_forbidden_path, run_container_python

_EXCEL_SCRIPT = r"""
import csv
import os

path = PAYLOAD["path"]
target_sheet = PAYLOAD.get("sheet")
start_row = max(1, int(PAYLOAD.get("start_row") or 1))
max_rows = max(1, min(int(PAYLOAD.get("max_rows") or 30), 200))
max_cols = max(1, min(int(PAYLOAD.get("max_cols") or 25), 100))

if not os.path.isfile(path):
    print(f"ERROR: Không tìm thấy tệp bảng tính: {path}")
    raise SystemExit(0)

ext = os.path.splitext(path)[1].lower()

if ext == ".csv":
    with open(path, "r", encoding="utf-8-sig", errors="replace", newline="") as f:
        rows = list(csv.reader(f))
    total_rows = len(rows)
    print(f"CSV: {path} (tổng {total_rows} dòng)")
    end_row = min(total_rows, start_row - 1 + max_rows)
    for idx in range(start_row - 1, end_row):
        vals = [str(c) for c in rows[idx][:max_cols]]
        print(f"R{idx + 1}: " + " | ".join(vals))
elif ext == ".xls":
    import xlrd
    wb = xlrd.open_workbook(path)
    names = wb.sheet_names()
    print(f"XLS: {path} | Sheets: {names}")
    chosen = [target_sheet] if (target_sheet and target_sheet in names) else names[:2]
    for sname in chosen:
        sh = wb.sheet_by_name(sname)
        print(f"\n=== Sheet '{sname}' ({sh.nrows}x{sh.ncols}) ===")
        end_r = min(sh.nrows, start_row - 1 + max_rows)
        for r in range(start_row - 1, end_r):
            vals = [str(sh.cell_value(r, c)) for c in range(min(sh.ncols, max_cols))]
            print(f"R{r + 1}: " + " | ".join(vals))
else:
    try:
        import openpyxl
        wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
        names = wb.sheetnames
        print(f"XLSX: {path} | Sheets: {names}")
        if target_sheet and target_sheet not in names:
            print(f"ERROR: Sheet '{target_sheet}' không tồn tại.")
        else:
            chosen = [target_sheet] if target_sheet else names[:2]
            for sname in chosen:
                ws = wb[sname]
                print(f"\n=== Sheet '{sname}' (rows={ws.max_row}, cols={ws.max_column}) ===")
                end_r = start_row + max_rows - 1
                for r_idx, row in enumerate(
                    ws.iter_rows(min_row=start_row, max_row=end_r, max_col=max_cols, values_only=True),
                    start=start_row,
                ):
                    vals = ["" if v is None else str(v) for v in row]
                    print(f"R{r_idx}: " + " | ".join(vals))
        wb.close()
    except ImportError:
        # Pure-Python stdlib fallback for .xlsx when openpyxl is not installed in the container
        import re as _re
        import xml.etree.ElementTree as _ET
        import zipfile as _zf

        _NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
        _REL_NS = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"

        def _col_to_idx(ref):
            letters = _re.match(r"([A-Z]+)", ref)
            if not letters:
                return 0
            idx = 0
            for ch in letters.group(1):
                idx = idx * 26 + (ord(ch) - 64)
            return idx - 1

        with _zf.ZipFile(path) as z:
            shared = []
            if "xl/sharedStrings.xml" in z.namelist():
                ss_root = _ET.fromstring(z.read("xl/sharedStrings.xml"))
                for si in ss_root.findall(f"{_NS}si"):
                    shared.append("".join(t.text or "" for t in si.iter(f"{_NS}t")))
            wb_root = _ET.fromstring(z.read("xl/workbook.xml"))
            rels_root = _ET.fromstring(z.read("xl/_rels/workbook.xml.rels"))
            rid_to_target = {r.attrib["Id"]: r.attrib["Target"] for r in rels_root}
            sheets_meta = []
            for sh in wb_root.findall(f".//{_NS}sheet"):
                sname = sh.attrib["name"]
                rid = sh.attrib.get(f"{_REL_NS}id", "")
                tgt = rid_to_target.get(rid, "").lstrip("/")
                if tgt and not tgt.startswith("xl/"):
                    tgt = "xl/" + tgt
                sheets_meta.append((sname, tgt))
            names = [n for n, _ in sheets_meta]
            print(f"XLSX (stdlib): {path} | Sheets: {names}")
            if target_sheet and target_sheet not in names:
                print(f"ERROR: Sheet '{target_sheet}' không tồn tại.")
            else:
                chosen = [m for m in sheets_meta if (m[0] == target_sheet)] if target_sheet else sheets_meta[:2]
                for sname, tgt in chosen:
                    if not tgt or tgt not in z.namelist():
                        continue
                    sroot = _ET.fromstring(z.read(tgt))
                    row_elems = sroot.findall(f".//{_NS}sheetData/{_NS}row")
                    print(f"\n=== Sheet '{sname}' (rows={len(row_elems)}) ===")
                    end_r = start_row + max_rows - 1
                    for r_el in row_elems:
                        r_num = int(r_el.attrib.get("r") or 0)
                        if r_num < start_row or r_num > end_r:
                            continue
                        row_map = {}
                        max_c = 0
                        for c_el in r_el.findall(f"{_NS}c"):
                            ci = _col_to_idx(c_el.attrib.get("r", "A1"))
                            if ci >= max_cols:
                                continue
                            ctype = c_el.attrib.get("t")
                            v_el = c_el.find(f"{_NS}v")
                            is_el = c_el.find(f"{_NS}is")
                            val = ""
                            if ctype == "s" and v_el is not None and v_el.text is not None:
                                sidx = int(v_el.text)
                                val = shared[sidx] if 0 <= sidx < len(shared) else v_el.text
                            elif ctype == "inlineStr" and is_el is not None:
                                val = "".join(t.text or "" for t in is_el.iter(f"{_NS}t"))
                            elif v_el is not None and v_el.text is not None:
                                val = v_el.text
                            row_map[ci] = val
                            if ci + 1 > max_c:
                                max_c = ci + 1
                        vals = [row_map.get(i, "") for i in range(max_c)]
                        print(f"R{r_num}: " + " | ".join(vals))
"""

# Pure-Python legacy Vietnamese encoding converter script executed inside the container.
# Supports standard TCVN3 (TCVN 5712), VNI-Windows, VISCII (RFC 1456), VIQR, and Windows-1258.
_VN_ENCODING_SCRIPT = r"""
import os
import unicodedata

# Standard TCVN3 (TCVN 5712) 1-byte codepoints (uppercase + lowercase) -> Unicode
_TCVN3_MAP = {
    # Uppercase accented + base vowels (note: excludes \t=0x09, \n=0x0A, \r=0x0D)
    0x83: "Á", 0x80: "À", 0x81: "Ả", 0x82: "Ã", 0x84: "Ạ", 0xA2: "Â",
    0xC4: "Ấ", 0xC1: "Ầ", 0xC2: "Ẩ", 0xC3: "Ẫ", 0x86: "Ậ", 0xA1: "Ă",
    0xC0: "Ắ", 0xAF: "Ằ", 0xBA: "Ẳ", 0xBF: "Ẵ", 0x85: "Ặ", 0xA7: "Đ",
    0x8A: "É", 0x87: "È", 0x88: "Ẻ", 0x89: "Ẽ", 0x8B: "Ẹ", 0xA3: "Ê",
    0xDA: "Ế", 0xC5: "Ề", 0xCD: "Ể", 0xD9: "Ễ", 0x8C: "Ệ", 0x90: "Í",
    0x8D: "Ì", 0x8E: "Ỉ", 0x8F: "Ĩ", 0x91: "Ị", 0x95: "Ó", 0x92: "Ò",
    0x93: "Ỏ", 0x94: "Õ", 0x96: "Ọ", 0xA4: "Ô", 0xFF: "Ố", 0xDB: "Ồ",
    0xE0: "Ổ", 0xF0: "Ỗ", 0x97: "Ộ", 0xA5: "Ơ", 0x9B: "Ớ", 0x98: "Ờ",
    0x99: "Ở", 0x9A: "Ỡ", 0x9C: "Ợ", 0x01: "Ú", 0x9D: "Ù", 0x9E: "Ủ",
    0x9F: "Ũ", 0x02: "Ụ", 0xA6: "Ư", 0x11: "Ứ", 0x04: "Ừ", 0x05: "Ử",
    0x06: "Ữ", 0x12: "Ự", 0x16: "Ý", 0x13: "Ỳ", 0x14: "Ỷ", 0x15: "Ỹ",
    0x17: "Ỵ",
    # Lowercase
    0xA8: "ă", 0xA9: "â", 0xAA: "ê", 0xAB: "ô", 0xAC: "ơ", 0xAD: "ư", 0xAE: "đ",
    0xB5: "à", 0xB6: "ả", 0xB7: "ã", 0xB8: "á", 0xB9: "ạ",
    0xBB: "ằ", 0xBC: "ẳ", 0xBD: "ẵ", 0xBE: "ắ", 0xC6: "ặ",
    0xC7: "ầ", 0xC8: "ẩ", 0xC9: "ẫ", 0xCA: "ấ", 0xCB: "ậ",
    0xCC: "è", 0xCE: "ẻ", 0xCF: "ẽ", 0xD0: "é", 0xD1: "ẹ",
    0xD2: "ề", 0xD3: "ể", 0xD4: "ễ", 0xD5: "ế", 0xD6: "ệ",
    0xD7: "ì", 0xD8: "ỉ", 0xDC: "ĩ", 0xDD: "í", 0xDE: "ị",
    0xDF: "ò", 0xE1: "ỏ", 0xE2: "õ", 0xE3: "ó", 0xE4: "ọ",
    0xE5: "ồ", 0xE6: "ổ", 0xE7: "ỗ", 0xE8: "ố", 0xE9: "ộ",
    0xEA: "ờ", 0xEB: "ở", 0xEC: "ỡ", 0xED: "ớ", 0xEE: "ợ",
    0xEF: "ù", 0xF1: "ủ", 0xF2: "ũ", 0xF3: "ú", 0xF4: "ụ",
    0xF5: "ừ", 0xF6: "ử", 0xF7: "ữ", 0xF8: "ứ", 0xF9: "ự",
    0xFA: "ỳ", 0xFB: "ỷ", 0xFC: "ỹ", 0xFD: "ý", 0xFE: "ỵ",
}

# Standard VNI-Windows 2-byte and 1-byte byte sequences -> Unicode
_VNI_TWO = {
    b"\x41\xd9": "Á", b"\x61\xf9": "á", b"\x41\xd8": "À", b"\x61\xf8": "à",
    b"\x41\xdb": "Ả", b"\x61\xfb": "ả", b"\x41\xd5": "Ã", b"\x61\xf5": "ã",
    b"\x41\xcf": "Ạ", b"\x61\xef": "ạ", b"\x41\xc2": "Â", b"\x61\xe2": "â",
    b"\x41\xc1": "Ấ", b"\x61\xe1": "ấ", b"\x41\xc0": "Ầ", b"\x61\xe0": "ầ",
    b"\x41\xc5": "Ẩ", b"\x61\xe5": "ẩ", b"\x41\xc3": "Ẫ", b"\x61\xe3": "ẫ",
    b"\x41\xc4": "Ậ", b"\x61\xe4": "ậ", b"\x41\xca": "Ă", b"\x61\xea": "ă",
    b"\x41\xc9": "Ắ", b"\x61\xe9": "ắ", b"\x41\xc8": "Ằ", b"\x61\xe8": "ằ",
    b"\x41\xda": "Ẳ", b"\x61\xfa": "ẳ", b"\x41\xdc": "Ẵ", b"\x61\xfc": "ẵ",
    b"\x41\xcb": "Ặ", b"\x61\xeb": "ặ",
    b"\x45\xd9": "É", b"\x65\xf9": "é", b"\x45\xd8": "È", b"\x65\xf8": "è",
    b"\x45\xdb": "Ẻ", b"\x65\xfb": "ẻ", b"\x45\xd5": "Ẽ", b"\x65\xf5": "ẽ",
    b"\x45\xcf": "Ẹ", b"\x65\xef": "ẹ", b"\x45\xc2": "Ê", b"\x65\xe2": "ê",
    b"\x45\xc1": "Ế", b"\x65\xe1": "ế", b"\x45\xc0": "Ề", b"\x65\xe0": "ề",
    b"\x45\xc5": "Ể", b"\x65\xe5": "ể", b"\x45\xc3": "Ễ", b"\x65\xe3": "ễ",
    b"\x45\xc4": "Ệ", b"\x65\xe4": "ệ",
    b"\x4f\xd9": "Ó", b"\x6f\xf9": "ó", b"\x4f\xd8": "Ò", b"\x6f\xf8": "ò",
    b"\x4f\xdb": "Ỏ", b"\x6f\xfb": "ỏ", b"\x4f\xd5": "Õ", b"\x6f\xf5": "õ",
    b"\x4f\xcf": "Ọ", b"\x6f\xef": "ọ", b"\x4f\xc2": "Ô", b"\x6f\xe2": "ô",
    b"\x4f\xc1": "Ố", b"\x6f\xe1": "ố", b"\x4f\xc0": "Ồ", b"\x6f\xe0": "ồ",
    b"\x4f\xc5": "Ổ", b"\x6f\xe5": "ổ", b"\x4f\xc3": "Ỗ", b"\x6f\xe3": "ỗ",
    b"\x4f\xc4": "Ộ", b"\x6f\xe4": "ộ",
    b"\xd4\xd9": "Ớ", b"\xf4\xf9": "ớ", b"\xd4\xd8": "Ờ", b"\xf4\xf8": "ờ",
    b"\xd4\xdb": "Ở", b"\xf4\xfb": "ở", b"\xd4\xd5": "Ỡ", b"\xf4\xf5": "ỡ",
    b"\xd4\xcf": "Ợ", b"\xf4\xef": "ợ",
    b"\x55\xd9": "Ú", b"\x75\xf9": "ú", b"\x55\xd8": "Ù", b"\x75\xf8": "ù",
    b"\x55\xdb": "Ủ", b"\x75\xfb": "ủ", b"\x55\xd5": "Ũ", b"\x75\xf5": "ũ",
    b"\x55\xcf": "Ụ", b"\x75\xef": "ụ",
    b"\xd6\xd9": "Ứ", b"\xf6\xf9": "ứ", b"\xd6\xd8": "Ừ", b"\xf6\xf8": "ừ",
    b"\xd6\xdb": "Ử", b"\xf6\xfb": "ử", b"\xd6\xd5": "Ữ", b"\xf6\xf5": "ữ",
    b"\xd6\xcf": "Ự", b"\xf6\xef": "ự",
    b"\x59\xd9": "Ý", b"\x79\xf9": "ý", b"\x59\xd8": "Ỳ", b"\x79\xf8": "ỳ",
    b"\x59\xdb": "Ỷ", b"\x79\xfb": "ỷ", b"\x59\xd5": "Ỹ", b"\x79\xf5": "ỹ",
}
_VNI_ONE = {
    0xD1: "Đ", 0xF1: "đ",
    0xD4: "Ơ", 0xF4: "ơ",
    0xD6: "Ư", 0xF6: "ư",
    0xCD: "Í", 0xED: "í", 0xCC: "Ì", 0xEC: "ì",
    0xC6: "Ỉ", 0xE6: "ỉ", 0xD3: "Ĩ", 0xF3: "ĩ",
    0xD2: "Ị", 0xF2: "ị", 0xCE: "Ỵ", 0xEE: "ỵ",
}

# Standard VISCII (RFC 1456) 1-byte map -> Unicode
_VISCII_MAP = {
    0xC1: "Á", 0xC0: "À", 0xC4: "Ả", 0xC3: "Ã", 0x80: "Ạ", 0xC2: "Â",
    0x84: "Ấ", 0x85: "Ầ", 0x86: "Ẩ", 0x06: "Ẫ", 0x87: "Ậ", 0xC5: "Ă",
    0x81: "Ắ", 0x82: "Ằ", 0x02: "Ẳ", 0x05: "Ẵ", 0x83: "Ặ", 0xD0: "Đ",
    0xC9: "É", 0xC8: "È", 0xCB: "Ẻ", 0x88: "Ẽ", 0x89: "Ẹ", 0xCA: "Ê",
    0x8A: "Ế", 0x8B: "Ề", 0x8C: "Ể", 0x8D: "Ễ", 0x8E: "Ệ", 0xCD: "Í",
    0xCC: "Ì", 0x9B: "Ỉ", 0xCE: "Ĩ", 0x98: "Ị", 0xD3: "Ó", 0xD2: "Ò",
    0x99: "Ỏ", 0xA0: "Õ", 0x9A: "Ọ", 0xD4: "Ô", 0x8F: "Ố", 0x90: "Ồ",
    0x91: "Ổ", 0x92: "Ỗ", 0x93: "Ộ", 0xB4: "Ơ", 0x95: "Ớ", 0x96: "Ờ",
    0x97: "Ở", 0xB3: "Ỡ", 0x94: "Ợ", 0xDA: "Ú", 0xD9: "Ù", 0x9C: "Ủ",
    0x9D: "Ũ", 0x9E: "Ụ", 0xBF: "Ư", 0xBA: "Ứ", 0xBB: "Ừ", 0xBC: "Ử",
    0xFF: "Ữ", 0xB9: "Ự", 0xDD: "Ý", 0x9F: "Ỳ", 0x14: "Ỷ", 0x19: "Ỹ",
    0x1E: "Ỵ",
    0xE1: "á", 0xE0: "à", 0xE4: "ả", 0xE3: "ã", 0xD5: "ạ", 0xE2: "â",
    0xA4: "ấ", 0xA5: "ầ", 0xA6: "ẩ", 0xE7: "ẫ", 0xA7: "ậ", 0xE5: "ă",
    0xA1: "ắ", 0xA2: "ằ", 0xC6: "ẳ", 0xC7: "ẵ", 0xA3: "ặ", 0xF0: "đ",
    0xE9: "é", 0xE8: "è", 0xEB: "ẻ", 0xA8: "ẽ", 0xA9: "ẹ", 0xEA: "ê",
    0xAA: "ế", 0xAB: "ề", 0xAC: "ể", 0xAD: "ễ", 0xAE: "ệ", 0xED: "í",
    0xEC: "ì", 0xEF: "ỉ", 0xEE: "ĩ", 0xB8: "ị", 0xF3: "ó", 0xF2: "ò",
    0xF6: "ỏ", 0xF5: "õ", 0xF7: "ọ", 0xF4: "ô", 0xAF: "ố", 0xB0: "ồ",
    0xB1: "ổ", 0xB2: "ỗ", 0xB5: "ộ", 0xBD: "ơ", 0xBE: "ớ", 0xB6: "ờ",
    0xB7: "ở", 0xDE: "ỡ", 0xFE: "ợ", 0xFA: "ú", 0xF9: "ù", 0xFC: "ủ",
    0xFB: "ũ", 0xF8: "ụ", 0xDF: "ư", 0xD1: "ứ", 0xD7: "ừ", 0xD8: "ử",
    0xE6: "ữ", 0xF1: "ự", 0xFD: "ý", 0xCF: "ỳ", 0xD6: "ỷ", 0xDB: "ỹ",
    0xDC: "ỵ",
}


def decode_tcvn3(raw_bytes: bytes) -> str:
    out = []
    for b in raw_bytes:
        if b in _TCVN3_MAP:
            out.append(_TCVN3_MAP[b])
        elif b < 0x80:
            out.append(chr(b))
        else:
            out.append(bytes([b]).decode("cp1252", errors="replace"))
    return unicodedata.normalize("NFC", "".join(out))


def decode_vni(raw_bytes: bytes) -> str:
    out = []
    i = 0
    n = len(raw_bytes)
    while i < n:
        if i + 1 < n and raw_bytes[i : i + 2] in _VNI_TWO:
            out.append(_VNI_TWO[raw_bytes[i : i + 2]])
            i += 2
        elif raw_bytes[i] in _VNI_ONE:
            out.append(_VNI_ONE[raw_bytes[i]])
            i += 1
        elif raw_bytes[i] < 0x80:
            out.append(chr(raw_bytes[i]))
            i += 1
        else:
            out.append(bytes([raw_bytes[i]]).decode("cp1252", errors="replace"))
            i += 1
    return unicodedata.normalize("NFC", "".join(out))


def decode_viscii(raw_bytes: bytes) -> str:
    out = []
    for b in raw_bytes:
        if b in _VISCII_MAP:
            out.append(_VISCII_MAP[b])
        elif b < 0x80:
            out.append(chr(b))
        else:
            out.append(bytes([b]).decode("cp1252", errors="replace"))
    return unicodedata.normalize("NFC", "".join(out))

_VIQR_MAP = [
    ("a(^", "â"), ("a(`", "ầ"), ("a('", "ấ"), ("a(?", "ẩ"), ("a(~", "ẫ"), ("a(.", "ậ"),
    ("a(`", "ằ"), ("a('", "ắ"), ("a(?", "ẳ"), ("a(~", "ẵ"), ("a(.", "ặ"), ("a(", "ă"),
    ("A(`", "Ằ"), ("A('", "Ắ"), ("A(?", "Ẳ"), ("A(~", "Ẵ"), ("A(.", "Ặ"), ("A(", "Ă"),
    ("a^`", "ầ"), ("a^'", "ấ"), ("a^?", "ẩ"), ("a^~", "ẫ"), ("a^.", "ậ"), ("a^", "â"),
    ("A^`", "Ầ"), ("A^'", "Ấ"), ("A^?", "Ẩ"), ("A^~", "Ẫ"), ("A^.", "Ậ"), ("A^", "Â"),
    ("e^`", "ề"), ("e^'", "ế"), ("e^?", "ể"), ("e^~", "ễ"), ("e^.", "ệ"), ("e^", "ê"),
    ("E^`", "Ề"), ("E^'", "Ế"), ("E^?", "Ể"), ("E^~", "Ễ"), ("E^.", "Ệ"), ("E^", "Ê"),
    ("o^`", "ồ"), ("o^'", "ố"), ("o^?", "ổ"), ("o^~", "ỗ"), ("o^.", "ộ"), ("o^", "ô"),
    ("O^`", "Ồ"), ("O^'", "Ố"), ("O^?", "Ổ"), ("O^~", "Ỗ"), ("O^.", "Ộ"), ("O^", "Ô"),
    ("o+`", "ờ"), ("o+'", "ớ"), ("o+?", "ở"), ("o+~", "ỡ"), ("o+.", "ợ"), ("o+", "ơ"),
    ("O+`", "Ờ"), ("O+'", "Ớ"), ("O+?", "Ở"), ("O+~", "Ỡ"), ("O+.", "Ợ"), ("O+", "Ơ"),
    ("u+`", "ừ"), ("u+'", "ứ"), ("u+?", "ử"), ("u+~", "ữ"), ("u+.", "ự"), ("u+", "ư"),
    ("U+`", "Ừ"), ("U+'", "Ứ"), ("U+?", "Ử"), ("U+~", "Ữ"), ("U+.", "Ự"), ("U+", "Ư"),
    ("dd", "đ"), ("DD", "Đ"),
]
_VIQR_SIMPLE_TONES = {
    "a": {"`": "à", "'": "á", "?": "ả", "~": "ã", ".": "ạ"},
    "A": {"`": "À", "'": "Á", "?": "Ả", "~": "Ã", ".": "Ạ"},
    "e": {"`": "è", "'": "é", "?": "ẻ", "~": "ẽ", ".": "ẹ"},
    "E": {"`": "È", "'": "É", "?": "Ẻ", "~": "Ẽ", ".": "Ẹ"},
    "i": {"`": "ì", "'": "í", "?": "ỉ", "~": "ĩ", ".": "ị"},
    "I": {"`": "Ì", "'": "Í", "?": "Ỉ", "~": "Ĩ", ".": "Ị"},
    "o": {"`": "ò", "'": "ó", "?": "ỏ", "~": "õ", ".": "ọ"},
    "O": {"`": "Ò", "'": "Ó", "?": "Ỏ", "~": "Õ", ".": "Ọ"},
    "u": {"`": "ù", "'": "ú", "?": "ủ", "~": "ũ", ".": "ụ"},
    "U": {"`": "Ù", "'": "Ú", "?": "Ủ", "~": "Ũ", ".": "Ụ"},
    "y": {"`": "ỳ", "'": "ý", "?": "ỷ", "~": "ỹ", ".": "ỵ"},
    "Y": {"`": "Ỳ", "'": "Ý", "?": "Ỷ", "~": "Ỹ", ".": "Ỵ"},
}

def decode_viqr(text: str) -> str:
    for src, dst in _VIQR_MAP:
        text = text.replace(src, dst)
    out = []
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if i + 1 < n and ch in _VIQR_SIMPLE_TONES and text[i + 1] in _VIQR_SIMPLE_TONES[ch]:
            # Only apply trailing '.' if next char is a letter (avoid breaking sentence-ending periods).
            if text[i + 1] == "." and (i + 2 >= n or not text[i + 2].isalpha()):
                out.append(ch)
                i += 1
            else:
                out.append(_VIQR_SIMPLE_TONES[ch][text[i + 1]])
                i += 2
        else:
            out.append(ch)
            i += 1
    return "".join(out)

_VN_UNICODE_CHARS = set(
    "àáảãạăằắẳẵặâầấẩẫậđèéẻẽẹêềếểễệìíỉĩịòóỏõọôồốổỗộơờớởỡợùúủũụưừứửữựỳýỷỹỵ"
    "ÀÁẢÃẠĂẰẮẲẴẶÂẦẤẨẪẬĐÈÉẺẼẸÊỀẾỂỄỆÌÍỈĨỊÒÓỎÕỌÔỒỐỔỖỘƠỜỚỞỠỢÙÚỦŨỤƯỪỨỬỮỰỲÝỶỸỴ"
)

def vn_score(s: str) -> int:
    return sum(1 for c in s if c in _VN_UNICODE_CHARS)

path = PAYLOAD.get("path")
raw_text = PAYLOAD.get("text")
source_encoding = (PAYLOAD.get("source_encoding") or "auto").lower().strip()
output_path = PAYLOAD.get("output_path")
preview_chars = max(200, min(int(PAYLOAD.get("preview_chars") or 4000), 16000))

if path:
    if not os.path.isfile(path):
        print(f"ERROR: Không tìm thấy tệp: {path}")
        raise SystemExit(0)
    raw_bytes = open(path, "rb").read()
else:
    raw_bytes = (raw_text or "").encode("utf-8")

detected = source_encoding
if source_encoding == "auto":
    try:
        utf8_try = unicodedata.normalize("NFC", raw_bytes.decode("utf-8"))
        if vn_score(utf8_try) > 0:
            detected = "utf-8"
    except UnicodeDecodeError:
        utf8_try = None

    if detected == "auto":
        candidates = {
            "tcvn3": decode_tcvn3(raw_bytes),
            "vni": decode_vni(raw_bytes),
            "viscii": decode_viscii(raw_bytes),
            "windows-1258": unicodedata.normalize("NFC", raw_bytes.decode("cp1258", errors="replace")),
        }
        try:
            ascii_txt = raw_bytes.decode("utf-8", errors="ignore")
            if any(tok in ascii_txt for tok in ("dd", "a^", "o+", "u+", "e^", "a(")):
                candidates["viqr"] = decode_viqr(ascii_txt)
        except Exception:
            pass
        detected = max(candidates, key=lambda k: vn_score(candidates[k]))

if detected == "tcvn3":
    result = decode_tcvn3(raw_bytes)
elif detected in ("vni", "vni-windows"):
    result = decode_vni(raw_bytes)
elif detected == "viscii":
    result = decode_viscii(raw_bytes)
elif detected == "viqr":
    result = decode_viqr(raw_bytes.decode("utf-8", errors="replace"))
elif detected in ("windows-1258", "cp1258"):
    result = unicodedata.normalize("NFC", raw_bytes.decode("cp1258", errors="replace"))
else:
    result = unicodedata.normalize("NFC", raw_bytes.decode("utf-8", errors="replace"))

if output_path:
    os.makedirs(os.path.dirname(output_path) or ".", exist_ok=True)
    with open(output_path, "w", encoding="utf-8") as f:
        f.write(result)
    print(f"Đã chuyển đổi ({detected} -> UTF-8) và lưu tại: {output_path} ({len(result)} ký tự).")

print(f"ENCODING_DETECTED: {detected}")
print("PREVIEW:\n" + result[:preview_chars])
"""


class InspectExcelTool(BaseTool):
    """Inspects Excel (.xlsx/.xlsm/.xls) and CSV files inside the container."""

    name = "inspect_excel"
    description = (
        "Xem cấu trúc tệp Excel (.xlsx, .xls, .xlsm) hoặc CSV trong container: "
        "liệt kê tên sheet, số dòng/cột và xem trước dữ liệu theo vùng dòng."
    )
    parameters = {
        "type": "object",
        "properties": {
            "path": {
                "type": "string",
                "description": "Đường dẫn tệp Excel/CSV trong container (ví dụ: /app/files/data.xlsx).",
            },
            "sheet": {
                "type": "string",
                "description": "Tên sheet cần xem (tùy chọn; bỏ trống sẽ xem các sheet đầu).",
            },
            "start_row": {
                "type": "integer",
                "description": "Dòng bắt đầu xem (tính từ 1), mặc định 1.",
            },
            "max_rows": {
                "type": "integer",
                "description": "Số dòng tối đa hiển thị (mặc định 30, tối đa 200).",
            },
            "max_cols": {
                "type": "integer",
                "description": "Số cột tối đa hiển thị (mặc định 25, tối đa 100).",
            },
        },
        "required": ["path"],
    }

    def __init__(self, *, max_output_chars: int = 16_000) -> None:
        self.max_output_chars = max_output_chars

    async def execute(self, environment: Any, args: dict[str, Any]) -> str:
        path = args.get("path")
        if not isinstance(path, str) or not path.strip():
            return "ERROR: Tham số 'path' phải là chuỗi không rỗng."
        if is_forbidden_path(path):
            return "ERROR: Yêu cầu bị từ chối vì vi phạm quy định (không được truy cập /tests)."

        payload = {
            "path": path.strip(),
            "sheet": args.get("sheet"),
            "start_row": args.get("start_row", 1),
            "max_rows": args.get("max_rows", 30),
            "max_cols": args.get("max_cols", 25),
        }
        rc, stdout, stderr = await run_container_python(
            environment,
            _EXCEL_SCRIPT,
            payload=payload,
            timeout_sec=45,
            max_output_chars=self.max_output_chars,
        )
        if rc not in (0, None) and not stdout:
            return f"ERROR: inspect_excel thất bại (exit_code={rc}): {stderr}"
        return stdout or stderr or "(tệp trống)"


class VietnameseEncodingTool(BaseTool):
    """Converts legacy Vietnamese encodings (TCVN3, VNI-Windows, VISCII, VIQR, CP1258) to UTF-8."""

    name = "convert_vietnamese_encoding"
    description = (
        "Nhận diện và chuyển đổi văn bản/tệp tiếng Việt bảng mã cũ (TCVN3/ABC, VNI-Windows, VISCII, VIQR, Windows-1258) "
        "sang chuẩn Unicode UTF-8."
    )
    parameters = {
        "type": "object",
        "properties": {
            "path": {
                "type": "string",
                "description": "Đường dẫn tệp nguồn trong container (tùy chọn nếu truyền 'text').",
            },
            "text": {
                "type": "string",
                "description": "Chuỗi văn bản cần chuyển đổi (tùy chọn nếu truyền 'path').",
            },
            "source_encoding": {
                "type": "string",
                "enum": ["auto", "tcvn3", "vni", "viscii", "viqr", "windows-1258", "utf-8"],
                "description": "Bảng mã nguồn (mặc định 'auto' để tự động nhận diện).",
            },
            "output_path": {
                "type": "string",
                "description": "Đường dẫn lưu tệp UTF-8 đầu ra (tùy chọn, nên lưu vào /app/output/...).",
            },
            "preview_chars": {
                "type": "integer",
                "description": "Số ký tự xem trước tối đa (mặc định 4000).",
            },
        },
        "required": [],
    }

    def __init__(self, *, max_output_chars: int = 16_000) -> None:
        self.max_output_chars = max_output_chars

    async def execute(self, environment: Any, args: dict[str, Any]) -> str:
        path = args.get("path")
        text = args.get("text")
        output_path = args.get("output_path")

        if not path and not text:
            return "ERROR: Cần cung cấp ít nhất một trong hai tham số 'path' hoặc 'text'."
        if isinstance(path, str) and is_forbidden_path(path):
            return "ERROR: Yêu cầu bị từ chối vì vi phạm quy định (không được truy cập /tests)."
        if isinstance(output_path, str) and is_forbidden_path(output_path):
            return "ERROR: Yêu cầu bị từ chối vì vi phạm quy định (không được truy cập /tests)."

        payload = {
            "path": path.strip() if isinstance(path, str) else None,
            "text": text,
            "source_encoding": args.get("source_encoding", "auto"),
            "output_path": output_path.strip() if isinstance(output_path, str) else None,
            "preview_chars": args.get("preview_chars", 4000),
        }
        rc, stdout, stderr = await run_container_python(
            environment,
            _VN_ENCODING_SCRIPT,
            payload=payload,
            timeout_sec=45,
            max_output_chars=self.max_output_chars,
        )
        if rc not in (0, None) and not stdout:
            return f"ERROR: convert_vietnamese_encoding thất bại (exit_code={rc}): {stderr}"
        return stdout or stderr or "(không có dữ liệu)"
