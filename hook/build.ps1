#requires -Version 5.1
<#
build.ps1 - build cs2cnloc.dll (ASCII messages to avoid CP65001/GBK parse issues)
Switches:
  -Collect   : touch out/.collect to enable runtime text collection mode
  -NoMinHookDL : do not auto-download MinHook even if missing (manual)
#>
[CmdletBinding()]
param(
    [switch]$Collect,
    [switch]$NoMinHookDL
)
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $ScriptDir
Write-Host ("[build.ps1] cd: " + $ScriptDir) -ForegroundColor Cyan

# ---------------------------------------------------------------------------
# 1) MinHook (third_party/minhook, downloaded if absent & allowed)
# ---------------------------------------------------------------------------
Write-Host "`n[1/5] MinHook ..." -ForegroundColor Green
$MinHookDir = Join-Path $ScriptDir "third_party\minhook"
$MinHookHeader = Join-Path $MinHookDir "include\MinHook.h"
if (-not (Test-Path $MinHookHeader)) {
    if ($NoMinHookDL) { throw "MinHook not found. Extract to third_party\minhook manually." }
    if (-not (Test-Path (Join-Path $ScriptDir "third_party"))) { mkdir -Force "third_party" | Out-Null }
    Write-Host "   Downloading minhook master.zip ..."
    $zip = Join-Path $ScriptDir "third_party\minhook.zip"
    $ProgressPreference = 'SilentlyContinue'
    try {
        Invoke-WebRequest -Uri 'https://github.com/TsudaKageyu/minhook/archive/refs/heads/master.zip' -OutFile $zip
    } catch {
        throw "MinHook download failed. Please download & extract manually to: $MinHookDir"
    }
    if (Test-Path $MinHookDir) { Remove-Item -Recurse -Force $MinHookDir }
    Expand-Archive -Path $zip -DestinationPath (Join-Path $ScriptDir "third_party") -Force
    Move-Item -Force (Join-Path $ScriptDir "third_party\minhook-master") $MinHookDir
    Write-Host "   extracted."
} else {
    Write-Host "   already present."
}

