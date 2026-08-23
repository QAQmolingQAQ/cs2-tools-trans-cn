#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
update_translations.py —— 更新翻译表脚本
==========================================
从 GitHub（或代理）拉取最新 `out/*.json` 翻译表，更新本地部署目录。

获取顺序：
  1. 默认从 GitHub 直连（raw.githubusercontent.com）
  2. 失败后从代理 URL（Cloudflare Worker 代理，带动态 token）

产物：
  - 更新目标目录下的 *.json（有差异才覆盖）
  - update_report.json —— 更新报告（每文件 来源/状态/耗时）
  - 更新前自动备份旧表到 update_backups/

Token 算法（代理要求）：SHA256( 当前 UTC 日期 "YYYY-MM-DD" 去掉前两位 )
  例如 2026-08-23 -> "26-08-23" -> SHA256。

用法：
  python update_translations.py                # 更新到 hook/out/translations
  python update_translations.py --target out   # 更新到项目 out/
  python update_translations.py --all          # 更新 out/ + hook/out/translations
  python update_translations.py --dry-run      # 只探测差异，不写盘
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

try:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    import config
except Exception:
    config = None

# ---------------------------------------------------------------------------
# 配置
# ---------------------------------------------------------------------------
REPO = "QAQmolingQAQ/cs2-tools-trans-cn"
BRANCH = "main"
# GitHub raw 直连（公共仓库可匿名）
GITHUB_RAW_BASE = f"https://raw.githubusercontent.com/{REPO}/{BRANCH}"
# 代理（Cloudflare Worker，带 token）
PROXY_BASE_TEMPLATE = "https://proxy-github-cs2-tools-trans-cn.qaqmolingqaq.top/{repo}/blob/{branch}"

# 默认目标：hook/out/translations（DLL 加载的部署目录）
DEFAULT_TARGET = config.CN_HOOK_OUT / "translations" if config else Path(
    __file__).resolve().parent.parent / "hook" / "out" / "translations"

# 超时
TIMEOUT = 30
MAX_WORKERS = 4  # 简单限流，串行即可，这里不用多线程
RETRY = 2


def compute_token() -> str:
    """按代理要求计算 token：SHA256( UTC 日期去掉前两位 )。"""
    date_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")  # e.g. 2026-08-23
    shifted = date_str[2:]  # 26-08-23
    return hashlib.sha256(shifted.encode("utf-8")).hexdigest()


