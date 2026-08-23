#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
launch_hammer.py —— 启动 CS2 Workshop Tools(Hammer) 并注入 dsh 编译的汉化 DLL

dsh 主分支专用：自动找到 dsh 的 cn_hook/out/cs2cnloc.dll，
启动 CS2 tools（csgocfg.exe 拉起 cs2.exe，hammer.dll 加载其中），
然后注入汉化 DLL。

用法：
  # 启动 Hammer + 注入（收集模式开关自动按需）
  python launch_hammer.py --launch

  # 只对已运行的 cs2/hammer 进程注入（不启动）
  python launch_hammer.py --inject-only

  # 注入前强制开收集模式（touch .collect，收集运行时显示文本）
  python launch_hammer.py --launch --collect

  # 只启动，不注入
  python launch_hammer.py --launch --no-inject

  # 指定进程名（默认自动识别 cs2.exe / hammer）
  python launch_hammer.py --inject-only --process hammer

说明：
  - 注入需要管理员权限（OpenProcess 跨进程注入）。非管理员会提示。
  - dll 会自动定位到 dsh 的 rewritten_pipeline/cn_hook/out/cs2cnloc.dll。
  - 编译 dll：到 cn_hook 运行 build.ps1（或 build.bat）。
"""
from __future__ import annotations

import argparse
import ctypes
import os
import subprocess
import sys
import time
from pathlib import Path

# 控制台编码兼容：GBK 终端遇到 ✓/✗ 等会崩，统一走 UTF-8
if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

# 让同级 dll_injector.py 可导入；并读项目根 config
_HERE = Path(__file__).resolve().parent
_PROJ = _HERE.parent
for p in (_HERE, _PROJ / "scripts", _PROJ):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import config  # noqa: E402
import dll_injector  # noqa: E402

# ---------------------------------------------------------------------------
# 路径配置
# ---------------------------------------------------------------------------
# 默认 CS2 安装根（Steam library 下，可用 config / CS2_ROOT 覆盖）
DEFAULT_CS2_ROOT = config.DEFAULT_CS2_ROOT
# 编译出的汉化 DLL（hook/out/cs2cnloc.dll）
DSH_DLL = _PROJ / "hook" / "out" / "cs2cnloc.dll"
# 进程候选（cs2.exe 是 tools 宿主；hammer 有时独立）
PROCESS_CANDIDATES = ("cs2.exe", "hammer")


def _is_admin() -> bool:
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def locate_dll() -> Path:
    """返回要注入的 dsh cs2cnloc.dll（不存在则报错）。"""
    if DSH_DLL.exists():
        return DSH_DLL
    # 兜底：也找 localization 的
    loc = Path(r"D:\ai\cs2_tool_trans\localization\cn_hook\out\cs2cnloc.dll")
    if loc.exists():
        return loc
    raise FileNotFoundError(
        f"未找到汉化 DLL：{DSH_DLL}\n"
        "请先到 cn_hook 运行 build.ps1（或 build.bat）编译 cs2cnloc.dll。"
    )


def ensure_collect_flag() -> None:
    """确保收集模式开启：在 dll 同目录 touch .collect"""
    dll = locate_dll()
    flag = dll.parent / ".collect"
    flag.write_text("", encoding="utf-8")
    print(f"[collect] 已创建 .collect -> 收集模式 ON（{flag}）")


def remove_collect_flag() -> None:
    """关闭收集模式：删除 dll 同目录的 .collect。

    收集模式下 cs2cnloc.cpp 对每一次文本绘制都 WriteFile+FlushFileBuffers 写盘，
    会显著拖慢 Hammer 反应并让内存/磁盘占用膨胀。日常使用汉化时**必须**删掉它。
    """
    dll = locate_dll()
    flag = dll.parent / ".collect"
    if flag.exists():
        flag.unlink()
        print(f"[collect] 已删除 .collect -> 收集模式 OFF（日常使用更流畅）")
    # 也清理已收集的 jsonl，避免下次误当作新收集
    jsonl = dll.parent / "collected_texts.jsonl"
    # 不自动删（可能是重要收集数据），仅提示
    if jsonl.exists():
        print(f"[collect] 提示：已收集数据在 {jsonl}（{jsonl.stat().st_size} bytes），需要时可手动归档/删除）")


def find_cs2_tools_launcher() -> Path | None:
    """返回 csgocfg.exe（启动 CS2 tools 的入口）。"""
    cand = DEFAULT_CS2_ROOT / "game" / "bin" / "win64" / "csgocfg.exe"
    if cand.exists():
        return cand
    # 探测其它 library 位置的 CS2
    # （简易：搜注册表/常见路径；此处先只认默认路径）
    return None


def launch_tools() -> bool:
    """启动 CS2 Workshop Tools（csgocfg.exe 拉起 cs2.exe）。"""
    launcher = find_cs2_tools_launcher()
    if launcher is None:
        print(f"[!] 找不到启动器 csgocfg.exe（默认路径 {DEFAULT_CS2_ROOT}）")
        print("    请确认 CS2 安装路径，或先手动启动 Hammer 再用 --inject-only")
        return False
    print(f"[launch] 启动 CS2 tools: {launcher}")
    try:
        # -insecure 避免反作弊干扰；gpuraytracing 加速加载（与 run-mapping 一致）
        subprocess.Popen(
            [str(launcher), "-insecure", "-gpuraytracing"],
            cwd=str(launcher.parent),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NEW_PROCESS_GROUP,
        )
        return True
    except Exception as e:
        print(f"[!] 启动失败：{e}")
        return False


def fgd_apply() -> bool:
    """临时替换 FGD 为中文（子进程调用 scripts/patch_fgd_temp.py --apply）。

    遗留 .fgd.orig 时先 restore 再 apply，避免重复启动累积污染。
    """
    script = _PROJ / "scripts" / "patch_fgd_temp.py"
    if not script.exists():
        print(f"[fgd] 找不到 {script}，跳过 FGD 汉化")
        return False
    print("[fgd] 应用中文 FGD（备份原文件并替换助读文本）...")
    try:
        # 先清理残留备份（安全：上次异常退出留下的 .orig）
        subprocess.run([sys.executable, str(script), "--restore"],
                       capture_output=True)
        # 再 apply
        cmd = [sys.executable, str(script), "--apply",
               "--game", str(DEFAULT_CS2_ROOT / "game"),
               "--trans", str(DSH_DLL.parent / "translations")]
        rc = subprocess.call(cmd)
        if rc != 0:
            print(f"[fgd] patch_fgd_temp --apply 退出码 {rc}")
        return rc == 0
    except KeyboardInterrupt:
        print("\n[fgd] 被中断")
        return False
    except Exception as e:
        print(f"[fgd] 调用失败：{e}")
        return False


def wait_for_process(names, timeout=90) -> int | None:
    """等待任一候选进程出现，返回 PID。"""
    deadline = time.time() + timeout
    print(f"[wait] 等待 {'/'.join(names)} 出现（最长 {timeout}s）...", end="", flush=True)
    while time.time() < deadline:
        pid = dll_injector.find_pid_by_name(names[0])
        if pid is None and len(names) > 1:
            pid = dll_injector.find_pid_by_name(names[1])
        if pid is not None:
            print(f" PID={pid}")
            return pid
        time.sleep(1)
    print(" 超时")
    return None


def inject_into(pid: int, dll: Path, process_name: str) -> bool:
    """注入 dll 到 pid。返回是否成功。"""
    if dll_injector.is_dll_loaded(pid, dll.name):
        print(f"[inject] {dll.name} 已在 {process_name}(PID {pid}) 中，跳过")
        return True
    print(f"[inject] 注入 {dll.name} 到 {process_name}(PID {pid}) ...")
    return dll_injector.inject_dll(pid, str(dll))


def main() -> int:
    ap = argparse.ArgumentParser(description="启动 Hammer + 注入 dsh 汉化 DLL")
    ap.add_argument("--launch", action="store_true", help="启动 CS2 tools（Hammer）")
    ap.add_argument("--inject-only", action="store_true", help="只注入已运行的进程，不启动")
    ap.add_argument("--collect", action="store_true",
                    help="开启收集模式(.collect)。注意：会显著拖慢 Hammer，仅在需要抓取文本时用")
    ap.add_argument("--no-inject", action="store_true", help="只启动，不注入")
    ap.add_argument("--process", default=None, help="目标进程名(默认自动识别 cs2.exe/hammer)")
    ap.add_argument("--no-fgd", action="store_true",
                    help="不临时替换 FGD（默认启动前 apply）")
    args = ap.parse_args()

    # 没有指定动作 → 默认启动+注入
    if not args.launch and not args.inject_only:
        args.launch = True

    if not _is_admin():
        print("[!] 警告：当前不是管理员。注入 cs2/hammer 进程通常需要管理员权限。")
        print("    若注入失败，请右键“以管理员身份运行”本脚本。\n")

    # 定位 dll
    dll = locate_dll()
    print(f"[*] 汉化 DLL: {dll} ({dll.stat().st_size} bytes)")

    if args.collect:
        ensure_collect_flag()
    else:
        # 默认关闭收集模式（收集会拖慢 Hammer + 占内存/磁盘），保证日常使用流畅
        remove_collect_flag()

    # 确定进程名
    process = args.process or PROCESS_CANDIDATES[0]

    if args.launch:
        # FGD 汉化：启动 tools 前先替换为中文（备份原 .fgd）
        if not args.no_fgd:
            fgd_apply()
        if not launch_tools():
            if args.inject_only:
                pass  # 继续尝试注入已运行的
            else:
                return 1
    else:
        print("[mode] 仅注入已运行进程（不启动）")

    if args.no_inject:
        print("[done] 已启动，跳过注入（--no-inject）")
        return 0

    # 等待进程并注入
    pid = wait_for_process((process,) if args.process else PROCESS_CANDIDATES)
    if pid is None:
        print("[!] 未找到目标进程，无法注入。请手动启动 Hammer 后重试。")
        return 1

    ok = inject_into(pid, dll, process)
    if ok:
        print(f"[✓] 汉化 DLL 注入成功 (PID {pid})")
        return 0
    else:
        print("[✗] 注入失败（通常需要管理员权限）")
        return 1


if __name__ == "__main__":
    sys.exit(main())
