#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
launch_tools_fix.py —— 带 fix(metamod/cs2fixes) 插件的 CS2 工具启动 + 汉化注入
================================================================================

基于 run-mapping.py 改造的独立自包含版本：
  1) 修改 gameinfo.gi 注入 `Game csgo/addons/metamod`，让 CS2 Workshop Tools
     加载 Metamod → cs2fixes 修复插件（工具所需的 source 修复）。
  2) 启动 CS2 tools（csgocfg.exe -insecure）。
  3) 等 cs2fixes.dll 加载（工具完全就绪标志）。
  4) 注入汉化 DLL（release 的 hook/out/cs2cnloc.dll）并加载翻译表。
  5) 退出后恢复原始 gameinfo.gi（不改坏 CS2 文件）。

不依赖 run-mapping/common，全部路径由 config.py 提供，注入复用 scripts/dll_injector。

用法：
  python launch_tools_fix.py                  # 完整流程（改gameinfo→启动→等fix→注入→恢复）
  python launch_tools_fix.py --no-inject      # 只启动 tools + fix，不注入汉化
  python launch_tools_fix.py --dry-run        # 只验证路径/配置，不实际修改/启动
  python launch_tools_fix.py --dll <路径>     # 指定汉化 DLL

注意：需要管理员权限（注入 + 可能修改 gameinfo）。gameinfo 用临时文件+symlink，
      异常退出也会尝试恢复。务必先关闭已运行的 cs2。
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

# 项目根 config + scripts/dll_injector
_HERE = Path(__file__).resolve().parent
_PROJ = _HERE.parent
for _p in (_PROJ / "scripts", _PROJ):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import config  # noqa: E402
import dll_injector  # noqa: E402

# ---------------------------------------------------------------------------
# 配置（可命令行覆盖）
# ---------------------------------------------------------------------------
CS2_ROOT = config.DEFAULT_CS2_ROOT
CNLOC_DLL = _PROJ / "hook" / "out" / "cs2cnloc.dll"
FIX_DLL_NAME = "cs2fixes.dll"
STEAM_APPID_TXT = Path(__file__).parent / "steam_appid.txt"


def locate_translations(dll_dir: Path) -> Path:
    """汉化 DLL 同目录的 translations/；没有则用项目 out/。"""
    t = dll_dir / "translations"
    if t.is_dir():
        return t
    return _PROJ / "out"


def modify_gameinfo(csgo_gi: Path, csgo_core_gi: Path) -> bool:
    """
    在 gameinfo.gi 注入 `csgo/addons/metamod`，让 tools 加载 Metamod/cs2fixes。
    返回 True 表示 csgo_gi 被修改（csgo_core 移除 CustomNavBuild）。
    """
    # 1) csgo/gameinfo.gi：插入 metamod
    target = "\t\t\tGame\tcsgo\n"
    insert = "\t\t\tGame\tcsgo/addons/metamod\n"
    modified_any = False
    lines = csgo_gi.read_text(encoding="utf-8", errors="replace").splitlines(keepends=True)
    out = []
    for line in lines:
        if line == target:
            out.append(insert)
            modified_any = True
        out.append(line)
    if modified_any:
        csgo_gi.write_text("".join(out), encoding="utf-8")

    # 2) csgo_core/gameinfo.gi：移除 CustomNavBuild 块
    lines = csgo_core_gi.read_text(encoding="utf-8", errors="replace").splitlines(keepends=True)
    out = []
    skip = 0
    for line in lines:
        if "CustomNavBuild" in line:
            skip = 5
        if skip > 0:
            skip -= 1
        else:
            out.append(line)
    csgo_core_gi.write_text("".join(out), encoding="utf-8")
    return modified_any


