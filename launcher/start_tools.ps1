<#
.SYNOPSIS
  CS2 Workshop Tools 汉化一键启动脚本（dsh 主分支）

.DESCRIPTION
  整合完整汉化启动流程，可选执行：
    1) [可选] 启动 llama-server（若需翻译/后续翻译）
    2) [可选] FGD 临时汉化（--FGD，apply 中文 FGD，退出时 restore）
    3) [可选] 开启收集模式（--Collect）
    4) 启动 Hammer 并注入 dsh 的 cs2cnloc.dll（launch_hammer.py）
  等待 hammer/cs2 退出后，自动恢复 FGD（restore）并清理收集标记。

.PARAMETER FGD
  启动前对 FGD 文件做临时汉化（备份+替换），退出时恢复原文件。
.PARAMETER Collect
  开启运行时文本收集模式（.collect 标记），收集 Hammer 显示文本。
.PARAMETER Translate
  启动 llama-server 并在后台跑 llm_translate.py 增量翻译（会占显存，勿与 Hammer 同开太久）。
.PARAMETER ServerOnly
  只启动 llama-server，不启动 Hammer（用于先翻译）。
.PARAMETER NoInject
  启动 Hammer 但不注入汉化 DLL。
.PARAMETER NoServer
  不自动启动/管理 llama-server（默认启动 Hammer 时不带 server，避免显存冲突）。

.USAGE
  .\start_tools.ps1                      # 启动 Hammer + 注入（默认）
  .\start_tools.ps1 -FGD                 # 启动前汉化 FGD，退出时恢复
  .\start_tools.ps1 -Collect             # 收集模式
  .\start_tools.ps1 -Translate           # 后台翻译（先启动 server）
  .\start_tools.ps1 -ServerOnly          # 只启动 llama-server
#>
param(
    [switch]$FGD,
    [switch]$Collect,
    [switch]$Translate,
    [switch]$ServerOnly,
    [switch]$NoInject,
    [switch]$NoServer
)
$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

$here = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $here
$python = "python"
# 脚本目录（release 结构里脚本在 ..\scripts）
$scriptsDir = Join-Path $here "..\scripts"
# llama-server / 模型路径（可用环境变量 LLAMA_SERVER / LLAMA_MODEL 覆盖）
$LLAMA = $env:LLAMA_SERVER
if (-not $LLAMA) { $LLAMA = "D:\Translator\llama-cuda13\llama-server.exe" }
$MODEL = $env:LLAMA_MODEL
if (-not $MODEL) { $MODEL = "D:\Translator\Hy-MT2-7B-Q4_K_M.gguf" }
$SERVER_URL = "http://127.0.0.1:8080"

Write-Host ""
Write-Host "==========================================" -ForegroundColor Cyan
Write-Host "  CS2 Workshop Tools 汉化一键启动" -ForegroundColor Cyan
Write-Host "==========================================" -ForegroundColor Cyan

function Test-Server {
    try { (Invoke-WebRequest -Uri "$SERVER_URL/health" -TimeoutSec 3 -UseBasicParsing -ErrorAction Stop).StatusCode -eq 200 }
    catch { $false }
}

# ---------- 1) llama-server ----------
$serverStarted = $false
if ($Translate -or $ServerOnly) {
    if (-not (Test-Server)) {
        Write-Host "[1/4] 启动 llama-server ..." -ForegroundColor Yellow
        Start-Process -FilePath $LLAMA -ArgumentList @("-m",$MODEL,"--host","127.0.0.1","--port","8080","-ngl","99","-c","8192") -WindowStyle Hidden
        Write-Host "  等待就绪..."
        $ready = $false
        for ($i=0; $i -lt 30; $i++) {
            Start-Sleep -Seconds 2
            if (Test-Server) { $ready = $true; break }
        }
        if ($ready) { Write-Host "  llama-server 就绪 @ $SERVER_URL" -ForegroundColor Green }
        else { Write-Host "  [!] llama-server 未在 60s 内就绪" -ForegroundColor Red }
        $serverStarted = $true
    } else {
        Write-Host "[1/4] llama-server 已在运行 @ $SERVER_URL" -ForegroundColor Green
    }
} else {
    Write-Host "[1/4] 跳过 llama-server（-Translate/-ServerOnly 才启动）" -ForegroundColor DarkGray
}

