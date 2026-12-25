"""Repository, kit integrity, security hygiene, and static compliance auditor (Role 4)."""
from __future__ import annotations

import importlib.metadata
import json
import os
import platform
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

JUNK_FILES = frozenset({".DS_Store", "Thumbs.db", "desktop.ini"})
JUNK_DIRS = frozenset({"__pycache__"})
MIN_FREE_GB = 30.0
HARBOR_REQUIRED_VERSION = "0.27.0"
EXPECTED_API_FORMAT = "openai_chat_completions"
EXPECTED_ENVIRONMENT = "docker"
REQUIRED_ENV_KEYS = ("VNPTAI_API_KEY", "VNPTAI_BASE_URL", "VNPTAI_MODELS")

_SYNC_OPENAI_RE = re.compile(r"\bfrom\s+openai\s+import\s+[^#\n]*\bOpenAI\b|\bopenai\.OpenAI\s*\(")
_DOCKER_CMD_RE = re.compile(r"""(?:subprocess\.\w+|os\.system|os\.popen)\s*\([^)]*['"]docker\b""")
_SECRET_LITERAL_RE = re.compile(r"""(?:VNPTAI_API_KEY\s*=\s*['"][A-Za-z0-9_\-]{12,}['"]|sk-[A-Za-z0-9]{20,})""")


def _status_row(check: str, status: str, detail: str) -> dict[str, str]:
    return {"check": check, "status": status, "detail": detail}


def _find_junk(root: Path) -> list[str]:
    found: list[str] = []
    if not root.is_dir():
        return found
    for dirpath, dirs, files in os.walk(root):
        for d in list(dirs):
            if d in JUNK_DIRS:
                found.append((Path(dirpath) / d).relative_to(root).as_posix())
                dirs.remove(d)
        for f in files:
            if f in JUNK_FILES or f.startswith("._"):
                found.append((Path(dirpath) / f).relative_to(root).as_posix())
    return sorted(found)


def _installed_version(pkg: str) -> str | None:
    try:
        return importlib.metadata.version(pkg)
    except importlib.metadata.PackageNotFoundError:
        return None


def _check_docker() -> tuple[bool, str]:
    if not shutil.which("docker"):
        return False, "Chưa cài Docker trên máy hiện tại (cần Linux x86_64 hoặc Windows WSL + Docker để chạy task thật)"
    try:
        res = subprocess.run(["docker", "info"], capture_output=True, text=True, timeout=10)
        if res.returncode == 0:
            return True, "Docker daemon đang chạy"
        return False, f"Docker đã cài nhưng không kết nối được daemon (exit={res.returncode})"
    except Exception as exc:
        return False, f"Không gọi được Docker: {exc}"


def _parse_env_keys_safely(env_file: Path) -> tuple[set[str], list[str], str]:
    """Read only key names, base_url, and model list from .env.team — NEVER exposes API key value."""
    present: set[str] = set()
    models: list[str] = []
    base_url = ""
    for line in env_file.read_text(encoding="utf-8-sig").splitlines():
        stripped = re.sub(r"^export\s+", "", line.strip())
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        k, _, v = stripped.partition("=")
        k = k.strip()
        v = v.strip().strip("'\"")
        if v:
            present.add(k)
        if k == "VNPTAI_MODELS" and v:
            models = [m.strip() for m in v.split(",") if m.strip()]
        elif k == "VNPTAI_BASE_URL" and v:
            base_url = v
    return present, models, base_url


def _scan_harness_static(harness_dir: Path) -> list[str]:
    """Static compliance scan on team_harness runtime files (excludes tests/ and qa/)."""
    violations: list[str] = []
    if not harness_dir.is_dir():
        return ["Không tìm thấy thư mục kit/team_harness"]
    for py_file in sorted(harness_dir.rglob("*.py")):
        rel = py_file.relative_to(harness_dir).as_posix()
        if rel.startswith(("tests/", "qa/")):
            continue
        src = py_file.read_text(encoding="utf-8")
        if _SYNC_OPENAI_RE.search(src):
            violations.append(f"{rel}: phát hiện dùng OpenAI đồng bộ (bắt buộc dùng AsyncOpenAI)")
        if _DOCKER_CMD_RE.search(src):
            violations.append(f"{rel}: phát hiện gọi trực tiếp CLI docker (vi phạm quy định Harbor)")
        if _SECRET_LITERAL_RE.search(src):
            violations.append(f"{rel}: nghi ngờ ghi cứng API key trong mã nguồn")
    return violations