def setup_gameinfo() -> tuple[Path, Path, Path, Path, Path, Path] | None:
    """
    备份原 gameinfo → 建临时 → symlink 到原位置 → 修改。
    返回 (gameinfo, core, backup, core_backup, temp, core_temp)；失败返回 None。
    """
    csgo = CS2_ROOT / "game" / "csgo"
    csgo_core = CS2_ROOT / "game" / "csgo_core"
    gi = csgo / "gameinfo.gi"
    core_gi = csgo_core / "gameinfo.gi"
    bak = csgo / "gameinfo_original.gi"
    core_bak = csgo_core / "gameinfo_original.gi"
    temp = csgo / "gameinfo_temp.gi"
    core_temp = csgo_core / "gameinfo_temp.gi"

    for p in (gi, core_gi):
        if not p.exists():
            print(f"[!] 缺少 {p}")
            return None
    # 清理旧的备份/临时
    for p in (bak, core_bak, temp, core_temp, gi, core_gi):
        if p.is_symlink():
            p.unlink()
    # 备份原文件（move 到 backup）
    shutil.move(str(gi), str(bak))
    shutil.move(str(core_gi), str(core_bak))
    shutil.copyfile(bak, temp)
    shutil.copyfile(core_bak, core_temp)
    # symlink 临时 → 原位置（避免 cs2 锁定原文件）；失败则 copy
    for src, dst in ((temp, gi), (core_temp, core_gi)):
        try:
            os.symlink(str(src), str(dst), target_is_directory=False)
        except (OSError, NotImplementedError):
            shutil.copyfile(str(src), str(dst))
    modify_gameinfo(gi, core_gi)
    return (gi, core_gi, bak, core_bak, temp, core_temp)


def restore_gameinfo(gi: Path, core_gi: Path, bak: Path, core_bak: Path,
                     temp: Path, core_temp: Path) -> None:
    """恢复原 gameinfo，清理临时/备份。"""
    try:
        for p in (gi, core_gi):
            if p.exists() or p.is_symlink():
                try:
                    if p.is_symlink():
                        p.unlink()
                    else:
                        p.unlink()
                except OSError:
                    pass
        if bak.exists():
            shutil.move(str(bak), str(gi))
        if core_bak.exists():
            shutil.move(str(core_bak), str(core_gi))
        for p in (temp, core_temp):
            if p.exists():
                p.unlink()
    except Exception as e:
        print(f"[!] 恢复 gameinfo 失败：{e}")


def launch_tools() -> bool:
    """启动 CS2 Workshop Tools（csgocfg.exe -insecure -gpuraytracing）。"""
    csgocfg = CS2_ROOT / "game" / "bin" / "win64" / "csgocfg.exe"
    if not csgocfg.exists():
        print(f"[!] 找不到 {csgocfg}（请检查 config.DEFAULT_CS2_ROOT）")
        return False
    print(f"[tools] 启动 {csgocfg}")
    subprocess.Popen(
        [str(csgocfg), "-insecure", "-gpuraytracing"],
        cwd=str(csgocfg.parent),
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
        creationflags=subprocess.CREATE_NEW_PROCESS_GROUP,
    )
    # 等 cs2.exe 出现
    deadline = time.time() + 10
    while time.time() < deadline:
        if dll_injector.find_pid_by_name("cs2.exe"):
            return True
        time.sleep(0.3)
    print("[!] cs2.exe 未在 10s 内启动")
    return False


def fgd_patch(action: str) -> bool:
    """临时替换/恢复 FGD 文件汉化（子进程调用 scripts/patch_fgd_temp.py）。

    action: "apply" 备份并替换为中文 FGD；"restore" 用 .orig 恢复。
    返回 True 表示命令执行成功（exit 0）；失败返回 False 但不抛异常。
    """
    script = _PROJ / "scripts" / "patch_fgd_temp.py"
    if not script.exists():
        print(f"[fgd] 找不到 {script}，跳过 FGD 汉化")
        return False
    flag = "--apply" if action == "apply" else "--restore"
    print(f"[fgd] {'应用中文 FGD（备份原文件并替换）...' if action == 'apply' else '恢复原始 FGD...'}")
    cmd = [sys.executable, str(script), flag,
           "--game", str(CS2_ROOT / "game"),
           "--trans", str(locate_translations(CNLOC_DLL.parent))]
    try:
        rc = subprocess.call(cmd)
        if rc != 0:
            print(f"[fgd] {'-'} patch_fgd_temp {action} 退出码 {rc}")
        return rc == 0
    except KeyboardInterrupt:
        print("\n[fgd] 被中断")
        return False
    except Exception as e:
        print(f"[fgd] 调用失败：{e}")
        return False


def wait_fix_loaded(timeout=60) -> bool:
    """等 cs2fixes.dll 加载（工具就绪标志）。"""
    print(f"[fix] 等待 {FIX_DLL_NAME} 加载...")
    deadline = time.time() + timeout
    while time.time() < deadline:
        pid = dll_injector.find_pid_by_name("cs2.exe")
        if pid and dll_injector.is_dll_loaded(pid, FIX_DLL_NAME):
            print(f"[fix] {FIX_DLL_NAME} 已加载 (PID {pid})")
            return True
        time.sleep(0.5)
    print(f"[fix] {timeout}s 内未检测到 {FIX_DLL_NAME}（可能无需此插件）")
    return False


