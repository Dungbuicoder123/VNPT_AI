"""Job trajectory analyzer, token budget tracker, and submission preflight (Role 4)."""
from __future__ import annotations

import json
import os
import re
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

TOKEN_QUOTA_TOTAL = 150_000_000  # Official Track 2 shared quota across all 3 models
MAX_ZIP_BYTES = 200 * 10**6  # Official Track 2 submission ZIP limit (200 MB)

INFRA_ERRORS = frozenset({
    "ServiceUnavailableError",
    "InternalServerError",
    "APIConnectionError",
    "RateLimitError",
})
ENV_ERRORS = frozenset({
    "RuntimeError",
    "EnvironmentStartTimeoutError",
    "HealthcheckError",
    "OSError",
})


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _extract_reward(result_data: dict[str, Any]) -> float | None:
    vr = result_data.get("verifier_result")
    if not isinstance(vr, dict):
        return None
    rewards = vr.get("rewards")
    if isinstance(rewards, dict) and rewards:
        first_val = next(iter(rewards.values()))
        if isinstance(first_val, (int, float)):
            return float(first_val)
    if isinstance(vr.get("reward"), (int, float)):
        return float(vr["reward"])
    return None


def _count_db_diff_entries(trial_dir: Path) -> int:
    total = 0
    for diff_file in trial_dir.rglob("db_diff.jsonl"):
        try:
            for ln in diff_file.read_text(encoding="utf-8").splitlines():
                ln = ln.strip()
                if not ln:
                    continue
                try:
                    obj = json.loads(ln)
                    if isinstance(obj, dict) and "_end" in obj:
                        continue
                except ValueError:
                    pass
                total += 1
        except OSError:
            continue
    return total


def _normalize_model_alias(model_name: str) -> str:
    if not model_name:
        return "unknown"
    return model_name.rsplit("/", 1)[-1].lower()


def _classify_trial(
    *,
    result_data: dict[str, Any] | None,
    traj_data: dict[str, Any] | None,
    reward: float | None,
    db_diff_count: int,
) -> tuple[str, str]:
    """Classify trial into `(category, owner_role_hint)` for actionable team feedback."""
    if result_data is None:
        return "corrupt_result", "Role 4 (Infra/Harbor)"

    exc_info = result_data.get("exception_info") or {}
    exc_type = exc_info.get("exception_type") or ""
    if exc_type:
        if exc_type in INFRA_ERRORS:
            return "infra_error_retryable", "Role 4 (chạy `track2 batch resume`)"
        if exc_type in ENV_ERRORS and result_data.get("environment_setup") and not result_data.get("agent_setup"):
            return "env_error_retryable", "Role 4 (Docker/môi trường, `track2 batch resume`)"
        return f"harness_error:{exc_type}", "Role 1 (Harness/LLM)"

    if traj_data is None:
        return "missing_trajectory", "Role 1 (Harness chưa ghi agent/trajectory.json)"

    traj_status = str(traj_data.get("status") or "unknown")
    if traj_status == "time_budget_reached":
        return "time_budget_reached", "Role 1/3 (tối ưu số bước & prompt)"
    if traj_status == "max_steps_reached":
        return "max_steps_reached", "Role 1/3 (tăng hiệu quả vòng lặp tool)"

    if reward is not None:
        if reward >= 1.0:
            return "passed", "OK"
        if reward > 0.0:
            return "partial_score", "Role 2/3 (kiểm tra quy tắc biên & đầu ra)"
        if db_diff_count > 0:
            return "failed_db_diff", "Role 2/3 (ghi trái phép vào DB / web)"
        return "failed_score", "Role 2/3 (đối chiếu trajectory với grade.py)"

    if traj_status == "completed":
        return "completed_ungraded", "OK (task public không có grader cục bộ)"
    return f"incomplete:{traj_status}", "Role 1 (kiểm tra trajectory)"


