#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
patch_fgd_temp.py —— 临时替换 FGD 文件实现汉化（关闭时恢复）

思路（不永久修改 CS2 文件）：
  Hammer 加载的 FGD 实体定义是纯文本 .fgd。本脚本用翻译表把引号内的
  助读/帮助文本替换成中文，**临时**替换原 FGD 文件；Hammer 启动即显示中文。
  退出 hammer 后调用 --restore 恢复原文件（已做备份）。

用法：
  # 启动 hammer 前，应用中文 FGD（备份原文件，生成中文版替换）
  python patch_fgd_temp.py --apply

  # 退出 hammer 后，恢复原 FGD
  python patch_fgd_temp.py --restore

  # 只看会替换哪些（不写盘）
  python patch_fgd_temp.py --dry-run

  # 指定游戏目录 / 翻译表目录
  python patch_fgd_temp.py --apply --game <game根目录> --trans <翻译表目录>

安全性：
  - 只替换 "..." 引号内、整串精确命中翻译表的文本（英文帮助句）。
  - 类名/属性名/路径/数字/语法符号一律不动。
  - 原文件先备份到 <fgd>.orig 再替换；--restore 用备份还原。
  - 替换前若检测到 hammer/cs2 在运行会拒绝（文件被占用/避免热修改）。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
import glob
from pathlib import Path

# 读取项目根 config.py（统一路径配置）
try:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    import config
except Exception:
    config = None

if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

DEFAULT_GAME = config.CS2_GAME if config else Path(
    r"D:\SteamLibrary\steamapps\common\Counter-Strike Global Offensive\game")
DEFAULT_TRANS = (config.CN_HOOK_OUT / "translations") if config else (
    Path(__file__).parent / "cn_hook" / "out" / "translations")


def load_translation_map(trans_dir: Path) -> dict[str, str]:
    """把 translations/*.json（含 *_fgd）合并成 {英文: 中文}，只取非空值。"""
    m: dict[str, str] = {}
    if not trans_dir.exists():
        print(f"[!] 翻译表目录不存在: {trans_dir}")
        return m
    for f in sorted(glob.glob(str(trans_dir / "*.json"))):
        try:
            d = json.load(open(f, encoding="utf-8"))
        except Exception as e:
            print(f"   [!] 跳过 {os.path.basename(f)}: {e}")
            continue
        for k, v in d.items():
            if isinstance(k, str) and isinstance(v, str) and v.strip():
                m[k] = v
    return m


def escape_fgd(s: str) -> str:
    """把译文转义成 FGD 引号字符串可安全承载的形式。

    FGD 引号串里的特殊字符需转义：
      - 双引号 "  → \"  （否则提前结束字符串）
      - 反斜杠 \  → \\  （否则被当转义前缀）
    LLM 常把换行误译成字面 "\\n"（反斜杠+n 两字符），这里规范化为真正的
    反斜杠+n（FGD 转义换行），避免"反斜杠后面跟别的字符"变成未知转义而破坏解析。
    """
    out = []
    i = 0
    n = len(s)
    while i < n:
        c = s[i]
        if c == '"':
            out.append('\\"')
        elif c == '\\':
            # 若是 "\\n" 或 "\\r" 或 "\\t" 这种 LLM 误写的字面转义，规范化为单反斜杠形式
            if i + 1 < n and s[i + 1] in 'nrt':
                out.append('\\' + s[i + 1])
                i += 1
            else:
                out.append('\\\\')
        else:
            out.append(c)
        i += 1
    return "".join(out)


def _is_technical_value(s: str) -> bool:
    """判断引号内容是否为「技术值」——绝不能翻译，否则破坏 FGD 语义。

    需跳过的：
      - 单 token 标识符（无空格、无分隔符）：filter_type 的值如 "toolsMaterial"、
        类名、属性名、flag 名等。
      - 路径 / 资源引用：含 / 且带扩展名（.vmat .vmdl .fgd .png .txt 等）、
        或 material= / model= / sound= 等字段的值。
      - 纯数字 / 数值。
    """
    t = s.strip()
    if not t:
        return True
    # 路径/资源引用（含扩展名）
    if re.search(r"\.(vmat|vmdl|vmdl_c|vtex|vpcf|vmap|vsnd|vts|vfx|txt|json|res|kv3|vdata|fgd|png|tga|wav|mp3|spr|mdl|wav)\b", t, re.I):
        return True
    # 含反斜杠路径
    if "\\" in t:
        return True
    # 单 token（无空格、无 / 无 :）→ 标识符
    if " " not in t and "/" not in t and ":" not in t:
        # 但纯英文多字母词如 "Disable" "On" 是 UI 词，允许翻译（它们通常不在这里出现）
        return True
    # 数值
    if re.fullmatch(r"[\d\s.,:;\-+]+", t):
        return True
    return False


