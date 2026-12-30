"""Dedicated Desktop GUI automation tool supporting both Track 2 GUI backends.

Supports:
1. HTTP Virtual Desktop Service (`http://gui.local:8000`, Bearer token in `/app/.gui_token`, 1280x720)
2. Local X11 Virtual Display (`DISPLAY=:99`, `xdotool` + `import -window root`, 1280x800)

Features:
- Automatic backend detection (`mode="auto"`).
- 3-tier image processor (Pillow -> ImageMagick -> pure-Python stdlib PNG) so the 100px coordinate
  grid, region crop (`action="crop"`), and JPEG compression work even when Pillow is not installed.
- Automatic screen-change detection (`UNCHANGED_SCREEN`) with magenta crosshair feedback at the
  missed click coordinate so the vision model can immediately self-correct instead of looping.
- Multi-action `batch` and key `repeat` support to cut multi-field GUI workflows from 10+ steps to 1-2.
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
    "batch",
})

_BATCH_SUB_ACTIONS = frozenset({
    "click",
    "double_click",
    "drag",
    "type",
    "key",
    "scroll",
    "wait",
})

_GUI_SCRIPT = r"""
import base64, hashlib, io, json, os, shutil, struct, subprocess, tempfile, time, urllib.error, urllib.request, zlib

P = PAYLOAD
action = P["action"]
mode = (P.get("mode") or "auto").lower()
base_url = (P.get("base_url") or "http://gui.local:8000").rstrip("/")
token_file = P.get("token_file") or "/app/.gui_token"
display = P.get("display") or ":99"
post_delay = max(0.0, min(float(P.get("post_delay", 0.4)), 5.0))
capture_after = bool(P.get("capture_after", True))
draw_grid = bool(P.get("grid", True))
grid_step = max(50, min(int(P.get("grid_step") or 100), 400))
crop_box = P.get("crop_box")
max_dim = max(320, min(int(P.get("max_dim") or 1280), 2048))
quality = max(45, min(int(P.get("quality") or 80), 95))
if mode == "auto":
    mode = "http" if (token_file and os.path.isfile(token_file)) else "x11"

def _tok():
    if not token_file or not os.path.isfile(token_file):
        raise RuntimeError(f"Không tìm thấy tệp token GUI: {token_file}")
    t = open(token_file, "r", encoding="utf-8", errors="ignore").read().strip()
    if not t:
        raise RuntimeError(f"Tệp token GUI trống: {token_file}")
    return t

def _hshot(t):
    r = urllib.request.Request(f"{base_url}/v1/screenshot", headers={"Authorization": f"Bearer {t}"}, method="GET")
    with urllib.request.urlopen(r, timeout=20) as resp:
        return resp.read()

