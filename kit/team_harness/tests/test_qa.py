"""Offline unit & integration tests for Role 4 QA, Evaluation, and Submission tools."""
from __future__ import annotations

import copy
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

KIT_DIR = Path(__file__).resolve().parents[2]
REPO_ROOT = KIT_DIR.parent
if str(KIT_DIR) not in sys.path:
    sys.path.insert(0, str(KIT_DIR))

from team_harness.agent import TeamAgent
from team_harness.qa import (
    analyze_job,
    audit_repository,
    format_markdown_report,
    preflight_submission,
)


class _FakeExecResult:
    def __init__(self, stdout: str = "", stderr: str = "", return_code: int = 0) -> None:
        self.stdout = stdout
        self.stderr = stderr
        self.return_code = return_code


class _RecordingEnv:
    def __init__(self) -> None:
        self.commands: list[str] = []

    async def exec(self, command: str, timeout_sec: int = 60) -> _FakeExecResult:
        self.commands.append(command)
        return _FakeExecResult(stdout="OK", return_code=0)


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
    usage = SimpleNamespace(prompt_tokens=120, completion_tokens=30, total_tokens=150)
    return SimpleNamespace(id=resp_id, model=model, choices=[choice], usage=usage)


def _build_synthetic_job(
    job_dir: Path,
    *,
    job_id: str = "job-test-001",
    trials: list[dict],
) -> None:
    job_dir.mkdir(parents=True, exist_ok=True)
    (job_dir / "config.json").write_text(json.dumps({"job_name": job_dir.name}), encoding="utf-8")
    (job_dir / "result.json").write_text(json.dumps({"id": job_id}), encoding="utf-8")
    for spec in trials:
        tdir = job_dir / spec["dir_name"]
        (tdir / "agent").mkdir(parents=True, exist_ok=True)
        (tdir / "config.json").write_text(json.dumps({"job_id": spec.get("job_id", job_id)}), encoding="utf-8")
        res_payload = {
            "task_name": spec["task_name"],
            "task_checksum": spec.get("task_checksum", "cs-ok"),
            "environment_setup": True,
            "agent_setup": spec.get("agent_setup", True),
        }
        if "reward" in spec:
            res_payload["verifier_result"] = {"rewards": {"reward": spec["reward"]}}
        if "exception_type" in spec:
            res_payload["exception_info"] = {"exception_type": spec["exception_type"]}
        (tdir / "result.json").write_text(json.dumps(res_payload), encoding="utf-8")

        if spec.get("write_trajectory", True):
            traj = {
                "status": spec.get("status", "completed"),
                "total_usage": {
                    "prompt_tokens": spec.get("prompt_tokens", 1000),
                    "completion_tokens": spec.get("completion_tokens", 200),
                    "total_tokens": spec.get("total_tokens", 1200),
                },
                "steps": spec.get(
                    "steps",
                    [
                        {
                            "step": 1,
                            "phase": "plan",
                            "model": "vnptai-hackathon-2026/v-pro",
                            "response_id": "resp-1",
                            "usage": {"total_tokens": 500},
                        },
                        {
                            "step": 2,
                            "phase": "execute",
                            "model": "vnptai-hackathon-2026/v-swift",
                            "response_id": "resp-2",
                            "usage": {"total_tokens": 700},
                        },
                    ],
                ),
            }
            (tdir / "agent" / "trajectory.json").write_text(json.dumps(traj), encoding="utf-8")
        if spec.get("db_diff"):
            vdir = tdir / "verifier"
            vdir.mkdir(exist_ok=True)
            (vdir / "db_diff.jsonl").write_text(spec["db_diff"], encoding="utf-8")


