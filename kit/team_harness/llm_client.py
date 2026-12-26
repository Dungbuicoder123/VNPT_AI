"""Async LLM client wrapper for VNPT AI Gateway (OpenAI Chat Completions compatible).

Implements all rules from VNPT-AI-Hackathon-2026_LLM-API-Integration_v1.0.pdf:
- Uses AsyncOpenAI (never sync OpenAI) so concurrent Harbor trials never block each other.
- Routes exclusively to models declared in VNPTAI_MODELS (v-pro, v-swift, v-flash).
- Applies model-specific reasoning controls (reasoning_effort for v-pro; chat_template_kwargs for v-flash/v-swift).
- Enforces max_tokens >= 8192 when reasoning is enabled and auto-recovers from finish_reason='length'.
- Preserves Harbor-recognized infra exception classes for automatic batch retries.
"""
from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from typing import Any

from .config import (
    INFRA_ERROR_NAMES,
    MIN_THINKING_MAX_TOKENS,
    V_PRO_ALLOWED_REASONING,
    HarnessConfig,
    ModelRegistry,
)


class ContextOverflowError(Exception):
    """Raised when the gateway rejects a request for exceeding context window."""


@dataclass
class LLMResult:
    response_id: str | None
    model: str
    alias: str
    finish_reason: str | None
    message: dict[str, Any]
    usage: dict[str, int]


def _extract_message_dict(msg: Any) -> dict[str, Any]:
    if isinstance(msg, dict):
        return {k: v for k, v in msg.items() if v is not None}
    if hasattr(msg, "model_dump"):
        return msg.model_dump(exclude_none=True)
    out: dict[str, Any] = {"role": getattr(msg, "role", "assistant")}
    content = getattr(msg, "content", None)
    if content is not None:
        out["content"] = content
    reasoning = getattr(msg, "reasoning_content", None)
    if reasoning is not None:
        out["reasoning_content"] = reasoning
    tool_calls = getattr(msg, "tool_calls", None)
    if tool_calls:
        out["tool_calls"] = [
            tc.model_dump(exclude_none=True) if hasattr(tc, "model_dump") else tc
            for tc in tool_calls
        ]
    return out


