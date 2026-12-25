"""Core Track 2 Agent Harness (Role 1).

Integrates with Harbor 0.27.0 via `BaseAgent`, `MODEL_CONNECTION`, and `AgentCapabilities`.
Run with:
    track2 run -p tasks/examples/<task> --agent-import-path team_harness.agent:TeamAgent
"""
from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from . import __version__
from .config import HarnessConfig, ModelRegistry
from .context_manager import compact_messages
from .interfaces import PromptProvider, ToolRegistry
from .llm_client import ContextOverflowError, VNPTLLMClient
from .prompts import Track2PromptProvider
from .tools import WebRequestTool, default_tools, extract_image_envelope, has_web_write_intent
from .trajectory import TrajectoryRecorder

try:
    from harbor.agents.base import AgentCapabilities, BaseAgent
    from harbor.agents.terminus_2.terminus_2 import Terminus2

    _HARBOR_AVAILABLE = True
except ImportError:  # Allows running offline unit tests on dev machines without Harbor installed.
    _HARBOR_AVAILABLE = False

    class AgentCapabilities:  # type: ignore[no-redef]
        def __init__(self, **kwargs: Any) -> None:
            self.kwargs = kwargs

    class Terminus2:  # type: ignore[no-redef]
        MODEL_CONNECTION = None

    class BaseAgent:  # type: ignore[no-redef]
        def __init__(self, logs_dir: Path | str = Path("."), **kwargs: Any) -> None:
            self.logs_dir = Path(logs_dir)

        @property
        def model_connection(self) -> Any:
            return None


