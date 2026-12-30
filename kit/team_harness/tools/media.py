"""PDF text/image extraction and token-efficient image encoding tools (Role 2)."""
from __future__ import annotations

from typing import Any

from ..interfaces import BaseTool
from .common import is_forbidden_path, make_image_envelope, run_container_python

_PDF_SCRIPT = r"""
import base64
import glob
import io
import json
import os
import shutil
import subprocess
import tempfile

path = PAYLOAD["path"]
page_start = max(1, int(PAYLOAD.get("page_start") or 1))
page_end = PAYLOAD.get("page_end")
render_images = bool(PAYLOAD.get("render_images", False))
auto_render_if_scanned = bool(PAYLOAD.get("auto_render_if_scanned", True))
max_dim = max(256, min(int(PAYLOAD.get("max_dim") or 1280), 2048))
max_image_pages = 4

if not os.path.isfile(path):
    print(json.dumps({"error": f"Không tìm thấy tệp PDF: {path}"}, ensure_ascii=False))
    raise SystemExit(0)

total_pages = None
extracted = []

try:
    import fitz  # PyMuPDF
    doc = fitz.open(path)
    total_pages = len(doc)
    end_idx = min(total_pages, int(page_end) if page_end else min(total_pages, page_start + 19))
    for pno in range(page_start - 1, end_idx):
        extracted.append((pno + 1, doc[pno].get_text("text") or ""))
    doc.close()
except Exception:
    pass

if not extracted:
    try:
        from pypdf import PdfReader
        reader = PdfReader(path)
        total_pages = len(reader.pages)
        end_idx = min(total_pages, int(page_end) if page_end else min(total_pages, page_start + 19))
        for pno in range(page_start - 1, end_idx):
            extracted.append((pno + 1, reader.pages[pno].extract_text() or ""))
    except Exception:
        pass

if not extracted and shutil.which("pdftotext"):
    end_p = int(page_end) if page_end else (page_start + 19)
    res = subprocess.run(
        ["pdftotext", "-f", str(page_start), "-l", str(end_p), path, "-"],
        capture_output=True,
        text=True,
    )
    if res.returncode == 0:
        pages_raw = (res.stdout or "").split("\x0c")
        if pages_raw and not pages_raw[-1].strip():
            pages_raw.pop()
        total_pages = total_pages or (page_start - 1 + len(pages_raw))
        for idx, ptxt in enumerate(pages_raw):
            extracted.append((page_start + idx, ptxt))

text_blocks = [f"--- Trang {p} ---\n{txt.strip()}" for p, txt in extracted if txt.strip()]
combined_text = "\n\n".join(text_blocks)

should_render = render_images or (auto_render_if_scanned and len(combined_text.strip()) < 40)
image_urls = []

if should_render:
    end_img = int(page_end) if page_end else min(total_pages or (page_start + max_image_pages - 1), page_start + max_image_pages - 1)
    end_img = min(end_img, page_start + max_image_pages - 1)
    try:
        import fitz
        from PIL import Image
        doc = fitz.open(path)
        total_pages = len(doc)
        end_img = min(end_img, total_pages)
        for pno in range(page_start - 1, end_img):
            pix = doc[pno].get_pixmap(dpi=150)
            img = Image.open(io.BytesIO(pix.tobytes("png"))).convert("RGB")
            img.thumbnail((max_dim, max_dim))
            buf = io.BytesIO()
            img.save(buf, format="JPEG", quality=80, optimize=True)
            b64 = base64.b64encode(buf.getvalue()).decode("ascii")
            image_urls.append(f"data:image/jpeg;base64,{b64}")
        doc.close()
    except Exception:
        if shutil.which("pdftoppm"):
            with tempfile.TemporaryDirectory() as tmpdir:
                prefix = os.path.join(tmpdir, "page")
                subprocess.run(
                    ["pdftoppm", "-jpeg", "-r", "150", "-f", str(page_start), "-l", str(end_img), path, prefix],
                    capture_output=True,
                )
                for img_path in sorted(glob.glob(prefix + "*.jpg"))[:max_image_pages]:
                    try:
                        from PIL import Image
                        img = Image.open(img_path).convert("RGB")
                        img.thumbnail((max_dim, max_dim))
                        buf = io.BytesIO()
                        img.save(buf, format="JPEG", quality=80, optimize=True)
                        raw_bytes = buf.getvalue()
                    except Exception:
                        raw_bytes = open(img_path, "rb").read()
                    b64 = base64.b64encode(raw_bytes).decode("ascii")
                    image_urls.append(f"data:image/jpeg;base64,{b64}")

print(
    json.dumps(
        {
            "path": path,
            "total_pages": total_pages,
            "text": combined_text,
            "image_urls": image_urls,
        },
        ensure_ascii=False,
    )
)
"""

