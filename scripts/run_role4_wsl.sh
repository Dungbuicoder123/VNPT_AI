#!/usr/bin/env bash
# Role 4 – Turnkey QA, Evaluation & Submission Script (Linux x86_64 / Windows WSL)
# Usage:
#   bash scripts/run_role4_wsl.sh setup
#   bash scripts/run_role4_wsl.sh doctor
#   bash scripts/run_role4_wsl.sh examples
#   bash scripts/run_role4_wsl.sh batch b0001 4
#   bash scripts/run_role4_wsl.sh resume b0001
#   bash scripts/run_role4_wsl.sh pack b0001
#   bash scripts/run_role4_wsl.sh report jobs/<job_name>
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
KIT_DIR="${REPO_ROOT}/kit"
# Prefer native Linux ext4 venv (/opt/track2-venv inside WSL2 virtual disk on D:) for 20x faster Python I/O
if [[ "${KIT_DIR}" == /mnt/* ]]; then
    VENV_DIR="${TRACK2_VENV_DIR:-/opt/track2-venv}"
else
    VENV_DIR="${TRACK2_VENV_DIR:-${KIT_DIR}/.venv}"
fi
AGENT_PATH="team_harness.agent:TeamAgent"

activate_venv() {
    if [[ ! -f "${VENV_DIR}/bin/activate" ]]; then
        echo "ERROR: Chưa có ${VENV_DIR}. Hãy chạy: bash scripts/run_role4_wsl.sh setup" >&2
        exit 1
    fi
    # shellcheck disable=SC1091
    source "${VENV_DIR}/bin/activate"
}

cmd_setup() {
    echo "=== [Role 4] 1. Kiểm tra Python >= 3.12 và tạo .venv trong kit/ ==="
    python3 -c 'import sys; assert sys.version_info >= (3, 12), f"Cần Python >= 3.12, hiện có {sys.version}"'
    cd "${KIT_DIR}"
    python3 -m venv "${VENV_DIR}"
    activate_venv
    python -m pip install --upgrade pip
    pip install .
    echo "=== [Role 4] 2. Chạy kiểm tra tuân thủ & unit test offline ==="
    python -m unittest discover -s "${KIT_DIR}/team_harness/tests" -v
    PYTHONPATH="${KIT_DIR}" python -m team_harness.qa audit --kit "${KIT_DIR}"
    if [[ ! -f "${KIT_DIR}/.env.team" ]]; then
        echo ""
        echo "LƯU Ý: Chưa có tệp ${KIT_DIR}/.env.team. Hãy tạo thủ công (KHÔNG commit lên Git):"
        echo "  VNPTAI_API_KEY=<key của đội>"
        echo "  VNPTAI_BASE_URL=https://api.genai.vnpt.vn/llm/v1"
        echo "  VNPTAI_MODELS=vnptai-hackathon-2026/v-swift,vnptai-hackathon-2026/v-flash,vnptai-hackathon-2026/v-pro"
    fi
}

cmd_doctor() {
    cd "${KIT_DIR}"
    activate_venv
    echo "=== [Role 4] Kiểm tra tuân thủ & toàn vẹn kit ==="
    PYTHONPATH="${KIT_DIR}" python -m team_harness.qa audit --kit "${KIT_DIR}"
    echo "=== [Role 4] Chạy track2 doctor (Docker, Harbor, Image, Gateway, Models) ==="
    track2 doctor
}

cmd_examples() {
    cd "${KIT_DIR}"
    activate_venv
    echo "=== [Role 4] 1. Kiểm chứng bộ chấm bằng oracle trên 6 task mẫu ==="
    track2 run -p tasks/examples -a oracle --job-name qa_oracle_examples -n 2
    PYTHONPATH="${KIT_DIR}" python -m team_harness.qa report "${KIT_DIR}/jobs/qa_oracle_examples" --kit "${KIT_DIR}"

    echo "=== [Role 4] 2. Chạy TeamAgent trên 6 task mẫu (d1..d6) ==="
    track2 run -p tasks/examples --agent-import-path "${AGENT_PATH}" --job-name qa_team_examples -n 2
    PYTHONPATH="${KIT_DIR}" python -m team_harness.qa report "${KIT_DIR}/jobs/qa_team_examples" --kit "${KIT_DIR}"
}

cmd_batch() {
    local batch_id="${1:?Cần truyền batch_id (vd: b0001)}"
    local conc="${2:-2}"
    cd "${KIT_DIR}"
    activate_venv
    echo "=== [Role 4] Kiểm tra trước khi chạy batch ${batch_id} ==="
    PYTHONPATH="${KIT_DIR}" python -m team_harness.qa audit --kit "${KIT_DIR}"
    track2 doctor
    echo "=== [Role 4] Chạy batch chính thức 100 task public (${batch_id}, -n ${conc}) ==="
    track2 batch run --batch-id "${batch_id}" --agent-import-path "${AGENT_PATH}" -n "${conc}"
    PYTHONPATH="${KIT_DIR}" python -m team_harness.qa report "${KIT_DIR}/jobs/${batch_id}" --kit "${KIT_DIR}"
}

cmd_resume() {
    local batch_id="${1:?Cần truyền batch_id để resume (vd: b0001)}"
    cd "${KIT_DIR}"
    activate_venv
    echo "=== [Role 4] Tiếp tục batch ${batch_id} ==="
    track2 batch resume "${batch_id}"
    PYTHONPATH="${KIT_DIR}" python -m team_harness.qa report "${KIT_DIR}/jobs/${batch_id}" --kit "${KIT_DIR}"
}

cmd_pack() {
    local batch_id="${1:?Cần truyền batch_id để đóng gói (vd: b0001)}"
    cd "${KIT_DIR}"
    activate_venv
    echo "=== [Role 4] Preflight kiểm tra điều kiện nộp bài (<=200MB, không lộ key, khớp checksum) ==="
    PYTHONPATH="${KIT_DIR}" python -m team_harness.qa preflight "${batch_id}" --kit "${KIT_DIR}"
    echo "=== [Role 4] Đóng gói nộp bài: track2 submit pack ${batch_id} ==="
    track2 submit pack "${batch_id}"
}

cmd_report() {
    local target="${1:?Cần truyền đường dẫn thư mục job (vd: jobs/b0001)}"
    cd "${KIT_DIR}"
    activate_venv
    PYTHONPATH="${KIT_DIR}" python -m team_harness.qa report "${target}" --kit "${KIT_DIR}"
}

case "${1:-}" in
    setup)    cmd_setup ;;
    doctor)   cmd_doctor ;;
    examples) cmd_examples ;;
    batch)    shift; cmd_batch "$@" ;;
    resume)   shift; cmd_resume "$@" ;;
    pack)     shift; cmd_pack "$@" ;;
    report)   shift; cmd_report "$@" ;;
    *)
        echo "Cách dùng: bash scripts/run_role4_wsl.sh <setup|doctor|examples|batch|resume|pack|report> [args]" >&2
        exit 1
        ;;
esac
