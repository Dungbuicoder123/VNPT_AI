"""Internal web HTTP/HTML tool with session cookie support and read-only guardrail."""
from __future__ import annotations

import re
from typing import Any

from ..interfaces import BaseTool
from .common import is_forbidden_path, run_container_python

_ALLOWED_METHODS = frozenset({"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE"})
_WRITE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})

# General-purpose intent keywords indicating the task may require mutating web state.
_WRITE_INTENT_RE = re.compile(
    r"(?i)\b("
    r"hủy|huỷ|đổi|thay\s+đổi|cập\s+nhật|chỉnh\s+sửa|sửa|xóa|xoá|"
    r"gửi\s+(?:thư|email|phản\s+hồi|trả\s+lời|yêu\s+cầu|phiếu|báo\s+cáo)|"
    r"tạo\s+(?:đơn|phiếu|mới|lịch|yêu\s+cầu)|lập\s+phiếu|thêm\s+(?:mới|đơn|phiếu)|"
    r"xếp\s+lịch|đăng\s+ký|phản\s+hồi|trả\s+lời\s+(?:thư|email|khách|đúng|vào)|"
    r"xác\s+nhận|duyệt|từ\s+chối|nộp|đóng\s+(?:yêu\s+cầu|đơn|ticket|hồ\s+sơ)|"
    r"cancel|reschedule|update|edit|modify|change|delete|remove|send|create|"
    r"add|book|schedule|submit|reply|confirm|approve|post|put|patch"
    r")\b"
)

# Clauses explicitly forbidding mutations (stripped before matching positive write verbs).
_NEGATED_CLAUSE_RE = re.compile(
    r"(?i)(?:"
    r"(?:tuyệt\s+đối\s+)?không(?:\s+(?:được|cần|nên|tự\s+ý|thực\s+hiện))?[^.\n;]*"
    r"|(?:do\s+not|don't|never|must\s+not)[^.\n;]*"
    r")"
)

# Explicit read-only declaration on web tasks.
_EXPLICIT_READ_ONLY_RE = re.compile(
    r"(?i)(?:đây\s+là\s+việc\s+tra\s+cứu|chỉ\s+(?:được\s+phép\s+)?tra\s+cứu|read[\s-]*only)"
)

_GUI_ENDPOINT_RE = re.compile(r"(?i)(?:gui\.local|/v1/action\b|\.gui_token)")


def has_web_write_intent(instruction: str) -> bool:
    """Return True if the task instruction appears to permit mutating web/GUI requests.

    Strips negated prohibition clauses (e.g. 'không tạo, sửa, hủy hay xóa...') and respects
    explicit read-only declarations so lookup-only tasks stay in read-only mode.
    """
    text = instruction or ""
    if not text.strip():
        return False
    if _GUI_ENDPOINT_RE.search(text):
        return True
    if _EXPLICIT_READ_ONLY_RE.search(text):
        return False
    cleaned = _NEGATED_CLAUSE_RE.sub(" ", text)
    return bool(_WRITE_INTENT_RE.search(cleaned))