def translate_fgd_content(content: str, tr: dict[str, str]) -> str:
    """遍历 '...' ，若引号内整串命中翻译表且非技术值，则替换成中文（转义后），否则保留。

    安全策略：
      - @ 开头的指令行（@VisGroupFilter / @include / @PointClass / @SolidClass / @BaseClass ...）
        整行不翻译：其引号内是 filter_type/material/tag/group 等技术关联字段，翻译会破坏
        Hammer 的分组/类型匹配。
      - 普通属性/定义行的引号内容：单 token / 路径 / 数值 不译，多词助读文本译。
    """
    lines = content.splitlines(keepends=True)
    out_lines = []
    for line in lines:
        stripped = line.lstrip()
        if stripped.startswith('@'):
            # 指令行整行保留
            out_lines.append(line)
            continue
        # 普通行：逐引号替换
        s = line
        buf = []
        i = 0
        n = len(s)
        while i < n:
            if s[i] == '"':
                j = i + 1
                while j < n and s[j] != '"':
                    if s[j] == '\\' and j + 1 < n:
                        j += 2
                    else:
                        j += 1
                if j >= n:
                    buf.append(s[i:])
                    break
                inner = s[i + 1:j]
                if _is_technical_value(inner):
                    buf.append(s[i:j + 1])
                else:
                    zh = tr.get(inner)
                    if zh:
                        buf.append('"' + escape_fgd(zh) + '"')
                    else:
                        buf.append(s[i:j + 1])
                i = j + 1
            else:
                buf.append(s[i])
                i += 1
        out_lines.append("".join(buf))
    return "".join(out_lines)


def find_fgd_files(game: Path) -> list[Path]:
    return sorted(game.rglob("*.fgd"))


def is_hammer_running() -> bool:
    import subprocess
    r = subprocess.run(["tasklist", "/FI", "IMAGENAME eq cs2.exe"], capture_output=True, text=True, encoding="utf-8", errors="ignore")
    out = r.stdout or ""
    # 有 cs2.exe 行且不是 "信息: 没有运行的任务"
    return "cs2.exe" in out and "没有运行" not in out


def main() -> int:
    ap = argparse.ArgumentParser(description="临时替换 FGD 文件汉化（可恢复）")
    ap.add_argument("--apply", action="store_true", help="备份并替换为中文 FGD")
    ap.add_argument("--restore", action="store_true", help="用备份恢复原 FGD")
    ap.add_argument("--dry-run", action="store_true", help="只打印将替换的内容，不写盘")
    ap.add_argument("--game", type=Path, default=DEFAULT_GAME, help="CS2 game 根目录")
    ap.add_argument("--trans", type=Path, default=DEFAULT_TRANS, help="translations 目录")
    args = ap.parse_args()

    if not args.apply and not args.restore and not args.dry_run:
        ap.error("请指定 --apply / --restore / --dry-run 之一")

    if args.apply or args.dry_run:
        if args.apply and is_hammer_running():
            print("[!] 检测到 cs2.exe 正在运行。请先关闭 hammer 再 apply（文件被占用/避免热修改）。")
            return 1
        tr = load_translation_map(args.trans)
        print(f"[*] 翻译表: {len(tr)} 条")
        fgds = find_fgd_files(args.game)
        if not fgds:
            print(f"[!] 未找到 FGD 文件: {args.game}")
            return 1
        print(f"[*] 找到 {len(fgds)} 个 FGD")
        total_hits = 0
        for f in fgds:
            try:
                content = f.read_text(encoding="utf-8", errors="replace")
            except Exception as e:
                print(f"   [!] 读取失败 {f}: {e}")
                continue
            translated = translate_fgd_content(content, tr)
            n_hits = sum(1 for m in re.finditer(r'"([^"]{1,300})"', content) if tr.get(m.group(1)))
            if n_hits > 0:
                total_hits += n_hits
                rel = f.relative_to(args.game)
                if args.dry_run:
                    print(f"   [DRY] {rel}: 将替换 {n_hits} 处")
                else:
                    # 备份原文件
                    bak = f.with_suffix(f.suffix + ".orig")
                    if not bak.exists():
                        shutil.copy2(f, bak)
                        print(f"   [备份] -> {bak.name}")
                    f.write_text(translated, encoding="utf-8")
                    print(f"   [✓] {rel}: 替换 {n_hits} 处")
        print(f"\n[+] 共将替换 {total_hits} 处助读文本。")
        if not args.dry_run:
            print("    现在可启动 hammer 查看中文 FGD。退出后运行 --restore 恢复。")
        return 0

    if args.restore:
        fgds = find_fgd_files(args.game)
        restored = 0
        for f in fgds:
            bak = f.with_suffix(f.suffix + ".orig")
            if bak.exists():
                shutil.copy2(bak, f)
                bak.unlink()
                restored += 1
                print(f"   [✓] 恢复 {f.relative_to(args.game)}")
        if restored == 0:
            print("[*] 没有需要恢复的 FGD（无 .orig 备份）。")
        else:
            print(f"[+] 已恢复 {restored} 个 FGD 原文件。")
        return 0

    return 0


if __name__ == "__main__":
    sys.exit(main())
