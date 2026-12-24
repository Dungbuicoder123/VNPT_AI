"""Role 4 – QA, Evaluation & Submission Lead toolkit.

Provides offline & live QA automation for VNPT AI Hackathon 2026 Track 2:
- Kit integrity, secret hygiene, and static harness compliance audit (`audit.py`)
- Trajectory, reward, db_diff, error classification, and 150M token quota reporting (`report.py`)
- Read-only submission preflight before `track2 submit pack` (`report.py`)
- CLI entry point: `python -m team_harness.qa <audit|report|preflight>`
"""
from __future__ import annotations

from .audit import audit_repository
from .report import (
    MAX_ZIP_BYTES,
    TOKEN_QUOTA_TOTAL,
    analyze_job,
    format_markdown_report,
    preflight_submission,
)

__all__ = [
    "MAX_ZIP_BYTES",
    "TOKEN_QUOTA_TOTAL",
    "analyze_job",
    "audit_repository",
    "format_markdown_report",
    "preflight_submission",
]
