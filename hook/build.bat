@echo off
REM =====================================================================
REM build.bat -- build the CS2 localization DLL (CS2 Workshop Tools)
REM   1. ensure MinHook source is present
REM   2. locate MSVC x64 toolchain via vswhere
REM   3. run cmake configure + build
REM   4. copy DLL + per-DLL translation tables into out\
REM NOTE: keep this file ASCII-only so cmd.exe (GBK codepage) parses it.
REM =====================================================================
setlocal enableextensions enabledelayedexpansion
set "SCRIPT_DIR=%~dp0"
cd /d "%SCRIPT_DIR%"

echo [1/4] prepare MinHook ...
set "MINHOOK=%SCRIPT_DIR%third_party\minhook"
if not exist "%MINHOOK%\include\MinHook.h" (
    if not exist "third_party" mkdir third_party
    echo      download MinHook ...
    powershell -NoProfile -Command ^
      "$ProgressPreference='SilentlyContinue';" ^
      "Invoke-WebRequest -Uri 'https://github.com/TsudaKageyu/minhook/archive/refs/heads/master.zip' -OutFile 'third_party\minhook.zip';" ^
      "if (Test-Path 'third_party\minhook') { Remove-Item -Recurse -Force 'third_party\minhook' };" ^
      "Expand-Archive -Force 'third_party\minhook.zip' 'third_party\';" ^
      "Move-Item -Force 'third_party\minhook-master' 'third_party\minhook';"
    if errorlevel 1 (
        echo [!] MinHook download failed. extract manually to third_party\minhook
        exit /b 1
    )
) else (
    echo      already present, skip
)

echo [2/4] locate MSVC x64 toolchain ...
where cl.exe >nul 2>&1
if errorlevel 1 (
    set "VSW=%ProgramFiles(x86)%\Microsoft Visual Studio\Installer\vswhere.exe"
    if not exist "!VSW!" set "VSW=%ProgramFiles%\Microsoft Visual Studio\Installer\vswhere.exe"
    if not exist "!VSW!" (
        echo [!] vswhere not found. install VS2019/2022 C++ workload, or run in x64 Native Tools prompt.
        exit /b 2
    )
    for /f "usebackq delims=" %%i in (`"!VSW!" -latest -products * -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath`) do set "VS=%%i"
    if not exist "!VS!" (
        echo [!] no compatible VS installation found
        exit /b 2
    )
    set "VCVARS=!VS!\VC\Auxiliary\Build\vcvars64.bat"
    if not exist "!VCVARS!" (
        echo [!] vcvars64.bat missing: !VCVARS!
        exit /b 2
    )
    call "!VCVARS!" >nul
    echo      using VS: !VS!
) else (
    echo      cl.exe available in current env
)

echo [3/4] cmake configure + build ...
if not exist build mkdir build
pushd build
cmake -G Ninja .. || goto :err
cmake --build . --config Release || goto :err
popd

echo [4/4] copy DLL + per-DLL translation tables ...
if not exist out mkdir out
copy /y "build\Release\cs2cnloc.dll" out\ >nul 2>&1
copy /y "build\cs2cnloc.dll" out\ >nul 2>&1

REM Use the packed runtime tables (collect_and_trans\out) so FGD tables are included.
set "PACKED=..\..\collect_and_trans\out"
if exist "%PACKED%\*.json" (
    if exist "out\translations" rmdir /s /q "out\translations"
    xcopy /e /i /y "%PACKED%\*.json" "out\translations\" >nul
    echo      copied packed runtime tables (incl. *_fgd.json) to out\translations\
) else (
    if exist "..\translations\hammer.json" (
        if exist "out\translations" rmdir /s /q "out\translations"
        xcopy /e /i /y "..\translations" "out\translations\" >nul
        echo      copied per-DLL tables to out\translations\
    ) else (
        echo      note: run pack_translations.py first to generate out\*.json
        if not exist "out\translations" mkdir "out\translations"
    )
)

REM legacy single-file fallback: use python (allows duplicate keys, last wins)
if exist "..\translation_template.json" (
    python -c "import json,sys; d={}; [d.setdefault(k, v.get('translation','') if isinstance(v,dict) else v) for k,v in json.load(open(r'..\translation_template.json',encoding='utf-8')).items()]; json.dump(d, open(r'out\translation.json','w',encoding='utf-8'), ensure_ascii=False)" 2>nul
    if errorlevel 1 (
        if not exist "out\translation.json" echo {} > out\translation.json
    )
    echo      generated out\translation.json (legacy single-file fallback)
) else (
    if not exist "out\translation.json" echo {} > out\translation.json
)

echo done. build output in %SCRIPT_DIR%out\
exit /b 0

:err
echo [!] build failed
exit /b %ERRORLEVEL%