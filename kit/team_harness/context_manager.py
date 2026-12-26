"""Context window estimator and safe history compactor.

Preserves:
- Single leading `system` message (PDF section 3.2).
- Initial `user` task instruction.
- Strict `assistant(tool_calls)` <-> `tool(tool_call_id)` pairing (PDF section 3.5).
"""
from __future__ import annotations

import json
from typing import Any


def estimate_message_tokens(msg: dict[str, Any]) -> int:
    """Conservative token estimator for Vietnamese/English text + base64 images."""
    tokens = 6  # role & framing overhead
    content = msg.get("content")
    if isinstance(content, str):
        # Vietnamese UTF-8 averages ~2.5-3 chars per token; use /2.5 for safety.
        tokens += max(1, int(len(content) / 2.5))
    elif isinstance(content, list):
        for part in content:
            if not isinstance(part, dict):
                continue
            ptype = part.get("type")
            if ptype == "text":
                tokens += max(1, int(len(str(part.get("text", ""))) / 2.5))
            elif ptype == "image_url":
                # PDF section 3.4: 1920x1080 image uses ~2000 tokens; estimate conservatively.
                tokens += 2200
    if msg.get("reasoning_content"):
        tokens += max(1, int(len(str(msg["reasoning_content"])) / 2.5))
    if msg.get("tool_calls"):
        tokens += max(1, int(len(json.dumps(msg["tool_calls"], ensure_ascii=False)) / 2.5))
    return tokens


def estimate_messages_tokens(messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None = None) -> int:
    total = sum(estimate_message_tokens(m) for m in messages)
    if tools:
        total += int(len(json.dumps(tools, ensure_ascii=False)) / 2.5)
    return total


