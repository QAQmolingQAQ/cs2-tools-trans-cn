"""
dll_injector.py
---------------
标准 Windows x64 DLL 注入器（CreateRemoteThread + LoadLibraryW 方案）。
可以从命令行直接使用，也可以作为模块被 run-mapping.py 调用。

用法（CLI）：
  # 注入到指定 PID
  python dll_injector.py --pid 12345 --dll .\\cs2cnloc.dll

  # 注入到第一个 cs2.exe 进程
  python dll_injector.py --process cs2.exe --dll .\\cs2cnloc.dll

  # 等待 cs2.exe 出现并注入（最多 60 秒）
  python dll_injector.py --process cs2.exe --dll .\\cs2cnloc.dll --wait 60

用法（模块）：
  from dll_injector import inject_dll, wait_and_inject
  ok = wait_and_inject("cs2.exe", r"D:\\path\\to\\cs2cnloc.dll", timeout=60)
"""
from __future__ import annotations

import argparse
import ctypes
import os
import sys
import time
from ctypes import wintypes
from pathlib import Path
from typing import Optional

# ============================================================
# Win32 API 定义
# ============================================================
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
psapi = ctypes.WinDLL("psapi", use_last_error=True)

PROCESS_VM_OPERATION = 0x0008
PROCESS_VM_WRITE = 0x0020
PROCESS_VM_READ = 0x0010
PROCESS_QUERY_INFORMATION = 0x0400
PROCESS_CREATE_THREAD = 0x0002

MEM_COMMIT = 0x1000
MEM_RESERVE = 0x2000
MEM_RELEASE = 0x8000

PAGE_READWRITE = 0x04

INFINITE = 0xFFFFFFFF

SIZE_T = ctypes.c_size_t
LPTHREAD_START_ROUTINE = ctypes.WINFUNCTYPE(wintypes.DWORD, wintypes.LPVOID)

kernel32.OpenProcess.restype = wintypes.HANDLE
kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]

kernel32.VirtualAllocEx.restype = wintypes.LPVOID
kernel32.VirtualAllocEx.argtypes = [
    wintypes.HANDLE, wintypes.LPVOID, SIZE_T, wintypes.DWORD, wintypes.DWORD,
]

kernel32.WriteProcessMemory.restype = wintypes.BOOL
kernel32.WriteProcessMemory.argtypes = [
    wintypes.HANDLE, wintypes.LPVOID, wintypes.LPCVOID, SIZE_T, ctypes.POINTER(SIZE_T),
]

kernel32.CreateRemoteThread.restype = wintypes.HANDLE
kernel32.CreateRemoteThread.argtypes = [
    wintypes.HANDLE, wintypes.LPVOID, SIZE_T,
    LPTHREAD_START_ROUTINE, wintypes.LPVOID, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD),
]

kernel32.GetProcAddress.restype = wintypes.LPVOID
kernel32.GetProcAddress.argtypes = [wintypes.HANDLE, wintypes.LPCSTR]

kernel32.GetModuleHandleW.restype = wintypes.HANDLE
kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]

kernel32.WaitForSingleObject.restype = wintypes.DWORD
kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]

kernel32.GetExitCodeThread.restype = wintypes.BOOL
kernel32.GetExitCodeThread.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]

kernel32.VirtualFreeEx.restype = wintypes.BOOL
kernel32.VirtualFreeEx.argtypes = [wintypes.HANDLE, wintypes.LPVOID, SIZE_T, wintypes.DWORD]

kernel32.CloseHandle.restype = wintypes.BOOL
kernel32.CloseHandle.argtypes = [wintypes.HANDLE]

# 用于枚举模块
class MODULEINFO(ctypes.Structure):
    _fields_ = [
        ("lpBaseOfDll", wintypes.LPVOID),
        ("SizeOfImage", wintypes.DWORD),
        ("EntryPoint", wintypes.LPVOID),
    ]

psapi.EnumProcessModulesEx.restype = wintypes.BOOL
psapi.GetModuleInformation.restype = wintypes.BOOL
psapi.GetModuleBaseNameW.restype = wintypes.DWORD


# ============================================================
# 进程/模块辅助
# ============================================================
def find_pid_by_name(exe_name: str) -> Optional[int]:
    """根据 exe 名返回第一个匹配的 PID（大小写不敏感）。需要 psutil。"""
    try:
        import psutil  # type: ignore
    except ImportError:
        # fallback: 用 toolhelp 快照
        return _find_pid_toolhelp(exe_name)
    target = exe_name.lower()
    for p in psutil.process_iter(["pid", "name"]):
        try:
            if (p.info.get("name") or "").lower() == target:
                return int(p.info["pid"])
        except Exception:
            continue
    return None


