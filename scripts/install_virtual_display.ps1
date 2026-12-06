﻿﻿param(
    [ValidateSet("install", "enable", "disable", "restart")]
    [string]$Action = "install"
)

$ErrorActionPreference = "Stop"

# 若非管理员，自动弹出标准 Windows UAC 提权窗口
$isAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
    [Security.Principal.WindowsBuiltInRole]::Administrator
)
if (-not $isAdmin) {
    Write-Host "正在请求 Windows 管理员权限以操作虚拟显示器驱动..." -ForegroundColor Cyan
    Start-Process powershell.exe -Verb RunAs -ArgumentList @(
        "-NoProfile",
        "-ExecutionPolicy", "Bypass",
        "-File", "`"$PSCommandPath`"",
        "-Action", $Action
    )
    exit 0
}

$pkgRoot = Get-ChildItem "$env:LOCALAPPDATA\Microsoft\WinGet\Packages" -Filter "VirtualDrivers.Virtual-Display-Driver*" -ErrorAction SilentlyContinue |
    Select-Object -First 1 -ExpandProperty FullName

if (-not $pkgRoot) {
    Write-Host "未找到 VirtualDrivers.Virtual-Display-Driver 包，请先运行: winget install --id VirtualDrivers.Virtual-Display-Driver -e" -ForegroundColor Red
    Read-Host "按回车键退出"
    exit 1
}

$devcon = Join-Path $pkgRoot "Dependencies\devcon.exe"
$infPath = Join-Path $pkgRoot "SignedDrivers\x86\VDD\MttVDD.inf"
$vddControl = Join-Path $pkgRoot "VDD Control.exe"
$customXml = Join-Path (Split-Path -Parent $PSScriptRoot) "docs\vdd_settings.tb710fu.xml"
$targetDir = "C:\VirtualDisplayDriver"
$targetXml = Join-Path $targetDir "vdd_settings.xml"

if (-not (Test-Path $devcon) -or -not (Test-Path $infPath)) {
    Write-Host "驱动文件不完整：$pkgRoot" -ForegroundColor Red
    Read-Host "按回车键退出"
    exit 1
}

if ($Action -eq "install" -or $Action -eq "restart") {
    New-Item -ItemType Directory -Path $targetDir -Force | Out-Null
    if (Test-Path $customXml) {
        Copy-Item -Path $customXml -Destination $targetXml -Force
        Write-Host "[1/3] 已写入 RTX 5070 + TB710FU (16:10) 配置文件 -> $targetXml" -ForegroundColor Green
    }

    $existing = & $devcon status "Root\MttVDD" 2>&1 | Out-String
    if ($existing -match "No matching devices found") {
        Write-Host "[2/3] 正在安装签名虚拟显示驱动 (MttVDD.inf)，屏幕可能会正常闪烁 1~2 秒..." -ForegroundColor Cyan
        & $devcon install $infPath "Root\MttVDD"
        if ($LASTEXITCODE -ne 0) {
            Write-Host "devcon 安装返回退出码 $LASTEXITCODE，正在为你打开 VDD Control 图形界面手动完成安装..." -ForegroundColor Yellow
            if (Test-Path $vddControl) { Start-Process $vddControl }
            Read-Host "按回车键退出"
            exit $LASTEXITCODE
        }
    } else {
        Write-Host "[2/3] 检测到虚拟显示驱动已存在，正在启用并重载最新配置..." -ForegroundColor Cyan
        & $devcon enable "Root\MttVDD" | Out-Null
        & $devcon restart "Root\MttVDD" | Out-Null
    }

    Start-Sleep -Seconds 2
    Write-Host "[3/3] 正在将 Windows 显示模式切换为「扩展」..." -ForegroundColor Cyan
    Start-Process "DisplaySwitch.exe" -ArgumentList "/extend"
    Start-Sleep -Seconds 2
} elseif ($Action -eq "enable") {
    Write-Host "正在启用虚拟扩展副屏..." -ForegroundColor Cyan
    & $devcon enable "Root\MttVDD"
    Start-Sleep -Seconds 1
    Start-Process "DisplaySwitch.exe" -ArgumentList "/extend"
} elseif ($Action -eq "disable") {
    Write-Host "正在停用虚拟扩展副屏并切回仅主屏..." -ForegroundColor Cyan
    & $devcon disable "Root\MttVDD"
    Start-Sleep -Seconds 1
    Start-Process "DisplaySwitch.exe" -ArgumentList "/internal"
}

Write-Host ""
Write-Host "=== 当前系统活动显示器 ===" -ForegroundColor Green
Get-PnpDevice -Class Display -ErrorAction SilentlyContinue |
    Where-Object { $_.FriendlyName -match "Virtual|Mtt|NVIDIA|AMD" } |
    ForEach-Object { Write-Host ("  [{0}] {1}" -f $_.Status, $_.FriendlyName) }

Write-Host ""
Write-Host "完成！请打开 USB Phone Monitor.exe ->「有线副屏」-> 点「刷新显示器」即可看到虚拟扩展副屏。" -ForegroundColor Green
Read-Host "按回车键关闭窗口"
