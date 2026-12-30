"""Core Track 2 Agent Harness (Role 1).

Integrates with Harbor 0.27.0 via `BaseAgent`, `MODEL_CONNECTION`, and `AgentCapabilities`.
Run with:
    track2 run -p tasks/examples/<task> --agent-import-path team_harness.agent:TeamAgent
"""
from __future__ import annotations

import asyncio
import json
import re
import time
from pathlib import Path
from typing import Any

from . import __version__
from .config import HarnessConfig, ModelRegistry
from .context_manager import compact_messages
from .interfaces import PromptProvider, ToolRegistry
from .llm_client import ContextOverflowError, VNPTLLMClient
from .prompts import Track2PromptProvider, detect_capabilities
from .tools import WebRequestTool, default_tools, extract_image_envelope, has_web_write_intent
from .tools.validator import ValidateOutputTool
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


_UNFINISHED_INTENT_RE = re.compile(
    r"(?i)("
    r"hãy\s+thử\s+(?:click|nhấn|bấm|lại|gõ|cuộn|mở|gọi)|"
    r"có\s+vẻ\s+như\s+click\s+chưa|"
    r"chưa\s+chuyển\s+trang|"
    r"(?:tôi|mình)\s+cần\s+(?:kiểm\s+tra\s+lại|xem\s+lại|thử\s+lại|click|nhấn|bấm|mở|cập\s+nhật|sửa\s+lại)|"
    r"(?:tôi|mình)\s+sẽ\s+(?:thử|click|nhấn|bấm|kiểm\s+tra\s+lại|xem\s+lại|chạy\s+lại|cập\s+nhật|ghi\s+lại)|"
    r"tuy\s+nhiên\s*,?\s*(?:tôi|mình)\s+cần"
    r")"
)

_GUI_DONE_CONFIRM_RE = re.compile(
    r"(?i)(?:đã\s+(?:lưu|hoàn\s+thành|hoàn\s+tất|gửi|duyệt|từ\s+chối|cập\s+nhật|xác\s+nhận|điền|nộp)|"
    r"hoàn\s+thành|hoàn\s+tất|thành\s+công|saved|submitted|completed|done)"
)

