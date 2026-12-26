"""Dedicated Desktop GUI automation tool supporting both Track 2 GUI backends.

Supports:
1. HTTP Virtual Desktop Service (`http://gui.local:8000`, Bearer token in `/app/.gui_token`, 1280x720)
2. Local X11 Virtual Display (`DISPLAY=:99`, `xdotool` + `import -window root`, 1280x800)

Features:
- Automatic backend detection (`mode="auto"`).
- Optional coordinate grid overlay (100px spacing with axis labels) for accurate clicking.
- Region crop (`action="crop"`) to zoom into small text, red stamps, or blurry receipts.
- Automatic post-action screenshot returned via `image_url` envelope without bloating `trajectory.json`.
- Never prints or logs `/app/.gui_token`.
"""
from __future__ import annotations

import json
from typing import Any

from ..interfaces import BaseTool
from .common import is_forbidden_path, make_image_envelope, run_container_python

_ALLOWED_ACTIONS = frozenset({
    "screenshot",
    "crop",
    "click",
    "double_click",
    "drag",
    "type",
    "key",
    "scroll",
    "wait",
})

_GUI_SCRIPT = r"""
import base64
import io
import json
import os
import shutil
import subprocess
import tempfile
import time
import urllib.error
import urllib.request

action = PAYLOAD["action"]
mode = (PAYLOAD.get("mode") or "auto").lower()
base_url = (PAYLOAD.get("base_url") or "http://gui.local:8000").rstrip("/")
token_file = PAYLOAD.get("token_file") or "/app/.gui_token"
display = PAYLOAD.get("display") or ":99"
x = PAYLOAD.get("x")
y = PAYLOAD.get("y")
to_x = PAYLOAD.get("to_x")
to_y = PAYLOAD.get("to_y")
button = (PAYLOAD.get("button") or "left").lower()
text = PAYLOAD.get("text")
key = PAYLOAD.get("key")
clear_first = bool(PAYLOAD.get("clear_first", False))
delta_y = PAYLOAD.get("delta_y")
direction = (PAYLOAD.get("direction") or "down").lower()
amount = int(PAYLOAD.get("amount") or 3)
wait_sec = float(PAYLOAD.get("seconds") or 0.5)
post_delay = max(0.0, min(float(PAYLOAD.get("post_delay", 0.4)), 5.0))
capture_after = bool(PAYLOAD.get("capture_after", True))
draw_grid = bool(PAYLOAD.get("grid", True))
grid_step = max(50, min(int(PAYLOAD.get("grid_step") or 100), 400))
crop_box = PAYLOAD.get("crop_box")
max_dim = max(320, min(int(PAYLOAD.get("max_dim") or 1280), 2048))
quality = max(45, min(int(PAYLOAD.get("quality") or 80), 95))

if mode == "auto":
    mode = "http" if (token_file and os.path.isfile(token_file)) else "x11"


def _read_token() -> str:
    if not token_file or not os.path.isfile(token_file):
        raise RuntimeError(f"Không tìm thấy tệp token GUI: {token_file}")
    tok = open(token_file, "r", encoding="utf-8", errors="ignore").read().strip()
    if not tok:
        raise RuntimeError(f"Tệp token GUI trống: {token_file}")
    return tok


def _http_screenshot(token: str) -> bytes:
    req = urllib.request.Request(
        f"{base_url}/v1/screenshot",
        headers={"Authorization": f"Bearer {token}"},
        method="GET",
    )
    with urllib.request.urlopen(req, timeout=20) as resp:
        return resp.read()


def _http_action(token: str, body: dict) -> dict:
    raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        f"{base_url}/v1/action",
        data=raw,
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json; charset=utf-8",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            txt = resp.read().decode("utf-8", errors="replace")
            return {"http_status": resp.status, "body": txt[:500]}
    except urllib.error.HTTPError as exc:
        err_body = exc.read().decode("utf-8", errors="replace")
        return {"http_status": exc.code, "error": err_body[:500]}


def _x11_env() -> dict:
    env = dict(os.environ)
    env["DISPLAY"] = display
    return env


def _run_x11(cmd: list[str]) -> tuple[int, str, str]:
    proc = subprocess.run(cmd, env=_x11_env(), capture_output=True, text=True, timeout=20)
    return proc.returncode, proc.stdout.strip(), proc.stderr.strip()


def _x11_screenshot() -> bytes:
    with tempfile.TemporaryDirectory() as td:
        out_png = os.path.join(td, "screen.png")
        if shutil.which("import"):
            rc, _, err = _run_x11(["import", "-window", "root", out_png])
            if rc == 0 and os.path.isfile(out_png):
                return open(out_png, "rb").read()
            last_err = err
        elif shutil.which("scrot"):
            rc, _, err = _run_x11(["scrot", out_png])
            if rc == 0 and os.path.isfile(out_png):
                return open(out_png, "rb").read()
            last_err = err
        else:
            last_err = "Không tìm thấy lệnh chụp màn hình (import hoặc scrot)."
        raise RuntimeError(f"Chụp màn hình X11 thất bại ({display}): {last_err}")


def _x11_btn(name: str) -> str:
    return {"left": "1", "middle": "2", "right": "3"}.get(name, "1")


def _x11_do_action() -> dict:
    if not shutil.which("xdotool"):
        raise RuntimeError("Không tìm thấy xdotool trong container X11.")
    if action == "click":
        rc, out, err = _run_x11(["xdotool", "mousemove", "--sync", str(int(x)), str(int(y)), "click", _x11_btn(button)])
    elif action == "double_click":
        rc, out, err = _run_x11(["xdotool", "mousemove", "--sync", str(int(x)), str(int(y)), "click", "--repeat", "2", "--delay", "80", _x11_btn(button)])
    elif action == "drag":
        rc, out, err = _run_x11([
            "xdotool", "mousemove", "--sync", str(int(x)), str(int(y)),
            "mousedown", _x11_btn(button),
            "mousemove", "--sync", str(int(to_x)), str(int(to_y)),
            "mouseup", _x11_btn(button),
        ])
    elif action == "type":
        if x is not None and y is not None:
            _run_x11(["xdotool", "mousemove", "--sync", str(int(x)), str(int(y)), "click", "1"])
            time.sleep(0.1)
        if clear_first:
            _run_x11(["xdotool", "key", "--clearmodifiers", "ctrl+a"])
            _run_x11(["xdotool", "key", "--clearmodifiers", "BackSpace"])
        rc, out, err = _run_x11(["xdotool", "type", "--clearmodifiers", "--delay", "20", "--", str(text)])
    elif action == "key":
        rc, out, err = _run_x11(["xdotool", "key", "--clearmodifiers", str(key)])
    elif action == "scroll":
        if x is not None and y is not None:
            _run_x11(["xdotool", "mousemove", "--sync", str(int(x)), str(int(y))])
        clicks = abs(int(delta_y)) if delta_y is not None else max(1, amount)
        scroll_btn = "4" if (delta_y is not None and int(delta_y) > 0) or (delta_y is None and direction == "up") else "5"
        rc, out, err = _run_x11(["xdotool", "click", "--repeat", str(min(clicks, 20)), scroll_btn])
    elif action == "wait":
        time.sleep(max(0.1, min(wait_sec, 10.0)))
        rc, out, err = 0, "waited", ""
    else:
        return {"ok": True}
    return {"rc": rc, "stdout": out[:300], "stderr": err[:300]}


def _encode_image(png_bytes: bytes, *, apply_grid: bool, box: list | None) -> tuple[str, list | None, list | None]:
    try:
        from PIL import Image, ImageDraw
        im = Image.open(io.BytesIO(png_bytes)).convert("RGB")
        orig_size = list(im.size)
        if box and len(box) == 4:
            x1, y1, x2, y2 = [int(v) for v in box]
            x1 = max(0, min(x1, im.width - 1))
            y1 = max(0, min(y1, im.height - 1))
            x2 = max(x1 + 1, min(x2, im.width))
            y2 = max(y1 + 1, min(y2, im.height))
            im = im.crop((x1, y1, x2, y2))
        elif apply_grid:
            draw = ImageDraw.Draw(im)
            w, h = im.size
            for gx in range(grid_step, w, grid_step):
                draw.line([(gx, 0), (gx, h)], fill=(255, 64, 64), width=1)
                draw.rectangle([(gx + 2, 2), (gx + 34, 15)], fill=(0, 0, 0))
                draw.text((gx + 4, 3), str(gx), fill=(255, 255, 0))
            for gy in range(grid_step, h, grid_step):
                draw.line([(0, gy), (w, gy)], fill=(255, 64, 64), width=1)
                draw.rectangle([(2, gy + 2), (34, gy + 15)], fill=(0, 0, 0))
                draw.text((4, gy + 3), str(gy), fill=(255, 255, 0))
        im.thumbnail((max_dim, max_dim))
        sent_size = list(im.size)
        buf = io.BytesIO()
        im.save(buf, format="JPEG", quality=quality, optimize=True)
        b64 = base64.b64encode(buf.getvalue()).decode("ascii")
        return f"data:image/jpeg;base64,{b64}", orig_size, sent_size
    except Exception:
        b64 = base64.b64encode(png_bytes).decode("ascii")
        return f"data:image/png;base64,{b64}", None, None


try:
    action_result = None
    token = _read_token() if mode == "http" else ""

    if action not in ("screenshot", "crop"):
        if mode == "http":
            if action == "click":
                body = {"type": "click", "x": int(x), "y": int(y), "button": button}
            elif action == "double_click":
                body = {"type": "double_click", "x": int(x), "y": int(y)}
            elif action == "drag":
                body = {
                    "type": "drag",
                    "x": int(x),
                    "y": int(y),
                    "to_x": int(to_x),
                    "to_y": int(to_y),
                    "button": button,
                }
            elif action == "type":
                if x is not None and y is not None:
                    _http_action(token, {"type": "click", "x": int(x), "y": int(y), "button": "left"})
                    time.sleep(0.1)
                if clear_first:
                    _http_action(token, {"type": "key", "keys": ["ctrl", "a"]})
                    _http_action(token, {"type": "key", "keys": ["BackSpace"]})
                body = {"type": "type", "text": str(text)}
            elif action == "key":
                if isinstance(key, list):
                    keys_list = [str(k).strip() for k in key if str(k).strip()]
                else:
                    keys_list = [k.strip() for k in str(key).split("+") if k.strip()]
                body = {"type": "key", "keys": keys_list}
            elif action == "scroll":
                raw_dy = int(delta_y) if delta_y is not None else (-amount if direction == "down" else amount)
                if raw_dy == 0:
                    raw_dy = -3 if direction == "down" else 3
                dy = max(-10, min(10, raw_dy))
                sx = int(x) if x is not None else 640
                sy = int(y) if y is not None else 360
                body = {"type": "scroll", "x": sx, "y": sy, "dy": dy}
            elif action == "wait":
                body = {"type": "wait", "seconds": max(0.1, min(wait_sec, 10.0))}
            else:
                body = {"type": action}
            action_result = _http_action(token, body)
        else:
            action_result = _x11_do_action()

        if action != "wait" and post_delay > 0 and capture_after:
            time.sleep(post_delay)

    data_url = None
    orig_size = None
    sent_size = None
    if capture_after or action in ("screenshot", "crop"):
        png_bytes = _http_screenshot(token) if mode == "http" else _x11_screenshot()
        data_url, orig_size, sent_size = _encode_image(
            png_bytes,
            apply_grid=(draw_grid and action != "crop"),
            box=crop_box if action == "crop" else None,
        )

    print(
        json.dumps(
            {
                "ok": True,
                "mode": mode,
                "action": action,
                "action_result": action_result,
                "orig_size": orig_size,
                "sent_size": sent_size,
                "grid": bool(draw_grid and action != "crop"),
                "data_url": data_url,
            },
            ensure_ascii=False,
        )
    )
except Exception as exc:
    print(json.dumps({"ok": False, "mode": mode, "action": action, "error": f"{type(exc).__name__}: {exc}"}, ensure_ascii=False))
"""