def _hact(t, body):
    r = urllib.request.Request(
        f"{base_url}/v1/action",
        data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers={"Authorization": f"Bearer {t}", "Content-Type": "application/json; charset=utf-8"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(r, timeout=20) as resp:
            return {"http_status": resp.status, "body": resp.read().decode("utf-8", errors="replace")[:500]}
    except urllib.error.HTTPError as e:
        return {"http_status": e.code, "error": e.read().decode("utf-8", errors="replace")[:500]}

def _rx11(cmd):
    env = dict(os.environ, DISPLAY=display)
    p = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=20)
    return p.returncode, p.stdout.strip(), p.stderr.strip()

def _xshot():
    with tempfile.TemporaryDirectory() as td:
        out = os.path.join(td, "s.png")
        for tool, args in (("import", ["import", "-window", "root", out]), ("scrot", ["scrot", out])):
            if shutil.which(tool):
                rc, _, err = _rx11(args)
                if rc == 0 and os.path.isfile(out):
                    return open(out, "rb").read()
                raise RuntimeError(f"Chụp màn hình X11 thất bại ({display}): {err}")
        raise RuntimeError(f"Chụp màn hình X11 thất bại ({display}): thiếu import/scrot")

def _do(act, sp, tok):
    x, y, tx, ty = sp.get("x"), sp.get("y"), sp.get("to_x"), sp.get("to_y")
    btn = (sp.get("button") or "left").lower()
    txt, key = sp.get("text"), sp.get("key")
    clr = bool(sp.get("clear_first", False))
    dy0, ddir, amt = sp.get("delta_y"), (sp.get("direction") or "down").lower(), int(sp.get("amount") or 3)
    wsec = float(sp.get("seconds") or 0.5)
    rep = max(1, min(int(sp.get("repeat") or 1), 20))
    pt = (int(x), int(y)) if (act in ("click", "double_click") and x is not None and y is not None) else None
    if mode == "http":
        if act == "click": return _hact(tok, {"type": "click", "x": int(x), "y": int(y), "button": btn}), pt
        if act == "double_click": return _hact(tok, {"type": "double_click", "x": int(x), "y": int(y)}), pt
        if act == "drag": return _hact(tok, {"type": "drag", "x": int(x), "y": int(y), "to_x": int(tx), "to_y": int(ty), "button": btn}), None
        if act == "type":
            if x is not None and y is not None:
                _hact(tok, {"type": "click", "x": int(x), "y": int(y), "button": "left"}); time.sleep(0.1)
            if clr:
                _hact(tok, {"type": "key", "keys": ["ctrl", "a"]})
                _hact(tok, {"type": "key", "keys": ["BackSpace"]})
            return _hact(tok, {"type": "type", "text": str(txt)}), None
        if act == "key":
            ks = [str(k).strip() for k in (key if isinstance(key, list) else str(key).split("+")) if str(k).strip()]
            res = {"http_status": 200, "body": "{}"}
            for i in range(rep):
                res = _hact(tok, {"type": "key", "keys": ks})
                if int(res.get("http_status") or 200) >= 400: break
                if i + 1 < rep: time.sleep(0.05)
            return res, None
        if act == "scroll":
            rdy = int(dy0) if dy0 is not None else (-amt if ddir == "down" else amt)
            dy = max(-10, min(10, rdy or (-3 if ddir == "down" else 3)))
            return _hact(tok, {"type": "scroll", "x": int(x) if x is not None else 640, "y": int(y) if y is not None else 360, "dy": dy}), None
        if act == "wait":
            return _hact(tok, {"type": "wait", "seconds": max(0.1, min(wsec, 10.0))}), None
        return _hact(tok, {"type": act}), None
    if not shutil.which("xdotool"):
        raise RuntimeError("Không tìm thấy xdotool trong container X11.")
    bn = {"left": "1", "middle": "2", "right": "3"}.get(btn, "1")
    if act == "click": rc, o, e = _rx11(["xdotool", "mousemove", "--sync", str(int(x)), str(int(y)), "click", bn])
    elif act == "double_click": rc, o, e = _rx11(["xdotool", "mousemove", "--sync", str(int(x)), str(int(y)), "click", "--repeat", "2", "--delay", "80", bn])
    elif act == "drag": rc, o, e = _rx11(["xdotool", "mousemove", "--sync", str(int(x)), str(int(y)), "mousedown", bn, "mousemove", "--sync", str(int(tx)), str(int(ty)), "mouseup", bn])
    elif act == "type":
        if x is not None and y is not None: _rx11(["xdotool", "mousemove", "--sync", str(int(x)), str(int(y)), "click", "1"]); time.sleep(0.1)
        if clr: _rx11(["xdotool", "key", "--clearmodifiers", "ctrl+a"]); _rx11(["xdotool", "key", "--clearmodifiers", "BackSpace"])
        rc, o, e = _rx11(["xdotool", "type", "--clearmodifiers", "--delay", "20", "--", str(txt)])
    elif act == "key":
        cmd = ["xdotool", "key", "--clearmodifiers"] + (["--repeat", str(rep), "--delay", "40"] if rep > 1 else []) + [str(key)]
        rc, o, e = _rx11(cmd)
    elif act == "scroll":
        if x is not None and y is not None: _rx11(["xdotool", "mousemove", "--sync", str(int(x)), str(int(y))])
        nclk = abs(int(dy0)) if dy0 is not None else max(1, amt)
        sb = "4" if (dy0 is not None and int(dy0) > 0) or (dy0 is None and ddir == "up") else "5"
        rc, o, e = _rx11(["xdotool", "click", "--repeat", str(min(nclk, 20)), sb])
    elif act == "wait": time.sleep(max(0.1, min(wsec, 10.0))); rc, o, e = 0, "waited", ""
    else: return {"ok": True}, None
    return {"rc": rc, "stdout": o[:300], "stderr": e[:300]}, pt

_F35 = {
    "0": (7,5,5,5,7), "1": (2,6,2,2,7), "2": (7,1,7,4,7), "3": (7,1,7,1,7), "4": (5,5,7,1,1),
    "5": (7,4,7,1,7), "6": (7,4,7,5,7), "7": (7,1,1,2,2), "8": (7,5,7,5,7), "9": (7,5,7,1,7),
}

def _pchunk(tag, data):
    return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

def _pdec(pb):
    if not pb.startswith(b"\x89PNG\r\n\x1a\n"): return None
    pos, n, w, h, bd, ct, il, pl, ids = 8, len(pb), 0, 0, 0, 0, 0, None, []
    while pos + 8 <= n:
        ln, tg = struct.unpack(">I4s", pb[pos:pos+8])
        d = pb[pos+8:pos+8+ln]; pos += 12 + ln
        if tg == b"IHDR" and len(d) >= 13: w, h, bd, ct, _, _, il = struct.unpack(">IIBBBBB", d[:13])
        elif tg == b"PLTE": pl = d
        elif tg == b"IDAT": ids.append(d)
        elif tg == b"IEND": break
    if w <= 0 or h <= 0 or bd != 8 or il != 0 or ct not in (0, 2, 3, 4, 6): return None
    bpp = (1, 0, 3, 1, 2, 0, 4)[ct]
    raw = zlib.decompress(b"".join(ids))
    st = w * bpp
    if len(raw) < h * (st + 1): return None
    prev, rgb, ioff, ooff = bytearray(st), bytearray(w * h * 3), 0, 0
    for _ in range(h):
        ft = raw[ioff]; ioff += 1
        row = bytearray(raw[ioff:ioff+st]); ioff += st
        if ft == 1:
            for i in range(bpp, st): row[i] = (row[i] + row[i-bpp]) & 255
        elif ft == 2:
            for i in range(st): row[i] = (row[i] + prev[i]) & 255
        elif ft == 3:
            for i in range(st): row[i] = (row[i] + (((row[i-bpp] if i >= bpp else 0) + prev[i]) >> 1)) & 255
        elif ft == 4:
            for i in range(st):
                a = row[i-bpp] if i >= bpp else 0; b = prev[i]; c = prev[i-bpp] if i >= bpp else 0
                p = a + b - c; pa, pb2, pc = abs(p-a), abs(p-b), abs(p-c)
                row[i] = (row[i] + (a if (pa <= pb2 and pa <= pc) else (b if pb2 <= pc else c))) & 255
        prev = row
        w3 = w * 3
        if ct == 2: rgb[ooff:ooff+w3] = row
        elif ct == 6: rgb[ooff:ooff+w3:3], rgb[ooff+1:ooff+w3:3], rgb[ooff+2:ooff+w3:3] = row[0::4], row[1::4], row[2::4]
        elif ct == 0: rgb[ooff:ooff+w3:3] = rgb[ooff+1:ooff+w3:3] = rgb[ooff+2:ooff+w3:3] = row
        elif ct == 4: g = row[0::2]; rgb[ooff:ooff+w3:3] = rgb[ooff+1:ooff+w3:3] = rgb[ooff+2:ooff+w3:3] = g
        elif ct == 3 and pl:
            plen = len(pl) // 3
            for xi, idx in enumerate(row):
                pi = (idx if idx < plen else 0) * 3; rgb[ooff+xi*3:ooff+xi*3+3] = pl[pi:pi+3]
        ooff += w3
    return w, h, rgb

def _penc(w, h, rgb):
    st = w * 3; raw = bytearray(h * (st + 1)); d = s = 0
    for _ in range(h):
        raw[d] = 0; raw[d+1:d+1+st] = rgb[s:s+st]; d += st + 1; s += st
    return b"\x89PNG\r\n\x1a\n" + _pchunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)) + _pchunk(b"IDAT", zlib.compress(bytes(raw), 6)) + _pchunk(b"IEND", b"")