def http_get(url: str, timeout: int = None) -> bytes | None:
    """GET，返回 bytes；超时/网络错误返回 None。带 UA 头。"""
    to = timeout or TIMEOUT
    req = urllib.request.Request(url, headers={"User-Agent": "cs2-tools-cn/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=to) as resp:
            return resp.read()
    except (urllib.error.URLError, OSError, Exception):
        return None


def looks_like_json(data: bytes) -> bool:
    """校验返回内容是否为 JSON 对象（以 { 开头）。"""
    s = data[:32].strip()
    return s.startswith(b"{") or s.startswith(b"[")


def fetch_file(name: str, token: str, github_first: bool = True,
               timeout: int = None) -> tuple[bytes | None, str]:
    """获取单个翻译文件。

    github_first=True：先 GitHub raw，失败走代理（默认）。
    github_first=False：只走代理（适合 GitHub 被墙的环境）。
    返回 (content, 来源标识)。
    """
    to = timeout or TIMEOUT

    if github_first:
        # 1) GitHub raw 直连（短超时，失败快速切代理）
        url_gh = f"{GITHUB_RAW_BASE}/out/{name}"
        data = http_get(url_gh, to)
        if data and looks_like_json(data):
            return data, "github"

    # 2) 代理（blob 路径 + token；worker 已改为返回 raw JSON）
    proxy_base = PROXY_BASE_TEMPLATE.format(repo=REPO, branch=BRANCH)
    url_proxy = f"{proxy_base}/out/{name}?token={token}"
    data = http_get(url_proxy, to)
    if data and looks_like_json(data):
        return data, "proxy"

    return None, "none"


def sha256_hex(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def main() -> int:
    ap = argparse.ArgumentParser(description="从 GitHub/代理更新翻译表")
    ap.add_argument("--target", type=Path, default=None,
                    help="更新到哪个目录（默认 hook/out/translations）")
    ap.add_argument("--all", action="store_true",
                    help="同时更新 out/ 与 hook/out/translations")
    ap.add_argument("--files", nargs="*", default=None,
                    help="只更新指定文件（不传=更新全部 out/*.json）")
    ap.add_argument("--dry-run", action="store_true",
                    help="只探测差异，不写盘")
    ap.add_argument("--proxy-only", action="store_true",
                    help="只走代理（跳过 GitHub 直连，适合 GitHub 被墙的环境）")
    ap.add_argument("--github-first", action="store_true",
                    help="默认先 GitHub 直连再代理；加此开关")
    ap.add_argument("--timeout", type=int, default=None,
                    help="单请求超时秒（默认 20）")
    args = ap.parse_args()

    project = Path(__file__).resolve().parent.parent
    src_dir = project / "out"  # 仓库里已有的打包表（作为"期望的文件清单来源"）
    targets: list[Path] = []
    if args.all:
        targets = [project / "out", DEFAULT_TARGET]
    elif args.target:
        targets = [args.target]
    else:
        targets = [DEFAULT_TARGET]

    # 要更新的文件清单：默认 = project/out 下所有 json；或用 --files
    if args.files:
        files = args.files
    else:
        files = sorted(p.name for p in src_dir.glob("*.json"))

    token = compute_token()
    print(f"[*] 仓库: {REPO}/{BRANCH}")
    print(f"[*] 代理 token: {token[:16]}... (日期偏移后 SHA256)")

    report = {"fetched_at": datetime.now(timezone.utc).isoformat(),
              "token_prefix": token[:16], "files": {}}
    total_updated = 0
    total_failed = 0

    for name in files:
        t0 = time.time()
        github_first = args.github_first and not args.proxy_only
        content, source = fetch_file(name, token, github_first=github_first,
                                     timeout=args.timeout)
        if content is None:
            print(f"  [!] {name}: 获取失败（全部源失败）")
            report["files"][name] = {"status": "failed", "source": "none"}
            total_failed += 1
            continue

        # 对比每个 target 的本地文件
        entry = {"fetched": source, "status": "ok"}
        for target in targets:
            target.mkdir(parents=True, exist_ok=True)
            dst = target / name
            if dst.exists():
                local_hash = sha256_hex(dst.read_bytes())
            else:
                local_hash = None
            new_hash = sha256_hex(content)
            entry[f"{target.name}_local_sha"] = local_hash
            entry[f"{target.name}_new_sha"] = new_hash

            if local_hash != new_hash:
                if not args.dry_run:
                    # 备份旧的
                    bak_dir = project / "update_backups"
                    if dst.exists():
                        bak_dir.mkdir(parents=True, exist_ok=True)
                        shutil_copy(dst, bak_dir / f"{name}.{int(time.time())}")
                    dst.write_bytes(content)
                    print(f"  [✓] {target.name}/{name}: 已更新 (来源 {source})")
                    total_updated += 1
                else:
                    print(f"  [~] {target.name}/{name}: 有更新（dry-run 不写）")
                    total_updated += 1
            else:
                print(f"  [-] {target.name}/{name}: 无变化")
        entry["elapsed"] = round(time.time() - t0, 2)
        report["files"][name] = entry

    report["summary"] = {"updated": total_updated, "failed": total_failed,
                         "dry_run": args.dry_run}
    if not args.dry_run:
        (project / "update_report.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"\n[✓] 更新报告: {project/'update_report.json'}")
    print(f"\n[+] 完成: 更新 {total_updated} 处, 失败 {total_failed}")
    return 0


def shutil_copy(src: Path, dst: Path):
    import shutil
    shutil.copy2(src, dst)


if __name__ == "__main__":
    sys.exit(main())