def _check_git_hygiene(repo_root: Path) -> list[dict[str, str]]:
    rows: list[dict[str, str]] = []
    gitignore = repo_root / ".gitignore"
    if gitignore.is_file():
        gi_text = gitignore.read_text(encoding="utf-8")
        required_patterns = (".env.team", "api-keys.json", "kit/jobs/", "batch_*.zip")
        missing = [p for p in required_patterns if p not in gi_text]
        if missing:
            rows.append(_status_row("gitignore", "WARN", f"Thiếu mẫu bỏ qua trong .gitignore: {', '.join(missing)}"))
        else:
            rows.append(_status_row("gitignore", "OK", "Đã chặn commit .env.team, api-keys.json, kit/jobs/, batch_*.zip"))
    else:
        rows.append(_status_row("gitignore", "WARN", "Không tìm thấy tệp .gitignore ở gốc repo"))

    if (repo_root / ".git").exists() and shutil.which("git"):
        try:
            ls = subprocess.run(
                ["git", "-C", str(repo_root), "ls-files"],
                capture_output=True,
                text=True,
                timeout=10,
            )
            if ls.returncode == 0:
                tracked = set(ls.stdout.splitlines())
                leaked = [f for f in tracked if f.endswith((".env.team", "api-keys.json")) or Path(f).name == ".env"]
                if leaked:
                    rows.append(_status_row("git_secrets", "FAIL", f"CẢNH BÁO BẢO MẬT: tệp bí mật đang bị track trên Git: {leaked}"))
                else:
                    rows.append(_status_row("git_secrets", "OK", "Không có tệp .env.team hoặc api-keys.json bị track trên Git"))

            diff = subprocess.run(
                ["git", "-C", str(repo_root), "status", "--porcelain", "--", "kit/track2.json", "kit/CHECKSUMS.json", "kit/RELEASE", "kit/IMAGES.txt", "kit/tasks"],
                capture_output=True,
                text=True,
                timeout=10,
            )
            if diff.returncode == 0:
                changed_protected = [line.strip() for line in diff.stdout.splitlines() if line.strip()]
                if changed_protected:
                    rows.append(_status_row("kit_protected_git", "FAIL", f"Tệp BTC bảo vệ bị thay đổi: {changed_protected[:5]}"))
                else:
                    rows.append(_status_row("kit_protected_git", "OK", "track2.json, CHECKSUMS.json, RELEASE, IMAGES.txt và kit/tasks/ còn nguyên vẹn theo Git"))
        except Exception as exc:
            rows.append(_status_row("git_check", "WARN", f"Không kiểm tra được trạng thái Git: {exc}"))
    return rows


