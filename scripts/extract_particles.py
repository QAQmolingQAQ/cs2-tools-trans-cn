#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
extract_particles.py —— 提取 particles.dll 的粒子操作符节点名
----------------------------------------------------------------
CS2 粒子编辑器（Pet）里的操作符名称（如 "Drive CP from global sound float"、
"Remap CP component to CP component"）编译在 **引擎核心模块 particles.dll**，
不在 tools 目录的编辑器 DLL 里。本脚本专门提取该模块的可翻译文本，
生成 translations/particles.json。

用法：
  python extract_particles.py                     # 用 config 定位 particles.dll
  python extract_particles.py --bin-dir <目录>     # 显式指定 bin/win64 目录
  python extract_particles.py --trans <翻译表目录>  # 指定输出翻译表目录
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from collections import OrderedDict
from pathlib import Path

try:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    import config
except Exception:
    config = None

# 复用 extract_strings_all 的分类方法（如果同目录有）
try:
    import extract_strings_all as _E
    is_translatable_ui = _E.is_translatable_ui
except Exception:
    # 内联精简版 is_translatable_ui（兜底）
    _UI_WORD_ALLOW = {"OK", "On", "Off", "Yes", "No", "None", "All", "New", "Open",
                      "Save", "Close", "Delete", "Cancel", "Reset", "Apply", "Undo",
                      "Redo", "Edit", "View", "Help", "File", "Tool", "Menu",
                      "Grid", "Play", "Stop", "Run", "Add", "Cut", "Copy", "Paste"}
    def is_translatable_ui(s):
        if not s or len(s) < 4:
            return False
        if re.match(r"^%[-+ 0#]*\*?\d*[a-zA-Z]", s):
            return False
        if s.strip() in _UI_WORD_ALLOW:
            return True
        if " " not in s:
            # 单 token：只有白名单放行
            return s.strip() in _UI_WORD_ALLOW
        # 多词：含字母，非纯数值
        if not re.search(r"[A-Za-z]{3,}", s):
            return False
        if re.fullmatch(r"[\d\s.,:;\-+]+", s):
            return False
        if any(h in s for h in ("C_INIT", "C_OP", "CParticle", "::", "0x", "http", "\\", "//")):
            return False
        return True


def main() -> int:
    ap = argparse.ArgumentParser(description="提取 particles.dll 粒子节点名")
    ap.add_argument("--bin-dir", type=Path, default=None,
                    help="bin/win64 目录（默认取 config.BIN_WIN64）")
    ap.add_argument("--trans", type=Path, default=None,
                    help="输出 translations 目录（默认 config.TRANSLATIONS_DIR）")
    args = ap.parse_args()

    bin_dir = args.bin_dir or (config.BIN_WIN64 if config else Path(
        r"D:\SteamLibrary\steamapps\common\Counter-Strike Global Offensive\game\bin\win64"))
    if args.trans:
        trans_dir = args.trans
    elif config:
        trans_dir = config.TRANSLATIONS_DIR
    else:
        trans_dir = Path(__file__).resolve().parent.parent / "translations"

    particles = bin_dir / "particles.dll"
    if not particles.exists():
        print(f"[!] 找不到 particles.dll: {particles}")
        print("    请确认 bin/win64 目录，或用 --bin-dir 指定")
        return 1

    print(f"[*] 扫描 {particles} ...")
    data = particles.read_bytes()
    # 提取可读 ASCII 串
    table = {}
    for m in re.finditer(rb"[\x20-\x7e]+", data):
        if m.end() - m.start() < 4:
            continue
        s = m.group(0).decode("latin1")
        if is_translatable_ui(s):
            table[s] = ""

    trans_dir.mkdir(parents=True, exist_ok=True)
    ordered = OrderedDict(sorted(table.items(), key=lambda kv: (-len(kv[0]), kv[0])))
    out = trans_dir / "particles.json"
    json.dump(ordered, open(out, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
    print(f"[✓] 已生成 {out}: {len(ordered)} 条")
    print("    下一步: python llm_translate.py --stem particles  翻译")
    return 0


if __name__ == "__main__":
    sys.exit(main())
