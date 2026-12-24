#!/usr/bin/env bash
# Automated Ubuntu 24.04 (WSL2 on D:) bootstrap for VNPT AI Hackathon 2026 Track 2.
# Installs Python 3.12 venv + native Docker Engine (docker-ce, compose, buildx) inside WSL2
# so 100% of Docker images (~10+ GB) live in D:\WSL\Ubuntu-Track2\ext4.vhdx instead of C:.
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

echo "=== [1/4] Cập nhật gói hệ thống & cài Python 3.12 + tiện ích cơ bản ==="
export DEBIAN_FRONTEND=noninteractive
apt-get update -y
apt-get install -y ca-certificates curl gnupg lsb-release git python3 python3-venv python3-pip

echo "=== [2/4] Cài đặt Docker Engine + Compose + Buildx chính thức ==="
if ! command -v docker >/dev/null 2>&1; then
    install -m 0755 -d /etc/apt/keyrings
    curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
    chmod a+r /etc/apt/keyrings/docker.asc
    CODENAME="$(. /etc/os-release && echo "${VERSION_CODENAME}")"
    echo \
      "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/ubuntu ${CODENAME} stable" \
      > /etc/apt/sources.list.d/docker.list
    apt-get update -y
    apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
else
    echo "Docker CLI đã được cài đặt."
fi

echo "=== [3/4] Khởi động Docker daemon trong WSL2 ==="
if ! docker info >/dev/null 2>&1; then
    if command -v systemctl >/dev/null 2>&1 && systemctl is-system-running >/dev/null 2>&1; then
        systemctl enable --now docker
    else
        nohup dockerd >/var/log/dockerd.log 2>&1 &
        for _ in $(seq 1 20); do
            if docker info >/dev/null 2>&1; then
                break
            fi
            sleep 1
        done
    fi
fi
docker --version
docker compose version
docker buildx version

echo "=== [4/4] Cài đặt kit (.venv + harbor==0.27.0 + track2) và chạy track2 doctor ==="
bash "${REPO_ROOT}/scripts/run_role4_wsl.sh" setup
bash "${REPO_ROOT}/scripts/run_role4_wsl.sh" doctor

echo ""
echo "=================================================================="
echo "HOÀN TẤT CÀI ĐẶT TRÊN WSL2 (Ổ D:)!"
echo "Để chạy thử 6 task mẫu:"
echo "  wsl -d Ubuntu-Track2 -- bash /mnt/d/code/vnpt_ai/scripts/run_role4_wsl.sh examples"
echo "Để chạy chính thức 100 task public:"
echo "  wsl -d Ubuntu-Track2 -- bash /mnt/d/code/vnpt_ai/scripts/run_role4_wsl.sh batch b0005 4"
echo "Để đóng gói nộp bài:"
echo "  wsl -d Ubuntu-Track2 -- bash /mnt/d/code/vnpt_ai/scripts/run_role4_wsl.sh pack b0005"
echo "=================================================================="
