"""Unit tests for Role 1 Harness core (runs offline without Harbor or live API calls)."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path
from types import SimpleNamespace

# Ensure `kit/` is importable when running unittest directly.
KIT_DIR = Path(__file__).resolve().parents[2]
if str(KIT_DIR) not in sys.path:
    sys.path.insert(0, str(KIT_DIR))

from team_harness.tools.common import make_image_envelope
from team_harness.agent import TeamAgent
from team_harness.config import HarnessConfig, ModelRegistry
from team_harness.context_manager import compact_messages, estimate_messages_tokens
from team_harness.interfaces import DefaultShellTool, ToolRegistry
from team_harness.llm_client import ContextOverflowError, VNPTLLMClient
from team_harness.trajectory import TrajectoryRecorder


class _FakeExecResult:
    def __init__(self, stdout: str = "", stderr: str = "", return_code: int = 0) -> None:
        self.stdout = stdout
        self.stderr = stderr
        self.return_code = return_code


class _FakeEnvironment:
    def __init__(self) -> None:
        self.commands: list[str] = []

    async def exec(self, command: str, timeout_sec: int = 60) -> _FakeExecResult:
        self.commands.append(command)
        return _FakeExecResult(stdout=f"ran: {command}", return_code=0)


class _FakeOpenAIClient:
    """Mock AsyncOpenAI client returning scripted responses."""

    def __init__(self, responses: list[object]) -> None:
        self.responses = list(responses)
        self.calls: list[dict] = []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    async def _create(self, **kwargs):
        self.calls.append(kwargs)
        nxt = self.responses.pop(0)
        if isinstance(nxt, Exception):
            raise nxt
        return nxt


def _make_response(
    resp_id: str,
    model: str,
    content: str | None = None,
    tool_calls: list[dict] | None = None,
    finish_reason: str = "stop",
    prompt_tokens: int = 100,
    completion_tokens: int = 20,
):
    msg = SimpleNamespace(
        role="assistant",
        content=content,
        tool_calls=tool_calls,
        model_dump=lambda exclude_none=True: {
            k: v
            for k, v in {
                "role": "assistant",
                "content": content,
                "tool_calls": tool_calls,
            }.items()
            if (not exclude_none or v is not None)
        },
    )
    choice = SimpleNamespace(message=msg, finish_reason=finish_reason)
    usage = SimpleNamespace(
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        total_tokens=prompt_tokens + completion_tokens,
    )
    return SimpleNamespace(id=resp_id, model=model, choices=[choice], usage=usage)


class TestRole1Harness(unittest.IsolatedAsyncioTestCase):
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

    def test_model_registry_and_kwargs_rules(self) -> None:
        reg = ModelRegistry.from_env()
        cfg = HarnessConfig()
        llm = VNPTLLMClient(base_url="https://example.invalid", api_key="secret", registry=reg, config=cfg, client=_FakeOpenAIClient([]))

        # V Pro reasoning_effort valid
        alias, model, kwargs = llm.build_request_kwargs(
            preferred_alias="v-pro",
            messages=[{"role": "user", "content": "hi"}],
            reasoning_effort="medium",
        )
        self.assertEqual(alias, "v-pro")
        self.assertEqual(model, "vnptai-hackathon-2026/v-pro")
        self.assertEqual(kwargs["reasoning_effort"], "medium")
        self.assertGreaterEqual(kwargs["max_tokens"], 8192)
        self.assertFalse(kwargs["stream"])

        # V Pro invalid reasoning_effort rejected
        with self.assertRaises(ValueError):
            llm.build_request_kwargs(
                preferred_alias="v-pro",
                messages=[{"role": "user", "content": "hi"}],
                reasoning_effort="high",
            )

        # V Flash enable_thinking via extra_body
        alias, _, kwargs = llm.build_request_kwargs(
            preferred_alias="v-flash",
            messages=[{"role": "user", "content": "hi"}],
            enable_thinking=True,
        )
        self.assertEqual(alias, "v-flash")
        self.assertEqual(kwargs["extra_body"], {"chat_template_kwargs": {"enable_thinking": True}})
        self.assertGreaterEqual(kwargs["max_tokens"], 8192)

    def test_trajectory_redacts_api_key(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            secret = "vnpt-super-secret-key-9999"
            rec = TrajectoryRecorder(Path(tmp), harness_version="0.1.0", secrets=[secret])
            rec.record_step(
                step=1,
                phase="execute",
                model="vnptai-hackathon-2026/v-swift",
                response_id="chatcmpl-123",
                finish_reason="stop",
                message={"role": "assistant", "content": f"debug leaked {secret} here"},
                usage={"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
            )
            raw = (Path(tmp) / "trajectory.json").read_text(encoding="utf-8")
            self.assertNotIn(secret, raw)
            self.assertIn("[REDACTED_API_KEY]", raw)
            data = json.loads(raw)
            self.assertEqual(data["steps"][0]["response_id"], "chatcmpl-123")
            self.assertEqual(data["total_usage"]["total_tokens"], 15)

    def test_context_compaction_preserves_system_and_tool_pairs(self) -> None:
        messages = [
            {"role": "system", "content": "System prompt"},
            {"role": "user", "content": "Initial task instruction"},
        ]
        for i in range(10):
            call_id = f"call_{i}"
            messages.append(
                {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [{"id": call_id, "type": "function", "function": {"name": "run_shell", "arguments": "{}"}}],
                }
            )
            messages.append({"role": "tool", "tool_call_id": call_id, "content": "X" * 3000})

        compacted, did_compact = compact_messages(messages, context_limit=4000, target_ratio=0.7)
        self.assertTrue(did_compact)
        self.assertEqual(compacted[0]["role"], "system")
        self.assertEqual(compacted[1]["role"], "user")
        self.assertLess(estimate_messages_tokens(compacted), estimate_messages_tokens(messages))

        # Verify every tool_call_id has a matching tool response right after its assistant message
        for idx, msg in enumerate(compacted):
            if msg.get("role") == "assistant" and msg.get("tool_calls"):
                expected_id = msg["tool_calls"][0]["id"]
                self.assertEqual(compacted[idx + 1]["role"], "tool")
                self.assertEqual(compacted[idx + 1]["tool_call_id"], expected_id)

    def test_context_compaction_evicts_older_images_keeping_last_two(self) -> None:
        messages = [
            {"role": "system", "content": "sys"},
            {"role": "user", "content": "task"},
        ]
        for i in range(4):
            messages.append(
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": f"img {i}"},
                        {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,AAA{i}"}},
                    ],
                }
            )
        compacted, did_compact = compact_messages(messages, context_limit=64_000, target_ratio=0.7)
        self.assertTrue(did_compact)
        remaining_imgs = [
            m for m in compacted
            if isinstance(m.get("content"), list)
            and any(p.get("type") == "image_url" for p in m["content"])
        ]
        self.assertEqual(len(remaining_imgs), 2)
        self.assertIn("AAA2", remaining_imgs[0]["content"][1]["image_url"]["url"])
        self.assertIn("AAA3", remaining_imgs[1]["content"][1]["image_url"]["url"])

    async def test_shell_tool_blocks_tests_dir_and_bad_json(self) -> None:
        env = _FakeEnvironment()
        reg = ToolRegistry([DefaultShellTool()])

        out_forbidden = await reg.dispatch(env, "run_shell", json.dumps({"command": "cat /tests/gold.json"}))
        self.assertIn("ERROR", out_forbidden)
        self.assertEqual(env.commands, [])

        out_bad_json = await reg.dispatch(env, "run_shell", "{not valid json")
        self.assertIn("ERROR", out_bad_json)

        out_ok = await reg.dispatch(env, "run_shell", json.dumps({"command": "ls /app/files"}))
        self.assertIn("ran: ls /app/files", out_ok)

    async def test_end_to_end_agent_loop(self) -> None:
        fake_client = _FakeOpenAIClient(
            [
                # Step 1: Planner (v-pro)
                _make_response("resp-plan-1", "vnptai-hackathon-2026/v-pro", content="1. Đọc PDF\n2. Ghi JSON"),
                # Step 2: Executor calls run_shell
                _make_response(
                    "resp-exec-1",
                    "vnptai-hackathon-2026/v-swift",
                    content=None,
                    tool_calls=[
                        {
                            "id": "tc_1",
                            "type": "function",
                            "function": {"name": "run_shell", "arguments": json.dumps({"command": "ls /app/files"})},
                        }
                    ],
                    finish_reason="tool_calls",
                ),
                # Step 3: Executor finishes
                _make_response("resp-exec-2", "vnptai-hackathon-2026/v-swift", content="Đã hoàn thành nhiệm vụ."),
            ]
        )
        env = _FakeEnvironment()
        with tempfile.TemporaryDirectory() as tmp:
            conn = SimpleNamespace(
                resolved_base_url="https://api.genai.vnpt.vn/llm/v1",
                api_key="test-secret-key-12345",
                model_id="vnptai-hackathon-2026/v-swift",
            )
            agent = TeamAgent(
                logs_dir=Path(tmp),
                model_connection=conn,
                llm_client_override=fake_client,
            )
            await agent.setup(env)
            await agent.run("Hoàn thành task mẫu", env, context=None)

            traj_path = Path(tmp) / "trajectory.json"
            self.assertTrue(traj_path.is_file())
            traj = json.loads(traj_path.read_text(encoding="utf-8"))
            self.assertEqual(traj["status"], "completed")
            self.assertEqual(len(traj["steps"]), 3)
            self.assertEqual(traj["steps"][0]["response_id"], "resp-plan-1")
            self.assertEqual(traj["steps"][1]["response_id"], "resp-exec-1")
            self.assertEqual(traj["steps"][2]["response_id"], "resp-exec-2")
            self.assertIn("mkdir -p /app/output", env.commands)
            self.assertIn("ls /app/files", env.commands)


    async def _simulate(self, replies, task="test", budget=60):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.log_path = Path(folder.name) / "trajectory.json"
        self.client = _FakeOpenAIClient(replies)
        agent = TeamAgent(
            logs_dir=Path(folder.name),
            harness_config=HarnessConfig(enable_initial_planning=False, task_time_budget_sec=budget),
            model_connection=SimpleNamespace(resolved_base_url="https://example.invalid",
                                             api_key="fake", model_id="vnptai-hackathon-2026/v-swift"),
            llm_client_override=self.client,
        )
        await agent.run(task, _FakeEnvironment(), None)
        return json.loads(self.log_path.read_text())["status"]

    async def test_truncated_and_empty_retry(self):
        status = await self._simulate([
            _make_response("1", "v-swift", "partial", finish_reason="length"),
            _make_response("2", "v-swift", "  "),
            _make_response("3", "v-swift", "done"),
        ])
        self.assertEqual(status, "completed")
        self.assertEqual(len(self.client.calls), 3)

    async def test_empty_limit(self):
        self.assertEqual(await self._simulate([_make_response("1", "v-swift")] * 3), "failed")

    async def test_error_finalized(self):
        with self.assertRaises(ValueError):
            await self._simulate([ValueError("bad request")], budget=10)
        self.assertEqual(json.loads(self.log_path.read_text())["status"], "failed")

    async def test_output_rechecked(self):
        from unittest.mock import patch
        with patch("team_harness.agent.ValidateOutputTool.execute",
                   side_effect=['{"ok":false}', '{"ok":true}']) as check:
            status = await self._simulate([_make_response("1", "v-swift", "done")] * 2,
                                          "Ghi /app/output/a.csv và `/app/output/b.json`.")
            self.assertEqual(status, "completed")
            self.assertEqual(check.await_count, 2)
            self.assertEqual(check.await_args.args[1]["expected_files"], ["a.csv", "b.json"])

    async def test_deadline_prevents_request(self):
        client = _FakeOpenAIClient([])
        llm = VNPTLLMClient(base_url="https://example.invalid", api_key="fake",
                            registry=ModelRegistry.from_env(), config=HarnessConfig(), client=client)
        with self.assertRaises(TimeoutError):
            await llm.complete(preferred_alias="v-swift", messages=[{"role":"user","content":"x"}],
                               deadline_monotonic=0)
        self.assertFalse(client.calls)

    def test_short_history_large_image(self):
        head = [{"role":"system","content":"s"}, {"role":"user","content":"u"}]
        result, changed = compact_messages(head + [{"role":"user","content":[{"type":"image_url"}]}],
                                           context_limit=1000)
        self.assertTrue(changed)
        self.assertEqual(result, head)

    async def test_premature_mid_thought_stop_rejected_and_resumed(self):
        status = await self._simulate(
            [
                _make_response("1", "v-swift", "Trang vẫn hiển thị 1/3. Có vẻ như click chưa chuyển trang. Hãy thử click lại nút Trang sau."),
                _make_response("2", "v-swift", "Đã hoàn thành đối chiếu và lưu kết quả."),
            ],
            task="Hoàn thành đối chiếu",
            budget=120,
        )
        self.assertEqual(status, "completed")
        self.assertEqual(len(self.client.calls), 2)
        traj = json.loads(self.log_path.read_text(encoding="utf-8"))
        events = [s["event"] for s in traj["steps"] if s.get("phase") == "event"]
        self.assertIn("completion_rejected", events)

    def test_expected_paths(self):
        from team_harness.agent import expected_outputs
        self.assertEqual(expected_outputs("Ghi /app/output/Báo cáo.xlsx."), ["Báo cáo.xlsx"])
        self.assertEqual(expected_outputs("/app/output/a.csv, b.json"), ["a.csv", "b.json"])
        self.assertEqual(expected_outputs("/app/output/dir/a.v2.csv"), ["dir/a.v2.csv"])
        self.assertEqual(expected_outputs("/app/output/../a.csv"), [])

    async def test_gui_no_evidence(self):
        task = "Bấm Lưu trên http://gui.local:8000 (token /app/.gui_token)"
        for budget, count in [(120, 3), (20, 1)]:
            replies = [_make_response(str(i), "v-swift", "Đã lưu") for i in range(count)]
            self.assertEqual(await self._simulate(replies, task, budget), "failed")

    async def test_gui_action_evidence(self):
        for args, result, goal, status in [
            ({"action": "click"}, "ERROR: timeout", "Bấm lưu", "failed"),
            ({"action": "scroll"}, "OK", "Bấm lưu", "failed"),
            ({"action": "scroll"}, "OK", "Chỉ xem được ảnh, điền form", "failed"),
            ({"action": "scroll"}, "OK", "Duyệt đơn, không sửa khách hàng", "failed"),
            ({"action": "batch", "actions": [{"action": "scroll"}]}, "OK", "Bấm lưu", "failed"),
            ({"action": "batch", "actions": [{"action": "click"}]}, "OK", "Bấm lưu", "completed"),
            ({"action": "screenshot"}, "OK", "Chỉ đọc", "completed"),
        ]:
            with self.subTest(args=args), patch("team_harness.tools.gui.DesktopGUITool.execute", return_value=result):
                call = _make_response("1", "v-swift", content=None, tool_calls=[{
                    "id": "tc", "type": "function",
                    "function": {"name": "gui_desktop", "arguments": json.dumps(args)},
                }], finish_reason="tool_calls")
                replies = [call, _make_response("2", "v-swift", "Đã lưu")]
                task = goal + " trên http://gui.local:8000 (token /app/.gui_token)"
                self.assertEqual(await self._simulate(replies, task, 20), status)

    @patch("team_harness.tools.gui.DesktopGUITool.execute", return_value="GUI [http] action=click thành công")
    async def test_non_gui_task_omits_gui_schema_and_gui_only_guardrail(self, gui):
        # Non-GUI task must omit gui_desktop from tool schemas sent to LLM
        status = await self._simulate([_make_response("1", "v-swift", "Đã hoàn tất.")], task="Tính tổng trong /app/files/a.csv")
        self.assertEqual(status, "completed")
        tool_names = {t["function"]["name"] for t in self.client.calls[0]["tools"]}
        self.assertNotIn("gui_desktop", tool_names)

        # GUI-only task includes gui_desktop and rejects completion when 0 GUI mutating calls occurred
        gui_task = "Mở phần mềm trên màn hình desktop ảo http://gui.local:8000 (token /app/.gui_token) và bấm Lưu."
        status_gui = await self._simulate(
            [
                _make_response("1", "v-swift", "Đã xem màn hình xong."),
                _make_response(
                    "2",
                    "v-swift",
                    content=None,
                    tool_calls=[{
                        "id": "tc_click",
                        "type": "function",
                        "function": {"name": "gui_desktop", "arguments": json.dumps({"action": "click", "x": 100, "y": 100})},
                    }],
                    finish_reason="tool_calls",
                ),
                _make_response("3", "v-swift", "Đã lưu kết quả thành công trên màn hình GUI."),
            ],
            task=gui_task,
            budget=120,
        )
        self.assertEqual(status_gui, "completed")
        gui_tool_names = {t["function"]["name"] for t in self.client.calls[0]["tools"]}
        self.assertIn("gui_desktop", gui_tool_names)
        self.assertEqual(len(self.client.calls), 3)

    async def test_gui_with_output_warns_once_on_unchanged_screen_and_tool_timeout(self):
        import asyncio
        from unittest.mock import patch

        # 1. GUI + /app/output/answer.json task where GUI click reports UNCHANGED_SCREEN -> warns once
        gui_out_task = (
            "Duyệt phiếu trên http://gui.local:8000 (token /app/.gui_token) rồi ghi /app/output/answer.json."
        )
        fake_gui_calls = [
            _make_response(
                "1",
                "v-swift",
                content=None,
                tool_calls=[{
                    "id": "tc_1",
                    "type": "function",
                    "function": {"name": "gui_desktop", "arguments": json.dumps({"action": "click", "x": 100, "y": 100})},
                }],
                finish_reason="tool_calls",
            ),
            _make_response("2", "v-swift", "Đã ghi /app/output/answer.json."),
            _make_response("shot", "v-swift", content=None, tool_calls=[{
                "id": "tc_shot", "type": "function",
                "function": {"name": "gui_desktop", "arguments": '{"action":"screenshot"}'},
            }], finish_reason="tool_calls"),
            _make_response("3", "v-swift", "Đã xác nhận thao tác trên GUI và ghi xong."),
        ]
        with patch("team_harness.agent.ValidateOutputTool.execute", return_value='{"ok":true}'), \
             patch("team_harness.tools.gui.DesktopGUITool.execute", side_effect=[
                 "GUI [http] action=click thành công. [UNCHANGED_SCREEN x1]",
                 make_image_envelope("GUI [http] action=screenshot thành công", ["data:image/png;base64,AA=="]),
             ]):
            status = await self._simulate(fake_gui_calls, task=gui_out_task, budget=120)
            self.assertEqual(status, "completed")
            self.assertEqual(len(self.client.calls), 4)
            traj = json.loads(self.log_path.read_text(encoding="utf-8"))
            events = [s["event"] for s in traj["steps"] if s.get("phase") == "event"]
            self.assertIn("completion_rejected", events)

        # 2. Setup timeout guard never blocks forever
        class _SlowEnv:
            async def exec(self, command: str, timeout_sec: int = 60):
                await asyncio.sleep(0.05)
                return _FakeExecResult(stdout="ok")

        with tempfile.TemporaryDirectory() as tmp:
            agent = TeamAgent(logs_dir=Path(tmp))
            await agent.setup(_SlowEnv())


if __name__ == "__main__":
    unittest.main()
