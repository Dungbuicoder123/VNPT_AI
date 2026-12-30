"""Offline unit & integration tests for DesktopGUITool (`gui_desktop`)."""
from __future__ import annotations

import base64
import json
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

KIT_DIR = Path(__file__).resolve().parents[2]
if str(KIT_DIR) not in sys.path:
    sys.path.insert(0, str(KIT_DIR))

from team_harness.interfaces import ToolRegistry
from team_harness.prompts import detect_capabilities
from team_harness.tools import DesktopGUITool, extract_image_envelope

# Minimal valid 1x1 PNG bytes
_TINY_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
)


class _ExecResult:
    def __init__(self, stdout: str = "", stderr: str = "", return_code: int = 0) -> None:
        self.stdout = stdout
        self.stderr = stderr
        self.return_code = return_code


class _LocalPythonEnvironment:
    async def exec(self, command: str, timeout_sec: int = 60) -> _ExecResult:
        actual_cmd = command
        if actual_cmd.startswith("python3 "):
            actual_cmd = f'"{sys.executable}" ' + actual_cmd[len("python3 "):]
        proc = subprocess.run(actual_cmd, shell=True, capture_output=True, text=True, timeout=timeout_sec)
        return _ExecResult(stdout=proc.stdout, stderr=proc.stderr, return_code=proc.returncode)


