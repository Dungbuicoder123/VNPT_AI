"""Configuration and model registry for the Track 2 Harness.

Strictly reads gateway models from VNPTAI_MODELS (no external models, no hardcoded keys).
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field

# Context window limits (in tokens) per VNPT AI Hackathon 2026 PDF spec.
MODEL_CONTEXT_LIMITS: dict[str, int] = {
    "v-flash": 128_000,
    "v-swift": 64_000,
    "v-pro": 64_000,
}

# Allowed reasoning_effort values for V Pro (PDF section 3.3).
V_PRO_ALLOWED_REASONING: frozenset[str] = frozenset({"low", "medium", "xhigh"})

# Minimum max_tokens recommended when reasoning/thinking is enabled (PDF section 3.3).
MIN_THINKING_MAX_TOKENS = 8192

# Infrastructure error class names recognized by Harbor / track2 batch retry.
INFRA_ERROR_NAMES: frozenset[str] = frozenset({
    "ServiceUnavailableError",
    "InternalServerError",
    "APIConnectionError",
    "RateLimitError",
})


@dataclass(frozen=True)
class ModelRegistry:
    """Maps short model aliases ('v-pro', 'v-swift', 'v-flash') to full gateway IDs."""

    by_alias: dict[str, str]
    ordered: tuple[str, ...]

    @classmethod
    def from_env(cls, env_var: str = "VNPTAI_MODELS", fallback_model_id: str | None = None) -> "ModelRegistry":
        raw = os.environ.get(env_var, "").strip()
        names = [m.strip() for m in raw.split(",") if m.strip()]
        if not names and fallback_model_id:
            names = [fallback_model_id.strip()]
        if not names:
            raise ValueError(
                f"Biến môi trường {env_var} trống và không có model_id dự phòng từ Harbor."
            )
        by_alias: dict[str, str] = {}
        for full_name in names:
            alias = full_name.rsplit("/", 1)[-1].lower()
            by_alias[alias] = full_name
        return cls(by_alias=by_alias, ordered=tuple(names))

    def resolve(self, preferred_alias: str) -> tuple[str, str]:
        """Resolve a preferred alias to (alias, full_model_id), falling back to available models."""
        key = preferred_alias.lower()
        if key in self.by_alias:
            return key, self.by_alias[key]
        # Deterministic fallback order among authorized gateway models only.
        for candidate in ("v-swift", "v-pro", "v-flash"):
            if candidate in self.by_alias:
                return candidate, self.by_alias[candidate]
        first_full = self.ordered[0]
        return first_full.rsplit("/", 1)[-1].lower(), first_full

    def context_limit(self, alias: str) -> int:
        return MODEL_CONTEXT_LIMITS.get(alias.lower(), 64_000)


@dataclass
class HarnessConfig:
    """Runtime tuning parameters for TeamAgent."""

    request_timeout_sec: float = 45.0  # Fail fast on stalled gateway sockets (p90 is ~17s)
    sdk_max_retries: int = 1
    task_time_budget_sec: float = 530.0  # 70s safety margin before 600s Harbor hard timeout
    wrap_up_time_sec: float = 400.0  # Inject wrap-up nudge when ~130s remain
    wrap_up_remaining_steps: int = 6  # Inject wrap-up nudge when <= 6 steps remain
    max_steps: int = 50
    enable_initial_planning: bool = True
    planner_alias: str = "v-pro"
    planner_reasoning_effort: str = "low"
    executor_alias: str = "v-swift"
    fast_alias: str = "v-flash"
    default_max_tokens: int = 8192
    thinking_max_tokens: int = 8192
    temperature_no_thinking: float = 0.7
    top_p_no_thinking: float = 0.8
    temperature_thinking: float = 1.0
    top_p_thinking: float = 0.95
    context_compact_ratio: float = 0.58  # Balanced: keeps PDF rulebooks intact while avoiding 429 TPM bursts
    max_tool_output_chars: int = 10_000
    max_trajectory_field_chars: int = 24_000  # Keeps 100-task zip well under 200 MB
    extra_secrets: list[str] = field(default_factory=list)
