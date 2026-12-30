"""Offline unit tests for Role 3 Prompts, Model Policy, and In-Container ValidateOutputTool."""
from __future__ import annotations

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
from team_harness.config import HarnessConfig, ModelRegistry
from team_harness.interfaces import ToolRegistry
from team_harness.llm_client import VNPTLLMClient
from team_harness.prompts import STAGE_MODEL_POLICY, Track2PromptProvider, detect_capabilities
from team_harness.tools.validator import ValidateOutputTool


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


class TestRole3PromptsAndValidator(unittest.IsolatedAsyncioTestCase):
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

    def test_model_policy_all_stages_valid_with_vnpt_llm_client(self) -> None:
        reg = ModelRegistry.from_env()
        cfg = HarnessConfig()
        llm = VNPTLLMClient(
            base_url="https://api.genai.vnpt.vn/llm/v1",
            api_key="test-key",
            registry=reg,
            config=cfg,
            client=SimpleNamespace(),
        )
        for stage in STAGE_MODEL_POLICY:
            alias, opts = Track2PromptProvider.model_policy(stage)
            resolved_alias, full_model, kwargs = llm.build_request_kwargs(
                preferred_alias=alias,
                messages=[{"role": "user", "content": "test"}],
                **opts,
            )
            self.assertEqual(resolved_alias, alias)
            self.assertTrue(full_model.startswith("vnptai-hackathon-2026/"))
            self.assertFalse(kwargs["stream"])
            if stage == "conflict":
                # Must use 'xhigh' (NOT invalid 'high')
                self.assertEqual(kwargs["reasoning_effort"], "xhigh")
                self.assertGreaterEqual(kwargs["max_tokens"], 8192)
            if stage == "verify":
                self.assertEqual(kwargs["extra_body"], {"chat_template_kwargs": {"enable_thinking": True}})
                self.assertGreaterEqual(kwargs["max_tokens"], 8192)

    def test_prompt_provider_general_purpose_and_never_crashes_on_unseen_tasks(self) -> None:
        pp = Track2PromptProvider()
        # Completely unknown Round 2 instruction must never raise ValueError
        unseen = "Hãy thực hiện một tác vụ hoàn toàn mới ở Vòng 2 chưa từng xuất hiện."
        self.assertEqual(detect_capabilities(unseen), [])
        planner = pp.planner_system_prompt(unseen)
        executor = pp.executor_system_prompt(unseen)
        self.assertIn("600 giây", planner)
        self.assertIn("validate_output", executor)

        # Read-only web task gets web_readonly addendum
        d1_like = (
            "Tra cứu trên http://shop.local:8080/admin theo /app/files/quy_uoc.pdf. "
            "Đây là việc tra cứu: không tạo, sửa, hủy hay xóa bất cứ thứ gì."
        )
        caps = detect_capabilities(d1_like)
        self.assertIn("web_readonly", caps)
        self.assertNotIn("web_write", caps)
        self.assertIn("Chỉ tra cứu", pp.executor_system_prompt(d1_like))

        # GUI task gets gui_desktop instructions (both http gui.local and X11 DISPLAY=:99)
        gui_like = "Mở Chromium trên http://gui.local:8000 (token /app/.gui_token) và gọi /v1/screenshot."
        self.assertIn("gui_desktop", detect_capabilities(gui_like))
        self.assertIn("gui_desktop(action='screenshot'", pp.executor_system_prompt(gui_like))

        x11_like = "Màn hình ảo đã chạy sẵn (DISPLAY=:99, 1280x800). Dùng xdotool để thao tác."
        self.assertIn("gui_desktop", detect_capabilities(x11_like))

        # Scheduling task gets scheduling capability + optimize_schedule guidance
        sched_like = "Xếp lịch phỏng vấn theo hộp thư http://mail.local:8080/mail và quy chế giãn ca."
        sched_caps = detect_capabilities(sched_like)
        self.assertIn("scheduling", sched_caps)
        self.assertIn("mail_multisource", sched_caps)
        sched_prompt = pp.executor_system_prompt(sched_like)
        self.assertIn("optimize_schedule", sched_prompt)
        self.assertIn("save_to='/tmp/...'", sched_prompt)

    def test_team_agent_uses_track2_prompt_provider_by_default(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            agent = TeamAgent(logs_dir=Path(tmp))
            self.assertIsInstance(agent.prompt_provider, Track2PromptProvider)

    async def test_validate_output_tool_json_csv_txt_and_guardrails(self) -> None:
        env = _LocalPythonEnvironment()
        reg = ToolRegistry([ValidateOutputTool()])

        # Guardrail blocks /tests
        blocked = await reg.dispatch(env, "validate_output", json.dumps({"output_dir": "/tests"}))
        self.assertIn("ERROR", blocked)

        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "output"
            src_dir = Path(tmp) / "files"
            out_dir.mkdir()
            src_dir.mkdir()

            # Valid JSON + CSV + TXT
            (out_dir / "answer.json").write_text('{"q1": "SP01", "q2": 10}', encoding="utf-8")
            (out_dir / "ket_qua.csv").write_text("ma,ten,gia\nA1,But,5000\n", encoding="utf-8")
            (out_dir / "tra_loi.txt").write_text("so_cv=12/CV\n", encoding="utf-8")

            raw_ok = await reg.dispatch(
                env,
                "validate_output",
                json.dumps(
                    {
                        "output_dir": str(out_dir),
                        "source_dir": str(src_dir),
                        "expected_files": ["answer.json", "ket_qua.csv", "tra_loi.txt"],
                    }
                ),
            )
            res_ok = json.loads(raw_ok)
            self.assertTrue(res_ok["ok"], res_ok)
            self.assertEqual(res_ok["issues"], [])

            # Duplicate JSON keys & mismatched CSV columns must fail
            (out_dir / "answer.json").write_text('{"x": 1, "x": 2}', encoding="utf-8")
            (out_dir / "ket_qua.csv").write_text("a,b\n1,2,3\n", encoding="utf-8")
            raw_bad = await reg.dispatch(
                env,
                "validate_output",
                json.dumps(
                    {
                        "output_dir": str(out_dir),
                        "source_dir": str(src_dir),
                        "expected_files": ["answer.json", "missing.json"],
                    }
                ),
            )
            res_bad = json.loads(raw_bad)
            self.assertFalse(res_bad["ok"])
            joined = "\n".join(res_bad["issues"])
            self.assertIn("khóa trùng lặp", joined)
            self.assertIn("không đồng nhất", joined)
            self.assertIn("missing.json", joined)


if __name__ == "__main__":
    unittest.main()
