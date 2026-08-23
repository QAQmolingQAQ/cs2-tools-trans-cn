#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
refresh_cdn.py —— 刷新 Cloudflare KV（CDN）翻译缓存
=====================================================
发布新翻译表（out/*.json）后，用本脚本让 Worker 强制从 GitHub 拉取最新
版本并覆写 KV namespace，使用户端请求（不带 update 参数）立即可命中 HIT。

原理：
  部署的 Worker 用 KV 缓存翻译文件。
    - 普通请求（无 update）：优先从 KV 边缘返回（HIT），未命中回源 GitHub（MISS）。
    - 带 update=1：强制回源 GitHub 拉最新并覆写 KV（REFRESH）。
  本脚本对每个 out/*.json 带 update=1 请求一次，触发 KV 刷新。

菜单（与 main.py 风格一致，可循环选择，直到退出）：
  1. 全量更新    —— 刷新全部 out/*.json 到 KV
  2. 单独更新    —— 从 out/ 里选 1 个文件刷新
  3. 批量更新    —— 从 out/ 里选多个文件刷新
  q. 退出

命令行直接选项（跳过菜单）：
  python refresh_cdn.py                  # 交互菜单
  python refresh_cdn.py 1                # 全量更新
  python refresh_cdn.py 2                # 单独更新（进入选择）
  python refresh_cdn.py 3                # 批量更新（进入选择）
  python refresh_cdn.py --files a.json [b.json ...]   # 直接指定文件刷新
  python refresh_cdn.py --out <dir>      # 指定 out 目录
  python refresh_cdn.py --dry-run        # 只打印将请求的 URL，不发请求

Token 算法（Worker 要求）：SHA256( 当前 UTC 日期 "YYYY-MM-DD" 去掉前两位 )
  例如 2026-08-23 -> "26-08-23" -> SHA256。
"""
from __future__ import annotations

import argparse
import hashlib
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

try:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import config
except Exception:
    config = None

# ---------------------------------------------------------------------------
# 配置
# ---------------------------------------------------------------------------
REPO = "QAQmolingQAQ/cs2-tools-trans-cn"
BRANCH = "main"
# Worker（Cloudflare 代理，带 token / update 参数）
PROXY_BASE = "https://proxy-github-cs2-tools-trans-cn.qaqmolingqaq.top/{repo}/blob/{branch}"

OUT_DIR = (config.OUT_DIR if config else None) or (
    Path(__file__).resolve().parent / "out"
)

TIMEOUT = 30

# 控制台编码兼容：GBK 终端遇到 ✓ 等会崩，统一走 UTF-8（与 cs2_fix.py 一致）
if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass


def compute_token() -> str:
    """SHA256( UTC 日期去掉前两位 )。"""
    date_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    return hashlib.sha256(date_str[2:].encode("utf-8")).hexdigest()


def build_url(name: str, token: str) -> str:
    """构造触发 KV 刷新的 URL（带 update=1）。"""
    return (f"{PROXY_BASE.format(repo=REPO, branch=BRANCH)}"
            f"/out/{name}?token={token}&update=1")


def refresh_file(name: str, token: str, timeout: int = TIMEOUT) -> str:
    """对单个 out 文件发起 update=1 请求，返回 worker 响应头 X-Cache。"""
    url = build_url(name, token)
    req = urllib.request.Request(url, headers={"User-Agent": "cs2-tools-cn/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            resp.read()  # 读完 body 确保 worker 已完成写 KV
            return resp.headers.get("X-Cache", "NO-HEADER")
    except urllib.error.HTTPError as e:
        return f"HTTP {e.code}"
    except urllib.error.URLError as e:
        return f"NET {getattr(e, 'reason', 'URLError')}"
    except TimeoutError:
        return "TIMEOUT"
    except Exception:
        return "FAIL"


def refresh_many(files: list[str], token: str, timeout: int,
                 dry_run: bool) -> tuple[int, int]:
    """刷新一组文件。返回 (成功数, 异常数)。"""
    ok = 0
    failed = 0
    if not files:
        print("  [!] 没有要刷新的文件。")
        return 0, 0
    for name in files:
        if dry_run:
            print(f"  [dry] {name}\n        {build_url(name, token)}")
            ok += 1
            continue
        cache = refresh_file(name, token, timeout)
        if cache == "REFRESH":
            print(f"  [✓] {name}: KV 已刷新 ({cache})")
            ok += 1
        else:
            print(f"  [!] {name}: 未按预期刷新 (X-Cache={cache})")
            failed += 1
    return ok, failed


def list_out_files(out_dir: Path) -> list[str]:
    """out 目录下所有 *.json，排序后返回。"""
    return sorted(p.name for p in out_dir.glob("*.json"))


def choose_files_interactive(out_dir: Path, multi: bool) -> list[str]:
    """交互式选择题：显示编号让用户选 1 个或多个文件。"""
    files = list_out_files(out_dir)
    if not files:
        print(f"[!] out 目录下没有 *.json: {out_dir}")
        return []
    print("-" * 50)
    for i, f in enumerate(files, 1):
        print(f"  {i:2d}. {f}")
    print("-" * 50)

    if multi:
        prompt = ("输入要刷新的文件编号（逗号/空格分隔，如 1,3,5；"
                  "0=全部）：").strip()
    else:
        prompt = "输入要刷新的文件编号: "

    try:
        raw = input(prompt)
    except (EOFError, KeyboardInterrupt):
        print()
        return []

    # 去逗号
    raw = raw.replace(",", " ")
    parts = [p for p in raw.split() if p.isdigit()]
    if not parts:
        print("[!] 未识别到有效编号，已取消。")
        return []

    if "0" in parts or any(int(p) == 0 for p in parts):
        return files  # 全选

    chosen = []
    seen = set()
    for p in parts:
        idx = int(p)
        if 1 <= idx <= len(files):
            name = files[idx - 1]
            if name not in seen:
                chosen.append(name)
                seen.add(name)
        else:
            print(f"  [!] 跳过无效编号: {p}")
    return chosen


# ---------------------------------------------------------------------------
# 各功能
# ---------------------------------------------------------------------------
def full_refresh(out_dir: Path, token: str, timeout: int, dry_run: bool) -> int:
    print(f"\n[1] 全量更新: 刷新全部 out/*.json 到 KV ...")
    files = list_out_files(out_dir)
    if not files:
        print(f"[!] out 目录下没有 *.json: {out_dir}")
        return 1
    print(f"    共 {len(files)} 个文件")
    ok, failed = refresh_many(files, token, timeout, dry_run)
    print(f"\n[+] 全量完成: 刷新 {ok} 个, 异常 {failed} 个")
    return 0 if failed == 0 else 2


def single_refresh(out_dir: Path, token: str, timeout: int, dry_run: bool) -> int:
    print(f"\n[2] 单独更新: 从 out/ 选 1 个文件刷新 KV ...")
    files = choose_files_interactive(out_dir, multi=False)
    if not files:
        print("[!] 未选择文件，已取消。")
        return 1
    ok, failed = refresh_many(files, token, timeout, dry_run)
    print(f"\n[+] 单独完成: 刷新 {ok} 个, 异常 {failed} 个")
    return 0 if failed == 0 else 2


def batch_refresh(out_dir: Path, token: str, timeout: int, dry_run: bool) -> int:
    print(f"\n[3] 批量更新: 从 out/ 选多个文件刷新 KV ...")
    files = choose_files_interactive(out_dir, multi=True)
    if not files:
        print("[!] 未选择文件，已取消。")
        return 1
    print(f"    将刷新: {', '.join(files)}")
    ok, failed = refresh_many(files, token, timeout, dry_run)
    print(f"\n[+] 批量完成: 刷新 {ok} 个, 异常 {failed} 个")
    return 0 if failed == 0 else 2


# ---------------------------------------------------------------------------
# 菜单
# ---------------------------------------------------------------------------
def show_menu() -> None:
    print()
    print("=" * 50)
    print("  CDN 翻译缓存刷新工具")
    print("=" * 50)
    print("  1. 全量更新         (刷新全部 out/*.json 到 KV)")
    print("  2. 单独更新         (从 out/ 选 1 个文件)")
    print("  3. 批量更新         (从 out/ 选多个文件)")
    print("  q. 退出")
    print("=" * 50)


def main() -> int:
    ap = argparse.ArgumentParser(description="刷新 Cloudflare KV（CDN）翻译缓存")
    ap.add_argument("choice", nargs="?", default=None,
                    help="直接选项: 1=全量 2=单独 3=批量 (省略则进入菜单)")
    ap.add_argument("--files", nargs="*", default=None,
                    help="直接指定要刷新的 out/*.json（跳过菜单）")
    ap.add_argument("--out", type=Path, default=None,
                    help="out 目录（默认 config.OUT_DIR）")
    ap.add_argument("--dry-run", action="store_true",
                    help="只打印将请求的 URL，不发请求")
    ap.add_argument("--timeout", type=int, default=TIMEOUT,
                    help="单请求超时秒（默认 30）")
    args, _ = ap.parse_known_args()

    out_dir = args.out or OUT_DIR
    if not out_dir.exists():
        print(f"[!] out 目录不存在: {out_dir}")
        return 1

    token = compute_token()
    print(f"[*] 仓库: {REPO}/{BRANCH}")
    print(f"[*] out 目录: {out_dir}")
    print(f"[*] token: {token[:16]}... (UTC 日期去2位后 SHA256)")
    if args.dry_run:
        print("[*] dry-run 模式：只列出将请求的 URL，不发请求")

    # 直接指定文件
    if args.files:
        files = [f for f in args.files]
        missing = [f for f in files if str(f) not in list_out_files(out_dir)]
        if missing:
            print(f"  [!] 以下不在 out/ 下: {', '.join(missing)}")
        ok, failed = refresh_many(files, token, args.timeout, args.dry_run)
        print(f"\n[+] 完成: 刷新 {ok} 个, 异常 {failed} 个")
        return 0 if failed == 0 else 2

    # 命令行直接选项
    mapping = {"1": full_refresh, "2": single_refresh, "3": batch_refresh}
    direct = args.choice
    if direct and direct in mapping:
        return mapping[direct](out_dir, token, args.timeout, args.dry_run)
    if direct and direct not in ("q", "quit", "0"):
        print(f"[!] 未知选项 '{direct}'，进入菜单")

    # 交互菜单（循环直到退出）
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
            full_refresh(out_dir, token, args.timeout, args.dry_run)
        elif choice == "2":
            single_refresh(out_dir, token, args.timeout, args.dry_run)
        elif choice == "3":
            batch_refresh(out_dir, token, args.timeout, args.dry_run)
        else:
            print("[!] 无效输入，请输入 1/2/3/q")

        try:
            input("\n按回车返回菜单...")
        except (EOFError, KeyboardInterrupt):
            print("\n退出")
            return 0


if __name__ == "__main__":
    sys.exit(main())
