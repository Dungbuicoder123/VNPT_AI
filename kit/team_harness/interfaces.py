"""Clean extension interfaces for Role 2 (Tools) and Role 3 (Prompts).

Role 2 registers container tools into `ToolRegistry` without modifying `agent.py`.
Role 3 customizes general-purpose prompts via `PromptProvider` without modifying `agent.py`.
"""
from __future__ import annotations

import json
import re
from abc import ABC, abstractmethod
from typing import Any

# Guardrail: prevent accidental reads/writes against grader directories (/tests).
_FORBIDDEN_COMMAND_PATTERNS = (
    re.compile(r"(^|[\s'\"=/;(|&])/tests(/|\b)"),
)


class BaseTool(ABC):
    """Abstract base class for every container tool exposed to the LLM."""

    name: str
    description: str
    parameters: dict[str, Any]

    def openai_schema(self) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }

    @abstractmethod
    async def execute(self, environment: Any, args: dict[str, Any]) -> str:
        """Run the tool inside the task container using `environment` APIs only."""


class DefaultShellTool(BaseTool):
    """Default shell tool using `environment.exec(...)` with `/tests` safety guardrail."""

    name = "run_shell"
    description = (
        "Chạy một lệnh bash trong container của nhiệm vụ (thư mục làm việc /app). "
        "Dùng để đọc tài liệu, gọi web nội bộ, chạy script Python, và ghi kết quả vào /app/output."
    )
    parameters = {
        "type": "object",
        "properties": {
            "command": {
                "type": "string",
                "description": "Lệnh bash cần thực thi trong container.",
            },
            "timeout_sec": {
                "type": "integer",
                "description": "Thời gian chờ tối đa (giây), mặc định 60.",
            },
        },
        "required": ["command"],
    }

    def __init__(self, max_output_chars: int = 16_000) -> None:
        self.max_output_chars = max_output_chars

    @staticmethod
    def _is_forbidden(command: str) -> bool:
        return any(p.search(command) for p in _FORBIDDEN_COMMAND_PATTERNS)

    def _truncate(self, text: str) -> str:
        if len(text) <= self.max_output_chars:
            return text
        keep = self.max_output_chars // 2
        omitted = len(text) - (keep * 2)
        return f"{text[:keep]}\n...[đã cắt bớt {omitted} ký tự]...\n{text[-keep:]}"

    async def execute(self, environment: Any, args: dict[str, Any]) -> str:
        command = args.get("command")
        if not isinstance(command, str) or not command.strip():
            return "ERROR: Tham số 'command' phải là chuỗi không rỗng."
        if self._is_forbidden(command):
            return "ERROR: Lệnh bị từ chối vì vi phạm quy định (không được truy cập /tests)."

        timeout_sec = args.get("timeout_sec", 60)
        if not isinstance(timeout_sec, int) or timeout_sec <= 0:
            timeout_sec = 60
        timeout_sec = min(timeout_sec, 180)

        try:
            res = await environment.exec(command=command, timeout_sec=timeout_sec)
        except TypeError:
            # Compatibility if Harbor environment.exec takes positional command only.
            res = await environment.exec(command)
        except Exception as exc:
            return f"ERROR: Thực thi lệnh thất bại: {type(exc).__name__}: {exc}"

        return_code = getattr(res, "return_code", getattr(res, "exit_code", None))
        stdout = getattr(res, "stdout", "") or ""
        stderr = getattr(res, "stderr", "") or ""
        parts = []
        if return_code is not None:
            parts.append(f"exit_code={return_code}")
        if stdout:
            parts.append(f"STDOUT:\n{stdout}")
        if stderr:
            parts.append(f"STDERR:\n{stderr}")
        output = "\n".join(parts) if parts else "(không có output)"
        return self._truncate(output)