_GUI_MUTATING_ACTIONS = frozenset({"click", "double_click", "drag", "type", "key", "scroll", "batch"})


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
            await asyncio.wait_for(
                environment.exec(command="mkdir -p /app/output", timeout_sec=30),
                timeout=35.0,
            )
        except TypeError:
            try:
                await asyncio.wait_for(environment.exec("mkdir -p /app/output"), timeout=35.0)
            except Exception:
                pass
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

        recorder = TrajectoryRecorder(
            logs_dir=Path(self.logs_dir),
            harness_version=__version__,
            secrets=[api_key, *cfg.extra_secrets],
            max_field_chars=cfg.max_trajectory_field_chars,
        )

        timer = asyncio.timeout(cfg.task_time_budget_sec)
        try:
            async with timer:
                registry = ModelRegistry.from_env(fallback_model_id=fallback_model)
                llm = VNPTLLMClient(
                    base_url=base_url, api_key=api_key, registry=registry,
                    config=cfg, client=self._llm_client_override,
                )
                await self._execute(instruction, environment, recorder, registry, llm, start_time)
        except asyncio.CancelledError:
            recorder.finalize("cancelled")
            raise
        except Exception as exc:
            if isinstance(exc, TimeoutError) and timer.expired():
                recorder.finalize("time_budget_reached")
                return
            recorder.finalize("failed", summary=f"{type(exc).__name__}: {exc}")
            raise

    async def _execute(self, instruction: str, environment: Any, recorder: TrajectoryRecorder,
                       registry: ModelRegistry, llm: VNPTLLMClient, start_time: float) -> None:
        cfg = self.harness_config
        # Only infer concrete paths, leaving GUI-only tasks alone.
        expected = sorted(set(re.findall(
            r"/app/output/([\w./-]+\.\w+)\b", instruction
        )))
        caps = detect_capabilities(instruction)
        is_gui_task = "gui_desktop" in caps
        consecutive_empty_or_truncated = 0
        validation_rejects = 0
        unfinished_rejects = 0
        mid_task_timeout_recoveries = 0
        gui_mutating_calls = 0
        gui_changed_calls = 0
        gui_unchanged_streak = 0
        last_gui_unchanged = False
        step_counter = 0
        plan_text = ""
        deadline_monotonic = start_time + cfg.task_time_budget_sec

        # Phase 1: Fast initial planning with V Pro (reasoning_effort="low")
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
                    deadline_monotonic=min(deadline_monotonic, start_time + 45.0),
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
                if (time.monotonic() - start_time) >= cfg.task_time_budget_sec:
                    raise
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
        if self._uses_default_tools and not is_gui_task:
            # Omit DesktopGUITool schema on non-GUI tasks to save ~400 tokens/step and prevent X11 errors.
            tools_schema = [
                s for s in tools_schema if (s.get("function") or {}).get("name") != "gui_desktop"
            ]
        wrap_up_nudged = False
        consecutive_tool_arg_errors = 0
        next_override_alias: str | None = None
        sticky_override_steps = 0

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

            remaining_steps = cfg.max_steps - exec_iter + 1
            remaining_sec = cfg.task_time_budget_sec - elapsed
            if (
                not wrap_up_nudged
                and exec_iter > 3
                and (elapsed >= cfg.wrap_up_time_sec or remaining_steps <= cfg.wrap_up_remaining_steps)
            ):
                wrap_up_nudged = True
                messages.append(
                    {
                        "role": "user",
                        "content": (
                            f"[CẢNH BÁO NGÂN SÁCH] Chỉ còn ~{int(remaining_sec)}s và {remaining_steps} bước. "
                            "Hãy dừng khám phá thêm, tổng hợp ngay dữ liệu đã có, ghi kết quả chính xác vào đúng tệp đích "
                            "trong /app/output/ (hoặc bấm Lưu trên GUI), gọi `validate_output` kiểm tra nhanh và kết thúc ngay."
                        ),
                    }
                )
                recorder.record_event(
                    step=step_counter,
                    event="wrap_up_nudge",
                    detail=f"Nhắc chốt kết quả (còn {remaining_sec:.0f}s, {remaining_steps} bước).",
                )

            step_counter += 1
            if next_override_alias is None and sticky_override_steps > 0:
                next_override_alias = cfg.fast_alias
                sticky_override_steps -= 1
            requested_alias = next_override_alias or cfg.executor_alias
            next_override_alias = None
            active_alias, _ = registry.resolve(requested_alias)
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
                    deadline_monotonic=deadline_monotonic,
                )
            except ContextOverflowError:
                previous = messages
                messages, _ = compact_messages(
                    messages,
                    context_limit=ctx_limit,
                    target_ratio=0.40,
                    tools=tools_schema,
                    keep_recent_groups=2,
                )
                if messages == previous:
                    # The local estimate may be lower than the provider's count.
                    if len(messages) <= 2:
                        raise
                    end = 3
                    while end < len(messages) and messages[end]["role"] == "tool":
                        end += 1
                    messages = messages[:2] + messages[end:] + [{
                        "role": "user",
                        "content": "Đã bỏ một lượt cũ. Kiểm tra trạng thái trước khi lặp thao tác ghi.",
                    }]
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
                    deadline_monotonic=deadline_monotonic,
                )
            except (TimeoutError, asyncio.TimeoutError) as exc:
                elapsed_now = time.monotonic() - start_time
                if elapsed_now >= (cfg.task_time_budget_sec - 20.0):
                    recorder.record_event(
                        step=step_counter,
                        event="time_budget_reached",
                        detail=f"Dừng an toàn khi hết ngân sách lúc gọi LLM ({type(exc).__name__}).",
                    )
                    recorder.finalize("time_budget_reached")
                    return
                if mid_task_timeout_recoveries < 1 and (cfg.task_time_budget_sec - elapsed_now) > 35.0:
                    mid_task_timeout_recoveries += 1
                    messages, _ = compact_messages(
                        messages,
                        context_limit=ctx_limit,
                        target_ratio=0.40,
                        tools=tools_schema,
                        keep_recent_groups=2,
                    )
                    next_override_alias = cfg.fast_alias
                    recorder.record_event(
                        step=step_counter,
                        event="mid_task_timeout_recovery",
                        detail=f"Quá thời gian gọi LLM ({type(exc).__name__}); rút gọn ngữ cảnh và chuyển sang {next_override_alias}.",
                    )
                    continue
                raise

            assistant_msg = res.message
            # Keep assistant message intact in history (PDF section 3.5).
            history_msg = {k: v for k, v in assistant_msg.items() if k != "reasoning_content"}
            messages.append(history_msg)

            tool_calls = assistant_msg.get("tool_calls") or []
            if not tool_calls or res.finish_reason == "length":
                recorder.record_step(
                    step=step_counter,
                    phase="execute",
                    model=res.model,
                    response_id=res.response_id,
                    finish_reason=res.finish_reason,
                    message=assistant_msg,
                    usage=res.usage,
                )
                content = str(assistant_msg.get("content") or "").strip()
                if not content or res.finish_reason not in ("stop", None):
                    # Never replay incomplete tool calls without matching replies.
                    messages.pop()
                    consecutive_empty_or_truncated += 1
                    if res.finish_reason == "length":
                        problem = (
                            "[LỖI CẮT NGẮN] Phản hồi trước bị cắt cụt do quá dài (`finish_reason=length`). "
                            "Hãy chia nhỏ mỗi lệnh (< 40 dòng), ghi script từng phần bằng heredoc "
                            "`cat >> /tmp/solve.py <<'EOF' ... EOF` rồi chạy `python3 /tmp/solve.py`."
                        )
                        if consecutive_empty_or_truncated >= 2:
                            sticky_override_steps = 2
                            next_override_alias = cfg.fast_alias
                    else:
                        problem = "Phản hồi rỗng hoặc bị ngắt. Hãy tiếp tục bằng bước ngắn hơn."
                    recorder.record_event(step=step_counter, event="completion_rejected", detail=problem)
                    if consecutive_empty_or_truncated >= 3:
                        recorder.finalize("failed", summary=problem)
                        return
                    messages.append({"role": "user", "content": problem})
                    continue

                # Non-empty, normal-stop candidate completion: reset empty counter.
                consecutive_empty_or_truncated = 0
                rem_after_llm = deadline_monotonic - time.monotonic()

                # Reject premature mid-thought stops (e.g. "Hãy thử click lại...", "Tôi cần kiểm tra lại...")
                if rem_after_llm > 25.0 and unfinished_rejects < 2 and _UNFINISHED_INTENT_RE.search(content):
                    unfinished_rejects += 1
                    problem = (
                        "Bạn vừa nêu ý định thực hiện thao tác tiếp theo hoặc kiểm tra lại nhưng KHÔNG gọi công cụ nào. "
                        "Hãy gọi công cụ ngay để hoàn tất thao tác và xác nhận kết quả thực tế (hoặc nếu mọi thứ đã xong "
                        "và đã lưu đúng, hãy tóm tắt rõ trạng thái đã hoàn tất)."
                    )
                    recorder.record_event(step=step_counter, event="completion_rejected", detail=problem)
                    messages.append({"role": "user", "content": problem})
                    continue

                if expected:
                    val_timeout = max(5.0, min(35.0, rem_after_llm - 2.0))
                    try:
                        raw = await asyncio.wait_for(
                            ValidateOutputTool().execute(
                                environment,
                                {"expected_files": expected, "summary_only": True, "instruction": instruction},
                            ),
                            timeout=val_timeout,
                        )
                    except (TimeoutError, asyncio.TimeoutError):
                        raw = '{"ok": false, "issues": ["validate_output timeout"]}'
                    try:
                        report = json.loads(raw)
                    except ValueError:
                        report = {}
                    if not isinstance(report, dict) or report.get("ok") is not True:
                        problem = "Hãy kiểm tra và sửa đầu ra. Kết quả kiểm tra: " + raw[:1500]
                        validation_rejects += 1
                        recorder.record_event(step=step_counter, event="completion_rejected", detail=problem)
                        if validation_rejects >= 3:
                            recorder.finalize("failed", summary=problem)
                            return
                        messages.append({"role": "user", "content": problem})
                        continue

                # GUI completion guardrails (prevent premature stop with unsaved GUI/DB state)
                if is_gui_task and not expected and rem_after_llm > 25.0 and unfinished_rejects < 2:
                    gui_problem = ""
                    if gui_mutating_calls == 0:
                        gui_problem = (
                            "Bạn chưa thực hiện thao tác nhập/lưu nào trên giao diện GUI (`gui_desktop`). "
                            "Hãy hoàn tất điền/thao tác và bấm Lưu trên màn hình GUI rồi xác nhận kết quả."
                        )
                    elif last_gui_unchanged:
                        gui_problem = (
                            "Thao tác `gui_desktop` gần nhất không làm thay đổi màn hình (`UNCHANGED_SCREEN`). "
                            "Hãy kiểm tra lại ảnh màn hình GUI (chữ thập hồng + lưới 100px) và xác nhận kết quả đã được lưu."
                        )
                    elif not _GUI_DONE_CONFIRM_RE.search(content):
                        gui_problem = (
                            "Nhiệm vụ này chấm theo trạng thái lưu trên ứng dụng GUI. Hãy kiểm tra ảnh màn hình cuối "
                            "và xác nhận rõ kết quả đã được lưu thành công trước khi kết thúc."
                        )
                    if gui_problem:
                        unfinished_rejects += 1
                        recorder.record_event(step=step_counter, event="completion_rejected", detail=gui_problem)
                        messages.append({"role": "user", "content": gui_problem})
                        continue
                elif (
                    is_gui_task
                    and expected
                    and rem_after_llm > 45.0
                    and unfinished_rejects < 1
                    and (gui_unchanged_streak >= 2 or (last_gui_unchanged and gui_changed_calls == 0))
                ):
                    unfinished_rejects += 1
                    gui_problem = (
                        "Các thao tác `gui_desktop` gần nhất đều báo màn hình KHÔNG THAY ĐỔI (`UNCHANGED_SCREEN`). "
                        "Bộ chấm kiểm tra cả trạng thái thực tế đã lưu trên ứng dụng GUI (DB), KHÔNG chỉ tệp trong `/app/output/`. "
                        "Hãy kiểm tra màn hình GUI để chắc chắn toàn bộ thao tác duyệt/từ chối/cập nhật đã thực sự được lưu trên hệ thống."
                    )
                    recorder.record_event(step=step_counter, event="completion_rejected", detail=gui_problem)
                    messages.append({"role": "user", "content": gui_problem})
                    continue

                recorder.finalize("completed", summary=content)
                return

            # Productive tool-call step: reset consecutive empty/truncated counter.
            consecutive_empty_or_truncated = 0
            tool_results_log: list[dict[str, Any]] = []
            pending_image_urls: list[str] = []
            for call in tool_calls:
                call_id = call.get("id") or f"call_{step_counter}"
                fn = call.get("function") or {}
                fn_name = fn.get("name", "")
                raw_args = fn.get("arguments", "{}")

                rem_for_tool = deadline_monotonic - time.monotonic()
                if rem_for_tool <= 5.0:
                    recorder.record_event(
                        step=step_counter,
                        event="time_budget_reached",
                        detail="Hết ngân sách thời gian trước khi thực thi công cụ.",
                    )
                    recorder.finalize("time_budget_reached")
                    return
                tool_timeout = max(5.0, min(150.0, rem_for_tool - 3.0))
                try:
                    raw_output = await asyncio.wait_for(
                        self.tool_registry.dispatch(environment, fn_name, raw_args),
                        timeout=tool_timeout,
                    )
                except (TimeoutError, asyncio.TimeoutError):
                    if time.monotonic() >= deadline_monotonic:
                        raise
                    raw_output = (
                        f"ERROR: Công cụ '{fn_name}' vượt quá giới hạn thời gian ({tool_timeout:.0f}s). "
                        "Hãy rút gọn lệnh/phạm vi xử lý."
                    )
                except Exception as exc:
                    raw_output = f"ERROR: Lỗi ngoài dự kiến khi chạy công cụ '{fn_name}': {type(exc).__name__}: {exc}"

                output, image_urls = extract_image_envelope(raw_output)
                if fn_name == "gui_desktop":
                    try:
                        g_act = str((json.loads(raw_args) if isinstance(raw_args, str) else raw_args).get("action") or "").lower()
                    except Exception:
                        g_act = ""
                    if g_act in _GUI_MUTATING_ACTIONS:
                        gui_mutating_calls += 1
                        if "UNCHANGED_SCREEN" in output:
                            last_gui_unchanged = True
                            gui_unchanged_streak += 1
                        elif not output.startswith("ERROR"):
                            last_gui_unchanged = False
                            gui_unchanged_streak = 0
                            gui_changed_calls += 1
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

            # Detect repeated empty/invalid tool-call loops (e.g., truncated huge script -> `{}`)
            all_arg_errors = bool(tool_results_log) and all(
                str(tr.get("output") or "").startswith(
                    ("ERROR: Thiếu tham số bắt buộc", "ERROR: Tham số JSON không hợp lệ")
                )
                for tr in tool_results_log
            )
            if all_arg_errors:
                consecutive_tool_arg_errors += 1
                # Remove the malformed call (+ its error replies) so the model cannot imitate
                # the empty `{}` pattern from its own history.
                n_bad = len(tool_results_log)
                if (
                    len(messages) >= n_bad + 1
                    and messages[-(n_bad + 1)].get("role") == "assistant"
                    and all(m.get("role") == "tool" for m in messages[-n_bad:])
                ):
                    del messages[-(n_bad + 1) :]
                messages.append(
                    {
                        "role": "user",
                        "content": (
                            "[LỖI CÔNG CỤ] Lệnh trước bị cắt cụt nên thiếu tham số bắt buộc và không được thực thi. "
                            "Hãy gọi lại với tham số ĐẦY ĐỦ, mỗi lệnh ngắn (< 40 dòng): ghi script từng phần "
                            "bằng heredoc `cat >> /tmp/solve.py <<'EOF' ... EOF` rồi chạy `python3 /tmp/solve.py`."
                        ),
                    }
                )
                if consecutive_tool_arg_errors >= 2:
                    sticky_override_steps = 2
                    next_override_alias = cfg.fast_alias
                    recorder.record_event(
                        step=step_counter,
                        event="tool_arg_loop_breaker",
                        detail=f"Phát hiện {consecutive_tool_arg_errors} lần gọi công cụ lỗi JSON/thiếu tham số liên tiếp; tạm chuyển sang {next_override_alias}.",
                    )
            else:
                consecutive_tool_arg_errors = 0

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