_IMAGE_SCRIPT = r"""
import base64
import io
import json
import mimetypes
import os
import shutil
import struct
import subprocess
import tempfile

path = PAYLOAD["path"]
max_dim = max(256, min(int(PAYLOAD.get("max_dim") or 1280), 2048))
quality = max(40, min(int(PAYLOAD.get("quality") or 80), 95))

if not os.path.isfile(path):
    print(json.dumps({"error": f"Không tìm thấy tệp ảnh: {path}"}, ensure_ascii=False))
    raise SystemExit(0)

orig_size = None
new_size = None
raw_bytes = None
mime = None

try:
    from PIL import Image, ImageOps
    with Image.open(path) as im:
        im = ImageOps.exif_transpose(im)
        orig_size = list(im.size)
        if im.mode != "RGB":
            im = im.convert("RGB")
        im.thumbnail((max_dim, max_dim))
        new_size = list(im.size)
        buf = io.BytesIO()
        im.save(buf, format="JPEG", quality=quality, optimize=True)
        raw_bytes = buf.getvalue()
        mime = "image/jpeg"
except Exception:
    # Fallback 1: ImageMagick `convert` (commonly installed in Linux containers without Pillow)
    conv = shutil.which("convert")
    if conv:
        try:
            with tempfile.TemporaryDirectory() as td:
                out_jpg = os.path.join(td, "out.jpg")
                ident = shutil.which("identify")
                if ident:
                    ir = subprocess.run([ident, "-format", "%w %h", f"{path}[0]"], capture_output=True, text=True, timeout=10)
                    parts = (ir.stdout or "").strip().split()
                    if len(parts) >= 2 and parts[0].isdigit() and parts[1].isdigit():
                        orig_size = [int(parts[0]), int(parts[1])]
                cr = subprocess.run(
                    [conv, f"{path}[0]", "-auto-orient", "-resize", f"{max_dim}x{max_dim}>", "-quality", str(quality), out_jpg],
                    capture_output=True,
                    timeout=20,
                )
                if cr.returncode == 0 and os.path.isfile(out_jpg) and os.path.getsize(out_jpg) > 0:
                    raw_bytes = open(out_jpg, "rb").read()
                    mime = "image/jpeg"
                    if ident:
                        ir2 = subprocess.run([ident, "-format", "%w %h", out_jpg], capture_output=True, text=True, timeout=10)
                        parts2 = (ir2.stdout or "").strip().split()
                        if len(parts2) >= 2 and parts2[0].isdigit() and parts2[1].isdigit():
                            new_size = [int(parts2[0]), int(parts2[1])]
        except Exception:
            raw_bytes = None
    if raw_bytes is None:
        raw_bytes = open(path, "rb").read()
        mime = mimetypes.guess_type(path)[0] or "image/png"
        if raw_bytes.startswith(b"\x89PNG\r\n\x1a\n") and len(raw_bytes) >= 24:
            w, h = struct.unpack(">II", raw_bytes[16:24])
            orig_size = [w, h]
            new_size = [w, h]

b64 = base64.b64encode(raw_bytes).decode("ascii")
print(
    json.dumps(
        {
            "path": path,
            "orig_size": orig_size,
            "sent_size": new_size,
            "bytes": len(raw_bytes),
            "data_url": f"data:{mime};base64,{b64}",
        },
        ensure_ascii=False,
    )
)
"""