def _pdraw(w, h, rgb, apply_grid, step, marker):
    def frect(x1, y1, x2, y2, r, g, b):
        x1, y1, x2, y2 = max(0, x1), max(0, y1), min(w-1, x2), min(h-1, y2)
        if x2 < x1 or y2 < y1: return
        seg = bytes((r, g, b)) * (x2 - x1 + 1)
        for py in range(y1, y2 + 1):
            o = (py * w + x1) * 3; rgb[o:o+len(seg)] = seg
    def digits(ox, oy, s):
        cx = ox
        for ch in s:
            rows = _F35.get(ch)
            if rows:
                for gy, bits in enumerate(rows):
                    for gx in range(3):
                        if bits & (4 >> gx): frect(cx+gx*2, oy+gy*2, cx+gx*2+1, oy+gy*2+1, 255, 255, 0)
            cx += 8
    gd = False
    if apply_grid and w >= step and h >= step:
        gd = True
        for gx in range(step, w, step):
            frect(gx, 0, gx, h-1, 255, 64, 64)
            lb = str(gx); frect(gx+2, 2, gx+len(lb)*8+6, 15, 0, 0, 0); digits(gx+4, 4, lb)
        for gy in range(step, h, step):
            frect(0, gy, w-1, gy, 255, 64, 64)
            lb = str(gy); frect(2, gy+2, len(lb)*8+6, gy+15, 0, 0, 0); digits(4, gy+4, lb)
    if marker:
        mx, my = marker
        if 0 <= mx < w and 0 <= my < h:
            for rct in ((mx-14,my-1,mx+14,my+1),(mx-1,my-14,mx+1,my+14),(mx-8,my-8,mx+8,my-7),(mx-8,my+7,mx+8,my+8),(mx-8,my-8,mx-7,my+8),(mx+7,my-8,mx+8,my+8)):
                frect(*rct, 255, 0, 255)
    return gd

