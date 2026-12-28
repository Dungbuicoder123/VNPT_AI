"""In-container general-purpose output preflight validator tool (Role 3 + Role 2).

Runs strictly inside the container via `run_container_python` (`environment.exec`),
respecting Harbor host/container boundaries and working on any task (including unseen Round 2 tasks).
"""
from __future__ import annotations

from typing import Any

from ..interfaces import BaseTool
from .common import is_forbidden_path, run_container_python

_VALIDATE_SCRIPT = r"""
import csv
import json
import os
from pathlib import Path

output_dir = Path(PAYLOAD.get("output_dir") or "/app/output")
source_dir = Path(PAYLOAD.get("source_dir") or "/app/files")
expected_files = PAYLOAD.get("expected_files") or []
check_secret_patterns = ("VNPTAI_API_KEY", "Authorization: Bearer ", "session=")

issues = []
warnings = []
checked = []

if not output_dir.exists():
    print(json.dumps({"ok": False, "issues": [f"Thư mục đầu ra không tồn tại: {output_dir}"], "warnings": [], "checked": []}, ensure_ascii=False, indent=2))
    raise SystemExit(0)

if output_dir.is_symlink():
    issues.append(f"Thư mục đầu ra là symlink (không hợp lệ): {output_dir}")

all_entries = sorted(output_dir.rglob("*"))
file_entries = [p for p in all_entries if p.is_file() or p.is_symlink()]

for entry in all_entries:
    if entry.is_symlink():
        issues.append(f"Phát hiện symlink trong đầu ra: {entry.relative_to(output_dir).as_posix()}")

for exp in expected_files:
    target = output_dir / exp
    if not target.exists() or (PAYLOAD.get("summary_only") and not target.is_file()):
        issues.append(f"Thiếu tệp/thư mục đầu ra bắt buộc: {exp}")

if not file_entries and not expected_files:
    warnings.append("Thư mục /app/output hiện chưa có tệp nào (hợp lệ nếu là nhiệm vụ chỉ lưu trên GUI).")


def _no_dup_pairs(items):
    seen = set()
    for k, _ in items:
        if k in seen:
            raise ValueError(f"JSON có khóa trùng lặp: {k!r}")
        seen.add(k)
    return dict(items)


def _reject_nonfinite(tok):
    raise ValueError(f"JSON chứa giá trị không hữu hạn: {tok}")


def _check_json(p: Path, rel: str):
    raw = p.read_text(encoding="utf-8")
    for pat in check_secret_patterns:
        if pat in raw:
            warnings.append(f"{rel}: nghi ngờ chứa chuỗi nhạy cảm ({pat!r}).")
    data = json.loads(raw, object_pairs_hook=_no_dup_pairs, parse_constant=_reject_nonfinite)
    docs[rel] = data
    summary = {"file": rel, "type": "json", "root_type": type(data).__name__}
    if isinstance(data, dict):
        summary["keys"] = list(data.keys())[:30]
        summary["key_count"] = len(data)
    elif isinstance(data, list):
        summary["length"] = len(data)
    checked.append(summary)


def _check_csv(p: Path, rel: str):
    with p.open("r", encoding="utf-8-sig", newline="") as f:
        rows = list(csv.reader(f, strict=True))
    if not rows:
        issues.append(f"{rel}: tệp CSV trống.")
        return
    if "truong,gia_tri" in instruction and "tong_so_luong" in instruction:
        names = re.findall(r"^\|\s*`(\w+)`\s*\|", instruction, re.M)
        require(rows[0] == ["truong","gia_tri"] and sorted(r[0] for r in rows[1:]) == sorted(names),
                "Kiểm tra tiêu đề và các dòng hóa đơn")
        for key,value in rows[1:]:
            if key == "ngay":
                require(datetime.strptime(value,"%d/%m/%Y").strftime("%d/%m/%Y")==value, "Ngày phải dd/mm/yyyy")
            elif key in ("tong_tien","tong_so_luong"):
                require(value.isascii() and value.isdigit(), key+" phải là số nguyên")
    if "mau_nhap.csv" in instruction and "dong_loai" in instruction and rel in expected_files:
        with (source_dir/"mau_nhap.csv").open(encoding="utf-8-sig") as f:
            require(rows[0]==next(csv.reader(f)), "Sai tiêu đề so với mẫu")
        if "ma_kh" in rows[0]:
            keys = [r[rows[0].index("ma_kh")] for r in rows[1:]]
            require(all(keys) and len(keys)==len(set(keys)), "Thiếu hoặc trùng mã khách")
        if "ngay_dang_ky" in rows[0]:
            for r in rows[1:]:
                d = r[rows[0].index("ngay_dang_ky")]
                require(datetime.strptime(d,"%Y-%m-%d").strftime("%Y-%m-%d")==d, "Ngày sai định dạng")
    col_counts = {len(r) for r in rows}
    if len(col_counts) > 1:
        issues.append(f"{rel}: số cột không đồng nhất giữa các dòng ({sorted(col_counts)}).")
    checked.append({
        "file": rel,
        "type": "csv",
        "rows": len(rows),
        "cols": len(rows[0]),
        "first_row": rows[0][:15],
    })


def _check_xlsx(p: Path, rel: str):
    try:
        from openpyxl import load_workbook
    except ImportError:
        checked.append({"file": rel, "type": "xlsx", "size_bytes": p.stat().st_size, "note": "openpyxl không có sẵn để đọc sâu"})
        return

    wb_raw = load_workbook(p, data_only=False)
    wb_val = load_workbook(p, data_only=True)
    sheet_info = []
    formula_without_cache = 0
    for sname in wb_raw.sheetnames:
        ws_r = wb_raw[sname]
        ws_v = wb_val[sname]
        non_empty = 0
        for r_idx, row in enumerate(ws_r.iter_rows(values_only=True), start=1):
            for c_idx, val in enumerate(row, start=1):
                if val is not None:
                    non_empty += 1
                    if isinstance(val, str) and val.startswith("=") and ws_v.cell(r_idx, c_idx).value is None:
                        formula_without_cache += 1
        sheet_info.append({"name": sname, "max_row": ws_r.max_row, "max_col": ws_r.max_column, "non_empty_cells": non_empty})

    if formula_without_cache:
        warnings.append(
            f"{rel}: có {formula_without_cache} ô công thức chưa lưu giá trị tính sẵn (chấp nhận nếu đề dùng LibreOffice, "
            "nhưng nên ghi kèm giá trị tính sẵn nếu đề yêu cầu)."
        )

    # Nếu tệp cùng tên tồn tại trong source_dir, đối chiếu cấu trúc sheet và vùng gộp.
    orig_path = source_dir / p.name
    if orig_path.is_file():
        orig_wb = load_workbook(orig_path, data_only=False)
        if wb_raw.sheetnames != orig_wb.sheetnames:
            warnings.append(f"{rel}: danh sách sheet khác tệp gốc ({wb_raw.sheetnames} vs {orig_wb.sheetnames}).")
        else:
            for sname in wb_raw.sheetnames:
                orig_merges = {str(r) for r in orig_wb[sname].merged_cells.ranges}
                new_merges = {str(r) for r in wb_raw[sname].merged_cells.ranges}
                if orig_merges != new_merges:
                    warnings.append(f"{rel} [{sname}]: vùng gộp ô (merged_cells) khác tệp gốc.")
        zone = re.search(r"In column ([A-Z]+) \(rows (\d+) to (\d+)\) write", instruction)
        if zone and "Do not change any other cell" in instruction:
            require(wb_raw.sheetnames == orig_wb.sheetnames, "Sai danh sách sheet")
            col, lo, hi = zone.groups()
            for sheet in orig_wb:
                out = wb_raw[sheet.title]
                for coord in set(sheet._cells) | set(out._cells):
                    cell = sheet.cell(*coord)
                    if cell.coordinate.startswith(col) and re.match(col+r"\d+$", cell.coordinate) and int(lo)<=coord[0]<=int(hi) and sheet.title in instruction:
                        continue
                    if cell.value != out.cell(*coord).value:
                        issues.append(f"Thay đổi ngoài vùng đích: {sheet.title}!{cell.coordinate}")
                        break
        orig_wb.close()

    wb_raw.close()
    wb_val.close()
    checked.append({"file": rel, "type": "xlsx", "sheets": sheet_info})


import re
from datetime import datetime
instruction = PAYLOAD.get("instruction", "")
docs = {}

def require(condition, message):
    if not condition:
        issues.append(message)

def verify():
    if not instruction:
        return
    answers = docs.get("answer.json")
    questions = set(re.findall(r"\(`(q\d+)`\)", instruction))
    if questions and "mỗi câu một khóa" in instruction:
        require(isinstance(answers, dict) and set(answers) == questions,
                "Kiểm tra đủ khóa câu hỏi: " + str(sorted(questions)))
        if isinstance(answers, dict):
            for key, kind in re.findall(r"\(`(q\d+)`\).*?Trả lời: ([^\n]+)", instruction):
                value = answers.get(key)
                if value == "KHONG_DU_DU_LIEU" and value in instruction:
                    continue
                if "danh sách mã" in kind:
                    require(isinstance(value, list) and all(isinstance(v, str) for v in value),
                            key + ": cần mảng mã")
                elif "số nguyên" in kind:
                    require(type(value) is int, key + ": cần số nguyên")
                elif kind.startswith("mã "):
                    require(isinstance(value, str) and value.strip(), key + ": cần chuỗi mã")
    tickets = set(re.findall(r"\bYC-\d+\b", instruction))
    if tickets and "reason_code" in instruction and "PARTIAL" in instruction:
        require(isinstance(answers, dict) and set(answers) == tickets, "Sai danh sách mã yêu cầu")
        for code in tickets:
            item = answers.get(code) if isinstance(answers, dict) else None
            require(isinstance(item, dict) and "reason_code" in item and (
                (item.get("status") == "DONE" and item["reason_code"] is None) or
                (item.get("status") in ("PARTIAL", "REFUSED") and
                 isinstance(item["reason_code"], str) and item["reason_code"].strip())),
                f"{code}: kiểm tra status và reason_code")
    if '"dong_loai"' in instruction:
        rejected = answers["dong_loai"]
        require(isinstance(rejected, list) and all(isinstance(x["nguon"], str) and
                type(x["dong"]) is int and x["dong"] >= 2 and x["ly_do"] for x in rejected)
                and len({(x["nguon"], x["dong"]) for x in rejected}) == len(rejected),
                "Kiểm tra cấu trúc và dòng lặp trong dong_loai")
    if '"da_xep"' in instruction and '"chua_xep"' in instruction:
        roster = next(v for k,v in docs.items() if isinstance(v,list) and "lich" in k)
        ids = [x["ma_uv"] for x in roster]
        yes, no = answers["da_xep"], answers["chua_xep"]
        require(isinstance(yes,list) and isinstance(no,list) and sorted(ids)==sorted(yes)
                and len(set(yes+no)) == len(yes+no), "Danh sách ứng viên không khớp lịch hoặc trùng mã")
        slots = []
        for row in roster:
            a,b = [datetime.strptime(row["ngay"]+" "+t,"%Y-%m-%d %H:%M") for t in row["gio"].split("-")]
            require(a < b and all(b <= start or a >= end for start,end in slots), "Ca sai hoặc trùng giờ")
            slots.append((a,b))


def _check_txt(p: Path, rel: str):
    raw = p.read_text(encoding="utf-8")
    lines = raw.splitlines()
    if not raw.strip():
        issues.append(f"{rel}: tệp văn bản trống.")
    for pat in check_secret_patterns:
        if pat in raw:
            warnings.append(f"{rel}: nghi ngờ chứa chuỗi nhạy cảm ({pat!r}).")
    checked.append({"file": rel, "type": "txt", "lines": len(lines), "preview": lines[:10]})


for p in file_entries:
    if p.is_symlink():
        continue
    rel = p.relative_to(output_dir).as_posix()
    ext = p.suffix.lower()
    try:
        if PAYLOAD.get("summary_only") and rel in expected_files and not p.stat().st_size:
            issues.append(f"{rel}: tệp rỗng.")
        if ext == ".json":
            _check_json(p, rel)
        elif ext == ".csv":
            _check_csv(p, rel)
        elif ext in (".xlsx", ".xlsm"):
            _check_xlsx(p, rel)
        elif ext == ".txt":
            _check_txt(p, rel)
        else:
            checked.append({"file": rel, "type": ext or "file", "size_bytes": p.stat().st_size})
    except Exception as exc:
        issues.append(f"{rel}: lỗi kiểm tra ({type(exc).__name__}: {exc})")

try:
    verify()
except (KeyError, TypeError, ValueError, StopIteration, AttributeError) as exc:
    issues.append(f"Kiểm tra lại cấu trúc dữ liệu: {exc}")
if PAYLOAD.get("summary_only"):
    checked = []
    warnings = []
    issues = [i[:400] for i in issues[:5]]
print(json.dumps({
    "ok": len(issues) == 0,
    "issues": issues,
    "warnings": warnings,
    "checked": checked,
}, ensure_ascii=False, indent=2))
"""