class DesktopGUITool(BaseTool):
    """Unified Desktop GUI tool for Track 2 (`http://gui.local:8000` and X11 `DISPLAY=:99`)."""

    name = "gui_desktop"
    description = (
        "Tương tác trực tiếp với màn hình desktop ảo của container (tự động hỗ trợ cả dịch vụ "
        "HTTP http://gui.local:8000 kèm /app/.gui_token lẫn màn hình X11 DISPLAY=:99 với xdotool). "
        "Hỗ trợ chụp màn hình có lưới tọa độ 100px (screenshot), phóng to vùng ảnh (crop), "
        "click, double_click, drag, type (UTF-8), key, scroll, wait và tự động trả ảnh màn hình sau thao tác."
    )
    parameters = {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": ["screenshot", "crop", "click", "double_click", "drag", "type", "key", "scroll", "wait"],
                "description": "Thao tác GUI cần thực hiện.",
            },
            "mode": {
                "type": "string",
                "enum": ["auto", "http", "x11"],
                "description": "Chế độ backend GUI: 'auto' (mặc định, ưu tiên http nếu có /app/.gui_token), 'http', hoặc 'x11'.",
            },
            "x": {"type": "integer", "description": "Tọa độ X (pixel) trên màn hình gốc (vd: 0..1280)."},
            "y": {"type": "integer", "description": "Tọa độ Y (pixel) trên màn hình gốc (vd: 0..720 hoặc 0..800)."},
            "to_x": {"type": "integer", "description": "Tọa độ X đích (chỉ dùng cho action='drag')."},
            "to_y": {"type": "integer", "description": "Tọa độ Y đích (chỉ dùng cho action='drag')."},
            "button": {
                "type": "string",
                "enum": ["left", "right", "middle"],
                "description": "Nút chuột (mặc định 'left').",
            },
            "text": {
                "type": "string",
                "description": "Chuỗi UTF-8 cần nhập (cho action='type'; giữ nguyên dấu tiếng Việt).",
            },
            "clear_first": {
                "type": "boolean",
                "description": "True để bấm Ctrl+A + BackSpace xóa nội dung ô cũ trước khi gõ (mặc định False).",
            },
            "key": {
                "type": "string",
                "description": "Phím hoặc tổ hợp phím (cho action='key', vd: 'Return', 'Tab', 'Escape', 'ctrl+a', 'Page_Down').",
            },
            "direction": {
                "type": "string",
                "enum": ["up", "down"],
                "description": "Hướng cuộn (cho action='scroll', mặc định 'down').",
            },
            "amount": {
                "type": "integer",
                "description": "Số nấc cuộn (mặc định 3).",
            },
            "delta_y": {
                "type": "integer",
                "description": "Độ cuộn dọc có dấu (tùy chọn thay cho direction/amount).",
            },
            "seconds": {
                "type": "number",
                "description": "Số giây chờ (cho action='wait', từ 0.1 đến 10).",
            },
            "crop_box": {
                "type": "array",
                "items": {"type": "integer"},
                "description": "Vùng cắt [x1, y1, x2, y2] để phóng to đọc chữ nhỏ/dấu đỏ (cho action='crop').",
            },
            "grid": {
                "type": "boolean",
                "description": "True để vẽ lưới tọa độ mỗi 100px giúp đọc chính xác tọa độ (mặc định True).",
            },
            "capture_after": {
                "type": "boolean",
                "description": "True để tự chụp lại màn hình sau khi thực hiện thao tác (mặc định True).",
            },
            "base_url": {
                "type": "string",
                "description": "URL dịch vụ GUI HTTP (mặc định http://gui.local:8000).",
            },
            "token_file": {
                "type": "string",
                "description": "Đường dẫn tệp token GUI (mặc định /app/.gui_token).",
            },
            "display": {
                "type": "string",
                "description": "Biến DISPLAY cho X11 (mặc định ':99').",
            },
        },
        "required": ["action"],
    }

    async def execute(self, environment: Any, args: dict[str, Any]) -> str:
        action = str(args.get("action") or "").strip().lower()
        if action not in _ALLOWED_ACTIONS:
            return f"ERROR: action '{action}' không hợp lệ. Chọn một trong: {sorted(_ALLOWED_ACTIONS)}."

        token_file = str(args.get("token_file") or "/app/.gui_token")
        base_url = str(args.get("base_url") or "http://gui.local:8000").strip()
        if is_forbidden_path(token_file) or is_forbidden_path(base_url):
            return "ERROR: Yêu cầu bị từ chối vì vi phạm quy định (không được truy cập /tests)."

        if action in ("click", "double_click"):
            if args.get("x") is None or args.get("y") is None:
                return f"ERROR: action='{action}' yêu cầu tọa độ 'x' và 'y'."
        elif action == "drag":
            if any(args.get(k) is None for k in ("x", "y", "to_x", "to_y")):
                return "ERROR: action='drag' yêu cầu đủ 'x', 'y', 'to_x', 'to_y'."
        elif action == "type":
            if args.get("text") is None:
                return "ERROR: action='type' yêu cầu tham số 'text'."
        elif action == "key":
            if not args.get("key"):
                return "ERROR: action='key' yêu cầu tham số 'key'."
        elif action == "crop":
            box = args.get("crop_box")
            if not isinstance(box, list) or len(box) != 4:
                return "ERROR: action='crop' yêu cầu 'crop_box' gồm đúng 4 số nguyên [x1, y1, x2, y2]."

        payload = {
            "action": action,
            "mode": args.get("mode", "auto"),
            "base_url": base_url,
            "token_file": token_file,
            "display": args.get("display", ":99"),
            "x": args.get("x"),
            "y": args.get("y"),
            "to_x": args.get("to_x"),
            "to_y": args.get("to_y"),
            "button": args.get("button", "left"),
            "text": args.get("text"),
            "clear_first": bool(args.get("clear_first", False)),
            "key": args.get("key"),
            "direction": args.get("direction", "down"),
            "amount": args.get("amount", 3),
            "delta_y": args.get("delta_y"),
            "seconds": args.get("seconds", 0.5),
            "post_delay": args.get("post_delay", 0.4),
            "capture_after": bool(args.get("capture_after", True)),
            "grid": bool(args.get("grid", True)),
            "grid_step": args.get("grid_step", 100),
            "crop_box": args.get("crop_box"),
            "max_dim": args.get("max_dim", 1280),
            "quality": args.get("quality", 80),
        }

        rc, stdout, stderr = await run_container_python(
            environment,
            _GUI_SCRIPT,
            payload=payload,
            timeout_sec=45,
            max_output_chars=2_000_000,
        )
        if not stdout:
            return f"ERROR: gui_desktop thất bại (exit_code={rc}): {stderr}"
        try:
            data = json.loads(stdout)
        except Exception:
            return f"ERROR: Phản hồi không hợp lệ từ gui_desktop: {stdout[:500]}"

        if not data.get("ok"):
            err_text = str(data.get("error"))
            hint = ""
            if "unable to open X" in err_text or "X11" in err_text or "gui_token" in err_text:
                hint = " (Task này KHÔNG có desktop GUI: đừng gọi lại gui_desktop, hãy dùng run_shell/web_request/read_pdf.)"
            return f"ERROR: gui_desktop ({data.get('mode')}/{action}): {err_text}{hint}"

        action_res = data.get("action_result")
        http_failed = isinstance(action_res, dict) and int(action_res.get("http_status") or 200) >= 400
        status_label = "THẤT BẠI (HTTP error)" if http_failed else "thành công"
        prefix = "ERROR: " if http_failed else ""
        summary_parts = [
            f"{prefix}GUI [{data.get('mode')}] action={action} {status_label}",
        ]
        if data.get("orig_size"):
            summary_parts.append(f"màn hình gốc={data['orig_size']} gửi={data.get('sent_size')}")
        if data.get("grid"):
            summary_parts.append("đã vẽ lưới tọa độ 100px")
        if action_res is not None:
            summary_parts.append(f"kết quả={json.dumps(action_res, ensure_ascii=False)}")
        summary = " | ".join(summary_parts) + "."

        data_url = data.get("data_url")
        if isinstance(data_url, str) and data_url.startswith("data:image/"):
            return make_image_envelope(summary, [data_url])
        return summary