def _encode(pb, apply_grid, box, marker):
    osz = list(struct.unpack(">II", pb[16:24])) if (pb.startswith(b"\x89PNG\r\n\x1a\n") and len(pb) >= 24) else None
    gd, ssz = False, list(osz) if osz else None
    # Decode to RGB via Pillow if installed, else pure-Python PNG decoder
    dec = None
    pil_cls = None
    try:
        from PIL import Image
        pil_cls = Image
        im = Image.open(io.BytesIO(pb)).convert("RGB")
        dec = (im.width, im.height, bytearray(im.tobytes()))
    except Exception:
        try:
            dec = _pdec(pb)
        except Exception:
            dec = None
    if dec:
        w, h, rgb = dec
        osz = [w, h]
        if box and len(box) == 4:
            x1, y1, x2, y2 = [int(v) for v in box]
            x1, y1 = max(0, min(x1, w-1)), max(0, min(y1, h-1))
            x2, y2 = max(x1+1, min(x2, w)), max(y1+1, min(y2, h))
            cw, ch = x2-x1, y2-y1; cr = bytearray(cw*ch*3)
            for ri in range(ch): cr[ri*cw*3:(ri+1)*cw*3] = rgb[((y1+ri)*w+x1)*3:((y1+ri)*w+x2)*3]
            w, h, rgb = cw, ch, cr
        else:
            gd = _pdraw(w, h, rgb, apply_grid, grid_step, marker)
        ssz = [w, h]
        if pil_cls is not None:
            try:
                im2 = pil_cls.frombytes("RGB", (w, h), bytes(rgb))
                im2.thumbnail((max_dim, max_dim)); ssz = list(im2.size); buf = io.BytesIO()
                im2.save(buf, format="JPEG", quality=quality, optimize=True)
                return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode("ascii"), osz, ssz, gd
            except Exception:
                pass
        out_png = _penc(w, h, rgb)
    else:
        out_png = pb
    conv = shutil.which("convert")
    if conv:
        try:
            with tempfile.TemporaryDirectory() as td:
                ip, oj = os.path.join(td, "i.png"), os.path.join(td, "o.jpg")
                open(ip, "wb").write(out_png)
                if subprocess.run([conv, ip, "-resize", f"{max_dim}x{max_dim}>", "-quality", str(quality), oj], capture_output=True, timeout=15).returncode == 0 and os.path.isfile(oj) and os.path.getsize(oj) > 0:
                    idn = shutil.which("identify")
                    if idn:
                        ps = (subprocess.run([idn, "-format", "%w %h", oj], capture_output=True, text=True, timeout=10).stdout or "").split()
                        if len(ps) >= 2 and ps[0].isdigit() and ps[1].isdigit(): ssz = [int(ps[0]), int(ps[1])]
                    return "data:image/jpeg;base64," + base64.b64encode(open(oj, "rb").read()).decode("ascii"), osz, ssz, gd
        except Exception:
            pass
    return "data:image/png;base64," + base64.b64encode(out_png).decode("ascii"), osz, ssz, gd

