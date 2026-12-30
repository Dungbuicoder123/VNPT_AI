"""Shared container execution and multimodal envelope helpers for Role 2 tools."""
from __future__ import annotations

import base64
import json
import re
import zlib
from typing import Any

_IMAGE_ENVELOPE_KEY = "__harness_image_urls__"

# Guardrail: prevent accidental reads/writes against grader directories (/tests).
_FORBIDDEN_PATH_RE = re.compile(r"(^|[\s'\"=/;(|&])/tests(/|\b)")


def is_forbidden_path(value: str) -> bool:
    """Return True if a path or URL targets forbidden grader directories."""
    return bool(_FORBIDDEN_PATH_RE.search(value))


def truncate_text(text: str, max_chars: int) -> str:
    """Truncate long text while preserving both head and tail context."""
    if len(text) <= max_chars:
        return text
    keep = max_chars // 2
    omitted = len(text) - (keep * 2)
    return f"{text[:keep]}\n...[đã cắt bớt {omitted} ký tự]...\n{text[-keep:]}"


def make_image_envelope(summary: str, image_urls: list[str]) -> str:
    """Wrap image data URIs alongside a concise text summary for TeamAgent."""
    if not image_urls:
        return summary
    return json.dumps(
        {
            "summary": summary,
            _IMAGE_ENVELOPE_KEY: image_urls,
        },
        ensure_ascii=False,
    )


def extract_image_envelope(output: str) -> tuple[str, list[str]]:
    """Unwrap an image envelope returned by a tool.

    Returns `(clean_text_for_tool_and_trajectory, list_of_image_data_urls)`.
    """
    if not output or _IMAGE_ENVELOPE_KEY not in output:
        return output, []
    try:
        parsed = json.loads(output)
    except json.JSONDecodeError:
        return output, []
    if not isinstance(parsed, dict) or _IMAGE_ENVELOPE_KEY not in parsed:
        return output, []
    urls = parsed.get(_IMAGE_ENVELOPE_KEY)
    if not isinstance(urls, list):
        return output, []
    clean_urls = [u for u in urls if isinstance(u, str) and u.startswith("data:image/")]
    summary = str(parsed.get("summary") or f"Đã trích xuất {len(clean_urls)} ảnh.")
    return summary, clean_urls


async def exec_in_container(
    environment: Any,
    command: str,
    *,
    timeout_sec: int = 60,
) -> tuple[int | None, str, str]:
    """Execute a shell command inside the container via `environment.exec`."""
    clamped = max(1, min(int(timeout_sec), 180))
    try:
        res = await environment.exec(command=command, timeout_sec=clamped)
    except TypeError:
        res = await environment.exec(command)
    return_code = getattr(res, "return_code", getattr(res, "exit_code", None))
    stdout = getattr(res, "stdout", "") or ""
    stderr = getattr(res, "stderr", "") or ""
    return return_code, stdout, stderr


async def run_container_python(
    environment: Any,
    script: str,
    *,
    payload: dict[str, Any] | None = None,
    timeout_sec: int = 60,
    max_output_chars: int = 16_000,
) -> tuple[int | None, str, str]:
    """Run a self-contained Python 3 script inside the container without shell quoting issues."""
    script_b64 = base64.b64encode(zlib.compress(script.encode("utf-8"), level=9)).decode("ascii")
    payload_b64 = base64.b64encode(
        zlib.compress(json.dumps(payload or {}, ensure_ascii=False).encode("utf-8"), level=9)
    ).decode("ascii")
    cmd = (
        "python3 -c "
        "\"import base64,json,sys,zlib;"
        "PAYLOAD=json.loads(zlib.decompress(base64.b64decode(sys.argv[1])).decode('utf-8'));"
        "exec(compile(zlib.decompress(base64.b64decode(sys.argv[2])).decode('utf-8'),'<tool>','exec'))\" "
        f"{payload_b64} {script_b64}"
    )
    rc, stdout, stderr = await exec_in_container(environment, cmd, timeout_sec=timeout_sec)
    return rc, truncate_text(stdout, max_output_chars), truncate_text(stderr, max_output_chars)
