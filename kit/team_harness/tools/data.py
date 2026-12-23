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
"""

# Pure-Python legacy Vietnamese encoding converter script executed inside the container.
_VN_ENCODING_SCRIPT = r"""
import os
import re
import unicodedata

# TCVN3 (ABC) 1-byte codepoints (0xA1..0xFE) -> Unicode
_TCVN3_MAP = {
    0xA1: "Ă", 0xA2: "Â", 0xA3: "Ê", 0xA4: "Ô", 0xA5: "Ơ", 0xA6: "Ư", 0xA7: "Đ",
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

# VNI-Windows 2-char sequences + single chars (Đ/đ, Ư/ư, Ơ/ơ)
_VNI_TWO_CHAR = {
    "aù": "à", "aû": "ả", "aõ": "ã", "aù": "à", "aù": "à",
    "aù": "à", "aù": "à",
}
# Complete VNI-Windows combining marks on base vowels
_VNI_BASE_TONES = {
    "a": {"ù": "à", "û": "ả", "õ": "ã", "ù": "à", "ù": "à"},
}
_VNI_SEQ = {
    # a
    "aù": "à", "aû": "ả", "aõ": "ã", "aï": "ạ", "aé": "á",
    "AÙ": "À", "AÛ": "Ả", "AÕ": "Ã", "AÏ": "Ạ", "AÉ": "Á",
    # ă
    "aê": "ă", "aè": "ằ", "aú": "ắ", "aü": "ẳ", "aã": "ẵ", "aë": "ặ",
    "AÊ": "Ă", "AÈ": "Ằ", "AÚ": "Ắ", "AÜ": "Ẳ", "AÃ": "Ẵ", "AË": "Ặ",
    # â
    "aâ": "â", "aà": "ầ", "aá": "ấ", "aå": "ẩ", "aã": "ẫ", "aä": "ậ",
    "AÂ": "Â", "AÀ": "Ầ", "AÁ": "Ấ", "AÅ": "Ẩ", "AÃ": "Ẫ", "AÄ": "Ậ",
    # e
    "eù": "è", "eû": "ẻ", "eõ": "ẽ", "eï": "ẹ", "eé": "é",
    "EÙ": "È", "EÛ": "Ẻ", "EÕ": "Ẽ", "EÏ": "Ẹ", "EÉ": "É",
    # ê
    "eâ": "ê", "eà": "ề", "eá": "ế", "eå": "ể", "eã": "ễ", "eä": "ệ",
    "EÂ": "Ê", "EÀ": "Ề", "EÁ": "Ế", "EÅ": "Ể", "EÃ": "Ễ", "EÄ": "Ệ",
    # o
    "où": "ò", "oû": "ỏ", "oõ": "õ", "oï": "ọ", "oé": "ó",
    "OÙ": "Ò", "OÛ": "Ỏ", "OÕ": "Õ", "OÏ": "Ọ", "OÉ": "Ó",
    # ô
    "oâ": "ô", "oà": "ồ", "oá": "ố", "oå": "ổ", "oã": "ỗ", "oä": "ộ",
    "OÂ": "Ô", "OÀ": "Ồ", "OÁ": "Ố", "OÅ": "Ổ", "OÃ": "Ỗ", "OÄ": "Ộ",
    # ơ
    "ôù": "ờ", "ôû": "ở", "ôõ": "ỡ", "ôï": "ợ", "ôé": "ớ",
    "ÔÙ": "Ờ", "ÔÛ": "Ở", "ÔÕ": "Ỡ", "ÔÏ": "Ợ", "ÔÉ": "Ớ",
    # u
    "uù": "ù", "uû": "ủ", "uõ": "ũ", "uï": "ụ", "ué": "ú",
    "UÙ": "Ù", "UÛ": "Ủ", "UÕ": "Ũ", "UÏ": "Ụ", "UÉ": "Ú",
    # ư
    "öù": "ừ", "öû": "ử", "öõ": "ữ", "öï": "ự", "öé": "ứ",
    "ÖÙ": "Ừ", "ÖÛ": "Ử", "ÖÕ": "Ữ", "ÖÏ": "Ự", "ÖÉ": "Ứ",
    # y
    "yù": "ỳ", "yû": "ỷ", "yõ": "ỹ", "yï": "ỵ", "yé": "ý",
    "YÙ": "Ỳ", "YÛ": "Ỷ", "YÕ": "Ỹ", "YÏ": "Ỵ", "YÉ": "Ý",
    # i
    "ì": "ì", "æ": "ỉ", "ó": "ĩ", "í": "í", "ò": "ị",
}
_VNI_SINGLE = {
    "ñ": "đ", "Ñ": "Đ",
    "ô": "ơ", "Ô": "Ơ",
    "ö": "ư", "Ö": "Ư",
    "í": "í", "ì": "ì", "æ": "ỉ", "ó": "ĩ", "ò": "ị",
    "Í": "Í", "Ì": "Ì", "Æ": "Ỉ", "Ó": "Ĩ", "Ò": "Ị",
}

def decode_tcvn3(raw_bytes: bytes) -> str:
    out = []
    for b in raw_bytes:
        if b < 0x80:
            out.append(chr(b))
        elif b in _TCVN3_MAP:
            out.append(_TCVN3_MAP[b])
        else:
            out.append(bytes([b]).decode("cp1252", errors="replace"))
    return "".join(out)

def decode_vni(raw_bytes: bytes) -> str:
    text = raw_bytes.decode("cp1252", errors="replace")
    out = []
    i = 0
    n = len(text)
    while i < n:
        if i + 1 < n and text[i : i + 2] in _VNI_SEQ:
            out.append(_VNI_SEQ[text[i : i + 2]])
            i += 2
        elif text[i] in _VNI_SINGLE:
            out.append(_VNI_SINGLE[text[i]])
            i += 1
        else:
            out.append(text[i])
            i += 1
    return "".join(out)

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
    """Converts legacy Vietnamese encodings (TCVN3, VNI-Windows, VIQR, CP1258) to UTF-8."""

    name = "convert_vietnamese_encoding"
    description = (
        "Nhận diện và chuyển đổi văn bản/tệp tiếng Việt bảng mã cũ (TCVN3/ABC, VNI-Windows, VIQR, Windows-1258) "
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
                "enum": ["auto", "tcvn3", "vni", "viqr", "windows-1258", "utf-8"],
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