# 仅启动 server 模式
if ($ServerOnly) {
    Write-Host ""
    Write-Host "=== Server 模式：llama-server 已启动/在运行 ===" -ForegroundColor Green
    Write-Host "  后台翻译: python llm_translate.py --batch-size 4 --max-tokens 512"
    Write-Host "  完成后用本脚本 -FGD 启动 Hammer 测试"
    Read-Host "按回车退出（会保留 llama-server 运行）"
    exit 0
}

# 后台翻译
if ($Translate -and (Test-Server)) {
    Write-Host "[2/4] 启动后台翻译 ..." -ForegroundColor Yellow
    Start-Process -FilePath $python -ArgumentList @("$scriptsDir\llm_translate.py","--batch-size","4","--max-tokens","512","--no-backup") -WorkingDirectory (Resolve-Path $here).Path -WindowStyle Hidden
    Write-Host "  后台翻译已启动（勿同时开 Hammer 太久，避免显存冲突）"
    Write-Host "  检查进度: cache\translations_cache.json"
}

# ---------- 2) FGD 临时汉化 ----------
if ($FGD) {
    Write-Host "[3/4] FGD 临时汉化 ..." -ForegroundColor Yellow
    & $python "$scriptsDir\patch_fgd_temp.py" --apply
    if ($LASTEXITCODE -ne 0) {
        Write-Host "  [!] FGD 汉化失败（可能 cs2 在运行），继续启动 Hammer" -ForegroundColor Red
    }
} else {
    Write-Host "[3/4] 跳过 FGD 汉化（-FGD 才开启）" -ForegroundColor DarkGray
}

# ---------- 3) 收集模式 ----------
$collectArg = @()
if ($Collect) { $collectArg += "--collect" }

# ---------- 4) 启动 Hammer + 注入 ----------
Write-Host "[4/4] 启动 Hammer + 注入 ..." -ForegroundColor Yellow
$launchArgs = @("launch_hammer.py", "--launch") + $collectArg
if ($NoInject) { $launchArgs += "--no-inject" }
Write-Host "  命令: $python $($launchArgs -join ' ')"
& $python @launchArgs

Write-Host ""
Write-Host "=== Hammer 已启动。操作完成后关闭 Hammer ... ===" -ForegroundColor Green
Write-Host "等待 cs2/hammer 进程退出（最长 30 分钟）..."

# ---------- 5) 等待 Hammer 退出 ----------
$deadline = (Get-Date).AddMinutes(30)
while ((Get-Date) -lt $deadline) {
    $running = Get-Process cs2,hammer -ErrorAction SilentlyContinue | Where-Object { $_.Responding }
    if (-not $running) {
        Write-Host "  cs2/hammer 已退出" -ForegroundColor Green
        break
    }
    Start-Sleep -Seconds 5
}
if ((Get-Date) -ge $deadline) {
    Write-Host "  [!] 等待超时（30 分钟）。可手动关闭 Hammer 后继续。" -ForegroundColor Red
}

# ---------- 6) 退出清理 ----------
Write-Host ""
Write-Host "=== 退出清理 ===" -ForegroundColor Yellow

# 收集模式：关闭 .collect
if ($Collect) {
    Remove-Item "$here\cn_hook\out\.collect" -Force -ErrorAction SilentlyContinue
    Write-Host "  已关闭收集模式(.collect)"
}

# FGD：恢复原文件
if ($FGD) {
    Write-Host "  恢复 FGD 原文件 ..."
    & $python "$scriptsDir\patch_fgd_temp.py" --restore
}

Write-Host ""
Write-Host "==========================================" -ForegroundColor Cyan
Write-Host "  完成! 退出清理已执行" -ForegroundColor Green
Write-Host "==========================================" -ForegroundColor Cyan