def analyze_job(
    job_dir: Path,
    *,
    kit_dir: Path | None = None,
    token_quota: int = TOKEN_QUOTA_TOTAL,
) -> dict[str, Any]:
    """Analyze a Harbor job directory (single run, 6-example eval, or 100-task public batch)."""
    job = Path(job_dir).resolve()
    if not job.is_dir():
        raise FileNotFoundError(f"Không tìm thấy thư mục job: {job}")

    checksums_pub: dict[str, str] = {}
    checksums_ex: dict[str, str] = {}
    if kit_dir:
        cs_file = Path(kit_dir) / "CHECKSUMS.json"
        cs_data = _read_json(cs_file)
        if isinstance(cs_data, dict):
            checksums_pub = cs_data.get("public") or {}
            checksums_ex = cs_data.get("examples") or {}

    trials_report: list[dict[str, Any]] = []
    category_counts: Counter[str] = Counter()
    model_tokens: dict[str, int] = defaultdict(int)
    total_prompt = 0
    total_completion = 0
    total_tokens = 0
    total_bytes = 0
    rewards: list[float] = []
    missing_response_ids = 0
    checksum_mismatches = 0

    for p in job.rglob("*"):
        if p.is_file():
            total_bytes += p.stat().st_size

    trial_dirs = sorted(p for p in job.iterdir() if p.is_dir())
    for trial in trial_dirs:
        res_data = _read_json(trial / "result.json")
        traj_path = trial / "agent" / "trajectory.json"
        traj_data = _read_json(traj_path) if traj_path.is_file() else None

        task_name = trial.name.rpartition("__")[0] or trial.name
        task_checksum = None
        if isinstance(res_data, dict):
            raw_tname = res_data.get("task_name")
            if isinstance(raw_tname, str) and raw_tname:
                task_name = raw_tname.split("/")[-1]
            task_checksum = res_data.get("task_checksum")

        expected_cs = checksums_pub.get(task_name) or checksums_ex.get(task_name)
        cs_ok = (expected_cs is None) or (task_checksum == expected_cs)
        if not cs_ok:
            checksum_mismatches += 1

        reward = _extract_reward(res_data) if isinstance(res_data, dict) else None
        if reward is not None:
            rewards.append(reward)

        db_diff_count = _count_db_diff_entries(trial)
        steps_count = 0
        tool_errors = 0
        compactions = 0
        trial_tokens = 0

        if isinstance(traj_data, dict):
            usage = traj_data.get("total_usage") or {}
            p_tok = int(usage.get("prompt_tokens", 0) or 0)
            c_tok = int(usage.get("completion_tokens", 0) or 0)
            t_tok = int(usage.get("total_tokens", 0) or (p_tok + c_tok))
            total_prompt += p_tok
            total_completion += c_tok
            total_tokens += t_tok
            trial_tokens = t_tok

            for step in traj_data.get("steps") or []:
                if not isinstance(step, dict):
                    continue
                phase = step.get("phase")
                if phase == "event":
                    if step.get("event") in ("context_compacted", "context_overflow_retry"):
                        compactions += 1
                    continue
                steps_count += 1
                if not step.get("response_id"):
                    missing_response_ids += 1
                s_usage = step.get("usage") or {}
                s_tot = int(s_usage.get("total_tokens", 0) or 0)
                model_tokens[_normalize_model_alias(str(step.get("model") or ""))] += s_tot
                for tr in step.get("tool_results") or []:
                    if isinstance(tr, dict) and str(tr.get("output") or "").startswith("ERROR"):
                        tool_errors += 1

        category, owner_hint = _classify_trial(
            result_data=res_data if isinstance(res_data, dict) else None,
            traj_data=traj_data if isinstance(traj_data, dict) else None,
            reward=reward,
            db_diff_count=db_diff_count,
        )
        category_counts[category] += 1

        trials_report.append(
            {
                "trial": trial.name,
                "task": task_name,
                "category": category,
                "owner_hint": owner_hint,
                "reward": reward,
                "steps": steps_count,
                "tokens": trial_tokens,
                "tool_errors": tool_errors,
                "compactions": compactions,
                "db_diff_lines": db_diff_count,
                "has_trajectory": traj_data is not None,
                "checksum_ok": cs_ok,
            }
        )

    n_trials = len(trials_report)
    avg_tokens = (total_tokens / n_trials) if n_trials else 0.0
    projected_100 = int(avg_tokens * 100)
    quota_pct = (total_tokens / token_quota * 100.0) if token_quota > 0 else 0.0
    projected_quota_pct = (projected_100 / token_quota * 100.0) if token_quota > 0 else 0.0

    # Estimate compressed ZIP size conservatively (JSON/text typically compresses to ~25-35%, use 0.45 for safety margin)
    est_zip_bytes = int(total_bytes * 0.45)

    return {
        "job_dir": str(job),
        "trial_count": n_trials,
        "graded_count": len(rewards),
        "mean_reward": round(sum(rewards) / len(rewards), 4) if rewards else None,
        "passed_count": sum(1 for r in rewards if r >= 1.0),
        "categories": dict(sorted(category_counts.items())),
        "tokens": {
            "prompt_tokens": total_prompt,
            "completion_tokens": total_completion,
            "total_tokens": total_tokens,
            "by_model": dict(sorted(model_tokens.items())),
            "avg_per_task": round(avg_tokens, 1),
            "projected_100_tasks": projected_100,
            "quota_limit": token_quota,
            "quota_used_pct": round(quota_pct, 2),
            "projected_100_quota_pct": round(projected_quota_pct, 2),
        },
        "integrity": {
            "missing_response_ids": missing_response_ids,
            "checksum_mismatches": checksum_mismatches,
            "raw_size_mb": round(total_bytes / 1e6, 2),
            "estimated_zip_mb": round(est_zip_bytes / 1e6, 2),
            "within_200mb_limit": est_zip_bytes <= MAX_ZIP_BYTES,
        },
        "trials": trials_report,
    }