def _group_turns(messages: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    """Group messages into atomic turns so tool_calls and their tool replies are never split."""
    groups: list[list[dict[str, Any]]] = []
    i = 0
    n = len(messages)
    while i < n:
        msg = messages[i]
        if msg.get("role") == "assistant" and msg.get("tool_calls"):
            group = [msg]
            i += 1
            while i < n and messages[i].get("role") == "tool":
                group.append(messages[i])
                i += 1
            groups.append(group)
        else:
            groups.append([msg])
            i += 1
    return groups


def _compact_messages(
    messages: list[dict[str, Any]],
    *,
    context_limit: int,
    target_ratio: float = 0.72,
    tools: list[dict[str, Any]] | None = None,
    keep_recent_groups: int = 4,
) -> tuple[list[dict[str, Any]], bool]:
    """Compact conversation history if estimated tokens exceed `context_limit * target_ratio`.

    Returns `(new_messages, was_compacted)`.
    """
    budget = int(context_limit * target_ratio)
    # 1) Evict older image_url messages (keep only the 2 most recent image messages intact)
    #    so GUI/OCR multi-turn tasks do not resend 10+ base64 screenshots every step.
    working = [dict(m) for m in messages]
    pre_trimmed = False
    img_msg_indices = [
        idx
        for idx, m in enumerate(working)
        if isinstance(m.get("content"), list)
        and any(isinstance(p, dict) and p.get("type") == "image_url" for p in m["content"])
    ]
    if len(img_msg_indices) > 2:
        for old_idx in img_msg_indices[:-2]:
            old_parts = working[old_idx]["content"]
            text_only = [p for p in old_parts if isinstance(p, dict) and p.get("type") == "text"]
            n_imgs = sum(1 for p in old_parts if isinstance(p, dict) and p.get("type") == "image_url")
            note = f"[{n_imgs} hình ảnh ở bước cũ đã được lược bỏ để tiết kiệm ngữ cảnh]"
            if text_only:
                working[old_idx]["content"] = " ".join(str(p.get("text", "")) for p in text_only) + " " + note
            else:
                working[old_idx]["content"] = note
            pre_trimmed = True

    # 2) Proactively trim bulky tool outputs older than the 3 most recent turn groups
    #    ONLY when approaching budget (>= 80% of budget), so early PDF rulebooks and tables
    #    stay intact during normal execution while preventing 429 TPM bursts near the limit.
    groups_pre = _group_turns(working)
    if len(groups_pre) > 5 and estimate_messages_tokens(working, tools) > int(budget * 0.80):
        for g in groups_pre[2:-3]:
            for m in g:
                if m.get("role") == "tool" and isinstance(m.get("content"), str) and len(m["content"]) > 4500:
                    m["content"] = (
                        m["content"][:2500]
                        + "\n...[đã rút gọn kết quả công cụ cũ để tiết kiệm token]...\n"
                        + m["content"][-1000:]
                    )
                    pre_trimmed = True
    if pre_trimmed:
        messages = [m for g in groups_pre for m in g]

    if estimate_messages_tokens(messages, tools) <= budget:
        return messages, pre_trimmed

    if len(messages) <= 2:
        return messages, False

    # Step 1: Truncate verbose `tool` outputs in older messages (keep system + initial user + tail).
    compacted = [dict(m) for m in messages]
    groups = _group_turns(compacted)
    if len(groups) <= 2 + keep_recent_groups:
        # Still shrink oversized tool outputs if needed.
        changed = False
        for idx, g in enumerate(groups):
            if idx < 2:
                continue
            for m in g:
                if m.get("role") == "tool" and isinstance(m.get("content"), str) and len(m["content"]) > 2000:
                    m["content"] = m["content"][:1000] + "\n...[rút gọn để tiết kiệm ngữ cảnh]...\n" + m["content"][-600:]
                    changed = True
        flat = [m for g in groups for m in g]
        return flat, changed

    # Preserve group 0 (system) and group 1 (initial user instruction), plus last `keep_recent_groups`.
    head = groups[:2]
    middle = groups[2:-keep_recent_groups]
    tail = groups[-keep_recent_groups:]

    # First pass: shrink tool outputs in middle groups.
    for g in middle:
        for m in g:
            if m.get("role") == "tool" and isinstance(m.get("content"), str) and len(m["content"]) > 800:
                m["content"] = m["content"][:400] + "\n...[đã rút gọn]...\n" + m["content"][-200:]
            if m.get("role") == "assistant" and m.get("reasoning_content"):
                m.pop("reasoning_content", None)

    flat = [m for g in (head + middle + tail) for m in g]
    if estimate_messages_tokens(flat, tools) <= budget:
        return flat, True

    # Second pass: drop oldest middle groups until within budget, inserting one concise summary note.
    dropped = 0
    while middle and estimate_messages_tokens([m for g in (head + middle + tail) for m in g], tools) > budget:
        middle.pop(0)
        dropped += 1

    marker = [
        {
            "role": "user",
            "content": (
                f"[Hệ thống đã rút gọn {dropped} lượt trao đổi cũ để không vượt giới hạn ngữ cảnh. "
                "Hãy tiếp tục nhiệm vụ dựa trên ngữ cảnh còn lại và kiểm tra lại tệp trên container nếu cần.]"
            ),
        }
    ]
    result = [m for g in head for m in g] + marker + [m for g in (middle + tail) for m in g]
    return result, True
def compact_messages(
    messages: list[dict[str, Any]],
    *,
    context_limit: int,
    target_ratio: float = 0.72,
    tools: list[dict[str, Any]] | None = None,
    keep_recent_groups: int = 4,
) -> tuple[list[dict[str, Any]], bool]:
    """Recheck the final estimate, preserving instructions and atomic tool turns."""
    result, changed = _compact_messages(
        messages, context_limit=context_limit, target_ratio=target_ratio,
        tools=tools, keep_recent_groups=keep_recent_groups,
    )
    budget = int(context_limit * target_ratio)
    if estimate_messages_tokens(result, tools) <= budget:
        return result, changed
    groups = _group_turns(result)
    while len(groups) > 2:
        groups.pop(2)
        result = [msg for group in groups for msg in group]
        if estimate_messages_tokens(result, tools) <= budget:
            return result, True
    if estimate_messages_tokens(result, tools) >= context_limit:
        raise ValueError("System prompt, task and tools exceed context limit")
    return result, changed or len(result) < len(messages)