class TestDesktopGUITool(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.expected_token = "gui-secret-token-xyz-999"
        self.received_actions: list[dict] = []
        self.screenshot_hits = 0
        test_case = self

        class _Handler(BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                return

            def _check_auth(self) -> bool:
                auth = self.headers.get("Authorization", "")
                if auth != f"Bearer {test_case.expected_token}":
                    self.send_response(401)
                    self.end_headers()
                    self.wfile.write(b"unauthorized")
                    return False
                return True

            def do_GET(self):
                if not self._check_auth():
                    return
                if self.path == "/v1/screenshot":
                    test_case.screenshot_hits += 1
                    self.send_response(200)
                    self.send_header("Content-Type", "image/png")
                    self.end_headers()
                    self.wfile.write(_TINY_PNG)
                else:
                    self.send_response(404)
                    self.end_headers()

            def do_POST(self):
                if not self._check_auth():
                    return
                if self.path == "/v1/action":
                    length = int(self.headers.get("Content-Length", "0"))
                    body = json.loads(self.rfile.read(length).decode("utf-8"))
                    test_case.received_actions.append(body)
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(b'{"ok": true}')
                else:
                    self.send_response(404)
                    self.end_headers()

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.port = self.server.server_address[1]
        self.base_url = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()

    async def test_http_gui_screenshot_click_type_scroll_and_no_token_leak(self) -> None:
        env = _LocalPythonEnvironment()
        reg = ToolRegistry([DesktopGUITool()])

        with tempfile.TemporaryDirectory() as tmp:
            tok_path = Path(tmp) / ".gui_token"
            tok_path.write_text(self.expected_token + "\n", encoding="utf-8")

            # 1. Screenshot
            raw = await reg.dispatch(
                env,
                "gui_desktop",
                json.dumps(
                    {
                        "action": "screenshot",
                        "base_url": self.base_url,
                        "token_file": str(tok_path),
                    }
                ),
            )
            summary, urls = extract_image_envelope(raw)
            self.assertIn("GUI [http] action=screenshot", summary)
            self.assertNotIn(self.expected_token, summary)
            self.assertEqual(len(urls), 1)
            self.assertTrue(urls[0].startswith("data:image/"))
            self.assertEqual(self.screenshot_hits, 1)

            # 2. Click + post-action screenshot
            raw_click = await reg.dispatch(
                env,
                "gui_desktop",
                json.dumps(
                    {
                        "action": "click",
                        "x": 320,
                        "y": 240,
                        "post_delay": 0.0,
                        "base_url": self.base_url,
                        "token_file": str(tok_path),
                    }
                ),
            )
            sum_click, urls_click = extract_image_envelope(raw_click)
            self.assertIn("action=click", sum_click)
            self.assertEqual(len(urls_click), 1)
            self.assertEqual(self.received_actions[-1], {"type": "click", "x": 320, "y": 240, "button": "left"})

            # 3. Type UTF-8 Vietnamese with click + clear_first
            self.received_actions.clear()
            raw_type = await reg.dispatch(
                env,
                "gui_desktop",
                json.dumps(
                    {
                        "action": "type",
                        "x": 500,
                        "y": 300,
                        "clear_first": True,
                        "text": "Kết quả cập nhật: CHAP_NHAN",
                        "post_delay": 0.0,
                        "capture_after": False,
                        "base_url": self.base_url,
                        "token_file": str(tok_path),
                    }
                ),
            )
            self.assertIn("action=type", raw_type)
            self.assertEqual(
                self.received_actions,
                [
                    {"type": "click", "x": 500, "y": 300, "button": "left"},
                    {"type": "key", "keys": ["ctrl", "a"]},
                    {"type": "key", "keys": ["BackSpace"]},
                    {"type": "type", "text": "Kết quả cập nhật: CHAP_NHAN"},
                ],
            )

            # 4. Scroll (uses exact Track 2 HTTP GUI schema: x, y, dy in [-10, 10])
            self.received_actions.clear()
            await reg.dispatch(
                env,
                "gui_desktop",
                json.dumps(
                    {
                        "action": "scroll",
                        "x": 640,
                        "y": 360,
                        "direction": "down",
                        "amount": 5,
                        "capture_after": False,
                        "base_url": self.base_url,
                        "token_file": str(tok_path),
                    }
                ),
            )
            self.assertEqual(
                self.received_actions[-1],
                {"type": "scroll", "x": 640, "y": 360, "dy": -5},
            )

            # 5. double_click (no extra button key) & key (keys list) & drag
            self.received_actions.clear()
            await reg.dispatch(
                env,
                "gui_desktop",
                json.dumps(
                    {
                        "action": "double_click",
                        "x": 120,
                        "y": 220,
                        "capture_after": False,
                        "base_url": self.base_url,
                        "token_file": str(tok_path),
                    }
                ),
            )
            await reg.dispatch(
                env,
                "gui_desktop",
                json.dumps(
                    {
                        "action": "key",
                        "key": "ctrl+s",
                        "capture_after": False,
                        "base_url": self.base_url,
                        "token_file": str(tok_path),
                    }
                ),
            )
            await reg.dispatch(
                env,
                "gui_desktop",
                json.dumps(
                    {
                        "action": "drag",
                        "x": 10,
                        "y": 20,
                        "to_x": 100,
                        "to_y": 200,
                        "capture_after": False,
                        "base_url": self.base_url,
                        "token_file": str(tok_path),
                    }
                ),
            )
            self.assertEqual(
                self.received_actions,
                [
                    {"type": "double_click", "x": 120, "y": 220},
                    {"type": "key", "keys": ["ctrl", "s"]},
                    {"type": "drag", "x": 10, "y": 20, "to_x": 100, "to_y": 200, "button": "left"},
                ],
            )

    async def test_gui_validation_and_forbidden_paths(self) -> None:
        env = _LocalPythonEnvironment()
        reg = ToolRegistry([DesktopGUITool()])

        self.assertIn("ERROR", await reg.dispatch(env, "gui_desktop", json.dumps({"action": "click"})))
        self.assertIn("ERROR", await reg.dispatch(env, "gui_desktop", json.dumps({"action": "type"})))
        self.assertIn("ERROR", await reg.dispatch(env, "gui_desktop", json.dumps({"action": "key"})))
        self.assertIn("ERROR", await reg.dispatch(env, "gui_desktop", json.dumps({"action": "crop", "crop_box": [1, 2]})))
        self.assertIn(
            "ERROR",
            await reg.dispatch(env, "gui_desktop", json.dumps({"action": "screenshot", "token_file": "/tests/tok"})),
        )

    def test_all_23_real_gui_tasks_detected_by_prompt_provider(self) -> None:
        pub_dir = KIT_DIR / "tasks" / "public"
        gui_tasks = []
        for task_dir in sorted(pub_dir.iterdir()):
            if not task_dir.is_dir():
                continue
            df = (task_dir / "environment" / "Dockerfile").read_text(encoding="utf-8") if (task_dir / "environment" / "Dockerfile").is_file() else ""
            dc = (task_dir / "environment" / "docker-compose.yaml").read_text(encoding="utf-8") if (task_dir / "environment" / "docker-compose.yaml").is_file() else ""
            if "gui" in df or "gui" in dc:
                gui_tasks.append(task_dir)

        self.assertEqual(len(gui_tasks), 23)
        for task_dir in gui_tasks:
            inst = (task_dir / "instruction.md").read_text(encoding="utf-8")
            caps = detect_capabilities(inst)
            self.assertIn("gui_desktop", caps, f"Missing gui_desktop capability on {task_dir.name}")

    async def test_batch_key_repeat_unchanged_screen_and_grid_crop_without_pillow(self) -> None:
        import struct
        import zlib

        def _make_solid_png(w: int, h: int, rgb: tuple[int, int, int]) -> bytes:
            def _chunk(tag: bytes, data: bytes) -> bytes:
                return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

            row = b"\x00" + bytes(rgb) * w
            ihdr = struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)
            return b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", zlib.compress(row * h)) + _chunk(b"IEND", b"")

        white_png = _make_solid_png(320, 240, (255, 255, 255))
        blue_png = _make_solid_png(320, 240, (10, 20, 200))
        state = {"png": white_png}
        actions_seen: list[dict] = []
        tok = self.expected_token

        class _ImgHandler(BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                return

            def do_GET(self):
                if self.headers.get("Authorization") != f"Bearer {tok}":
                    self.send_response(401)
                    self.end_headers()
                    return
                if self.path == "/v1/screenshot":
                    self.send_response(200)
                    self.send_header("Content-Type", "image/png")
                    self.end_headers()
                    self.wfile.write(state["png"])
                else:
                    self.send_response(404)
                    self.end_headers()

            def do_POST(self):
                if self.headers.get("Authorization") != f"Bearer {tok}":
                    self.send_response(401)
                    self.end_headers()
                    return
                length = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(length).decode("utf-8"))
                actions_seen.append(body)
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b'{"ok": true}')

        srv = ThreadingHTTPServer(("127.0.0.1", 0), _ImgHandler)
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        try:
            env = _LocalPythonEnvironment()
            reg = ToolRegistry([DesktopGUITool()])
            url = f"http://127.0.0.1:{srv.server_address[1]}"
            with tempfile.TemporaryDirectory() as tmp:
                tok_path = Path(tmp) / ".gui_token"
                tok_path.write_text(tok + "\n", encoding="utf-8")

                # 1. Initial screenshot reports real size & draws 100px grid
                raw0 = await reg.dispatch(
                    env,
                    "gui_desktop",
                    json.dumps({"action": "screenshot", "base_url": url, "token_file": str(tok_path)}),
                )
                sum0, urls0 = extract_image_envelope(raw0)
                self.assertIn("[320, 240]", sum0)
                self.assertIn("đã vẽ lưới tọa độ 100px", sum0)
                self.assertEqual(len(urls0), 1)

                # 2. Click when screen does NOT change -> UNCHANGED_SCREEN warning + magenta marker
                raw1 = await reg.dispatch(
                    env,
                    "gui_desktop",
                    json.dumps({
                        "action": "click",
                        "x": 150,
                        "y": 120,
                        "post_delay": 0.0,
                        "base_url": url,
                        "token_file": str(tok_path),
                    }),
                )
                sum1, urls1 = extract_image_envelope(raw1)
                self.assertIn("UNCHANGED_SCREEN x1", sum1)
                self.assertIn("[150, 120]", sum1)
                self.assertEqual(len(urls1), 1)

                # 3. Crop returns exact cropped dimensions [100, 80]
                raw_crop = await reg.dispatch(
                    env,
                    "gui_desktop",
                    json.dumps({
                        "action": "crop",
                        "crop_box": [20, 30, 120, 110],
                        "base_url": url,
                        "token_file": str(tok_path),
                    }),
                )
                sum_crop, urls_crop = extract_image_envelope(raw_crop)
                self.assertIn("gửi=[100, 80]", sum_crop)
                self.assertNotIn("đã vẽ lưới tọa độ 100px", sum_crop)
                self.assertEqual(len(urls_crop), 1)

                # 4. Key repeat=3 sends 3 key presses in 1 call; batch executes sequence and clears UNCHANGED_SCREEN when image changes
                actions_seen.clear()
                state["png"] = blue_png
                raw_batch = await reg.dispatch(
                    env,
                    "gui_desktop",
                    json.dumps({
                        "action": "batch",
                        "post_delay": 0.0,
                        "base_url": url,
                        "token_file": str(tok_path),
                        "actions": [
                            {"action": "click", "x": 80, "y": 90},
                            {"action": "key", "key": "BackSpace", "repeat": 3},
                            {"action": "type", "text": "Hợp lệ"},
                        ],
                    }),
                )
                sum_b, urls_b = extract_image_envelope(raw_batch)
                self.assertIn("action=batch thành công", sum_b)
                self.assertNotIn("UNCHANGED_SCREEN", sum_b)
                self.assertEqual(len(urls_b), 1)
                self.assertEqual(
                    actions_seen,
                    [
                        {"type": "click", "x": 80, "y": 90, "button": "left"},
                        {"type": "key", "keys": ["BackSpace"]},
                        {"type": "key", "keys": ["BackSpace"]},
                        {"type": "key", "keys": ["BackSpace"]},
                        {"type": "type", "text": "Hợp lệ"},
                    ],
                )
        finally:
            srv.shutdown()
            srv.server_close()


if __name__ == "__main__":
    unittest.main()