class TestRole4QAAndSubmission(unittest.IsolatedAsyncioTestCase):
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

    def test_audit_real_kit_passes_compliance_and_integrity(self) -> None:
        res = audit_repository(KIT_DIR, repo_root=REPO_ROOT)
        self.assertTrue(res["ok"], f"Audit failed: {[c for c in res['checks'] if c['status'] == 'FAIL']}")
        by_name = {c["check"]: c for c in res["checks"]}
        self.assertEqual(by_name["track2.json"]["status"], "OK")
        self.assertEqual(by_name["CHECKSUMS.json"]["status"], "OK")
        self.assertEqual(by_name["tasks/examples"]["status"], "OK")
        self.assertEqual(by_name["tasks/public"]["status"], "OK")
        self.assertEqual(by_name["harness_static"]["status"], "OK")
        self.assertEqual(by_name["harbor_contract"]["status"], "OK")
        self.assertEqual(by_name["tasks_junk"]["status"], "OK")

    def test_analyze_job_tracks_scores_tokens_db_diff_and_error_categories(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            job_dir = Path(tmp) / "qa_eval"
            _build_synthetic_job(
                job_dir,
                trials=[
                    {
                        "dir_name": "d1.tra-cuu-doanh-so.s0001__a1",
                        "task_name": "d1.tra-cuu-doanh-so.s0001",
                        "reward": 1.0,
                        "total_tokens": 20_000,
                    },
                    {
                        "dir_name": "d2.tra-nhieu-ma.s0004__a2",
                        "task_name": "d2.tra-nhieu-ma.s0004",
                        "reward": 0.0,
                        "db_diff": '{"table":"orders","op":"UPDATE"}\n',
                        "total_tokens": 15_000,
                    },
                    {
                        "dir_name": "d3.chuyen-du-lieu-cu.s0004__a3",
                        "task_name": "d3.chuyen-du-lieu-cu.s0004",
                        "exception_type": "RateLimitError",
                        "write_trajectory": False,
                    },
                ],
            )
            analysis = analyze_job(job_dir)
            self.assertEqual(analysis["trial_count"], 3)
            self.assertEqual(analysis["graded_count"], 2)
            self.assertEqual(analysis["passed_count"], 1)
            self.assertAlmostEqual(analysis["mean_reward"], 0.5)
            self.assertEqual(analysis["tokens"]["total_tokens"], 35_000)
            self.assertEqual(analysis["categories"]["passed"], 1)
            self.assertEqual(analysis["categories"]["failed_db_diff"], 1)
            self.assertEqual(analysis["categories"]["infra_error_retryable"], 1)

            md = format_markdown_report(analysis)
            self.assertIn("Báo cáo QA Track 2", md)
            self.assertIn("failed_db_diff", md)
            self.assertIn("track2 batch resume", md)

    def test_preflight_submission_detects_secret_leak_and_duplicate_trials(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            jobs_dir = Path(tmp) / "jobs"
            job_dir = jobs_dir / "b0099"
            cs = json.loads((KIT_DIR / "CHECKSUMS.json").read_text(encoding="utf-8"))
            sample_pub_task, sample_pub_cs = next(iter(cs["public"].items()))

            # 1. Valid single-trial structure (warnings for remaining 99 tasks, 0 errors)
            _build_synthetic_job(
                job_dir,
                trials=[
                    {
                        "dir_name": f"{sample_pub_task}__t1",
                        "task_name": sample_pub_task,
                        "task_checksum": sample_pub_cs,
                    }
                ],
            )
            env_file = Path(tmp) / ".env.team"
            secret = "vnpt-dummy-secret-for-unit-test-987654"
            env_file.write_text(f"VNPTAI_API_KEY={secret}\n", encoding="utf-8")

            ok_res = preflight_submission("b0099", kit_dir=KIT_DIR, jobs_dir=jobs_dir, env_files=[env_file])
            self.assertTrue(ok_res["ready"], ok_res["errors"])

            # 2. Inject leaked secret -> must FAIL preflight
            traj_p = job_dir / f"{sample_pub_task}__t1" / "agent" / "trajectory.json"
            traj_p.write_text(traj_p.read_text(encoding="utf-8") + f"\n/* {secret} */", encoding="utf-8")
            leak_res = preflight_submission("b0099", kit_dir=KIT_DIR, jobs_dir=jobs_dir, env_files=[env_file])
            self.assertFalse(leak_res["ready"])
            self.assertTrue(any("LỘ API KEY" in e for e in leak_res["errors"]))

            # 3. Duplicate trial for same task -> must FAIL preflight
            _build_synthetic_job(
                job_dir,
                trials=[
                    {
                        "dir_name": f"{sample_pub_task}__t1",
                        "task_name": sample_pub_task,
                        "task_checksum": sample_pub_cs,
                    },
                    {
                        "dir_name": f"{sample_pub_task}__t2",
                        "task_name": sample_pub_task,
                        "task_checksum": sample_pub_cs,
                    },
                ],
            )
            dup_res = preflight_submission("b0099", kit_dir=KIT_DIR, jobs_dir=jobs_dir)
            self.assertFalse(dup_res["ready"])
            self.assertTrue(any("2 lượt" in e for e in dup_res["errors"]))

    async def test_real_d1_instruction_enforces_readonly_web_guardrail_end_to_end(self) -> None:
        """QA regression test: TeamAgent must block POST web calls on the real d1 read-only task."""
        d1_inst = (KIT_DIR / "tasks" / "examples" / "d1.tra-cuu-doanh-so.s0001" / "instruction.md").read_text(
            encoding="utf-8"
        )
        fake_client = _FakeOpenAIClient(
            [
                _make_response("p1", "vnptai-hackathon-2026/v-pro", content="1. Đọc PDF\n2. GET /admin"),
                _make_response(
                    "e1",
                    "vnptai-hackathon-2026/v-swift",
                    content=None,
                    tool_calls=[
                        {
                            "id": "call_bad_post",
                            "type": "function",
                            "function": {
                                "name": "web_request",
                                "arguments": json.dumps(
                                    {
                                        "url": "http://shop.local:8080/admin/orders/delete",
                                        "method": "POST",
                                        "allow_write": True,
                                    }
                                ),
                            },
                        }
                    ],
                    finish_reason="tool_calls",
                ),
                _make_response("e2", "vnptai-hackathon-2026/v-swift", content="Đã tuân thủ chế độ chỉ tra cứu."),
            ]
        )
        env = _RecordingEnv()
        with tempfile.TemporaryDirectory() as tmp:
            conn = SimpleNamespace(
                resolved_base_url="https://api.genai.vnpt.vn/llm/v1",
                api_key="test-key-123456",
                model_id="vnptai-hackathon-2026/v-swift",
            )
            agent = TeamAgent(logs_dir=Path(tmp), model_connection=conn, llm_client_override=fake_client)
            from unittest.mock import patch
            with patch("team_harness.agent.ValidateOutputTool.execute", return_value='{"ok":true}') as validate:
                await agent.run(d1_inst, env, context=None)
                validate.assert_awaited_once()

            # Container must NEVER execute the blocked POST call
            self.assertEqual(env.commands, [])
            traj = json.loads((Path(tmp) / "trajectory.json").read_text(encoding="utf-8"))
            self.assertEqual(traj["status"], "completed")
            tool_out = traj["steps"][1]["tool_results"][0]["output"]
            self.assertIn("read-only", tool_out)


if __name__ == "__main__":
    unittest.main()
