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


def http_get(url: str, timeout: int = None) -> tuple[bytes | None, str]:
    """GET，返回 (content, status)。

    status:
      "ok"        成功
      "http_403"  返回 403（被墙/拒绝）
      "http_err"  其它 HTTP 错误（404 等）
      "conn_err"  连接被拒/网络不可达（立即失败，不等超时）
      "timeout"   超时（可能仅慢，可重试）
      "fail"      其它
    """
    to = timeout or TIMEOUT
    req = urllib.request.Request(url, headers={"User-Agent": "cs2-tools-cn/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=to) as resp:
            return resp.read(), "ok"
    except urllib.error.HTTPError as e:
        code = e.code
        if code == 403:
            return None, "http_403"
        return None, "http_err"
    except urllib.error.URLError as e:
        # 连接拒绝 / DNS / 无法访问 → 立即失败，不等超时
        reason = getattr(e, "reason", None)
        if isinstance(reason, ConnectionRefusedError) or reason is not None:
            return None, "conn_err"
        return None, "conn_err"
    except TimeoutError:
        return None, "timeout"
    except OSError:
        return None, "conn_err"
    except Exception:
        return None, "fail"


def github_reachable(probe_timeout: int = 5) -> bool:
    """快速探测 GitHub 是否可直连。403/拒绝连接/网络不可达 → 返回 False。
    仅用于决定是否值得先走 GitHub；真正慢/超时时让上层决定。"""
    probe = f"{GITHUB_RAW_BASE}/README.md"
    _, status = http_get(probe, probe_timeout)
    # ok 或 timeout(可能慢但可达) → True；403/conn_err → False
    if status in ("ok", "timeout"):
        return True
    return False


def looks_like_json(data: bytes) -> bool:
    """校验返回内容是否为 JSON 对象（以 { 开头）。"""
    s = data[:32].strip()
    return s.startswith(b"{") or s.startswith(b"[")


def fetch_file(name: str, token: str, github_first: bool = True,
               timeout: int = None, fast_fail: bool = True) -> tuple[bytes | None, str]:
    """获取单个翻译文件。

    github_first=True：先 GitHub raw，失败走代理（默认）。
    github_first=False：只走代理。
    fast_fail=True：若 GitHub 返回 403/连接拒绝（被墙），立即切代理，不等超时。
    返回 (content, 来源标识)。
    """
    to = timeout or TIMEOUT

    if github_first:
        # 0) 快速探测 GitHub 可达性（短超时，避免 403/被墙 时等满 30s）
        if fast_fail and not github_reachable(min(to, 5)):
            print(f"  [net] GitHub 检测不可达（403/连接拒绝），直接走代理")
            # 走代理
            proxy_base = PROXY_BASE_TEMPLATE.format(repo=REPO, branch=BRANCH)
            url_proxy = f"{proxy_base}/out/{name}?token={token}"
            data, st = http_get(url_proxy, to)
            if st == "ok" and looks_like_json(data):
                return data, "proxy"
            return None, "none"

        # 1) GitHub raw 直连
        data, st = http_get(f"{GITHUB_RAW_BASE}/out/{name}", to)
        if st == "ok" and data and looks_like_json(data):
            return data, "github"
        # GitHub 明确失败(403/连接拒绝) → 直接代理，不等
        if st in ("http_403", "conn_err", "http_err"):
            # 走代理
            proxy_base = PROXY_BASE_TEMPLATE.format(repo=REPO, branch=BRANCH)
            url_proxy = f"{proxy_base}/out/{name}?token={token}"
            data, st2 = http_get(url_proxy, to)
            if st2 == "ok" and looks_like_json(data):
                return data, "proxy"
            return None, "none"

    # 2) 代理
    proxy_base = PROXY_BASE_TEMPLATE.format(repo=REPO, branch=BRANCH)
    url_proxy = f"{proxy_base}/out/{name}?token={token}"
    data, st = http_get(url_proxy, to)
    if st == "ok" and looks_like_json(data):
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

    # project = 脚本所在的项目根（cs2-tools-trans-cn/）。
    # 注意：脚本本就位于项目根，不能用 parent.parent（那会指到 release/）。
    project = Path(__file__).resolve().parent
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
