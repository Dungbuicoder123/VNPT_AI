<#
.SYNOPSIS
    Cài đặt tự động WSL 2 + Ubuntu 24.04 + Docker Engine sang thẳng ổ D: (không làm đầy ổ C:).
    Chạy lệnh:
        powershell -ExecutionPolicy Bypass -File .\scripts\install_wsl_on_d.ps1
#>
$ErrorActionPreference = "Stop"

# 1. Tự động xin quyền Administrator (UAC) nếu đang chạy ở cửa sổ thường
$isAdmin = ([Security.Principal.WindowsPrincipal] [Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
    [Security.Principal.WindowsBuiltInRole]::Administrator
)
if (-not $isAdmin) {
    Write-Host "Đang mở cửa sổ PowerShell với quyền Administrator (hãy bấm Yes ở hộp thoại UAC)..." -ForegroundColor Cyan
    $scriptPath = $MyInvocation.MyCommand.Definition
    Start-Process powershell.exe -Verb RunAs -ArgumentList "-NoExit -ExecutionPolicy Bypass -File `"$scriptPath`""
    exit 0
}

Write-Host "=== [VNPT AI Track 2] Cài đặt WSL 2 + Ubuntu 24.04 + Docker trên ổ D: ===" -ForegroundColor Green

# 2. Kiểm tra và bật 2 tính năng Windows cần thiết cho WSL 2
$wslFeat = Get-WindowsOptionalFeature -Online -FeatureName Microsoft-Windows-Subsystem-Linux
$vmpFeat = Get-WindowsOptionalFeature -Online -FeatureName VirtualMachinePlatform

$needReboot = $false
if ($wslFeat.State -ne "Enabled") {
    Write-Host "Đang bật Microsoft-Windows-Subsystem-Linux..." -ForegroundColor Yellow
    dism.exe /online /enable-feature /featurename:Microsoft-Windows-Subsystem-Linux /all /norestart | Out-Host
    $needReboot = $true
}
if ($vmpFeat.State -ne "Enabled") {
    Write-Host "Đang bật VirtualMachinePlatform..." -ForegroundColor Yellow
    dism.exe /online /enable-feature /featurename:VirtualMachinePlatform /all /norestart | Out-Host
    $needReboot = $true
}

if ($needReboot) {
    Write-Host ""
    Write-Host "======================================================================" -ForegroundColor Yellow
    Write-Host "ĐÃ BẬT XONG TÍNH NĂNG WSL 2 CỦA WINDOWS!" -ForegroundColor Green
    Write-Host "BƯỚC TIẾP THEO: Hãy KHỞI ĐỘNG LẠI MÁY (Restart Windows) 1 lần," -ForegroundColor Yellow
    Write-Host "sau đó chạy lại đúng lệnh này để tự động tải Ubuntu & Docker vào ổ D::" -ForegroundColor Yellow
    Write-Host "  powershell -ExecutionPolicy Bypass -File D:\code\vnpt_ai\scripts\install_wsl_on_d.ps1" -ForegroundColor Cyan
    Write-Host "======================================================================" -ForegroundColor Yellow
    exit 0
}

# 3. Cập nhật nhân WSL 2 và đặt mặc định WSL 2
Write-Host "Đang cập nhật nhân WSL 2..." -ForegroundColor Cyan
try {
    wsl.exe --update --web-download
} catch {
    wsl.exe --update
}
wsl.exe --set-default-version 2

# 4. Tạo thư mục lưu trữ trên ổ D: (tránh dùng ổ C:)
$wslRoot = "D:\WSL"
$installerDir = Join-Path $wslRoot "installers"
$distroDir = Join-Path $wslRoot "Ubuntu-Track2"
$rootfsPath = Join-Path $installerDir "ubuntu-noble-wsl-amd64-24.04lts.rootfs.tar.gz"
$rootfsUrl = "https://cloud-images.ubuntu.com/wsl/releases/24.04/current/ubuntu-noble-wsl-amd64-24.04lts.rootfs.tar.gz"
$distroName = "Ubuntu-Track2"

New-Item -ItemType Directory -Force -Path $installerDir | Out-Null

# Kiểm tra distro đã được import chưa
$existing = (wsl.exe --list --quiet 2>$null) -replace "\0", "" | ForEach-Object { $_.Trim() } | Where-Object { $_ -ne "" }
if ($existing -notcontains $distroName) {
    New-Item -ItemType Directory -Force -Path $distroDir | Out-Null
    if (-not (Test-Path $rootfsPath)) {
        Write-Host "Đang tải Ubuntu 24.04 LTS rootfs (~356 MB) thẳng về $rootfsPath ..." -ForegroundColor Cyan
        curl.exe -L --fail --retry 3 -o $rootfsPath $rootfsUrl
    }
    Write-Host "Đang import $distroName vào $distroDir (toàn bộ đĩa ảo nằm trên ổ D:)..." -ForegroundColor Cyan
    wsl.exe --import $distroName $distroDir $rootfsPath --version 2
} else {
    Write-Host "Distro $distroName đã tồn tại trên máy." -ForegroundColor Green
}

# 5. Bật systemd trong /etc/wsl.conf để Docker Engine chạy mượt không cần Docker Desktop trên ổ C:
Write-Host "Đang cấu hình systemd cho $distroName ..." -ForegroundColor Cyan
wsl.exe -d $distroName -u root -- bash -c "printf '[boot]\nsystemd=true\n' > /etc/wsl.conf"
wsl.exe --terminate $distroName
Start-Sleep -Seconds 2

# 6. Chạy script cài Docker Engine + Python 3.12 venv + Harbor 0.27.0 + track2 doctor
Write-Host "Đang cài đặt Docker Engine, Harbor 0.27.0, track2 và kéo 5 image nền vào ổ D:..." -ForegroundColor Cyan
wsl.exe -d $distroName -u root -- bash -c "sed -i 's/\r$//' /mnt/d/code/vnpt_ai/scripts/*.sh && bash /mnt/d/code/vnpt_ai/scripts/setup_ubuntu_docker.sh"

Write-Host "HOÀN TẤT TOÀN BỘ CÀI ĐẶT!" -ForegroundColor Green
