#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
extract_core.py —— 提取 assets/material 核心 DLL 的 UI 文本
============================================================
材质编辑器（met.dll, Material Editor）的许多属性面板文本，实际由
game/bin/win64 里的**核心 DLL** 提供（与 particles 同理 —— 文本宿主
不在 tools 目录，而在 core bin 的共享工具模块里）。这些 DLL 长期未被
扫描，导致材质/资产编辑器的部分文本没有中文。

本脚本扫描这些 core bin DLL，提取可翻译 UI 文本，生成翻译表。

覆盖模块（默认在 game/bin/win64 下）：
  - assetpreview.dll        —— 资产预览 / 属性面板
  - assetrename.dll         —— 资产重命名 / 批量改名对话框
  - modeldoc_utils.dll      —— 模型/材质编辑器共用工具文本
  - modeldoc_editor.dll     —— 模型文档编辑器（vmat/vmdl）
  - toolscenenodes.dll      —— 3D 场景节点 / 属性
  - toolframework2.dll      —— 工具框架 UI
  - materialsystem2.dll     —— 材质系统
  - resourcecompiler.dll    —— 资源编译器

用法：
  python extract_core.py                    # 提取默认清单
  python extract_core.py --dll assetpreview modeldoc_utils   # 指定 DLL
  python extract_core.py --dry-run          # 只统计不写表
  python extract_core.py --min-len 4

产物：
  translations/<stem>.json   —— 每个 DLL 的可译 UI 表（沿用现有 zh，新串留空）
  translations/common.json   —— 跨 2+ DLL 的公共 UI 词（合并）
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from collections import Counter, OrderedDict, defaultdict
from pathlib import Path

try:
    _here = Path(__file__).resolve().parent
    for _p in (_here, _here.parent):
        if str(_p) not in sys.path:
            sys.path.insert(0, str(_p))
    import config
except Exception:
    config = None

if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

# 复用 extract_strings_all 的扫描/过滤；extract_met 里加了 _is_met_ui 噪声增强
try:
    from extract_strings_all import scan_file_both, _load_existing_zh
    from analyze_structure import classify as _CLASSIFY
except Exception:
    def scan_file_both(path, ml):
        data = path.read_bytes()
        pat = re.compile(rb"[\x20-\x7e]{4,}")
        return [(m.start(), m.group(0).decode("latin1")) for m in pat.finditer(data)], []
    def _load_existing_zh(p):
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
            return {k: (v.get("zh", "") if isinstance(v, dict) else v) for k, v in d.items()}
        except Exception:
            return {}
    def _CLASSIFY(s):
        return "misc", "其它"

DEFAULT_DLLS = [
    "assetpreview.dll", "assetrename.dll", "modeldoc_utils.dll",
    "modeldoc_editor.dll", "toolscenenodes.dll", "toolframework2.dll",
    "materialsystem2.dll", "resourcecompiler.dll",
    "met.dll", "hammer.dll", "sdkbase.dll",
]

# 复用 extract_met 的 met 噪声增强（函数/签名/符号放这里不合适，这里复用通用即可）
from extract_strings_all import is_translatable_ui