def _sf():
    return os.path.join(tempfile.gettempdir(), f".gui_st_{hashlib.sha1(f'{mode}|{base_url}|{display}'.encode()).hexdigest()[:12]}.json")

try:
    ares, lpt = None, None
    tok = _tok() if mode == "http" else ""
    if action == "batch":
        subs, rlist = (P.get("actions") or [])[:10], []
        for idx, sub in enumerate(subs):
            sa = str(sub.get("action") or "").strip().lower()
            r, pt = _do(sa, sub, tok); rlist.append({"idx": idx, "action": sa, "result": r})
            if pt: lpt = pt
            if isinstance(r, dict) and int(r.get("http_status") or 200) >= 400: break
            if idx + 1 < len(subs) and sa != "wait": time.sleep(0.15)
        ares = {"batch_count": len(rlist), "steps": rlist}
        if post_delay > 0 and capture_after: time.sleep(post_delay)
    elif action not in ("screenshot", "crop"):
        ares, lpt = _do(action, P, tok)
        if action != "wait" and post_delay > 0 and capture_after: time.sleep(post_delay)
    durl = osz = ssz = chg = None; gd = False; ustr = 0
    if capture_after or action in ("screenshot", "crop"):
        pb = _hshot(tok) if mode == "http" else _xshot()
        ch = hashlib.sha256(pb).hexdigest()
        try: pst = json.loads(open(_sf(), "r", encoding="utf-8").read())
        except Exception: pst = {}
        if action == "screenshot":
            try: open(_sf(), "w", encoding="utf-8").write(json.dumps({"hash": ch, "unchanged_streak": 0}))
            except Exception: pass
        elif action != "crop":
            if pst.get("hash"):
                if ch == pst["hash"]: chg, ustr = False, int(pst.get("unchanged_streak") or 0) + 1
                else: chg, ustr = True, 0
            try: open(_sf(), "w", encoding="utf-8").write(json.dumps({"hash": ch, "unchanged_streak": ustr}))
            except Exception: pass
        mk = lpt if (chg is False and lpt) else None
        durl, osz, ssz, gd = _encode(pb, draw_grid and action != "crop", crop_box if action == "crop" else None, mk)
    print(json.dumps({"ok": True, "mode": mode, "action": action, "action_result": ares, "orig_size": osz, "sent_size": ssz, "grid": gd, "screen_changed": chg, "unchanged_streak": ustr, "marker": list(lpt) if (chg is False and lpt) else None, "data_url": durl}, ensure_ascii=False))
except Exception as exc:
    print(json.dumps({"ok": False, "mode": mode, "action": action, "error": f"{type(exc).__name__}: {exc}"}, ensure_ascii=False))