class TeamAgent(BaseAgent):
    """VNPT AI Hackathon 2026 Track 2 Agent Harness."""

    MODEL_CONNECTION = Terminus2.MODEL_CONNECTION
    capabilities = AgentCapabilities(base_url=True)

    def __init__(
        self,
        *args: Any,
        harness_config: HarnessConfig | None = None,
        tool_registry: ToolRegistry | None = None,
        prompt_provider: PromptProvider | None = None,
        llm_client_override: Any | None = None,
        model_connection: Any | None = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(*args, **kwargs)
        self.harness_config = harness_config or HarnessConfig()
        self._uses_default_tools = tool_registry is None
        self.tool_registry = tool_registry or ToolRegistry(
            default_tools(max_output_chars=self.harness_config.max_tool_output_chars)
        )
        self.prompt_provider = prompt_provider or Track2PromptProvider()
        self._llm_client_override = llm_client_override
        self._model_connection_override = model_connection

    @staticmethod
    def name() -> str:
        """Agent identifier required by Harbor 0.27.0 BaseAgent."""
        return "vnpt-team-harness"

    def version(self) -> str | None:
        """Agent version required by Harbor 0.27.0 BaseAgent."""
        return __version__

    def _build_prompt(self, method_name: str, instruction: str) -> str:
        fn = getattr(self.prompt_provider, method_name)
        try:
            return fn(instruction)
        except TypeError:
            return fn()

    async def setup(self, environment: Any) -> None:
        """Prepare container working directory (/app/output) via environment.exec only."""
        try:
            await environment.exec(command="mkdir -p /app/output", timeout_sec=30)
        except TypeError:
            await environment.exec("mkdir -p /app/output")
        except Exception:
            # Non-fatal; agent can still create /app/output during execution.
            pass

    async def run(self, instruction: str, environment: Any, context: Any) -> None:
        """Execute the task autonomously and persist trajectory.json after every step."""
        start_time = time.monotonic()
        cfg = self.harness_config

        if self._uses_default_tools:
            read_only_web = not has_web_write_intent(instruction)
            for tool in self.tool_registry._tools.values():
                if isinstance(tool, WebRequestTool):
                    tool.read_only = read_only_web

        conn = self._model_connection_override if self._model_connection_override is not None else self.model_connection
        api_key = getattr(conn, "api_key", "") or ""
        base_url = getattr(conn, "resolved_base_url", "") or ""
        fallback_model = getattr(conn, "model_id", None)

        registry = ModelRegistry.from_env(fallback_model_id=fallback_model)
        recorder = TrajectoryRecorder(
            logs_dir=Path(self.logs_dir),
            harness_version=__version__,
            secrets=[api_key, *cfg.extra_secrets],
            max_field_chars=cfg.max_trajectory_field_chars,
        )

        llm = VNPTLLMClient(
            base_url=base_url,
            api_key=api_key,
            registry=registry,
            config=cfg,
            client=self._llm_client_override,
        )

        step_counter = 0
        plan_text = ""

        # Phase 1: Optional planning with V Pro (reasoning_effort="medium")
        if cfg.enable_initial_planning:
            step_counter += 1
            plan_messages = [
                {"role": "system", "content": self._build_prompt("planner_system_prompt", instruction)},
                {"role": "user", "content": instruction},
            ]
            try:
                plan_res = await llm.complete(
                    preferred_alias=cfg.planner_alias,
                    messages=plan_messages,
                    reasoning_effort=cfg.planner_reasoning_effort,
                    max_tokens=cfg.thinking_max_tokens,
                )
                plan_text = (plan_res.message.get("content") or "").strip()
                recorder.record_step(
                    step=step_counter,
                    phase="plan",
                    model=plan_res.model,
                    response_id=plan_res.response_id,
                    finish_reason=plan_res.finish_reason,
                    message=plan_res.message,
                    usage=plan_res.usage,
                )
            except Exception as exc:
                # Planning failure should not abort the task if executor can still run,
                # except infra errors are logged and re-raised if fatal.
                recorder.record_event(
                    step=step_counter,
                    event="plan_failed",
                    detail=f"{type(exc).__name__}: {exc}",
                )

        # Phase 2: Execution loop with tool calling
        user_prompt = instruction
        if plan_text:
            user_prompt = (
                f"{instruction}\n\n"
                f"--- KẾ HOẠCH THAM KHẢO ---\n{plan_text}\n"
                "--- HẾT KẾ HOẠCH ---\n"
                "Hãy bắt đầu kiểm tra môi trường và thực hiện nhiệm vụ bằng công cụ."
            )

        messages: list[dict[str, Any]] = [
            {"role": "system", "content": self._build_prompt("executor_system_prompt", instruction)},
            {"role": "user", "content": user_prompt},
        ]
        tools_schema = self.tool_registry.schemas()

        for exec_iter in range(1, cfg.max_steps + 1):
            elapsed = time.monotonic() - start_time
            if elapsed >= cfg.task_time_budget_sec:
                recorder.record_event(
                    step=step_counter,
                    event="time_budget_reached",
                    detail=f"Dừng an toàn sau {elapsed:.1f}s (ngân sách {cfg.task_time_budget_sec:.0f}s).",
                )
                recorder.finalize("time_budget_reached")
                return

            step_counter += 1
            active_alias, _ = registry.resolve(cfg.executor_alias)
            ctx_limit = registry.context_limit(active_alias)
            messages, compacted = compact_messages(
                messages,
                context_limit=ctx_limit,
                target_ratio=cfg.context_compact_ratio,
                tools=tools_schema,
            )
            if compacted:
                recorder.record_event(
                    step=step_counter,
                    event="context_compacted",
                    detail=f"Rút gọn lịch sử hội thoại cho giới hạn {ctx_limit} tokens.",
                )

            try:
                res = await llm.complete(
                    preferred_alias=active_alias,
                    messages=messages,
                    tools=tools_schema,
                    tool_choice="auto",
                )
            except ContextOverflowError:
                messages, _ = compact_messages(
                    messages,
                    context_limit=ctx_limit,
                    target_ratio=0.45,
                    tools=tools_schema,
                    keep_recent_groups=2,
                )
                recorder.record_event(
                    step=step_counter,
                    event="context_overflow_retry",
                    detail="Gặp lỗi 400 quá ngữ cảnh, đã rút gọn mạnh và gửi lại.",
                )
                res = await llm.complete(
                    preferred_alias=active_alias,
                    messages=messages,
                    tools=tools_schema,
                    tool_choice="auto",
                )

            assistant_msg = res.message
            # Keep assistant message intact in history (PDF section 3.5).
            history_msg = {k: v for k, v in assistant_msg.items() if k != "reasoning_content"}
            messages.append(history_msg)

            tool_calls = assistant_msg.get("tool_calls") or []
            if not tool_calls:
                recorder.record_step(
                    step=step_counter,
                    phase="execute",
                    model=res.model,
                    response_id=res.response_id,
                    finish_reason=res.finish_reason,
                    message=assistant_msg,
                    usage=res.usage,
                )
                recorder.finalize("completed", summary=str(assistant_msg.get("content") or ""))
                return

            tool_results_log: list[dict[str, Any]] = []
            pending_image_urls: list[str] = []
            for call in tool_calls:
                call_id = call.get("id") or f"call_{step_counter}"
                fn = call.get("function") or {}
                fn_name = fn.get("name", "")
                raw_args = fn.get("arguments", "{}")

                raw_output = await self.tool_registry.dispatch(environment, fn_name, raw_args)
                output, image_urls = extract_image_envelope(raw_output)
                if image_urls:
                    pending_image_urls.extend(image_urls)
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": call_id,
                        "content": output,
                    }
                )
                tool_results_log.append(
                    {
                        "tool_call_id": call_id,
                        "name": fn_name,
                        "arguments": raw_args,
                        "output": output,
                    }
                )

            if pending_image_urls:
                image_parts: list[dict[str, Any]] = [
                    {"type": "text", "text": "Hình ảnh được trích xuất từ công cụ ở bước vừa rồi:"}
                ]
                for img_url in pending_image_urls:
                    image_parts.append({"type": "image_url", "image_url": {"url": img_url}})
                messages.append({"role": "user", "content": image_parts})

            recorder.record_step(
                step=step_counter,
                phase="execute",
                model=res.model,
                response_id=res.response_id,
                finish_reason=res.finish_reason,
                message=assistant_msg,
                usage=res.usage,
                tool_results=tool_results_log,
            )

        recorder.finalize("max_steps_reached", summary=f"Đạt giới hạn {cfg.max_steps} bước thực thi.")
