"""Offline unit tests for Role 2 tools and TeamAgent multimodal integration."""
from __future__ import annotations

import base64
import copy
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

KIT_DIR = Path(__file__).resolve().parents[2]
if str(KIT_DIR) not in sys.path:
    sys.path.insert(0, str(KIT_DIR))

from team_harness.agent import TeamAgent
from team_harness.interfaces import ToolRegistry
from team_harness.tools import (
    InspectExcelTool,
    InspectImageTool,
    ReadPDFTool,
    VietnameseEncodingTool,
    WebRequestTool,
    extract_image_envelope,
    has_web_write_intent,
)
from team_harness.tools.common import make_image_envelope


class _ExecResult:
    def __init__(self, stdout: str = "", stderr: str = "", return_code: int = 0) -> None:
        self.stdout = stdout
        self.stderr = stderr
        self.return_code = return_code


class _LocalPythonEnvironment:
    """Runs `python3 -c ...` tool scripts locally using `sys.executable` for offline testing."""

    def __init__(self) -> None:
        self.commands: list[str] = []

    async def exec(self, command: str, timeout_sec: int = 60) -> _ExecResult:
        self.commands.append(command)
        actual_cmd = command
        if actual_cmd.startswith("python3 "):
            actual_cmd = f'"{sys.executable}" ' + actual_cmd[len("python3 "):]
        proc = subprocess.run(actual_cmd, shell=True, capture_output=True, text=True, timeout=timeout_sec)
        return _ExecResult(stdout=proc.stdout, stderr=proc.stderr, return_code=proc.returncode)


class _ScriptedEnvironment:
    def __init__(self, stdout: str = "", return_code: int = 0) -> None:
        self.stdout = stdout
        self.return_code = return_code
        self.commands: list[str] = []

    async def exec(self, command: str, timeout_sec: int = 60) -> _ExecResult:
        self.commands.append(command)
        return _ExecResult(stdout=self.stdout, return_code=self.return_code)


class _FakeOpenAIClient:
    def __init__(self, responses: list[object]) -> None:
        self.responses = list(responses)
        self.calls: list[dict] = []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    async def _create(self, **kwargs):
        self.calls.append(copy.deepcopy(kwargs))
        return self.responses.pop(0)


def _make_response(resp_id: str, model: str, content: str | None = None, tool_calls: list[dict] | None = None, finish_reason: str = "stop"):
    msg = SimpleNamespace(
        role="assistant",
        content=content,
        tool_calls=tool_calls,
        model_dump=lambda exclude_none=True: {
            k: v
            for k, v in {"role": "assistant", "content": content, "tool_calls": tool_calls}.items()
            if (not exclude_none or v is not None)
        },
    )
    choice = SimpleNamespace(message=msg, finish_reason=finish_reason)
    usage = SimpleNamespace(prompt_tokens=50, completion_tokens=10, total_tokens=60)
    return SimpleNamespace(id=resp_id, model=model, choices=[choice], usage=usage)