def main() -> int:
    ap = argparse.ArgumentParser(description="提取 assets/material 核心 DLL UI 文本")
    _def_dirs = ([(config.BIN_WIN64 if config else None),
                  (config.TOOLS_DIR if config else None)])
    _def_dirs = [d for d in _def_dirs if d]
    ap.add_argument("--dir", action="append", type=Path, default=_def_dirs or [
        Path(r"D:\SteamLibrary\steamapps\common\Counter-Strike Global Offensive\game\bin\win64"),
        Path(r"D:\SteamLibrary\steamapps\common\Counter-Strike Global Offensive\game\bin\win64\tools"),
    ], help="扫描目录（可多次；默认 bin/win64 + tools）")
    ap.add_argument("--dll", nargs="*", default=None, help="指定 DLL stem（默认全部默认清单）")
    ap.add_argument("--outdir", type=Path, default=Path(__file__).parent)
    ap.add_argument("--min-len", type=int, default=4)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--index", action="store_true",
                    help="额外把所有 core DLL 全量文本写进 strings_all_dll.json 的对应模块 "
                         "（供 collect_text.py 做 host 模块定位，不强制翻译全部）")
    ap.add_argument("--only-index", action="store_true",
                    help="只生成/更新 strings_all_dll.json 定位索引，不写 translations 表格（推荐配合 --index）")
    args = ap.parse_args()

    if not args.dir or not any(d.exists() for d in args.dir):
        print(f"[!] 未提供有效扫描目录: {[str(d) for d in args.dir]}")
        return 2

    dll_names = [f"{d}.dll" if not d.endswith(".dll") else d for d in (args.dll or DEFAULT_DLLS)]
    # 在多个目录里按名查找首个存在的
    exist: list[Path] = []
    found_map: dict[str, Path] = {}
    for n in dll_names:
        for d in args.dir:
            p = d / n
            if p.exists():
                found_map[n] = p
                exist.append(p)
                break
    missing = [n for n in dll_names if n not in found_map]
    if missing:
        print(f"[!] 缺失 DLL: {missing}")
    if not exist:
        print("[!] 没有可用 DLL")
        return 1
    for p in exist:
        print(f"  用 {p} ({p.stat().st_size:,} bytes)")

    args.outdir.mkdir(parents=True, exist_ok=True)
    tdir = args.outdir / "translations"
    tdir.mkdir(exist_ok=True)

    occ: dict[str, set[str]] = defaultdict(set)
    per_dll: dict[str, list[str]] = {}
    per_dll_full: dict[str, list[dict]] = {}   # 全量文本（含非 UI）用于 --index 定位
    t0 = time.time()
    for p in exist:
        stem = p.stem
        a, w = scan_file_both(p, args.min_len)
        txts = []
        for off, s in a:
            txts.append(s)
        for off, s in w:
            txts.append(s)
        uniq = list(dict.fromkeys(txts))  # 保序去重
        # 过滤可译 UI
        ui = [s for s in uniq if is_translatable_ui(s)]
        per_dll[stem] = ui
        per_dll_full[stem] = [{"text": s, "cat": "misc", "cat_desc": "core-index"} for s in uniq]
        for s in ui:
            occ[s].add(p.name)
        print(f"  [*] {stem}: 唯一 {len(uniq)} 可译UI {len(ui)}")
    print(f"[+] 扫描完成 {time.time()-t0:.1f}s")

    if args.dry_run:
        for stem, ui in sorted(per_dll.items()):
            print(f"  {stem}.json 可译 {len(ui)} 条")
        print("[dry-run] 不写表。")
        return 0

    # 写每个 DLL 的表（沿用现有 zh，新串留空）
    if not args.only_index:
        # 写每个 DLL 的表（沿用现有 zh，新串留空）
        for stem, ui in sorted(per_dll.items()):
            old = _load_existing_zh(tdir / f"{stem}.json")
            table = {s: old.get(s, "") for s in ui}
            ordered = OrderedDict(sorted(table.items(), key=lambda kv: (-len(kv[0]), kv[0])))
            (tdir / f"{stem}.json").write_text(
                json.dumps(ordered, ensure_ascii=False, indent=2), encoding="utf-8")
            covered = sum(1 for v in ordered.values() if v and v.strip())
            print(f"  [✓] {stem}.json: {len(ordered)} 条 (已译 {covered}, 待翻 {len(ordered)-covered})")

        # common.json：跨 2+ DLL 公共串
        common_old = _load_existing_zh(tdir / "common.json")
        common_tbl = {}
        for s, dlls in occ.items():
            if len(dlls) >= 2:
                common_tbl[s] = common_old.get(s, "")
        ordered_c = OrderedDict(sorted(common_tbl.items(), key=lambda kv: (-len(kv[0]), kv[0])))
        (tdir / "common.json").write_text(json.dumps(ordered_c, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"  [✓] common.json: {len(ordered_c)} 条 (跨 {len(occ)}, 去重)")
    else:
        print("  [--only-index] 不写 translations 表格，仅生成定位索引。")

    # --index：把 core DLL 全量文本合并进 strings_all_dll.json（供 collect_text 定位 host 模块）
    if args.index:
        idx_path = args.outdir / "strings_all_dll.json"
        idx: dict[str, list] = {}
        if idx_path.exists():
            try:
                _d = json.loads(idx_path.read_text(encoding="utf-8"))
                if isinstance(_d, dict):
                    idx = _d
            except Exception:
                idx = {}
        for stem, full in per_dll_full.items():
            idx[stem] = full  # 覆盖对应模块（以 core 为准）
        idx_path.write_text(json.dumps(idx, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"[✓] strings_all_dll.json: 已含 {len(idx)} 模块（含 core DLL），供 collect_text 定位")
    return 0


if __name__ == "__main__":
    sys.exit(main())
