"""Unit tests for Role 1 Harness core (runs offline without Harbor or live API calls)."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

# Ensure `kit/` is importable when running unittest directly.
KIT_DIR = Path(__file__).resolve().parents[2]
if str(KIT_DIR) not in sys.path:
    sys.path.insert(0, str(KIT_DIR))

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


    async def test_empty_tool_call_loop_is_removed_from_history(self):
        bad = [{"id": "c1", "type": "function", "function": {"name": "run_shell", "arguments": "{}"}}]
        status = await self._simulate([
            _make_response("1", "v-swift", tool_calls=bad, finish_reason="tool_calls"),
            _make_response("2", "v-swift", tool_calls=bad, finish_reason="tool_calls"),
            _make_response("3", "v-swift", tool_calls=bad, finish_reason="tool_calls"),
            _make_response("4", "v-swift", "done"),
        ])
        self.assertEqual(status, "completed")
        # Malformed `{}` calls must not accumulate in the history sent to the model.
        last_msgs = self.client.calls[-1]["messages"]
        self.assertEqual(sum(1 for m in last_msgs if m.get("tool_calls")), 0)
        self.assertTrue(any("LỖI CÔNG CỤ" in str(m.get("content")) for m in last_msgs))
        # After 2 consecutive failures the fast model is used (sticky), so call 4 targets v-flash.
        self.assertIn("v-flash", self.client.calls[2]["model"])

    async def test_length_truncation_resets_after_progress_and_allows_validation_retry(self):
        from unittest.mock import patch

        ok_call = [{"id": "c1", "type": "function", "function": {"name": "run_shell", "arguments": '{"command":"ls"}'}}]
        with patch(
            "team_harness.agent.ValidateOutputTool.execute",
            side_effect=['{"ok":false,"issues":["missing"]}', '{"ok":true,"issues":[]}'],
        ) as check:
            status = await self._simulate(
                [
                    _make_response("1", "v-swift", "partial1", finish_reason="length"),
                    _make_response("2", "v-swift", "partial2", finish_reason="length"),
                    _make_response("3", "v-flash", tool_calls=ok_call, finish_reason="tool_calls"),
                    _make_response("4", "v-swift", "done first"),
                    _make_response("5", "v-swift", "fixed and done"),
                ],
                task="Ghi /app/output/answer.json.",
            )
            self.assertEqual(status, "completed")
            self.assertEqual(check.await_count, 2)
            # 2nd consecutive length truncation switches the 3rd call to v-flash.
            self.assertIn("v-flash", self.client.calls[2]["model"])

    async def test_gui_desktop_schema_filtered_for_non_gui_tasks(self):
        await self._simulate([_make_response("1", "v-swift", "done")], task="Tính doanh số và ghi JSON.")
        non_gui_names = {(t.get("function") or {}).get("name") for t in self.client.calls[0]["tools"]}
        self.assertNotIn("gui_desktop", non_gui_names)

        await self._simulate(
            [_make_response("1", "v-swift", "done")],
            task="Mở màn hình desktop ảo http://gui.local:8000 với /app/.gui_token.",
        )
        gui_names = {(t.get("function") or {}).get("name") for t in self.client.calls[0]["tools"]}
        self.assertIn("gui_desktop", gui_names)

    async def test_mid_task_timeout_recovers_with_fast_model(self):
        status = await self._simulate(
            [
                TimeoutError("gateway stall"),
                _make_response("2", "v-flash", "recovered"),
            ],
            budget=120,
        )
        self.assertEqual(status, "completed")
        self.assertIn("v-flash", self.client.calls[-1]["model"])

    def test_context_compaction_keeps_rulebook_intact_well_below_budget(self):
        messages = [
            {"role": "system", "content": "sys"},
            {"role": "user", "content": "task"},
        ]
        rulebook = "RULE_" + ("A" * 3500) + "_END"
        for i in range(6):
            cid = f"c_{i}"
            messages.append(
                {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [{"id": cid, "type": "function", "function": {"name": "read_pdf", "arguments": "{}"}}],
                }
            )
            messages.append({"role": "tool", "tool_call_id": cid, "content": rulebook if i == 0 else f"ok {i}"})
        compacted, changed = compact_messages(messages, context_limit=64_000, target_ratio=0.58)
        self.assertFalse(changed)
        self.assertEqual(compacted[3]["content"], rulebook)


if __name__ == "__main__":
    unittest.main()