class TestRole2Tools(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._old_models = os.environ.get("VNPTAI_MODELS")
        os.environ["VNPTAI_MODELS"] = (
            "vnptai-hackathon-2026/v-swift,"
            "vnptai-hackathon-2026/v-flash,"
            "vnptai-hackathon-2026/v-pro"
        )

    def tearDown(self) -> None:
        if self._old_models is None:
            os.environ.pop("VNPTAI_MODELS", None)
        else:
            os.environ["VNPTAI_MODELS"] = self._old_models

    def test_ranked_matching(self):
        from team_harness.tools.schedule import optimize
        day = "2026-02-01"
        a = [day, "08:00-09:00", 1]
        b = [day, "09:00-10:00", 2]
        c = [day, "10:00-11:00", 3]
        result = optimize({"A": [a,b,c], "B": [a]}, 2, 1)
        self.assertEqual(result["rank_sum"], 4)
        self.assertEqual(result["assignments"]["A"], day+" "+c[1])
        self.assertIsNone(optimize({"B":[a],"A":[a]},1,0)["assignments"]["B"])
        self.assertIsNone(optimize({"A":[c],"B":[a]},1,0)["assignments"]["A"])

    async def test_example_contracts(self):
        from team_harness.tools.validator import ValidateOutputTool
        from team_harness.prompts import workflow
        import re
        for file in sorted((KIT_DIR/"tasks/examples").glob("*/instruction.md")):
            task = file.read_text(encoding="utf8")
            self.assertTrue(workflow(task))
            source = file.parent/"environment/files"
            with self.subTest(task=file.parent.name), tempfile.TemporaryDirectory() as folder:
                root = Path(folder)
                names = re.findall(r"/app/output/([\w.-]+)", task)
                args = dict(source_dir=str(source), output_dir=folder, expected_files=names,
                            instruction=task, summary_only=True)
                for ok in (True, False):
                    answer = {}
                    if "q1" in task:
                        answer = dict(q1="X", q2=1, q3=[] if ok else 1, q4=2)
                    elif "lookup table" in task:
                        try:
                            import openpyxl
                        except ImportError:
                            continue
                        book = openpyxl.load_workbook(source/names[0])
                        book.active["D5" if ok else "C5"] = "example"
                        book.save(root/names[0])
                    elif "dong_loai" in task:
                        header = (source/"mau_nhap.csv").read_text().splitlines()[0]
                        (root/"data_import.csv").write_text(header if ok else "invalid")
                        answer = {"dong_loai":[]}
                    elif "tong_so_luong" in task:
                        (root/names[0]).write_text("truong,gia_tri\ntong_tien,1\nngay,01/01/2026\ntong_so_luong,1"
                                                    + ("" if ok else "\nngay,01/01/2026"))
                    elif "da_xep" in task:
                        answer = {"da_xep":["A","B"],"chua_xep":[]}
                        slots = [dict(ma_uv=k,ngay="2026-01-01",gio=t) for k,t in
                                 zip("AB",["08:00-09:00","10:00-11:00" if ok else "08:00-09:00"])]
                        (root/"lich_phong_van.json").write_text(json.dumps(slots))
                    else:
                        answer = {k:dict(status="DONE",reason_code=None if ok else "error")
                                  for k in re.findall(r"YC-\d+",task)}
                    if "answer.json" in names:
                        (root/"answer.json").write_text(json.dumps(answer))
                    raw = await ValidateOutputTool().execute(_LocalPythonEnvironment(),args)
                    self.assertEqual(json.loads(raw)["ok"],ok,raw)

    async def test_output_summary(self):
        from team_harness.tools.validator import ValidateOutputTool
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "answer.json"
            args = {"output_dir": folder, "expected_files": [target.name], "summary_only": True}
            for data, ok in [(None, False), ("", False), ("{", False), ('{"a":1}', True)]:
                if data is not None:
                    target.write_text(data)
                raw = await ValidateOutputTool().execute(_LocalPythonEnvironment(), args)
                self.assertIs(json.loads(raw)["ok"], ok)

    def test_default_tools_registered_on_team_agent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            agent = TeamAgent(logs_dir=Path(tmp))
            names = {s["function"]["name"] for s in agent.tool_registry.schemas()}
            self.assertEqual(
                names,
                {
                    "run_shell",
                    "web_request",
                    "read_pdf",
                    "inspect_image",
                    "inspect_excel",
                    "convert_vietnamese_encoding",
                    "validate_output",
                    "gui_desktop",
                    "optimize_schedule",
                },
            )

    def test_web_write_intent_detection(self) -> None:
        self.assertFalse(has_web_write_intent("Tra cứu tổng doanh số tháng 10 trên shop.local"))
        # Negated write prohibitions (like d1.tra-cuu-doanh-so) must remain read-only
        self.assertFalse(
            has_web_write_intent(
                "Tra cứu trên http://shop.local:8080/admin. "
                "Đây là việc tra cứu: không tạo, sửa, hủy hay xóa bất cứ thứ gì trên trang quản trị."
            )
        )
        self.assertTrue(has_web_write_intent("Hãy hủy đơn hàng #1234 trên http://shop.local:8080"))
        self.assertTrue(has_web_write_intent("Xếp lịch phỏng vấn và gửi email xác nhận"))
        self.assertTrue(has_web_write_intent("Thao tác qua http://gui.local:8000 (/v1/action)"))

    async def test_web_request_read_only_and_allow_write_guardrails(self) -> None:
        env = _ScriptedEnvironment(stdout="HTTP 200 http://shop.local:8080\nTEXT:\nOK")
        ro_tool = WebRequestTool(read_only=True)
        reg = ToolRegistry([ro_tool])

        # POST blocked in read-only mode
        blocked = await reg.dispatch(
            env,
            "web_request",
            json.dumps({"url": "http://shop.local:8080/cancel", "method": "POST", "allow_write": True}),
        )
        self.assertIn("ERROR", blocked)
        self.assertEqual(env.commands, [])

        # POST without allow_write blocked even when read_only=False
        rw_tool = WebRequestTool(read_only=False)
        rw_reg = ToolRegistry([rw_tool])
        missing_confirm = await rw_reg.dispatch(
            env,
            "web_request",
            json.dumps({"url": "http://shop.local:8080/cancel", "method": "POST"}),
        )
        self.assertIn("allow_write", missing_confirm)
        self.assertEqual(env.commands, [])

        # /tests cookie_file blocked
        forbidden = await rw_reg.dispatch(
            env,
            "web_request",
            json.dumps({"url": "http://shop.local:8080", "cookie_file": "/tests/secret"}),
        )
        self.assertIn("ERROR", forbidden)
        self.assertEqual(env.commands, [])

        # GET succeeds
        ok = await reg.dispatch(env, "web_request", json.dumps({"url": "http://shop.local:8080"}))
        self.assertIn("HTTP 200", ok)
        self.assertEqual(len(env.commands), 1)

    async def test_vietnamese_encoding_converter_tcvn3_vni_viqr(self) -> None:
        env = _LocalPythonEnvironment()
        reg = ToolRegistry([VietnameseEncodingTool()])

        # 1. VIQR -> UTF-8
        out_viqr = await reg.dispatch(
            env,
            "convert_vietnamese_encoding",
            json.dumps({"text": "Co^.ng ho`a xa~ ho^.i chu? nghi~a Vie^.t Nam dd", "source_encoding": "viqr"}),
        )
        self.assertIn("Việt Nam đ", out_viqr)

        # 2. TCVN3 bytes in a temp file -> UTF-8
        # "Hà Nội" in TCVN3: H (0x48), à (0xB5), ' ', N (0x4E), ộ (0xE9), i (0x69)
        tcvn3_bytes = bytes([0x48, 0xB5, 0x20, 0x4E, 0xE9, 0x69])
        with tempfile.TemporaryDirectory() as tmp:
            src_path = Path(tmp) / "legacy_tcvn3.txt"
            out_path = Path(tmp) / "utf8_out.txt"
            src_path.write_bytes(tcvn3_bytes)
            out_tcvn = await reg.dispatch(
                env,
                "convert_vietnamese_encoding",
                json.dumps({"path": str(src_path), "output_path": str(out_path), "source_encoding": "tcvn3"}),
            )
            self.assertIn("Hà Nội", out_tcvn)
            self.assertEqual(out_path.read_text(encoding="utf-8"), "Hà Nội")

            # 3. Standard VNI-Windows bytes -> UTF-8 ("Đà Nẵng": 0xD1 + a 0xF8 + ' ' + N + a 0xFC + ng)
            vni_bytes = b"\xd1a\xf8 Na\xfcng - B\x61\xf9n h\x61\xf8ng"
            vni_path = Path(tmp) / "legacy_vni.txt"
            vni_path.write_bytes(vni_bytes)
            out_vni = await reg.dispatch(
                env,
                "convert_vietnamese_encoding",
                json.dumps({"path": str(vni_path), "source_encoding": "vni"}),
            )
            self.assertIn("Đà Nẵng - Bán hàng", out_vni)

            # 4. Standard VISCII bytes -> UTF-8 ("Đà Nẵng": 0xD0 + 0xE0 + ' ' + N + 0xC7 + ng)
            viscii_bytes = b"\xd0\xe0 N\xc7ng"
            viscii_path = Path(tmp) / "legacy_viscii.txt"
            viscii_path.write_bytes(viscii_bytes)
            out_viscii = await reg.dispatch(
                env,
                "convert_vietnamese_encoding",
                json.dumps({"path": str(viscii_path), "source_encoding": "viscii"}),
            )
            self.assertIn("Đà Nẵng", out_viscii)

    async def test_inspect_excel_csv_and_forbidden_paths(self) -> None:
        env = _LocalPythonEnvironment()
        reg = ToolRegistry([InspectExcelTool()])

        forbidden = await reg.dispatch(env, "inspect_excel", json.dumps({"path": "/tests/data.xlsx"}))
        self.assertIn("ERROR", forbidden)

        with tempfile.TemporaryDirectory() as tmp:
            csv_path = Path(tmp) / "sales.csv"
            csv_path.write_text("ma,ten,doanh_so\nSP01,Bút bi,150000\n", encoding="utf-8")
            out = await reg.dispatch(env, "inspect_excel", json.dumps({"path": str(csv_path)}))
            self.assertIn("SP01 | Bút bi | 150000", out)

    async def test_image_envelope_unwrapped_in_agent_without_bloating_trajectory(self) -> None:
        fake_b64 = base64.b64encode(b"fake-jpeg-bytes").decode("ascii")
        data_url = f"data:image/jpeg;base64,{fake_b64}"
        envelope = make_image_envelope("Đã nạp ảnh hóa đơn.", [data_url])
        summary, urls = extract_image_envelope(envelope)
        self.assertEqual(summary, "Đã nạp ảnh hóa đơn.")
        self.assertEqual(urls, [data_url])

        fake_env = _ScriptedEnvironment(
            stdout=json.dumps(
                {
                    "path": "/app/files/invoice.png",
                    "orig_size": [2000, 1500],
                    "sent_size": [1280, 960],
                    "bytes": 12345,
                    "data_url": data_url,
                }
            )
        )
        fake_client = _FakeOpenAIClient(
            [
                _make_response("plan-1", "vnptai-hackathon-2026/v-pro", content="1. Xem ảnh"),
                _make_response(
                    "exec-1",
                    "vnptai-hackathon-2026/v-swift",
                    content=None,
                    tool_calls=[
                        {
                            "id": "tc_img",
                            "type": "function",
                            "function": {
                                "name": "inspect_image",
                                "arguments": json.dumps({"path": "/app/files/invoice.png"}),
                            },
                        }
                    ],
                    finish_reason="tool_calls",
                ),
                _make_response("exec-2", "vnptai-hackathon-2026/v-swift", content="Tổng tiền là 100000."),
            ]
        )

        with tempfile.TemporaryDirectory() as tmp:
            conn = SimpleNamespace(
                resolved_base_url="https://api.genai.vnpt.vn/llm/v1",
                api_key="test-key-123456",
                model_id="vnptai-hackathon-2026/v-swift",
            )
            agent = TeamAgent(logs_dir=Path(tmp), model_connection=conn, llm_client_override=fake_client)
            await agent.run("Đọc tổng tiền hóa đơn trong ảnh", fake_env, context=None)

            # Second executor LLM call must receive the multimodal user message with image_url.
            second_exec_msgs = fake_client.calls[2]["messages"]
            self.assertEqual(second_exec_msgs[-1]["role"], "user")
            self.assertEqual(second_exec_msgs[-1]["content"][1]["type"], "image_url")
            self.assertEqual(second_exec_msgs[-1]["content"][1]["image_url"]["url"], data_url)

            # Trajectory must keep clean summary without raw base64 data.
            traj_raw = (Path(tmp) / "trajectory.json").read_text(encoding="utf-8")
            self.assertNotIn(fake_b64, traj_raw)
            self.assertIn("Đã nạp ảnh /app/files/invoice.png", traj_raw)

    async def test_read_pdf_large_scanned_base64_not_truncated(self) -> None:
        big_b64 = "A" * 200_000
        data_url = f"data:image/jpeg;base64,{big_b64}"
        env = _ScriptedEnvironment(
            stdout=json.dumps(
                {
                    "path": "/app/files/scan.pdf",
                    "total_pages": 1,
                    "text": "",
                    "image_urls": [data_url],
                }
            )
        )
        reg = ToolRegistry([ReadPDFTool()])
        out = await reg.dispatch(env, "read_pdf", json.dumps({"path": "/app/files/scan.pdf"}))
        summary, urls = extract_image_envelope(out)
        self.assertIn("Đã trích xuất 1 trang ảnh", summary)
        self.assertEqual(len(urls), 1)
        self.assertEqual(len(urls[0]), len(data_url))

    async def test_web_request_auto_discovers_spa_api_endpoints(self) -> None:
        import threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

        class _SPAHandler(BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                return

            def do_GET(self):
                if self.path == "/":
                    body = b"<!doctype html><html><head><title>App</title></head><body><div id='app'>\xc4\x90ang t\xe1\xba\xa3i \xe1\xbb\xa9ng d\xe1\xbb\xa5ng\xe2\x80\xa6</div><script src='/assets/app.js'></script></body></html>"
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.end_headers()
                    self.wfile.write(body)
                elif self.path == "/assets/app.js":
                    js = b"async function load(){ await fetch('/api/v1/support-requests'); await fetch('/api/v1/orders'); }"
                    self.send_response(200)
                    self.send_header("Content-Type", "application/javascript")
                    self.end_headers()
                    self.wfile.write(js)
                else:
                    self.send_response(404)
                    self.end_headers()

        srv = ThreadingHTTPServer(("127.0.0.1", 0), _SPAHandler)
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            env = _LocalPythonEnvironment()
            reg = ToolRegistry([WebRequestTool(read_only=True)])
            out = await reg.dispatch(
                env,
                "web_request",
                json.dumps({"url": f"http://127.0.0.1:{srv.server_address[1]}/", "cookie_file": ""}),
            )
            self.assertIn("SPA_API_ENDPOINTS", out)
            self.assertIn("/api/v1/support-requests", out)
            self.assertIn("/api/v1/orders", out)
        finally:
            srv.shutdown()
            srv.server_close()

    async def test_web_request_binary_attachment_autosave_and_save_to_guardrail(self) -> None:
        import threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

        pdf_bytes = b"%PDF-1.4\n%fake-attachment-bytes\n%%EOF\n"

        class _AttachHandler(BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                return

            def do_GET(self):
                if self.path == "/mail/M-1":
                    body = b"<!doctype html><html><body><a href='/files/doc.pdf'>doc.pdf</a></body></html>"
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.end_headers()
                    self.wfile.write(body)
                elif self.path == "/files/doc.pdf":
                    self.send_response(200)
                    self.send_header("Content-Type", "application/pdf")
                    self.end_headers()
                    self.wfile.write(pdf_bytes)
                else:
                    self.send_response(404)
                    self.end_headers()

        srv = ThreadingHTTPServer(("127.0.0.1", 0), _AttachHandler)
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            env = _LocalPythonEnvironment()
            reg = ToolRegistry([WebRequestTool(read_only=True)])
            base = f"http://127.0.0.1:{srv.server_address[1]}"

            # Relative file link in HTML is annotated with full download URL
            html_out = await reg.dispatch(env, "web_request", json.dumps({"url": f"{base}/mail/M-1", "cookie_file": ""}))
            self.assertIn(f"{base}/files/doc.pdf", html_out)

            # save_to outside /tmp/ is blocked
            bad_save = await reg.dispatch(
                env,
                "web_request",
                json.dumps({"url": f"{base}/files/doc.pdf", "cookie_file": "", "save_to": "/app/files/doc.pdf"}),
            )
            self.assertIn("ERROR", bad_save)

            # Binary PDF response is automatically saved to temp file
            bin_out = await reg.dispatch(env, "web_request", json.dumps({"url": f"{base}/files/doc.pdf", "cookie_file": ""}))
            self.assertIn("SAVED_TO:", bin_out)
            saved_line = [ln for ln in bin_out.splitlines() if ln.startswith("SAVED_TO:")][0]
            saved_path = saved_line.split("SAVED_TO:", 1)[1].strip().split(" (", 1)[0]
            try:
                self.assertEqual(Path(saved_path).read_bytes(), pdf_bytes)
            finally:
                Path(saved_path).unlink(missing_ok=True)
        finally:
            srv.shutdown()
            srv.server_close()

    async def test_web_request_preserves_pagination_select_options_and_query_pdf_magic(self) -> None:
        import threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

        pdf_bytes = b"%PDF-1.4\n%magic-header-without-null-bytes\n%%EOF\n"

        class _PagHandler(BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                return

            def do_GET(self):
                if self.path == "/erp":
                    rows = "".join(
                        f"<tr><td><a href='/erp?m=cong-tac&id=DN-{4051 + i}'>DN-{4051 + i}</a></td></tr>"
                        for i in range(55)
                    )
                    html = (
                        "<!doctype html><html><head><title>ERP</title></head><body>"
                        "<form action='/erp' method='GET'>"
                        "<input name='loc' placeholder='Tìm theo phòng ban'>"
                        "<select name='status'><option value=''>Tất cả</option><option value='CD'>Chờ duyệt</option></select>"
                        "<button type='submit'>Áp dụng</button></form>"
                        f"<table>{rows}</table>"
                        "<div class='pager'><a href='/erp?m=cong-tac&trang=2'>Trang sau</a>"
                        "<a href='/erp/dinh-kem?ten=IMG_0001.pdf'>Tải phiếu</a></div>"
                        "</body></html>"
                    ).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.end_headers()
                    self.wfile.write(html)
                elif self.path == "/erp/dinh-kem?ten=IMG_0001.pdf":
                    # Served with wrong text/plain header, must still auto-save by %PDF- magic + ?ten= filename
                    self.send_response(200)
                    self.send_header("Content-Type", "text/plain")
                    self.end_headers()
                    self.wfile.write(pdf_bytes)
                else:
                    self.send_response(404)
                    self.end_headers()

        srv = ThreadingHTTPServer(("127.0.0.1", 0), _PagHandler)
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            env = _LocalPythonEnvironment()
            reg = ToolRegistry([WebRequestTool(read_only=True)])
            base = f"http://127.0.0.1:{srv.server_address[1]}"

            out = await reg.dispatch(env, "web_request", json.dumps({"url": f"{base}/erp", "cookie_file": ""}))
            self.assertIn("PAGINATION_AND_NAV_LINKS", out)
            self.assertIn("/erp?m=cong-tac&trang=2", out)
            self.assertIn("ATTACHMENT_LINKS", out)
            self.assertIn(f"{base}/erp/dinh-kem?ten=IMG_0001.pdf", out)
            self.assertIn("Chờ duyệt", out)
            self.assertIn("Tìm theo phòng ban", out)

            pdf_out = await reg.dispatch(
                env, "web_request", json.dumps({"url": f"{base}/erp/dinh-kem?ten=IMG_0001.pdf", "cookie_file": ""})
            )
            self.assertIn("SAVED_TO:", pdf_out)
            self.assertIn("IMG_0001.pdf", pdf_out)
            saved_line = [ln for ln in pdf_out.splitlines() if ln.startswith("SAVED_TO:")][0]
            saved_path = saved_line.split("SAVED_TO:", 1)[1].strip().split(" (", 1)[0]
            try:
                self.assertEqual(Path(saved_path).read_bytes(), pdf_bytes)
            finally:
                Path(saved_path).unlink(missing_ok=True)
        finally:
            srv.shutdown()
            srv.server_close()