class ReadPDFTool(BaseTool):
    """Extracts text from PDFs and optionally renders scanned pages as resized images."""

    name = "read_pdf"
    description = (
        "Đọc nội dung văn bản từ tệp PDF trong container (hỗ trợ chọn khoảng trang). "
        "Nếu PDF là bản scan/ảnh hoặc bật render_images=true, công cụ tự động nén ảnh chuẩn image_url để model đọc trực tiếp."
    )
    parameters = {
        "type": "object",
        "properties": {
            "path": {
                "type": "string",
                "description": "Đường dẫn tệp PDF trong container (ví dụ: /app/files/quy_dinh.pdf).",
            },
            "page_start": {
                "type": "integer",
                "description": "Trang bắt đầu (tính từ 1), mặc định 1.",
            },
            "page_end": {
                "type": "integer",
                "description": "Trang kết thúc (tùy chọn, mặc định đọc tối đa 20 trang/lần).",
            },
            "render_images": {
                "type": "boolean",
                "description": "True để xuất ảnh trang PDF (tối đa 4 trang/lần) gửi cho model vision.",
            },
            "max_dim": {
                "type": "integer",
                "description": "Kích thước cạnh dài tối đa của ảnh khi nén (mặc định 1280px).",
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
            "page_start": args.get("page_start", 1),
            "page_end": args.get("page_end"),
            "render_images": bool(args.get("render_images", False)),
            "max_dim": args.get("max_dim", 1280),
        }
        rc, stdout, stderr = await run_container_python(
            environment,
            _PDF_SCRIPT,
            payload=payload,
            timeout_sec=60,
            max_output_chars=4_000_000,
        )
        if not stdout:
            return f"ERROR: Không thể đọc PDF (exit_code={rc}): {stderr}"
        try:
            import json
            data = json.loads(stdout)
        except Exception as exc:
            return f"ERROR: Phản hồi đọc PDF không hợp lệ ({type(exc).__name__}: {exc}). Hãy thử đọc ít trang hơn (page_start/page_end)."

        if data.get("error"):
            return f"ERROR: {data['error']}"

        total_pages = data.get("total_pages")
        text = (data.get("text") or "").strip()
        image_urls = data.get("image_urls") or []
        header = f"PDF: {path} (tổng số trang: {total_pages or 'không rõ'})"
        if len(text) > self.max_output_chars:
            text = text[: self.max_output_chars] + "\n...[đã cắt bớt nội dung PDF]..."

        if image_urls:
            page_start = max(1, int(args.get("page_start") or 1))
            rendered_end = page_start + len(image_urls) - 1
            more_note = ""
            if isinstance(total_pages, int) and total_pages > rendered_end:
                more_note = (
                    f"\n(Còn trang {rendered_end + 1}..{total_pages} chưa render ảnh; "
                    f"gọi lại read_pdf(path={path!r}, page_start={rendered_end + 1}, render_images=true) nếu cần xem tiếp.)"
                )
            summary = (
                f"{header}\n{text}{more_note}"
                if text
                else f"{header}\nĐã trích xuất {len(image_urls)} trang ảnh ({page_start}..{rendered_end}) để quan sát trực tiếp.{more_note}"
            )
            return make_image_envelope(summary, image_urls)
        return f"{header}\n{text}" if text else f"{header}\n(Không trích xuất được văn bản từ PDF.)"


class InspectImageTool(BaseTool):
    """Encodes and resizes container images to token-efficient base64 image_url payloads."""

    name = "inspect_image"
    description = (
        "Đọc và nén 1 hoặc nhiều ảnh (tối đa 4 ảnh qua 'paths') trong container (.png, .jpg, .webp, ...) "
        "xuống kích thước tối ưu rồi gửi trực tiếp cho model ở dạng image_url để đọc hóa đơn, lịch biểu, sơ đồ. "
        "Nếu truyền tệp .pdf sẽ tự động chuyển sang read_pdf(render_images=true)."
    )
    parameters = {
        "type": "object",
        "properties": {
            "path": {
                "type": "string",
                "description": "Đường dẫn 1 tệp ảnh trong container (ví dụ: /app/files/hoa_don.png).",
            },
            "paths": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Danh sách tối đa 4 đường dẫn ảnh cần xem cùng lúc để tiết kiệm số bước (tùy chọn thay cho 'path').",
            },
            "max_dim": {
                "type": "integer",
                "description": "Cạnh dài tối đa sau khi resize (mặc định 1280px để tiết kiệm token).",
            },
            "quality": {
                "type": "integer",
                "description": "Chất lượng JPEG (40-95, mặc định 80).",
            },
        },
        "required": [],
    }

    async def _inspect_single(self, environment: Any, path: str, max_dim: Any, quality: Any) -> tuple[str, list[str]]:
        if is_forbidden_path(path):
            return "ERROR: Yêu cầu bị từ chối vì vi phạm quy định (không được truy cập /tests).", []
        if path.lower().endswith(".pdf"):
            raw = await ReadPDFTool().execute(
                environment,
                {"path": path, "render_images": True, "max_dim": max_dim},
            )
            from .common import extract_image_envelope
            return extract_image_envelope(raw)

        payload = {
            "path": path,
            "max_dim": max_dim,
            "quality": quality,
        }
        rc, stdout, stderr = await run_container_python(
            environment,
            _IMAGE_SCRIPT,
            payload=payload,
            timeout_sec=45,
            max_output_chars=2_000_000,
        )
        if not stdout:
            return f"ERROR: Không thể đọc ảnh {path} (exit_code={rc}): {stderr}", []
        try:
            import json
            data = json.loads(stdout)
        except Exception:
            return f"ERROR: Phản hồi không hợp lệ khi đọc ảnh {path}: {stdout[:500]}", []

        if data.get("error"):
            return f"ERROR: {data['error']}", []
        data_url = data.get("data_url")
        if not isinstance(data_url, str) or not data_url.startswith("data:image/"):
            return f"ERROR: Không tạo được dữ liệu ảnh base64 hợp lệ cho {path}.", []

        summary = (
            f"Đã nạp ảnh {data.get('path')} "
            f"(gốc: {data.get('orig_size')}, gửi: {data.get('sent_size')}, {data.get('bytes')} bytes)."
        )
        return summary, [data_url]

    async def execute(self, environment: Any, args: dict[str, Any]) -> str:
        raw_paths = args.get("paths")
        single_path = args.get("path")
        target_paths: list[str] = []
        if isinstance(raw_paths, list) and raw_paths:
            for item in raw_paths[:4]:
                if isinstance(item, str) and item.strip():
                    target_paths.append(item.strip())
        elif isinstance(single_path, str) and single_path.strip():
            target_paths.append(single_path.strip())

        if not target_paths:
            return "ERROR: Cần truyền tham số 'path' (chuỗi) hoặc 'paths' (danh sách đường dẫn ảnh không rỗng)."

        max_dim = args.get("max_dim", 1280)
        quality = args.get("quality", 80)
        summaries: list[str] = []
        all_urls: list[str] = []
        for p in target_paths:
            summary, urls = await self._inspect_single(environment, p, max_dim, quality)
            summaries.append(summary)
            all_urls.extend(urls)
        if isinstance(raw_paths, list) and len(raw_paths) > 4:
            summaries.append(f"(Chỉ nạp tối đa 4 ảnh/lần; còn {len(raw_paths) - 4} ảnh chưa đọc.)")
        joined = "\n".join(summaries)
        if all_urls:
            return make_image_envelope(joined, all_urls)
        return joined
