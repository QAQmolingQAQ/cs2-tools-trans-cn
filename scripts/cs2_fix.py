#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
cs2_fix.py —— CS2 文件修复 / 备份模块
======================================
被 main.py 调用，提供三个能力：
  1) backup_local()   备份所有被本工具修改的 CS2 文件到 local_backup/
  2) restore_local()  从 local_backup/ 恢复（本地修复）
  3) repair_network() 从 GitHub/代理下载原始文件恢复（先对比 steam.inf 版本，一致才恢复）

可单独运行：
  python cs2_fix.py --backup         # 本地备份
  python cs2_fix.py --restore        # 本地恢复（用 local_backup）
  python cs2_fix.py --net            # 网络修复 + steam.inf 版本校验
  python cs2_fix.py --net --force    # 网络修复（跳过 steam.inf 校验）
"""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

try:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    import config
except Exception:
    config = None

# 控制台编码兼容：GBK 终端遇到 ✓/✗ 等会崩，统一走 UTF-8
if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

# ---------------------------------------------------------------------------
# 配置
# ---------------------------------------------------------------------------
REPO = "QAQmolingQAQ/cs2-tools-trans-cn"
BRANCH = "main"
GITHUB_RAW_BASE = f"https://raw.githubusercontent.com/{REPO}/{BRANCH}"
PROXY_BASE_TEMPLATE = "https://proxy-github-cs2-tools-trans-cn.qaqmolingqaq.top/{repo}/blob/{branch}"
TIMEOUT = 30


def _rel_files(files=None) -> list[str]:
    """MODIFIED_FILES 清单。"""
    if config is None:
        raise RuntimeError("缺少 config.py")
    return files or config.MODIFIED_FILES


def _cs2_game() -> Path:
    return config.CS2_GAME


def _local_backup() -> Path:
    return config.LOCAL_BACKUP_DIR


def backup_local(files=None) -> int:
    """备份被修改的 CS2 文件到 local_backup（保留相对路径）。"""
    backup = _local_backup()
    game = _cs2_game()
    total = 0
    print(f"[backup] 本地备份到 {backup}")
    for rel in _rel_files(files):
        src = game / rel
        if not src.exists():
            continue
        dst = backup / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
        print(f"  [✓] {rel}")
        total += 1
    print(f"[backup] 完成，备份 {total} 个文件 -> {backup}")
    return total


def restore_local(files=None) -> int:
    """从 local_backup 恢复（本地修复）。"""
    backup = _local_backup()
    game = _cs2_game()
    if not backup.exists():
        print("[restore] local_backup 不存在，先执行 --backup")
        return 0
    total = 0
    for rel in _rel_files(files):
        src = backup / rel
        if not src.exists():
            continue
        dst = game / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
        print(f"  [✓] 恢复 {rel}")
        total += 1
    print(f"[restore] 本地修复完成，恢复 {total} 个文件")
    return total


# ---------------------------------------------------------------------------
# 网络修复（GitHub/代理 + steam.inf 版本校验）
# ---------------------------------------------------------------------------
def _compute_token() -> str:
    date_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    return hashlib.sha256(date_str[2:].encode("utf-8")).hexdigest()


def _http_get(url: str, timeout: int = None) -> tuple[bytes | None, str]:
    """GET，返回 (content, status)。status: ok/http_403/http_err/conn_err/timeout/fail"""
    req = urllib.request.Request(url, headers={"User-Agent": "cs2-tools-cn/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=timeout or TIMEOUT) as r:
            return r.read(), "ok"
    except urllib.error.HTTPError as e:
        return None, ("http_403" if e.code == 403 else "http_err")
    except urllib.error.URLError:
        return None, "conn_err"
    except TimeoutError:
        return None, "timeout"
    except OSError:
        return None, "conn_err"
    except Exception:
        return None, "fail"


def _github_reachable(probe_timeout: int = 5) -> bool:
    probe = f"{GITHUB_RAW_BASE}/README.md"
    _, status = _http_get(probe, probe_timeout)
    return status in ("ok", "timeout")


def _looks_text(data: bytes) -> bool:
    s = data[:64].strip().lower()
    # 排除 HTML/XML 页面
    if s.startswith(b"<!doctype") or s.startswith(b"<html"):
        return False
    return True


def fetch_remote(rel: str, token: str, github_first=True) -> bytes | None:
    """从 GitHub/代理拉取 fix_files/{rel} 或文件本身。

    若 GitHub 返回 403/连接拒绝（被墙），立即走代理，不等超时。
    """
    remote_rel = f"fix_files/{rel}"
    proxy_base = PROXY_BASE_TEMPLATE.format(repo=REPO, branch=BRANCH)

    if github_first:
        # 快速探测 GitHub 可达性
        if not _github_reachable(5):
            # GitHub 不可达(403/拒绝) → 直接代理
            data, st = _http_get(f"{proxy_base}/{remote_rel}?token={token}")
            if st == "ok" and data is not None and _looks_text(data):
                return data
            # 兜底同名
            data, st = _http_get(f"{proxy_base}/{rel}?token={token}")
            if st == "ok" and data is not None and _looks_text(data):
                return data
            return None
        # GitHub 可达
        data, st = _http_get(f"{GITHUB_RAW_BASE}/{remote_rel}")
        if st == "ok" and data is not None and _looks_text(data):
            return data
        if st in ("http_403", "conn_err", "http_err"):
            # GitHub 明确失败 → 代理
            data, st = _http_get(f"{proxy_base}/{remote_rel}?token={token}")
            if st == "ok" and data is not None and _looks_text(data):
                return data
            data, st = _http_get(f"{proxy_base}/{rel}?token={token}")
            if st == "ok" and data is not None and _looks_text(data):
                return data
            return None

    # 直接代理
    data, st = _http_get(f"{proxy_base}/{remote_rel}?token={token}")
    if st == "ok" and data is not None and _looks_text(data):
        return data
    data, st = _http_get(f"{proxy_base}/{rel}?token={token}")
    if st == "ok" and data is not None and _looks_text(data):
        return data
    return None


def _version_dict(txt: str) -> dict:
    d = {}
    for line in txt.splitlines():
        line = line.strip()
        if "=" in line:
            k, v = line.split("=", 1)
            d[k.strip()] = v.strip()
    return d


def _read_steam_inf() -> dict | None:
    path = _cs2_game() / config.STEAM_INFO_REL
    if not path.exists():
        return None
    try:
        return _version_dict(path.read_text(encoding="utf-8", errors="replace"))
    except Exception:
        return None


def repair_network(github_first=True, check_version=True, force=False) -> int:
    """网络修复：从 GitHub/代理拉修复文件，对比 steam.inf 版本一致才恢复。"""
    token = _compute_token()
    print("[net] 网络修复 (GitHub → 代理)")

    # 1) 取本地 steam.inf 版本
    local_ver = _read_steam_inf()
    if local_ver is None and not force:
        print("[!] 本地 steam.inf 不存在，无法校验版本。用 --force 跳过。")
        return 2

    # 2) 拉云端 fix_files/steam.inf 对比
    if check_version and not force:
        remote_steam = fetch_remote(config.STEAM_INFO_REL, token, github_first)
        if remote_steam is None:
            print("[!] 获取云端 steam.inf 失败，无法校验，放弃。")
            return 2
        remote_ver = _version_dict(remote_steam.decode("utf-8", "replace"))
        match = (local_ver or {}).get("ClientVersion") == remote_ver.get("ClientVersion")
        if not match:
            print("[✗] 云端版本不一致：")
            print(f"    本地 ClientVersion = {(local_ver or {}).get('ClientVersion')}")
            print(f"    云端 ClientVersion = {remote_ver.get('ClientVersion')}")
            print("    为防止用错版本覆盖 CS2 文件，已取消恢复。")
            return 3
        print("[✓] steam.inf 版本一致，继续恢复")

    # 3) 下载并恢复
    game = _cs2_game()
    total = 0
    for rel in _rel_files():
        data = fetch_remote(rel, token, github_first)
        if data is None:
            print(f"  [!] 无法获取 {rel}（跳过）")
            continue
        dst = game / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes(data)
        print(f"  [✓] 已恢复 {rel}")
        total += 1
    print(f"[net] 网络修复完成，恢复 {total} 个文件")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="CS2 文件修复/备份")
    ap.add_argument("--backup", action="store_true", help="本地备份到 local_backup")
    ap.add_argument("--restore", action="store_true", help="从 local_backup 恢复(本地修复)")
    ap.add_argument("--net", action="store_true", help="网络修复(GitHub/代理)")
    ap.add_argument("--force", action="store_true", help="网络修复跳过 steam.inf 版本校验")
    ap.add_argument("--proxy-only", action="store_true")
    args = ap.parse_args()

    if args.backup:
        return 0 if backup_local() else 1
    if args.restore:
        return 0 if restore_local() else 1
    if args.net:
        return repair_network(github_first=not args.proxy_only, force=args.force)
    ap.print_help()
    return 0


if __name__ == "__main__":
    sys.exit(main())