def audit_repository(kit_dir: Path, repo_root: Path | None = None) -> dict[str, Any]:
    """Run complete Role 4 QA & compliance audit on kit, tasks, harness, and host environment."""
    kit = Path(kit_dir).resolve()
    root = Path(repo_root).resolve() if repo_root else kit.parent
    rows: list[dict[str, str]] = []

    # 1. Core kit metadata files
    track2_json = kit / "track2.json"
    if track2_json.is_file():
        try:
            cfg = json.loads(track2_json.read_text(encoding="utf-8"))
            ok = cfg.get("api_format") == EXPECTED_API_FORMAT and cfg.get("environment") == EXPECTED_ENVIRONMENT
            rows.append(
                _status_row(
                    "track2.json",
                    "OK" if ok else "FAIL",
                    f"api_format={cfg.get('api_format')}, environment={cfg.get('environment')}",
                )
            )
        except Exception as exc:
            rows.append(_status_row("track2.json", "FAIL", f"Không đọc được track2.json: {exc}"))
    else:
        rows.append(_status_row("track2.json", "FAIL", f"Thiếu {track2_json}"))

    for meta in ("RELEASE", "IMAGES.txt"):
        p = kit / meta
        if p.is_file() and p.read_text(encoding="utf-8").strip():
            lines = [ln.strip() for ln in p.read_text(encoding="utf-8").splitlines() if ln.strip()]
            rows.append(_status_row(meta, "OK", f"{lines[0]}" if meta == "RELEASE" else f"{len(lines)} base images"))
        else:
            rows.append(_status_row(meta, "FAIL", f"Thiếu hoặc rỗng: {p}"))

    # 2. Checksums & tasks directory integrity
    checksums_path = kit / "CHECKSUMS.json"
    checksums_data: dict[str, dict[str, str]] | None = None
    if checksums_path.is_file():
        try:
            checksums_data = json.loads(checksums_path.read_text(encoding="utf-8"))
            ex_cnt = len(checksums_data.get("examples", {}))
            pub_cnt = len(checksums_data.get("public", {}))
            rows.append(_status_row("CHECKSUMS.json", "OK", f"examples={ex_cnt}, public={pub_cnt}"))
        except Exception as exc:
            rows.append(_status_row("CHECKSUMS.json", "FAIL", f"Lỗi JSON: {exc}"))
    else:
        rows.append(_status_row("CHECKSUMS.json", "FAIL", f"Thiếu {checksums_path}"))

    junk = _find_junk(kit / "tasks")
    if junk:
        rows.append(_status_row("tasks_junk", "WARN", f"Phát hiện {len(junk)} file rác trong kit/tasks/ (vd: {junk[0]})"))
    else:
        rows.append(_status_row("tasks_junk", "OK", "Không có file rác (.DS_Store/Thumbs.db/__pycache__) trong kit/tasks/"))

    if checksums_data is not None:
        has_dirhash = _installed_version("dirhash") is not None
        for split in ("examples", "public"):
            split_dir = kit / "tasks" / split
            expected = checksums_data.get(split, {})
            present = {p.name: p for p in split_dir.iterdir() if p.is_dir()} if split_dir.is_dir() else {}
            missing = sorted(expected.keys() - present.keys())
            extra = sorted(present.keys() - expected.keys())
            if missing or extra:
                rows.append(
                    _status_row(
                        f"tasks/{split}",
                        "FAIL",
                        f"Thiếu {len(missing)} task, thừa {len(extra)} task so với CHECKSUMS.json",
                    )
                )
            elif has_dirhash:
                from dirhash import dirhash

                changed = [
                    name for name in sorted(expected)
                    if dirhash(present[name], "sha256") != expected[name]
                ]
                if changed:
                    rows.append(
                        _status_row(
                            f"tasks/{split}",
                            "FAIL",
                            f"{len(changed)} task sai SHA-256 checksum: {changed[:3]}",
                        )
                    )
                else:
                    rows.append(
                        _status_row(
                            f"tasks/{split}",
                            "OK",
                            f"Đủ {len(expected)}/{len(expected)} task, khớp 100% SHA-256 dirhash",
                        )
                    )
            else:
                rows.append(
                    _status_row(
                        f"tasks/{split}",
                        "OK",
                        f"Đủ {len(expected)}/{len(expected)} thư mục task (cài harbor/dirhash để đối chiếu sâu SHA-256)",
                    )
                )

    # 3. Git & secret hygiene
    rows.extend(_check_git_hygiene(root))

    # 4. .env.team readiness (masked — NEVER prints API key)
    env_file = kit / ".env.team"
    if env_file.is_file():
        present_keys, models, base_url = _parse_env_keys_safely(env_file)
        missing_keys = [k for k in REQUIRED_ENV_KEYS if k not in present_keys]
        if missing_keys:
            rows.append(_status_row(".env.team", "FAIL", f"Thiếu biến trong kit/.env.team: {', '.join(missing_keys)}"))
        else:
            rows.append(
                _status_row(
                    ".env.team",
                    "OK",
                    f"Đủ 3 biến bắt buộc | gateway={base_url} | models={len(models)} ({', '.join(models)})",
                )
            )
    else:
        rows.append(
            _status_row(
                ".env.team",
                "WARN",
                "Chưa tạo kit/.env.team (bắt buộc trước khi chạy track2 doctor và track2 run trên Linux/WSL)",
            )
        )

    # 5. Static compliance & Harbor contract of team_harness
    violations = _scan_harness_static(kit / "team_harness")
    if violations:
        rows.append(_status_row("harness_static", "FAIL", "; ".join(violations)))
    else:
        rows.append(_status_row("harness_static", "OK", "Không phát hiện vi phạm AsyncOpenAI / docker / hardcoded key"))

    try:
        if str(kit) not in sys.path:
            sys.path.insert(0, str(kit))
        from team_harness.agent import TeamAgent

        abstract_left = getattr(TeamAgent, "__abstractmethods__", frozenset())
        has_contract = (
            not abstract_left
            and hasattr(TeamAgent, "MODEL_CONNECTION")
            and hasattr(TeamAgent, "capabilities")
            and callable(getattr(TeamAgent, "name", None))
            and callable(getattr(TeamAgent, "version", None))
            and callable(getattr(TeamAgent, "setup", None))
            and callable(getattr(TeamAgent, "run", None))
        )
        rows.append(
            _status_row(
                "harbor_contract",
                "OK" if has_contract else "FAIL",
                "TeamAgent khai báo đủ MODEL_CONNECTION, capabilities, name(), version(), setup(), run()"
                if has_contract
                else f"TeamAgent thiếu hợp đồng BaseAgent của Harbor (abstract còn thiếu: {sorted(abstract_left)})",
            )
        )
    except Exception as exc:
        rows.append(_status_row("harbor_contract", "FAIL", f"Không import được TeamAgent: {exc}"))

    # 6. Host runtime readiness (Linux/WSL, Python, Harbor, Docker, Disk)
    py_ver = f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"
    rows.append(
        _status_row(
            "python",
            "OK" if sys.version_info >= (3, 12) else "FAIL",
            f"Python {py_ver} (yêu cầu >= 3.12)",
        )
    )
    os_name = f"{platform.system()} {platform.machine()}"
    is_linux = platform.system().lower() == "linux"
    rows.append(
        _status_row(
            "os_platform",
            "OK" if is_linux else "WARN",
            f"{os_name}" + ("" if is_linux else " — BTC khuyến nghị chạy Docker/track2 trên Linux x86_64 hoặc Windows WSL"),
        )
    )

    harbor_ver = _installed_version("harbor")
    if harbor_ver == HARBOR_REQUIRED_VERSION:
        rows.append(_status_row("harbor", "OK", f"harbor=={harbor_ver}"))
    else:
        rows.append(
            _status_row(
                "harbor",
                "WARN",
                f"Hiện tại: {harbor_ver or 'chưa cài'} (cần harbor=={HARBOR_REQUIRED_VERSION} trong kit/.venv để chạy track2)",
            )
        )

    docker_ok, docker_msg = _check_docker()
    rows.append(_status_row("docker", "OK" if docker_ok else "WARN", docker_msg))

    free_gb = shutil.disk_usage(kit).free / (1024**3)
    rows.append(
        _status_row(
            "disk_space",
            "OK" if free_gb >= MIN_FREE_GB else "WARN",
            f"Ổ chứa kit còn {free_gb:.1f} GB (yêu cầu >= {MIN_FREE_GB:.0f} GB)",
        )
    )

    fail_count = sum(1 for r in rows if r["status"] == "FAIL")
    warn_count = sum(1 for r in rows if r["status"] == "WARN")
    can_run_live = is_linux and docker_ok and harbor_ver == HARBOR_REQUIRED_VERSION and env_file.is_file()

    return {
        "ok": fail_count == 0,
        "ready_for_live_track2": fail_count == 0 and can_run_live,
        "fail_count": fail_count,
        "warn_count": warn_count,
        "checks": rows,
    }