"""


def _validate_single_action_args(act: str, spec: dict[str, Any]) -> str | None:
    if act in ("click", "double_click"):
        if spec.get("x") is None or spec.get("y") is None:
            return f"ERROR: action='{act}' yêu cầu tọa độ 'x' và 'y'."
    elif act == "drag":
        if any(spec.get(k) is None for k in ("x", "y", "to_x", "to_y")):
            return "ERROR: action='drag' yêu cầu đủ 'x', 'y', 'to_x', 'to_y'."
    elif act == "type":
        if spec.get("text") is None:
            return "ERROR: action='type' yêu cầu tham số 'text'."
    elif act == "key":
        if not spec.get("key"):
            return "ERROR: action='key' yêu cầu tham số 'key'."
    return None


class DesktopGUITool(BaseTool):
    """Unified Desktop GUI tool for Track 2 (`http://gui.local:8000` and X11 `DISPLAY=:99`)."""

    name = "gui_desktop"
    description = (
        "Tương tác trực tiếp với màn hình desktop ảo của container (tự động hỗ trợ cả dịch vụ "
        "HTTP http://gui.local:8000 kèm /app/.gui_token lẫn màn hình X11 DISPLAY=:99 với xdotool). "
        "Hỗ trợ chụp màn hình có lưới tọa độ 100px (screenshot), phóng to vùng ảnh (crop), "
        "click, double_click, drag, type (UTF-8), key (hỗ trợ repeat), scroll, wait, "
        "và chuỗi thao tác liên tiếp (batch) chỉ chụp 1 ảnh cuối để tiết kiệm bước; "
        "tự phát hiện màn hình không thay đổi (UNCHANGED_SCREEN) và đánh dấu chữ thập hồng tại điểm click lệch."
    )
    parameters = {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": [
                    "screenshot",
                    "crop",
                    "click",
                    "double_click",
                    "drag",
                    "type",
                    "key",
                    "scroll",
                    "wait",
                    "batch",
                ],
                "description": "Thao tác GUI cần thực hiện (dùng 'batch' + 'actions' để gom nhiều click/type/key trong 1 bước).",
            },
            "actions": {
                "type": "array",
                "items": {"type": "object"},
                "description": "Danh sách tối đa 10 thao tác con cho action='batch' (mỗi phần tử có 'action' và tham số tương ứng).",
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
            "repeat": {
                "type": "integer",
                "description": "Số lần bấm lặp cho action='key' (1..20, mặc định 1 — tránh gọi 1 bước cho từng phím Delete/Tab).",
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

        if action == "crop":
            box = args.get("crop_box")
            if not isinstance(box, list) or len(box) != 4:
                return "ERROR: action='crop' yêu cầu 'crop_box' gồm đúng 4 số nguyên [x1, y1, x2, y2]."
        elif action == "batch":
            sub_actions = args.get("actions")
            if not isinstance(sub_actions, list) or not sub_actions:
                return "ERROR: action='batch' yêu cầu danh sách 'actions' không rỗng (1..10 thao tác)."
            for idx, sub in enumerate(sub_actions[:10]):
                if not isinstance(sub, dict):
                    return f"ERROR: actions[{idx}] phải là object."
                sub_act = str(sub.get("action") or "").strip().lower()
                if sub_act not in _BATCH_SUB_ACTIONS:
                    return f"ERROR: actions[{idx}].action='{sub_act}' không hợp lệ trong batch."
                err = _validate_single_action_args(sub_act, sub)
                if err:
                    return f"ERROR: actions[{idx}]: {err}"
        else:
            err = _validate_single_action_args(action, args)
            if err:
                return err

        payload = {
            "action": action,
            "actions": args.get("actions"),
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
            "repeat": args.get("repeat", 1),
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
        http_failed = False
        if isinstance(action_res, dict):
            if int(action_res.get("http_status") or 200) >= 400:
                http_failed = True
            elif isinstance(action_res.get("steps"), list):
                http_failed = any(
                    isinstance(st.get("result"), dict) and int(st["result"].get("http_status") or 200) >= 400
                    for st in action_res["steps"]
                )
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

        if data.get("screen_changed") is False:
            streak = int(data.get("unchanged_streak") or 1)
            marker_note = ""
            if data.get("marker"):
                marker_note = f" (điểm click {data['marker']} đã được đánh dấu chữ thập màu hồng trên ảnh)"
            summary += (
                f"\nCẢNH BÁO [UNCHANGED_SCREEN x{streak}]: Màn hình KHÔNG THAY ĐỔI sau thao tác này{marker_note}. "
                "KHÔNG lặp lại đúng tọa độ vừa click — hãy căn lại chính xác theo lưới 100px, cuộn trang (scroll), "
                "hoặc dùng phím tắt (Tab/Return/Page_Down/Ctrl+S)."
            )

        data_url = data.get("data_url")
        if isinstance(data_url, str) and data_url.startswith("data:image/"):
            return make_image_envelope(summary, [data_url])
        return summary