class ToolRegistry:
    """Manages registered tools, OpenAI schemas, and safe JSON argument validation."""

    def __init__(self, tools: list[BaseTool] | None = None) -> None:
        self._tools: dict[str, BaseTool] = {}
        for tool in tools or []:
            self.register(tool)

    def register(self, tool: BaseTool) -> None:
        self._tools[tool.name] = tool

    def schemas(self) -> list[dict[str, Any]]:
        return [t.openai_schema() for t in self._tools.values()]

    async def dispatch(self, environment: Any, name: str, raw_arguments: str) -> str:
        """Validate tool name and JSON arguments before execution (PDF section 3.5)."""
        tool = self._tools.get(name)
        if tool is None:
            available = ", ".join(sorted(self._tools))
            return f"ERROR: Công cụ '{name}' không tồn tại. Các công cụ hợp lệ: {available}"

        try:
            parsed = json.loads(raw_arguments) if raw_arguments else {}
        except json.JSONDecodeError as exc:
            return f"ERROR: Tham số JSON không hợp lệ cho '{name}': {exc}. Hãy sửa lại JSON đúng chuẩn."

        if not isinstance(parsed, dict):
            return f"ERROR: Tham số cho '{name}' phải là JSON object."

        required = tool.parameters.get("required", [])
        missing = [k for k in required if k not in parsed]
        if missing:
            return f"ERROR: Thiếu tham số bắt buộc {missing} cho công cụ '{name}'."

        return await tool.execute(environment, parsed)


class PromptProvider:
    """Provides general-purpose prompts for planning and execution (Role 3 extension point).

    IMPORTANT: Keep all prompts general-purpose. Never hardcode solutions for specific tasks.
    """

    def planner_system_prompt(self, instruction: str = "") -> str:
        return (
            "Bạn là kỹ sư lập kế hoạch cho một AI Agent hoạt động trong Docker container. "
            "Hãy đọc kỹ đề bài và lập kế hoạch ngắn gọn, rõ ràng theo từng bước:\n"
            "1. Liệt kê các tệp/tài liệu quy ước hoặc dịch vụ web nội bộ cần kiểm tra trước.\n"
            "2. Xác định rõ các ràng buộc an toàn (ví dụ: không sửa tệp gốc trong /app/files, "
            "chỉ tra cứu hay được phép cập nhật dữ liệu).\n"
            "3. Xác định đường dẫn và định dạng chính xác của tệp kết quả đầu ra (/app/output/...).\n"
            "4. Đề xuất cách tự kiểm tra kết quả bằng script Python trước khi kết thúc.\n"
            "Trả lời ngắn gọn, không chào hỏi."
        )

    def executor_system_prompt(self, instruction: str = "") -> str:
        return (
            "Bạn là AI Agent tự chủ làm việc trong Docker container (thư mục /app). "
            "Hãy dùng công cụ được cung cấp để hoàn thành chính xác yêu cầu đề bài.\n"
            "Nguyên tắc bắt buộc:\n"
            "- Luôn kiểm tra đầy đủ các tệp đầu vào và đọc kỹ tài liệu quy ước/chính sách (PDF, TXT, Excel, ảnh) trước khi tính toán.\n"
            "- Không bao giờ sửa, xóa hoặc ghi đè tệp gốc trong /app/files hoặc thư mục dữ liệu nguồn.\n"
            "- Chỉ thay đổi dữ liệu trên web app nội bộ khi đề bài yêu cầu rõ; nếu chỉ tra cứu thì tuyệt đối không gửi thao tác ghi/xóa.\n"
            "- Dùng script Python để tính toán và kiểm chứng số liệu thay vì tính nhẩm.\n"
            "- Ghi kết quả cuối cùng đúng đường dẫn và đúng định dạng (JSON/CSV/XLSX) mà đề bài yêu cầu, sau đó kiểm tra lại nội dung tệp đầu ra trước khi kết thúc.\n"
            "- Tuyệt đối không truy cập /tests.\n"
            "Trả lời ngắn gọn, không chào hỏi."
        )