def _find_pid_toolhelp(exe_name: str) -> Optional[int]:
    TH32CS_SNAPPROCESS = 0x00000002
    class PROCESSENTRY32(ctypes.Structure):
        _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD),
                    ("th32ProcessID", wintypes.DWORD), ("th32DefaultHeapID", ctypes.POINTER(ctypes.c_ulong)),
                    ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
                    ("th32ParentProcessID", wintypes.DWORD), ("pcPriClassBase", ctypes.c_long),
                    ("dwFlags", wintypes.DWORD), ("szExeFile", ctypes.c_char * 260)]
    k32 = ctypes.WinDLL("kernel32")
    snap = k32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    try:
        pe = PROCESSENTRY32()
        pe.dwSize = ctypes.sizeof(PROCESSENTRY32)
        if not k32.Process32First(snap, ctypes.byref(pe)):
            return None
        target = exe_name.lower().encode()
        while True:
            if pe.szExeFile.lower() == target or pe.szExeFile.lower().decode(errors="ignore").lower() == exe_name.lower():
                return pe.th32ProcessID
            if not k32.Process32Next(snap, ctypes.byref(pe)):
                break
        return None
    finally:
        k32.CloseHandle(snap)


def is_dll_loaded(pid: int, dll_name: str) -> bool:
    """检查指定进程是否已加载 DLL（按 basename 判断）。"""
    import psutil  # type: ignore
    target = dll_name.lower()
    try:
        p = psutil.Process(pid)
        for m in p.memory_maps():
            if target in os.path.basename(m.path).lower():
                return True
    except Exception:
        return False
    return False


# ============================================================
# 核心：注入逻辑
# ============================================================
def inject_dll(pid: int, dll_path: str, verbose: bool = True) -> bool:
    """
    将 dll_path (绝对路径推荐) 注入到 pid 进程。
    返回 True 表示 LoadLibraryW 在远程线程里返回了非 NULL（即成功加载）。
    """
    dll_path = os.path.abspath(str(dll_path))
    if not os.path.isfile(dll_path):
        raise FileNotFoundError(dll_path)

    log = print if verbose else (lambda *a, **k: None)

    # 1) 打开目标进程
    access = PROCESS_CREATE_THREAD | PROCESS_QUERY_INFORMATION | PROCESS_VM_OPERATION | PROCESS_VM_WRITE | PROCESS_VM_READ
    h_proc = kernel32.OpenProcess(access, False, pid)
    if not h_proc:
        err = ctypes.get_last_error()
        log(f"[!] OpenProcess 失败，PID={pid}，LastError={err} (可能需要管理员权限)")
        return False
    log(f"[+] OpenProcess 成功，PID={pid}")

    dll_bytes = (dll_path + "\x00").encode("utf-16-le")
    dll_len = len(dll_bytes)
    remote_addr = None
    h_thread = None
    ok = False

    try:
        # 2) 申请远程内存
        remote_addr = kernel32.VirtualAllocEx(h_proc, None, dll_len, MEM_COMMIT | MEM_RESERVE, PAGE_READWRITE)
        if not remote_addr:
            log(f"[!] VirtualAllocEx 失败，LastError={ctypes.get_last_error()}")
            return False
        log(f"[+] VirtualAllocEx: 0x{remote_addr:X} ({dll_len} bytes)")

        # 3) 写入 DLL 路径（UTF-16LE）
        written = SIZE_T(0)
        if not kernel32.WriteProcessMemory(h_proc, remote_addr, dll_bytes, dll_len, ctypes.byref(written)):
            log(f"[!] WriteProcessMemory 失败，LastError={ctypes.get_last_error()}")
            return False
        log(f"[+] WriteProcessMemory: 写入 {written.value}/{dll_len} 字节")

        # 4) 获取本地 kernel32.LoadLibraryW 地址（现代 Windows ASLR 下在所有进程中一致）
        h_k32 = kernel32.GetModuleHandleW("kernel32.dll")
        if not h_k32:
            log("[!] GetModuleHandleW('kernel32.dll') 失败")
            return False
        loadlib_w = kernel32.GetProcAddress(h_k32, b"LoadLibraryW")
        if not loadlib_w:
            log("[!] GetProcAddress(LoadLibraryW) 失败")
            return False
        log(f"[+] LoadLibraryW 地址: 0x{loadlib_w:X}")

        # 5) 创建远程线程
        tid = wintypes.DWORD(0)
        h_thread = kernel32.CreateRemoteThread(
            h_proc, None, 0,
            LPTHREAD_START_ROUTINE(loadlib_w),  # 函数指针
            remote_addr, 0, ctypes.byref(tid),
        )
        if not h_thread:
            log(f"[!] CreateRemoteThread 失败，LastError={ctypes.get_last_error()}")
            return False
        log(f"[+] CreateRemoteThread 成功，TID={tid.value}，等待线程结束...")

        # 6) 等待最多 15 秒
        wait = kernel32.WaitForSingleObject(h_thread, 15 * 1000)
        if wait == 0x00000102:  # WAIT_TIMEOUT
            log("[!] 等待 LoadLibraryW 超时（15s），远程可能挂起")
            return False
        if wait != 0:
            log(f"[!] WaitForSingleObject 返回 0x{wait:X}")
            return False

        # 7) 读取退出码 → 即 LoadLibraryW 返回的模块句柄；NULL 表示失败
        exit_code = wintypes.DWORD(0)
        if not kernel32.GetExitCodeThread(h_thread, ctypes.byref(exit_code)):
            log(f"[!] GetExitCodeThread 失败，LastError={ctypes.get_last_error()}")
            return False
        if exit_code.value == 0:
            log("[!] 远程 LoadLibraryW 返回 NULL（加载失败，通常是 DLL 路径错误或依赖缺失）")
            return False
        log(f"[+] ✓ 远程 LoadLibraryW 返回 HMODULE=0x{exit_code.value:X}，注入成功")
        ok = True
    finally:
        if h_thread:
            kernel32.CloseHandle(h_thread)
        if remote_addr:
            # 此时 LoadLibraryW 已把路径复制走，释放这页没问题
            kernel32.VirtualFreeEx(h_proc, remote_addr, 0, MEM_RELEASE)
        kernel32.CloseHandle(h_proc)
    return ok


