"""Atomic trajectory recorder with automatic secret redaction.

Guarantees `agent/trajectory.json` is written after every model call and never leaks API keys.
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


class TrajectoryRecorder:
    """Persists step-by-step LLM calls (including response `id`) to `self.logs_dir / 'trajectory.json'`."""

    def __init__(
        self,
        logs_dir: Path,
        *,
        harness_version: str,
        secrets: list[str] | None = None,
        max_field_chars: int = 24_000,
    ) -> None:
        self.logs_dir = Path(logs_dir)
        self.logs_dir.mkdir(parents=True, exist_ok=True)
        self.path = self.logs_dir / "trajectory.json"
        self.max_field_chars = max_field_chars
        self._secrets = self._collect_secrets(secrets or [])
        now = self._now_iso()
        self._data: dict[str, Any] = {
            "harness_version": harness_version,
            "started_at": now,
            "updated_at": now,
            "status": "running",
            "total_usage": {
                "prompt_tokens": 0,
                "completion_tokens": 0,
                "total_tokens": 0,
            },
            "steps": [],
        }
        self._flush()

    @staticmethod
    def _now_iso() -> str:
        return datetime.now(timezone.utc).isoformat(timespec="seconds")

    @staticmethod
    def _collect_secrets(explicit: list[str]) -> list[str]:
        candidates = list(explicit)
        env_key = os.environ.get("VNPTAI_API_KEY", "").strip()
        if env_key:
            candidates.append(env_key)
        # Keep unique non-empty secrets (longest first to avoid partial masking issues).
        unique = {s for s in candidates if s and len(s) >= 6}
        return sorted(unique, key=len, reverse=True)

    def redact_text(self, text: str) -> str:
        out = text
        for secret in self._secrets:
            if secret in out:
                out = out.replace(secret, "[REDACTED_API_KEY]")
        if len(out) > self.max_field_chars:
            keep = self.max_field_chars // 2
            omitted = len(out) - (keep * 2)
            out = f"{out[:keep]}\n...[truncated {omitted} chars]...\n{out[-keep:]}"
        return out

    def sanitize(self, value: Any) -> Any:
        if isinstance(value, str):
            return self.redact_text(value)
        if isinstance(value, dict):
            return {str(k): self.sanitize(v) for k, v in value.items()}
        if isinstance(value, list):
            return [self.sanitize(item) for item in value]
        return value

    def record_step(
        self,
        *,
        step: int,
        phase: str,
        model: str,
        response_id: str | None,
        finish_reason: str | None,
        message: dict[str, Any],
        usage: dict[str, int] | None = None,
        tool_results: list[dict[str, Any]] | None = None,
        note: str | None = None,
    ) -> None:
        entry: dict[str, Any] = {
            "step": step,
            "phase": phase,
            "timestamp": self._now_iso(),
            "model": model,
            "response_id": response_id,
            "finish_reason": finish_reason,
            "message": self.sanitize(message),
        }
        if usage:
            entry["usage"] = usage
            for k in ("prompt_tokens", "completion_tokens", "total_tokens"):
                self._data["total_usage"][k] += int(usage.get(k, 0) or 0)
        if tool_results:
            entry["tool_results"] = self.sanitize(tool_results)
        if note:
            entry["note"] = self.redact_text(note)

        self._data["steps"].append(entry)
        self._data["updated_at"] = self._now_iso()
        self._flush()

    def record_event(self, *, step: int, event: str, detail: str) -> None:
        self._data["steps"].append(
            {
                "step": step,
                "phase": "event",
                "timestamp": self._now_iso(),
                "event": event,
                "detail": self.redact_text(detail),
            }
        )
        self._data["updated_at"] = self._now_iso()
        self._flush()

    def finalize(self, status: str, summary: str | None = None) -> None:
        self._data["status"] = status
        if summary:
            self._data["summary"] = self.redact_text(summary)
        self._data["updated_at"] = self._now_iso()
        self._flush()

    def _flush(self) -> None:
        tmp_path = self.path.with_suffix(".json.tmp")
        payload = json.dumps(self._data, ensure_ascii=False, indent=2)
        tmp_path.write_text(payload, encoding="utf-8")
        os.replace(tmp_path, self.path)