_WEB_SCRIPT = r"""
import html.parser
import json
import os
import re
import tempfile
import urllib.error
import urllib.parse
import urllib.request

url = PAYLOAD["url"]
method = PAYLOAD["method"]
params = PAYLOAD.get("params") or {}
data = PAYLOAD.get("data")
json_body = bool(PAYLOAD.get("json_body", False))
extra_headers = PAYLOAD.get("headers") or {}
cookie_file = PAYLOAD.get("cookie_file") or "/app/.session"
parse_html = bool(PAYLOAD.get("parse_html", True))
save_to = (PAYLOAD.get("save_to") or "").strip()

if params:
    parsed = urllib.parse.urlsplit(url)
    existing = urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
    for k, v in params.items():
        existing.append((str(k), str(v)))
    url = urllib.parse.urlunsplit(
        (parsed.scheme, parsed.netloc, parsed.path, urllib.parse.urlencode(existing), parsed.fragment)
    )

headers = {"User-Agent": "VNPT-TeamAgent/0.2"}
for k, v in extra_headers.items():
    headers[str(k)] = str(v)

if cookie_file and os.path.isfile(cookie_file):
    try:
        raw_cookie = open(cookie_file, "r", encoding="utf-8", errors="ignore").read().strip()
        if raw_cookie:
            pairs = []
            for line in raw_cookie.splitlines():
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                if line.lower().startswith("cookie:"):
                    line = line.split(":", 1)[1].strip()
                parts = line.split("\t")
                if len(parts) >= 7:
                    pairs.append(f"{parts[5]}={parts[6]}")
                else:
                    pairs.append(line)
            if pairs and "Cookie" not in headers and "cookie" not in headers:
                headers["Cookie"] = "; ".join(pairs)
    except Exception:
        pass

body_bytes = None
if data is not None:
    if isinstance(data, (dict, list)):
        if json_body:
            body_bytes = json.dumps(data, ensure_ascii=False).encode("utf-8")
            headers.setdefault("Content-Type", "application/json; charset=utf-8")
        else:
            body_bytes = urllib.parse.urlencode(data, doseq=True).encode("utf-8")
            headers.setdefault("Content-Type", "application/x-www-form-urlencoded; charset=utf-8")
    else:
        body_bytes = str(data).encode("utf-8")
        if json_body:
            headers.setdefault("Content-Type", "application/json; charset=utf-8")

req = urllib.request.Request(url, data=body_bytes, headers=headers, method=method)

class _CompactHTMLParser(html.parser.HTMLParser):
    def __init__(self):
        super().__init__()
        self.skip_depth = 0
        self.in_title = False
        self.title = []
        self.text_parts = []
        self.links = []
        self.scripts = []
        self.forms = []
        self._cur_form = None
        self._cur_select = None
        self._cur_option = None
        self._cur_button = None
        self._cur_link_href = None
        self._cur_link_text = []

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        attr_map = dict(attrs)
        if tag in ("script", "style", "noscript"):
            if tag == "script" and attr_map.get("src"):
                self.scripts.append(attr_map["src"])
            self.skip_depth += 1
            return
        if self.skip_depth > 0:
            return
        if tag == "title":
            self.in_title = True
        elif tag in ("p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6"):
            self.text_parts.append("\n")
        elif tag in ("td", "th"):
            self.text_parts.append(" | ")
        elif tag == "a":
            self._cur_link_href = attr_map.get("href")
            self._cur_link_text = []
        elif tag == "form":
            self._cur_form = {
                "action": attr_map.get("action", ""),
                "method": (attr_map.get("method") or "GET").upper(),
                "inputs": [],
            }
        elif tag in ("input", "select", "textarea", "button") and self._cur_form is not None:
            item = {
                "tag": tag,
                "type": attr_map.get("type", ""),
                "name": attr_map.get("name", ""),
                "value": attr_map.get("value", ""),
            }
            if attr_map.get("placeholder"):
                item["placeholder"] = attr_map["placeholder"]
            if attr_map.get("title"):
                item["title"] = attr_map["title"]
            if tag == "select":
                item["options"] = []
                self._cur_select = item
            elif tag == "button":
                self._cur_button = (item, [])
            self._cur_form["inputs"].append(item)
        elif tag == "option" and self._cur_select is not None:
            self._cur_option = {"value": attr_map.get("value", ""), "label": []}
            if "selected" in attr_map:
                self._cur_option["selected"] = True

    def handle_endtag(self, tag):
        tag = tag.lower()
        if tag in ("script", "style", "noscript"):
            self.skip_depth = max(0, self.skip_depth - 1)
            return
        if self.skip_depth > 0:
            return
        if tag == "title":
            self.in_title = False
        elif tag == "a" and self._cur_link_href is not None:
            label = " ".join("".join(self._cur_link_text).split())
            self.links.append((label, self._cur_link_href))
            self._cur_link_href = None
            self._cur_link_text = []
        elif tag == "option" and self._cur_option is not None and self._cur_select is not None:
            lbl = " ".join("".join(self._cur_option["label"]).split())
            if len(self._cur_select["options"]) < 20:
                entry = {"value": self._cur_option["value"], "label": lbl}
                if self._cur_option.get("selected"):
                    entry["selected"] = True
                self._cur_select["options"].append(entry)
            self._cur_option = None
        elif tag == "select":
            self._cur_select = None
        elif tag == "button" and self._cur_button is not None:
            btn_item, btn_parts = self._cur_button
            lbl = " ".join("".join(btn_parts).split())
            if lbl:
                btn_item["label"] = lbl
            self._cur_button = None
        elif tag == "form" and self._cur_form is not None:
            self.forms.append(self._cur_form)
            self._cur_form = None

    def handle_data(self, data):
        if self.skip_depth > 0:
            return
        if self.in_title:
            self.title.append(data)
        if self._cur_link_href is not None:
            self._cur_link_text.append(data)
        if self._cur_option is not None:
            self._cur_option["label"].append(data)
        if self._cur_button is not None:
            self._cur_button[1].append(data)
        self.text_parts.append(data)

try:
    with urllib.request.urlopen(req, timeout=30) as resp:
        status = resp.status
        resp_headers = dict(resp.headers.items())
        raw_bytes = resp.read()
except urllib.error.HTTPError as exc:
    status = exc.code
    resp_headers = dict(exc.headers.items()) if exc.headers else {}
    raw_bytes = exc.read()

ctype = (resp_headers.get("Content-Type") or resp_headers.get("content-type") or "").lower()
cdisp = resp_headers.get("Content-Disposition") or resp_headers.get("content-disposition") or ""
_BINARY_MAGIC = (
    b"%PDF-",
    b"\x89PNG\r\n\x1a\n",
    b"\xff\xd8\xff",
    b"PK\x03\x04",
    b"GIF87a",
    b"GIF89a",
    b"\xd0\xcf\x11\xe0",
    b"\x1f\x8b\x08",
)
is_binary = (
    ctype.startswith(("application/pdf", "image/", "application/vnd.", "application/zip", "application/octet-stream", "application/msword"))
    or raw_bytes.startswith(_BINARY_MAGIC)
    or ("attachment" in cdisp.lower() and "html" not in ctype)
    or (not ctype.startswith(("text/", "application/json", "application/xml", "application/javascript")) and b"\x00" in raw_bytes[:1024])
)

if save_to or (is_binary and 200 <= status < 300):
    target_path = save_to
    if not target_path:
        base_name = ""
        m_cd = re.search(r'filename\*?=(?:UTF-8\'\')?"?([^";\r\n]+)"?', cdisp, re.I)
        if m_cd:
            base_name = os.path.basename(urllib.parse.unquote(m_cd.group(1).strip()))
        if not base_name:
            parts = urllib.parse.urlsplit(url)
            qmap = dict(urllib.parse.parse_qsl(parts.query))
            for qk in ("ten", "file", "filename", "name", "attachment"):
                if qmap.get(qk):
                    base_name = os.path.basename(qmap[qk])
                    break
            if not base_name:
                base_name = os.path.basename(parts.path) or "download.bin"
        base_name = re.sub(r"[^A-Za-z0-9._-]", "_", base_name)
        if "." not in base_name:
            if raw_bytes.startswith(b"%PDF-") or "pdf" in ctype:
                base_name += ".pdf"
            elif raw_bytes.startswith(b"\x89PNG"):
                base_name += ".png"
            elif raw_bytes.startswith(b"\xff\xd8\xff"):
                base_name += ".jpg"
            elif raw_bytes.startswith(b"PK\x03\x04"):
                base_name += ".xlsx" if "sheet" in ctype or "excel" in ctype else ".zip"
        base_tmp = "/tmp" if os.path.isdir("/tmp") else tempfile.gettempdir()
        target_path = os.path.join(base_tmp, f"web_download_{base_name}")
    os.makedirs(os.path.dirname(target_path) or tempfile.gettempdir(), exist_ok=True)
    with open(target_path, "wb") as fh:
        fh.write(raw_bytes)
    print(f"HTTP {status} {url}")
    print(f"SAVED_TO: {target_path} ({len(raw_bytes)} bytes, Content-Type: {ctype or 'unknown'})")
    print("GỢI Ý: Dùng read_pdf(render_images=true) / inspect_image / inspect_excel để đọc tệp vừa tải.")
    raise SystemExit(0)

raw = raw_bytes.decode("utf-8", errors="replace")
is_html = ("html" in ctype) or raw.lstrip().lower().startswith(("<!doctype html", "<html"))

print(f"HTTP {status} {url}")
if parse_html and is_html:
    parser = _CompactHTMLParser()
    parser.feed(raw)
    title = " ".join("".join(parser.title).split())
    if title:
        print(f"TITLE: {title}")
    lines = [" ".join(line.split()) for line in "".join(parser.text_parts).splitlines()]
    clean_text = "\n".join(line for line in lines if line)
    print("TEXT:\n" + clean_text)
    if parser.links:
        _FILE_EXTS = (".pdf", ".png", ".jpg", ".jpeg", ".gif", ".webp", ".xlsx", ".xls", ".csv", ".zip", ".gz", ".docx", ".doc")
        _PAG_QUERY_RE = re.compile(r"(?i)(?:^|[?&])(page|p|trang|offset|cursor|start|limit|per_page|status|tab|loc|q|filter)=")
        _PAG_LABEL_RE = re.compile(r"(?i)^(?:\d+|trang\s*\d*|sau|tiếp|tiếp\s*theo|trước|cuối|đầu|next|prev|previous|last|first|>+|>>|<+|<<|»|«|→|←)$")
        attach_links = []
        pag_links = []
        regular_links = []
        seen_attach = set()
        seen_pag = set()
        for label, href in parser.links:
            full_href = urllib.parse.urljoin(url, href)
            split_h = urllib.parse.urlsplit(full_href)
            path_l = split_h.path.lower()
            query_l = split_h.query.lower()
            is_file_link = (
                path_l.endswith(_FILE_EXTS)
                or any(ext in query_l for ext in _FILE_EXTS)
                or any(tok in path_l for tok in ("/files/", "/dinh-kem", "/download", "/attachment"))
            )
            if is_file_link:
                if full_href not in seen_attach:
                    seen_attach.add(full_href)
                    attach_links.append((label, href, full_href))
                continue
            if _PAG_QUERY_RE.search(full_href) or _PAG_LABEL_RE.match((label or "").strip()):
                if full_href not in seen_pag:
                    seen_pag.add(full_href)
                    pag_links.append((label, href, full_href))
                continue
            regular_links.append((label, href, full_href))

        if attach_links:
            print("\nATTACHMENT_LINKS (tải về /tmp/ bằng web_request):")
            for label, href, full_href in attach_links[:30]:
                if href != full_href:
                    print(f"- [{label}] -> {href} (tải qua web_request: {full_href})")
                else:
                    print(f"- [{label}] -> {href}")
        if pag_links:
            print("\nPAGINATION_AND_NAV_LINKS (phân trang / bộ lọc / điều hướng):")
            for label, href, full_href in pag_links[:30]:
                print(f"- [{label}] -> {href}")
        if regular_links:
            print("\nLINKS:")
            if len(regular_links) <= 40:
                show_links = regular_links
                tail_links = []
            else:
                show_links = regular_links[:25]
                tail_links = regular_links[-10:]
            for label, href, full_href in show_links:
                print(f"- [{label}] -> {href}")
            if tail_links:
                print(f"... (ẩn {len(regular_links) - len(show_links) - len(tail_links)} liên kết ở giữa) ...")
                for label, href, full_href in tail_links:
                    print(f"- [{label}] -> {href}")
    if parser.forms:
        print("\nFORMS:")
        for form in parser.forms[:10]:
            print(json.dumps(form, ensure_ascii=False))
    if parser.scripts:
        print("\nSCRIPTS:")
        for src in parser.scripts[:10]:
            print(f"- {src}")
        is_spa_shell = (len(clean_text) < 320 and not parser.links) or ("đang tải ứng dụng" in clean_text.lower())
        if is_spa_shell:
            base_origin = urllib.parse.urlsplit(url)
            api_paths = []
            seen_api = set()
            for src in parser.scripts[:4]:
                js_url = urllib.parse.urljoin(url, src)
                if urllib.parse.urlsplit(js_url).netloc != base_origin.netloc:
                    continue
                try:
                    js_req = urllib.request.Request(js_url, headers=headers, method="GET")
                    with urllib.request.urlopen(js_req, timeout=15) as jr:
                        js_text = jr.read(300_000).decode("utf-8", errors="replace")
                    for m in re.findall(r'''['"`](/api/[A-Za-z0-9_/${}.:?=&%-]+)['"`]''', js_text):
                        if m not in seen_api:
                            seen_api.add(m)
                            api_paths.append(m)
                    for m in re.findall(r'''fetch\s*\(\s*[`'"]([^`'"]{2,120})[`'"]''', js_text):
                        if m not in seen_api:
                            seen_api.add(m)
                            api_paths.append(m)
                except Exception:
                    pass
            if api_paths:
                print("\nSPA_API_ENDPOINTS (tự động phát hiện từ JS):")
                for ep in api_paths[:40]:
                    print(f"- {ep}")
else:
    print("BODY:\n" + raw)
"""