def _collect_secret_values(kit_dir: Path, env_files: list[Path] | None = None) -> list[str]:
    """Collect gateway key values solely for in-memory leak detection (never logged/returned)."""
    candidates = [kit_dir / ".env.team", *(env_files or [])]
    secrets: list[str] = []
    env_key = os.environ.get("VNPTAI_API_KEY", "").strip()
    if env_key:
        secrets.append(env_key)
    for path in dict.fromkeys(candidates):
        if not path.is_file():
            continue
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            stripped = re.sub(r"^export\s+", "", line.strip())
            k, eq, v = stripped.partition("=")
            if eq and k.strip() == "VNPTAI_API_KEY":
                val = v.strip().strip("'\"")
                if val:
                    secrets.append(val)
    return list(dict.fromkeys(secrets))


def preflight_submission(
    batch_id: str,
    *,
    kit_dir: Path,
    jobs_dir: Path | None = None,
    env_files: list[Path] | None = None,
) -> dict[str, Any]:
    """Read-only submission preflight mirroring `track2 submit pack` rules."""
    kit = Path(kit_dir).resolve()
    jdir = Path(jobs_dir).resolve() if jobs_dir else kit / "jobs"
    job = jdir / batch_id

    errors: list[str] = []
    warnings: list[str] = []

    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,39}", batch_id):
        errors.append("Mã batch chỉ được gồm chữ không dấu, số, '-' và '_', tối đa 40 ký tự.")
    if not job.is_dir():
        return {
            "batch_id": batch_id,
            "ready": False,
            "errors": [*errors, f"Không tìm thấy thư mục job: {job}"],
            "warnings": warnings,
            "analysis": None,
        }

    # Reuse official track2.pack checks (read-only)
    import sys

    if str(kit) not in sys.path:
        sys.path.insert(0, str(kit))
    from track2 import pack as t2_pack

    pub_dir = kit / "tasks" / "public"
    pub_tasks = sorted(p.name for p in pub_dir.iterdir() if (p / "task.toml").is_file()) if pub_dir.is_dir() else []
    cs_data = _read_json(kit / "CHECKSUMS.json") or {}
    pub_cs = cs_data.get("public") if isinstance(cs_data, dict) else None

    pack_errors, pack_warnings = t2_pack.check_job(job, pub_tasks, pub_cs)
    errors.extend(pack_errors)
    warnings.extend(pack_warnings)

    secrets = _collect_secret_values(kit, env_files)
    if secrets:
        leak = t2_pack.find_secret(job, secrets)
        if leak is not None:
            errors.append(f"LỘ API KEY trong tệp: {leak.relative_to(job).as_posix()} (từ chối đóng gói)")

    analysis = analyze_job(job, kit_dir=kit)
    if not analysis["integrity"]["within_200mb_limit"]:
        errors.append(
            f"Ước lượng dung lượng gói ({analysis['integrity']['estimated_zip_mb']} MB) vượt giới hạn 200 MB."
        )
    if analysis["tokens"]["projected_100_quota_pct"] > 90.0:
        warnings.append(
            f"Cảnh báo hạn mức token: trung bình mỗi task dùng {analysis['tokens']['avg_per_task']:.0f} tokens "
            f"(ước tính 100 task = {analysis['tokens']['projected_100_quota_pct']:.1f}% hạn mức 150M)."
        )

    return {
        "batch_id": batch_id,
        "ready": len(errors) == 0,
        "errors": errors,
        "warnings": warnings,
        "analysis": analysis,
    }


