"""Exact interval assignment for small ranked matching problems."""
import asyncio
import json
from datetime import date, time
from itertools import combinations

from ..interfaces import BaseTool


def optimize(options, daily_limit, gap_minutes):
    if not 1 <= daily_limit <= 5 or not 0 <= gap_minutes <= 1440:
        raise ValueError("Invalid daily limit or gap")
    if not isinstance(options, dict) or len(options) > 18:
        raise ValueError("Expected at most 18 participants")
    names = sorted(options)
    days = {}
    for i, name in enumerate(names):
        for day, interval, rank in options[name]:
            date.fromisoformat(day)
            start, end = map(time.fromisoformat, interval.split("-"))
            a, b = [t.hour * 60 + t.minute for t in (start, end)]
            if a >= b or type(rank) is not int or rank < 1:
                raise ValueError("Invalid interval or preference")
            days.setdefault(day, []).append((a, b, i, rank, interval))
    # One best partial solution per participant mask. Future days are independent.
    states = {0: (0, ("~",) * len(names))}
    remaining = 1000000
    for day, slots in sorted(days.items()):
        following = states.copy()
        for size in range(1, min(daily_limit, len(names)) + 1):
            for group in combinations(sorted(slots), size):
                remaining -= 1
                if remaining < 0:
                    raise ValueError("Search limit exceeded")
                if any(x[1] + gap_minutes > y[0] for x, y in zip(group, group[1:])):
                    continue
                bits = sum(1 << i for i in {s[2] for s in group})
                if bits.bit_count() != size:
                    continue
                remaining -= len(states)
                if remaining < 0:
                    raise ValueError("Search limit exceeded")
                for mask, (cost, chosen) in states.items():
                    if mask & bits:
                        continue
                    new = list(chosen)
                    total = cost
                    for _, _, i, rank, interval in group:
                        new[i] = day + " " + interval
                        total += rank
                    key = mask | bits
                    candidate = total, tuple(new)
                    if key not in following or candidate < following[key]:
                        following[key] = candidate
        states = following
    mask = min(states, key=lambda m: (-m.bit_count(), states[m]))
    cost, selected = states[mask]
    return {"rank_sum": cost, "assignments": dict(zip(names, (None if s == "~" else s for s in selected)))}


class ScheduleTool(BaseTool):
    name = "optimize_schedule"
    description = ('Tối đa số người, sau đó giảm tổng hạng rồi ưu tiên mã tăng dần có lịch và giờ sớm. '
                   'options là mã -> các ca hợp lệ đã lọc, ví dụ {"A":[["2026-01-01","08:00-09:00",1]]}. '
                   'Giữ hạng gốc. gap_minutes=1 để cấm ca sát nhau. Không gửi thư.')
    parameters = {"type": "object", "properties": {
        "options": {"type": "object"}, "daily_limit": {"type": "integer"},
        "gap_minutes": {"type": "integer"}},
        "required": ["options", "daily_limit", "gap_minutes"]}

    async def execute(self, environment, args):
        result = await asyncio.to_thread(optimize, **args)
        return json.dumps(result, ensure_ascii=False)