class WebRequestTool(BaseTool):
    """HTTP/HTML helper for internal web apps (e.g. shop.local:8080, mail.local:8080)."""

    name = "web_request"
    description = (
        "Gửi yêu cầu HTTP tới web nội bộ (như http://shop.local:8080, http://mail.local:8080), "
        "tự động đính kèm cookie từ /app/.session và trích xuất nội dung HTML sạch (text, links, forms). "
        "Mặc định chỉ cho phép GET; thao tác ghi/xóa (POST/PUT/PATCH/DELETE) bị chặn nếu nhiệm vụ chỉ yêu cầu tra cứu."
    )
    parameters = {
        "type": "object",
        "properties": {
            "url": {
                "type": "string",
                "description": "URL đầy đủ cần truy cập (ví dụ: http://shop.local:8080/orders).",
            },
            "method": {
                "type": "string",
                "enum": ["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE"],
                "description": "Phương thức HTTP, mặc định GET.",
            },
            "params": {
                "type": "object",
                "description": "Query parameters dạng object (tùy chọn).",
            },
            "data": {
                "type": ["object", "string"],
                "description": "Dữ liệu body cho POST/PUT/PATCH (tùy chọn).",
            },
            "json_body": {
                "type": "boolean",
                "description": "True nếu gửi body dạng JSON, False nếu form-urlencoded (mặc định False).",
            },
            "headers": {
                "type": "object",
                "description": "HTTP headers bổ sung (tùy chọn).",
            },
            "cookie_file": {
                "type": "string",
                "description": "Đường dẫn file cookie trong container, mặc định /app/.session.",
            },
            "allow_write": {
                "type": "boolean",
                "description": "Bắt buộc đặt True khi thực hiện POST/PUT/PATCH/DELETE theo yêu cầu đề bài.",
            },
            "parse_html": {
                "type": "boolean",
                "description": "True để chuyển HTML sang text + links + forms gọn nhẹ (mặc định True).",
            },
            "save_to": {
                "type": "string",
                "description": "Đường dẫn trong /tmp/ để lưu nguyên bản nội dung phản hồi (dùng để tải tệp đính kèm PDF/ảnh/Excel, ví dụ: /tmp/attachment.pdf).",
            },
        },
        "required": ["url"],
    }

    def __init__(self, *, read_only: bool = False, max_output_chars: int = 16_000) -> None:
        self.read_only = read_only
        self.max_output_chars = max_output_chars

    async def execute(self, environment: Any, args: dict[str, Any]) -> str:
        url = args.get("url")
        if not isinstance(url, str) or not url.strip():
            return "ERROR: Tham số 'url' phải là chuỗi không rỗng."
        url = url.strip()
        if not url.startswith(("http://", "https://")):
            return "ERROR: 'url' phải bắt đầu bằng http:// hoặc https://."

        cookie_file = str(args.get("cookie_file") or "/app/.session")
        if is_forbidden_path(cookie_file) or is_forbidden_path(url):
            return "ERROR: Yêu cầu bị từ chối vì vi phạm quy định (không được truy cập /tests)."

        method = str(args.get("method") or "GET").upper().strip()
        if method not in _ALLOWED_METHODS:
            return f"ERROR: Phương thức HTTP '{method}' không được hỗ trợ."

        if method in _WRITE_METHODS:
            if self.read_only:
                return (
                    f"ERROR: Chặn thao tác ghi/xóa ({method} {url}) vì nhiệm vụ hiện tại ở chế độ chỉ tra cứu (read-only)."
                )
            if not args.get("allow_write"):
                return (
                    f"ERROR: Thao tác {method} yêu cầu đặt 'allow_write': true để xác nhận đề bài có yêu cầu thay đổi dữ liệu."
                )

        save_to = str(args.get("save_to") or "").strip()
        if save_to:
            norm_save = save_to.replace("\\", "/")
            if is_forbidden_path(norm_save) or not norm_save.startswith("/tmp/") or "/../" in norm_save or norm_save.endswith("/.."):
                return "ERROR: Tham số 'save_to' chỉ được phép lưu tệp tạm bên trong thư mục /tmp/ (ví dụ: /tmp/file.pdf)."

        payload = {
            "url": url,
            "method": method,
            "params": args.get("params"),
            "data": args.get("data"),
            "json_body": bool(args.get("json_body", False)),
            "headers": args.get("headers"),
            "cookie_file": cookie_file,
            "parse_html": bool(args.get("parse_html", True)),
            "save_to": save_to,
        }
        rc, stdout, stderr = await run_container_python(
            environment,
            _WEB_SCRIPT,
            payload=payload,
            timeout_sec=45,
            max_output_chars=self.max_output_chars,
        )
        if rc not in (0, None) and not stdout:
            return f"ERROR: web_request thất bại (exit_code={rc}): {stderr}"
        return stdout or stderr or "(không có phản hồi)"
