#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
main.py —— CS2 工具汉化主菜单
================================
一键菜单，方便普通用户：
  1. 直接启动（普通启动 + 注入汉化）
  2. 带 fix 启动（metamod/cs2fixes 插件启动 + 注入汉化）
  3. 自动更新（从 GitHub/代理更新 out/*.json 翻译表）
  q. 退出

更新逻辑：
  - 默认先从 GitHub 获取
  - 超时 30 秒自动切换到代理
  - 若代理也超时/失败 → 不更新，返回主菜单
  - 更新完成后返回主菜单
  - 更新所有 GitHub 上 out/ 里的 json（27 个翻译表）

用法：
  python main.py                 # 交互式菜单
  python main.py 1               # 直接启动
  python main.py 2               # 带 fix 启动
  python main.py 3               # 自动更新
  python main.py --update        # 等同选 3
"""
from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

_HERE = Path(__file__).resolve().parent
_PROJ = _HERE
# 脚本目录
SCRIPTS = _PROJ / "scripts"
LAUNCHER = _PROJ / "launcher"

# 更新超时（秒）：GitHub 先试，超时后切代理
UPDATE_TIMEOUT_GITHUB = 30
UPDATE_TIMEOUT_PROXY = 30


def _run(py_args: list[str], cwd: Path) -> int:
    """在指定目录运行 python 脚本。"""
    print()
    print(f"[run] python {' '.join(py_args)}")
    try:
        return subprocess.call([sys.executable] + py_args, cwd=str(cwd))
    except KeyboardInterrupt:
        print("\n[!] 被中断")
        return 130


# ---------------------------------------------------------------------------
# 1. 直接启动
# ---------------------------------------------------------------------------
def direct_launch() -> int:
    print("\n[1] 直接启动 Hammer + 注入汉化 ...")
    return _run(["launch_hammer.py", "--launch"], LAUNCHER)


# ---------------------------------------------------------------------------
# 2. 带 fix 启动
# ---------------------------------------------------------------------------
def fix_launch() -> int:
    print("\n[2] 带 fix(cs2fixes/metamod) 插件启动 + 注入汉化 ...")
    return _run(["launch_tools_fix.py"], LAUNCHER)


# ---------------------------------------------------------------------------
# 3. 自动更新
# ---------------------------------------------------------------------------
def auto_update() -> int:
    """自动更新 out/*.json（GitHub → 代理，各 30s 超时切换），完成后回主菜单。"""
    print("\n[3] 自动更新翻译表 ...")
    print(f"    来源: GitHub（超时 {UPDATE_TIMEOUT_GITHUB}s）→ 代理（超时 {UPDATE_TIMEOUT_PROXY}s）")

    update_py = _PROJ / "update_translations.py"
    if not update_py.exists():
        print(f"[!] 找不到 {update_py}")
        return 1

    # 列出待更新文件（以本地 out/ 为清单）
    out_dir = _PROJ / "out"
    if not out_dir.is_dir():
        print("[!] 缺少 out/ 目录，无法确定更新文件清单")
        print("    请先运行 scripts/extract_strings_all.py + pack_translations.py 生成 out/")
        return 1
    files = sorted(p.name for p in out_dir.glob("*.json"))
    print(f"    将更新 {len(files)} 个翻译表")

    # update_translations.py 内部已按「GitHub 先、超时切代理、都失败放弃」处理
    # 这里只需传统一超时，GitHub 与代理各用该超时
    print("\n[更新] 尝试 GitHub → 代理 ...")
    rc = _run(["update_translations.py", "--github-first",
               "--timeout", str(UPDATE_TIMEOUT_GITHUB)], _PROJ)

    if rc != 0:
        print("\n[更新] 第一轮失败，重试代理 ...")
        rc = _run(["update_translations.py", "--proxy-only",
                   "--timeout", str(UPDATE_TIMEOUT_PROXY)], _PROJ)

    print("\n[更新] 完成，返回主菜单。")
    return 0


# ---------------------------------------------------------------------------
# 修复 / 备份
# ---------------------------------------------------------------------------
def local_backup() -> int:
    """本地备份所有被修改的 CS2 文件到 local_backup/。"""
    print("\n[备份] 备份被修改的 CS2 文件到 local_backup ...")
    return _run(["cs2_fix.py", "--backup"], SCRIPTS)


def local_restore() -> int:
    """本地修复：从 local_backup/ 恢复被修改的 CS2 文件。"""
    print("\n[本地修复] 从 local_backup 恢复 CS2 文件 ...")
    return _run(["cs2_fix.py", "--restore"], SCRIPTS)


def network_repair() -> int:
    """网络修复：从 GitHub/代理下载修复文件，对比 steam.inf 版本一致才恢复。"""
    print("\n[网络修复] 从 GitHub/代理下载修复文件（先校验 steam.inf 版本）...")
    return _run(["cs2_fix.py", "--net"], SCRIPTS)


# ---------------------------------------------------------------------------
# 菜单
# ---------------------------------------------------------------------------
def show_menu() -> None:
    # 检测 CS2 路径（config 自动定位，可用 CS2_ROOT 环境变量覆盖）
    cs_root = _detect_cs_root()
    cs_root_txt = str(cs_root) if cs_root else "（未检测到，请设 CS2_ROOT）"
    print()
    print("=" * 50)
    print("  CS2 Workshop Tools 汉化工具")
    print("=" * 50)
    print(f"  CS2 路径: {cs_root_txt}")
    print("-" * 50)
    print("  1. 直接启动         (普通启动 + 汉化)")
    print("  2. 带 fix 启动      (cs2fixes/metamod + 汉化)")
    print("  3. 自动更新         (GitHub/代理 更新翻译表)")
    print("  4. 本地备份         (备份被修改的 CS2 文件到 local_backup)")
    print("  5. 本地修复         (从 local_backup 恢复 CS2 文件)")
    print("  6. 网络修复 CS      (GitHub 下载 + steam.inf 版本校验恢复)")
    print("  q. 退出")
    print("=" * 50)


def _detect_cs_root() -> Path | None:
    """自动获取 CS2 安装地址（config.py，支持 CS2_ROOT 环境变量）。"""
    try:
        sys.path.insert(0, str(_PROJ))
        import config  # noqa: F401
        root = config.DEFAULT_CS2_ROOT
        # 校验：存在 game/bin/win64 才认为有效
        if (root / "game" / "bin" / "win64").is_dir():
            return root
        # fallback 环境变量已由 config 处理；若默认路径无效返回 None
        return root if (root / "game").is_dir() else None
    except Exception:
        return None


def main() -> int:
    # 命令行直接指定选项
    if len(sys.argv) > 1:
        choice = sys.argv[1]
        if choice in ("1",):
            return direct_launch()
        if choice in ("2",):
            return fix_launch()
        if choice in ("3", "--update"):
            return auto_update()
        if choice in ("4", "--backup"):
            return local_backup()
        if choice in ("5", "--restore"):
            return local_restore()
        if choice in ("6", "--net", "--netfix"):
            return network_repair()
        if choice in ("q", "quit", "exit", "0"):
            return 0
        print("[!] 未知选项，进入菜单")

    # 交互菜单（循环，直到用户退出）
    while True:
        show_menu()
        try:
            choice = input("请选择: ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            print("\n退出")
            return 0
        if choice in ("q", "quit", "exit", "0"):
            print("退出")
            return 0
        elif choice == "1":
            direct_launch()
        elif choice == "2":
            fix_launch()
        elif choice == "3":
            auto_update()
        elif choice == "4":
            local_backup()
        elif choice == "5":
            local_restore()
        elif choice == "6":
            network_repair()
        else:
            print("[!] 无效输入，请输入 1/2/3/4/5/6/q")

        # 完成后暂停一下，返回主菜单
        try:
            input("\n按回车返回主菜单...")
        except (EOFError, KeyboardInterrupt):
            return 0


if __name__ == "__main__":
    sys.exit(main())