def wait_and_inject(process_name: str, dll_path: str, timeout: int = 60,
                    interval: float = 0.5, require_admin: bool = True) -> bool:
    """
    等待 process_name 出现后立即注入 DLL。
    timeout: 最长等待秒数。
    """
    if require_admin and not _is_admin():
        print("[!] 警告：当前进程不是管理员。注入系统级或受保护进程大概率会 OpenProcess 失败。"
              " 请右键 -> 以管理员身份运行。", file=sys.stderr)

    deadline = time.time() + timeout
    dll_path = os.path.abspath(str(dll_path))
    if not os.path.isfile(dll_path):
        print(f"[X] DLL 不存在：{dll_path}")
        return False

    last_pid = None
    while time.time() < deadline:
        pid = find_pid_by_name(process_name)
        if pid and pid != last_pid and not is_dll_loaded(pid, os.path.basename(dll_path)):
            print(f"[>] 发现 {process_name}，PID={pid}，开始注入 {os.path.basename(dll_path)}")
            if inject_dll(pid, dll_path):
                return True
            last_pid = pid  # 同一进程不再重试
        time.sleep(interval)
    print(f"[X] 在 {timeout}s 内未等到 {process_name}，注入失败")
    return False


def _is_admin() -> bool:
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


# ============================================================
# CLI
# ============================================================
def main() -> int:
    ap = argparse.ArgumentParser(description="Windows DLL 注入器 (CreateRemoteThread + LoadLibraryW)")
    ap.add_argument("--pid", type=int, help="目标进程 PID")
    ap.add_argument("--process", type=str, help="目标进程名（如 cs2.exe）")
    ap.add_argument("--dll", type=str, required=True, help="要注入的 DLL 路径")
    ap.add_argument("--wait", type=int, default=0, help="等待进程出现的最长秒数（0 不等待）")
    args = ap.parse_args()

    if args.pid:
        pid = args.pid
    else:
        if not args.process:
            ap.error("--pid 或 --process 必须提供其一")
        if args.wait:
            return 0 if wait_and_inject(args.process, args.dll, timeout=args.wait) else 1
        pid = find_pid_by_name(args.process)
        if pid is None:
            print(f"[X] 未发现进程 {args.process}")
            return 1

    return 0 if inject_dll(pid, args.dll) else 1


if __name__ == "__main__":
    sys.exit(main())