def format_markdown_report(analysis: dict[str, Any]) -> str:
    """Format a concise Vietnamese Markdown QA report for the team."""
    tok = analysis["tokens"]
    integ = analysis["integrity"]
    lines = [
        f"# Báo cáo QA Track 2 – `{Path(analysis['job_dir']).name}`",
        "",
        "## 1. Tổng quan lượt chạy",
        f"- **Số lượt (trials):** {analysis['trial_count']}",
    ]
    if analysis["graded_count"]:
        lines.append(
            f"- **Điểm trung bình (tasks có grader):** {analysis['mean_reward']:.4f} "
            f"({analysis['passed_count']}/{analysis['graded_count']} đạt 1.0)"
        )
    lines.extend(
        [
            f"- **Tổng token sử dụng:** {tok['total_tokens']:,} "
            f"({tok['quota_used_pct']:.2f}% / {tok['quota_limit']:,} token hạn mức)",
            f"- **Trung bình/task:** {tok['avg_per_task']:,.1f} tokens "
            f"(ước tính 100 task: {tok['projected_100_tasks']:,} tokens = {tok['projected_100_quota_pct']:.1f}% hạn mức)",
            f"- **Dung lượng thư mục job:** {integ['raw_size_mb']} MB "
            f"(ước tính ZIP: ~{integ['estimated_zip_mb']} MB / giới hạn 200 MB)",
            f"- **Lỗi checksum:** {integ['checksum_mismatches']} | **Bước thiếu `response_id`:** {integ['missing_response_ids']}",
            "",
            "## 2. Phân bổ theo trạng thái",
        ]
    )
    for cat, cnt in analysis["categories"].items():
        lines.append(f"- `{cat}`: **{cnt}**")

    if tok["by_model"]:
        lines.extend(["", "## 3. Token theo từng model"])
        for model, cnt in tok["by_model"].items():
            lines.append(f"- `{model}`: {cnt:,} tokens")

    lines.extend(
        [
            "",
            "## 4. Chi tiết từng task",
            "| Task | Trạng thái | Điểm | Bước | Token | Lỗi tool | DB diff | Phản hồi cho vai trò |",
            "|---|---|---:|---:|---:|---:|---:|---|",
        ]
    )
    for t in analysis["trials"]:
        reward_str = f"{t['reward']:.2f}" if t["reward"] is not None else "—"
        lines.append(
            f"| `{t['task']}` | `{t['category']}` | {reward_str} | {t['steps']} | "
            f"{t['tokens']:,} | {t['tool_errors']} | {t['db_diff_lines']} | {t['owner_hint']} |"
        )
    return "\n".join(lines) + "\n"