def _extract_usage_dict(usage: Any) -> dict[str, int]:
    if not usage:
        return {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
    if isinstance(usage, dict):
        return {
            "prompt_tokens": int(usage.get("prompt_tokens", 0) or 0),
            "completion_tokens": int(usage.get("completion_tokens", 0) or 0),
            "total_tokens": int(usage.get("total_tokens", 0) or 0),
        }
    return {
        "prompt_tokens": int(getattr(usage, "prompt_tokens", 0) or 0),
        "completion_tokens": int(getattr(usage, "completion_tokens", 0) or 0),
        "total_tokens": int(getattr(usage, "total_tokens", 0) or 0),
    }


def _is_context_overflow(exc: Exception) -> bool:
    text = str(exc).lower()
    return (
        "bad_request" in text
        or "context" in text
        or "maximum context length" in text
        or "too many tokens" in text
        or "token limit" in text
    )


def _is_infra_error(exc: Exception) -> bool:
    return type(exc).__name__ in INFRA_ERROR_NAMES


class VNPTLLMClient:
    """High-reliability async client for VNPT AI Gateway."""

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        registry: ModelRegistry,
        config: HarnessConfig,
        client: Any | None = None,
    ) -> None:
        self.registry = registry
        self.config = config
        if client is not None:
            self._client = client
        else:
            from openai import AsyncOpenAI  # lazy import so unit tests run without openai installed

            self._client = AsyncOpenAI(
                base_url=base_url,
                api_key=api_key,
                timeout=config.request_timeout_sec,
                max_retries=config.sdk_max_retries,
            )

    def build_request_kwargs(
        self,
        *,
        preferred_alias: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        tool_choice: str | dict[str, Any] | None = None,
        enable_thinking: bool = False,
        reasoning_effort: str | None = None,
        max_tokens: int | None = None,
        response_format: dict[str, Any] | None = None,
    ) -> tuple[str, str, dict[str, Any]]:
        """Construct OpenAI-compatible request kwargs respecting VNPT AI model specs."""
        alias, full_model = self.registry.resolve(preferred_alias)

        is_reasoning_on = False
        kwargs: dict[str, Any] = {
            "model": full_model,
            "messages": messages,
            "stream": False,  # Required by kit/README.md
        }

        if alias == "v-pro":
            if reasoning_effort is not None:
                if reasoning_effort not in V_PRO_ALLOWED_REASONING:
                    raise ValueError(
                        f"reasoning_effort={reasoning_effort!r} không được V Pro hỗ trợ "
                        f"(chỉ hỗ trợ {sorted(V_PRO_ALLOWED_REASONING)} hoặc None)."
                    )
                kwargs["reasoning_effort"] = reasoning_effort
                is_reasoning_on = True
        else:
            if enable_thinking:
                kwargs["extra_body"] = {"chat_template_kwargs": {"enable_thinking": True}}
                is_reasoning_on = True

        if is_reasoning_on:
            effective_max = max(max_tokens or self.config.thinking_max_tokens, MIN_THINKING_MAX_TOKENS)
            kwargs["max_tokens"] = effective_max
            kwargs["temperature"] = self.config.temperature_thinking
            kwargs["top_p"] = self.config.top_p_thinking
        else:
            kwargs["max_tokens"] = max_tokens or self.config.default_max_tokens
            kwargs["temperature"] = self.config.temperature_no_thinking
            kwargs["top_p"] = self.config.top_p_no_thinking

        if tools:
            kwargs["tools"] = tools
            if tool_choice is not None:
                kwargs["tool_choice"] = tool_choice
        if response_format is not None:
            kwargs["response_format"] = response_format

        return alias, full_model, kwargs

    async def complete(
        self,
        *,
        preferred_alias: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        tool_choice: str | dict[str, Any] | None = None,
        enable_thinking: bool = False,
        reasoning_effort: str | None = None,
        max_tokens: int | None = None,
        response_format: dict[str, Any] | None = None,
        fallback_aliases: tuple[str, ...] = ("v-swift", "v-flash", "v-pro"),
        deadline_monotonic: float | None = None,
    ) -> LLMResult:
        """Send a chat completion request with deadline-aware timeout, smart recovery, and fallback."""
        alias, full_model, kwargs = self.build_request_kwargs(
            preferred_alias=preferred_alias,
            messages=messages,
            tools=tools,
            tool_choice=tool_choice,
            enable_thinking=enable_thinking,
            reasoning_effort=reasoning_effort,
            max_tokens=max_tokens,
            response_format=response_format,
        )

        def _call_timeout() -> float:
            base = float(self.config.request_timeout_sec)
            if deadline_monotonic is None:
                return base
            rem = deadline_monotonic - time.monotonic()
            if rem <= 2.0:
                raise TimeoutError("LLM deadline reached")
            return min(base, rem - 2.0)

        async def _invoke(req_kwargs: dict[str, Any]) -> Any:
            timeout = _call_timeout()
            return await asyncio.wait_for(
                self._client.chat.completions.create(**req_kwargs),
                timeout=timeout,
            )

        try:
            response = await _invoke(kwargs)
        except Exception as exc:
            if _is_context_overflow(exc):
                raise ContextOverflowError(str(exc)) from exc

            # Multi-round backoff + model rotation on 429 RateLimitError / timeouts / 5xx errors
            # bounded strictly by `deadline_monotonic` so Harbor never hard-kills mid-retry.
            is_rate_limit = type(exc).__name__ == "RateLimitError" or "429" in str(exc)
            is_timeout = isinstance(exc, (TimeoutError, asyncio.TimeoutError)) or "timeout" in type(exc).__name__.lower()
            backoff_schedule = (5.0, 12.0, 22.0, 35.0) if is_rate_limit else ((1.0, 3.0, 5.0) if is_timeout else (2.0, 6.0, 10.0))
            candidates = [alias, *[fb for fb in fallback_aliases if self.registry.resolve(fb)[0] != alias]]
            if is_timeout and len(candidates) > 1:
                # Rotate away from the stalled model first on timeout
                candidates = candidates[1:] + candidates[:1]
            recovered = False

            for attempt_idx, delay in enumerate(backoff_schedule):
                if deadline_monotonic is not None:
                    rem = deadline_monotonic - time.monotonic()
                    if rem <= 12.0:
                        break
                    delay = min(delay, max(0.5, rem - 12.0))
                await asyncio.sleep(delay)
                cand_pref = candidates[attempt_idx % len(candidates)]
                cand_alias, _ = self.registry.resolve(cand_pref)
                use_same = cand_alias == alias
                try:
                    cand_alias, cand_model, cand_kwargs = self.build_request_kwargs(
                        preferred_alias=cand_alias,
                        messages=messages,
                        tools=tools,
                        tool_choice=tool_choice,
                        enable_thinking=enable_thinking if use_same else False,
                        reasoning_effort=reasoning_effort if use_same else None,
                        max_tokens=max_tokens,
                        response_format=response_format,
                    )
                    response = await _invoke(cand_kwargs)
                    alias, full_model = cand_alias, cand_model
                    recovered = True
                    break
                except Exception as retry_exc:
                    if _is_context_overflow(retry_exc):
                        raise ContextOverflowError(str(retry_exc)) from retry_exc
                    exc = retry_exc

            if not recovered:
                # Re-raise infra errors directly so Harbor/track2 batch can auto-retry the trial.
                if _is_infra_error(exc):
                    raise
                raise

        choice = response.choices[0]
        msg_dict = _extract_message_dict(choice.message)
        finish_reason = getattr(choice, "finish_reason", None)

        # PDF section 3.3: if thinking exhausted max_tokens (empty content & no tool_calls & length),
        # retry once with thinking disabled so we still get an actionable answer.
        if (
            finish_reason == "length"
            and not msg_dict.get("content")
            and not msg_dict.get("tool_calls")
            and (enable_thinking or reasoning_effort is not None)
        ):
            _, _, retry_kwargs = self.build_request_kwargs(
                preferred_alias=alias,
                messages=messages,
                tools=tools,
                tool_choice=tool_choice,
                enable_thinking=False,
                reasoning_effort=None,
                max_tokens=max_tokens or self.config.default_max_tokens,
                response_format=response_format,
            )
            response = await _invoke(retry_kwargs)
            choice = response.choices[0]
            msg_dict = _extract_message_dict(choice.message)
            finish_reason = getattr(choice, "finish_reason", None)

        return LLMResult(
            response_id=getattr(response, "id", None),
            model=getattr(response, "model", full_model) or full_model,
            alias=alias,
            finish_reason=finish_reason,
            message=msg_dict,
            usage=_extract_usage_dict(getattr(response, "usage", None)),
        )