# ---------------------------------------------------------------------------
# 2) Locate MSVC x64 toolchain & set environment
# ---------------------------------------------------------------------------
Write-Host "`n[2/5] MSVC x64 toolchain ..." -ForegroundColor Green
function Invoke-VCVars {
    param([Parameter(Mandatory)][string]$Bat)
    $lines = & $env:ComSpec /c "`"$Bat`" >nul 2>&1 && set"
    if (-not $lines) { throw "vcvars64.bat failed: $Bat" }
    foreach ($l in $lines) {
        if ($l -match '^(.+?)=(.*)$') { Set-Item -Force -Path ("env:" + $Matches[1]) -Value $Matches[2] }
    }
}

$have_cl = $false
try { $null = Get-Command cl.exe -ErrorAction Stop ; $have_cl = $true } catch {}

$vs = $null
if (-not $have_cl) {
    $vswhere = "${env:ProgramFiles(x86)}\Microsoft Visual Studio\Installer\vswhere.exe"
    if (-not (Test-Path $vswhere)) { $vswhere = "${env:ProgramFiles}\Microsoft Visual Studio\Installer\vswhere.exe" }
    if (-not (Test-Path $vswhere)) { throw "vswhere.exe not found. Install VS 2019/2022 with Desktop C++ workload, or run inside x64 Native Tools Command Prompt." }
    $vs = (& $vswhere -latest -products * -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath | Out-String).Trim()
    if (-not $vs -or -not (Test-Path $vs)) { throw "VS installation with Desktop C++ x64 not found." }
    $vcvars = Join-Path $vs "VC\Auxiliary\Build\vcvars64.bat"
    if (-not (Test-Path $vcvars)) { throw ("vcvars64.bat missing: " + $vcvars) }
    Invoke-VCVars $vcvars
    Write-Host ("   using VS: " + $vs)
} else {
    Write-Host "   cl.exe already in PATH."
}

$cmake = Get-Command cmake -ErrorAction Stop
Write-Host ("   cmake: " + $cmake.Source)
try {
    $ninja = Get-Command ninja -ErrorAction Stop
    Write-Host ("   ninja: " + $ninja.Source)
} catch {
    Write-Warning "ninja.exe not in PATH, trying VS-bundled copies..."
    $candidates = @(
        (Join-Path $vs "Common7\IDE\CommonExtensions\Microsoft\CMake\Ninja\ninja.exe"),
        (Join-Path $vs "MSBuild\Tools\CMake\Ninja\ninja.exe"),
        "${env:ProgramFiles}\Microsoft Visual Studio\Shared\CMake\bin\ninja.exe"
    )
    $found = $candidates | Where-Object { Test-Path $_ } | Select-Object -First 1
    if (-not $found) { throw "ninja.exe not found. Install 'C++ CMake tools' via VS Installer, or add ninja to PATH." }
    $dir = Split-Path -Parent $found
    $env:PATH = $dir + ';' + $env:PATH
    Write-Host ("   ninja (bundled): " + $found)
}

# ---------------------------------------------------------------------------
# 3) CMake configure
# ---------------------------------------------------------------------------
Write-Host "`n[3/5] CMake configure ..." -ForegroundColor Green
$buildDir = Join-Path $ScriptDir "build"
if (-not (Test-Path $buildDir)) { mkdir -Force $buildDir | Out-Null }
$cmakeArgs = @(
    '-S', (Resolve-Path $ScriptDir).Path
    '-B', $buildDir
    '-G', 'Ninja'
    '-DCMAKE_BUILD_TYPE=Release'
)
Write-Host ("   cmake " + ($cmakeArgs -join ' '))
& cmake @cmakeArgs
if ($LASTEXITCODE -ne 0) { throw "cmake configure failed (exit=$LASTEXITCODE)" }

# ---------------------------------------------------------------------------
# 4) CMake build
# ---------------------------------------------------------------------------
Write-Host "`n[4/5] CMake build ..." -ForegroundColor Green
$jobs = [int]$env:NUMBER_OF_PROCESSORS
if ($jobs -lt 1) { $jobs = 2 }
& cmake --build $buildDir --config Release -- -j $jobs
if ($LASTEXITCODE -ne 0) { throw "cmake build failed (exit=$LASTEXITCODE)" }

# ---------------------------------------------------------------------------
# 5) Stage out/ :  DLL  +  translations/*.json  +  translation.json (legacy)  +  .collect flag
# ---------------------------------------------------------------------------
Write-Host "`n[5/5] stage out/ ..." -ForegroundColor Green
$outDir = Join-Path $ScriptDir "out"
if (-not (Test-Path $outDir)) { mkdir -Force $outDir | Out-Null }

$dll = $null
$candidates = @(
    (Join-Path $buildDir "Release\cs2cnloc.dll"),
    (Join-Path $buildDir "cs2cnloc.dll")
)
foreach ($c in $candidates) { if (Test-Path $c) { $dll = $c ; break } }
if (-not $dll) { throw "build succeeded but cs2cnloc.dll not found in build\ tree" }
Copy-Item -Force $dll (Join-Path $outDir "cs2cnloc.dll")
$fi = [System.IO.FileInfo]::new((Join-Path $outDir "cs2cnloc.dll"))
Write-Host ("   cs2cnloc.dll -> out\  size=" + $fi.Length)

$srcT = Join-Path (Split-Path -Parent $ScriptDir) "translations"
$dstT = Join-Path $outDir "translations"
if (Test-Path (Join-Path $srcT "hammer.json")) {
    if (Test-Path $dstT) { Remove-Item -Recurse -Force $dstT }
    Copy-Item -Recurse -Force $srcT $dstT
    $n = (Get-ChildItem $dstT -Filter *.json).Count
    Write-Host ("   translations/ copied: " + $n + " JSON files (hammer / workshop_manager / common ...)")
} else {
    Write-Warning "translations/ source dir absent (run extract_strings.py first or copy runtime_translations/*.json in later)."
    if (-not (Test-Path $dstT)) { mkdir -Force $dstT | Out-Null }
}

$legacyTpl = Join-Path (Split-Path -Parent $ScriptDir) "translation_template.json"
$legacyOut = Join-Path $outDir "translation.json"
if (Test-Path $legacyTpl) {
    $t = Get-Content $legacyTpl -Raw -Encoding UTF8 | ConvertFrom-Json
    $o = [ordered]@{}
    foreach ($p in $t.PSObject.Properties) { $o[$p.Name] = [string]$p.Value.translation }
    [System.IO.File]::WriteAllText($legacyOut, ($o | ConvertTo-Json -Depth 3), [System.Text.UTF8Encoding]::new($false))
    Write-Host "   translation.json (legacy single file) written."
} elseif (-not (Test-Path $legacyOut)) {
    [System.IO.File]::WriteAllText($legacyOut, '{}', [System.Text.UTF8Encoding]::new($false))
    Write-Host "   translation.json (empty) written."
}

$flag = Join-Path $outDir ".collect"
if ($Collect) {
    [System.IO.File]::WriteAllText($flag, '', [System.Text.UTF8Encoding]::new($false))
    Write-Host "   .collect flag CREATED -> collection mode ON."
} else {
    if (Test-Path $flag) { Write-Host "   .collect flag present -> collection mode ON." }
    else                 { Write-Host "   no .collect flag -> collection mode OFF (re-run with -Collect to enable)." }
}

Write-Host "`n============================================================" -ForegroundColor Cyan
Write-Host " BUILD SUCCEEDED" -ForegroundColor Green
Write-Host ("  DLL        : " + (Join-Path $outDir 'cs2cnloc.dll'))
Write-Host ("  per-DLL t  : " + (Join-Path $outDir 'translations\*.json'))
Write-Host ("  legacy t   : " + $legacyOut)
Write-Host ""
Write-Host " Inject options (run admin):"
Write-Host ("   python ..\dll_injector.py --process cs2.exe --dll " + (Join-Path $outDir 'cs2cnloc.dll') + " --wait 60")
Write-Host "   python ..\..\run-mapping\run-mapping.py   (auto-detect & inject after cs2fixes.dll)"
Write-Host "============================================================" -ForegroundColor Cyan