def inject_cnloc(dll: Path) -> bool:
    """注入汉化 DLL。"""
    if not dll.exists():
        print(f"[cn_loc] 未编译汉化 DLL：{dll}")
        return False
    pid = dll_injector.find_pid_by_name("cs2.exe")
    if pid is None:
        print("[cn_loc] 找不到 cs2.exe")
        return False
    if dll_injector.is_dll_loaded(pid, dll.name):
        print("[cn_loc] 汉化 DLL 已加载，跳过")
        return True
    print(f"[cn_loc] 注入 {dll.name} (PID {pid}) ...")
    ok = dll_injector.inject_dll(pid, str(dll))
    print("[cn_loc] ✓ 汉化注入成功" if ok else "[cn_loc] ✗ 注入失败（需管理员）")
    return ok


def main() -> int:
    import argparse
    ap = argparse.ArgumentParser(description="带 fix(metamod/cs2fixes) 的 CS2 工具启动 + 汉化注入")
    ap.add_argument("--dll", type=Path, default=CNLOC_DLL, help="汉化 DLL 路径")
    ap.add_argument("--no-inject", action="store_true", help="只启动 tools+fix，不注入汉化")
    ap.add_argument("--no-fgd", action="store_true",
                    help="不临时替换 FGD（默认启动前 apply、退出后 restore）")
    ap.add_argument("--dry-run", action="store_true", help="只验证配置，不修改/启动")
    args = ap.parse_args()

    cnloc_dll = args.dll if args.dll.exists() else CNLOC_DLL

    if args.dry_run:
        print("=== DRY-RUN ===")
        print(f"  CS2_ROOT : {CS2_ROOT}")
        print(f"  csgocfg  : {(CS2_ROOT/'game'/'bin'/'win64'/'csgocfg.exe')}")
        print(f"  cs2fixes : {(CS2_ROOT/'game'/'csgo'/'addons'/'cs2fixes'/'bin'/'win64'/FIX_DLL_NAME)}")
        print(f"  汉化DLL  : {cnloc_dll}  exists={cnloc_dll.exists()}")
        print(f"  翻译表   : {locate_translations(cnloc_dll.parent)}")
        print(f"  FGD汉化  : {'禁用(--no-fgd)' if args.no_fgd else '启用(启动前 apply / 退出后 restore)'}")
        # 检查 cs2fixes 是否已安装
        fx = CS2_ROOT / "game" / "csgo" / "addons" / "cs2fixes" / "bin" / "win64" / FIX_DLL_NAME
        print(f"  cs2fixes 已安装: {fx.exists()}")
        return 0

    # 清理可能残留的 steam_appid.txt
    if STEAM_APPID_TXT.exists():
        STEAM_APPID_TXT.unlink()

    setup = setup_gameinfo()
    if setup is None:
        print("[!] gameinfo 准备失败，中止")
        return 1
    gi, core_gi, bak, core_bak, temp, core_temp = setup
    print("[gameinfo] 已启用 metamod（cs2fixes）")

    # FGD 汉化：启动前先替换为中文（备份原文件），cs2 未运行时执行
    if not args.no_fgd:
        fgd_patch("apply")

    try:
        if launch_tools():
            time.sleep(2)
            wait_fix_loaded(timeout=60)
            time.sleep(2)
            if not args.no_inject:
                inject_cnloc(cnloc_dll)
        print("[+] tools 运行中。关闭后本脚本自动恢复 gameinfo 与原始 FGD。")
        # 等待用户关闭（阻塞，最多 60 分钟）
        deadline = time.time() + 3600
        while time.time() < deadline:
            # 两个进程都退出 → 用户已关闭，跳出等待
            if (dll_injector.find_pid_by_name("cs2.exe") is None and
                    dll_injector.find_pid_by_name("hammer") is None):
                break
            time.sleep(5)
    finally:
        restore_gameinfo(gi, core_gi, bak, core_bak, temp, core_temp)
        print("[gameinfo] 已恢复原始 gameinfo.gi")
        # 退出后恢复原始 FGD（此时 cs2 已退出，文件不再占用）
        if not args.no_fgd:
            fgd_patch("restore")
    return 0


if __name__ == "__main__":
    sys.exit(main())