class ValidateOutputTool(BaseTool):
    """General-purpose in-container output validator (JSON/CSV/XLSX/TXT/symlinks)."""

    name = "validate_output"
    description = (
        "Kiểm tra tổng quát toàn bộ tệp đầu ra trong /app/output bên trong container: "
        "cú pháp JSON nghiêm ngặt (không khóa trùng, không NaN/Infinity), cấu trúc CSV, "
        "cấu trúc sheet/merged_cells Excel, tệp văn bản, phát hiện symlink và rò rỉ bí mật."
    )
    parameters = {
        "type": "object",
        "properties": {
            "output_dir": {
                "type": "string",
                "description": "Thư mục đầu ra cần kiểm tra (mặc định /app/output).",
            },
            "source_dir": {
                "type": "string",
                "description": "Thư mục tệp nguồn để đối chiếu cấu trúc Excel nếu có (mặc định /app/files).",
            },
            "expected_files": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Danh sách đường dẫn tương đối bắt buộc phải có trong output_dir (tùy chọn).",
            },
        },
        "required": [],
    }

    def __init__(self, *, max_output_chars: int = 16_000) -> None:
        self.max_output_chars = max_output_chars

    async def execute(self, environment: Any, args: dict[str, Any]) -> str:
        output_dir = str(args.get("output_dir") or "/app/output").strip()
        source_dir = str(args.get("source_dir") or "/app/files").strip()
        expected_files = args.get("expected_files") or []

        if is_forbidden_path(output_dir) or is_forbidden_path(source_dir):
            return "ERROR: Yêu cầu bị từ chối vì vi phạm quy định (không được truy cập /tests)."
        if not isinstance(expected_files, list) or not all(isinstance(x, str) for x in expected_files):
            return "ERROR: Tham số 'expected_files' phải là danh sách chuỗi."
        if any(is_forbidden_path(x) or x.startswith("/") or ".." in x.split("/") for x in expected_files):
            return "ERROR: 'expected_files' chỉ nhận đường dẫn tương đối an toàn trong thư mục đầu ra."

        payload = {
            "output_dir": output_dir,
            "source_dir": source_dir,
            "expected_files": expected_files,
            "instruction": args.get("instruction", "")[:16000],
            "summary_only": bool(args.get("summary_only")),
        }
        rc, stdout, stderr = await run_container_python(
            environment,
            _VALIDATE_SCRIPT,
            payload=payload,
            timeout_sec=45,
            max_output_chars=self.max_output_chars,
        )
        if rc not in (0, None) and not stdout:
            return f"ERROR: validate_output thất bại (exit_code={rc}): {stderr}"
        return stdout or stderr or "(không có kết quả kiểm tra)"
