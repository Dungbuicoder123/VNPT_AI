"""CLI entry point for Role 4 QA tools (`python -m team_harness.qa ...`)."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .audit import audit_repository
from .report import analyze_job, format_markdown_report, preflight_submission


def _default_kit_dir() -> Path:
    # kit/team_harness/qa/__main__.py -> parents[2] == kit/
    return Path(__file__).resolve().parents[2]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m team_harness.qa",
        description="Công cụ QA, đánh giá trajectory và kiểm tra nộp bài (Vai trò 4 – Track 2).",
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_audit = sub.add_parser("audit", help="Kiểm tra toàn vẹn kit, bảo mật Git, tuân thủ quy định và môi trường máy")
    p_audit.add_argument("--kit", type=Path, default=_default_kit_dir(), help="Đường dẫn thư mục kit/")
    p_audit.add_argument("--json", action="store_true", dest="as_json", help="Xuất kết quả dạng JSON")

    p_rep = sub.add_parser("report", help="Phân tích thư mục job (điểm, token, lỗi, db_diff) và xuất báo cáo")
    p_rep.add_argument("job_dir", type=Path, help="Đường dẫn thư mục job của Harbor (vd: kit/jobs/b0001)")
    p_rep.add_argument("--kit", type=Path, default=_default_kit_dir(), help="Đường dẫn thư mục kit/")
    p_rep.add_argument("--out", type=Path, help="Ghi báo cáo Markdown ra tệp")
    p_rep.add_argument("--json", action="store_true", dest="as_json", help="Xuất kết quả dạng JSON")

    p_pre = sub.add_parser("preflight", help="Kiểm tra read-only toàn bộ điều kiện nộp bài trước `track2 submit pack`")
    p_pre.add_argument("batch_id", help="Mã batch (vd: b0001)")
    p_pre.add_argument("--kit", type=Path, default=_default_kit_dir(), help="Đường dẫn thư mục kit/")
    p_pre.add_argument("--jobs-dir", type=Path, help="Thư mục jobs (mặc định <kit>/jobs)")
    p_pre.add_argument("--json", action="store_true", dest="as_json", help="Xuất kết quả dạng JSON")

    args = parser.parse_args(argv)

    if args.cmd == "audit":
        res = audit_repository(args.kit)
        if args.as_json:
            print(json.dumps(res, ensure_ascii=False, indent=2))
        else:
            for row in res["checks"]:
                print(f"{row['status']:6s} {row['check']:20s} {row['detail']}")
            print(
                f"\nTỔNG KẾT: ok={res['ok']} | fail={res['fail_count']} | warn={res['warn_count']} "
                f"| ready_for_live_track2={res['ready_for_live_track2']}"
            )
        return 0 if res["ok"] else 1

    if args.cmd == "report":
        analysis = analyze_job(args.job_dir, kit_dir=args.kit)
        if args.as_json:
            text = json.dumps(analysis, ensure_ascii=False, indent=2)
        else:
            text = format_markdown_report(analysis)
        if args.out:
            args.out.parent.mkdir(parents=True, exist_ok=True)
            args.out.write_text(text, encoding="utf-8")
            print(f"Đã ghi báo cáo QA vào: {args.out}")
        else:
            print(text)
        return 0

    if args.cmd == "preflight":
        res = preflight_submission(args.batch_id, kit_dir=args.kit, jobs_dir=args.jobs_dir)
        if args.as_json:
            print(json.dumps(res, ensure_ascii=False, indent=2))
        else:
            for w in res["warnings"]:
                print(f"WARN : {w}", file=sys.stderr)
            for e in res["errors"]:
                print(f"ERROR: {e}", file=sys.stderr)
            print(f"PREFLIGHT batch={args.batch_id}: ready={res['ready']} (errors={len(res['errors'])}, warnings={len(res['warnings'])})")
        return 0 if res["ready"] else 1

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
