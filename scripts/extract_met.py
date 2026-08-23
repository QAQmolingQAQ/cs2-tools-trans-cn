#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
extract_met.py —— 材质编辑器（Material Editor, tools/met.dll）文本提取
=====================================================================
专门提取 CS2 Workshop Tools 裁剪自 met.dll（sdkenginetools.txt 的
m_FriendlyName = "Material Editor"，即材质编辑器）的全部可翻译文本，
并生成/合并翻译表。

为什么单独提供：
  met.dll 是材质编辑器本体，其 UI 文本（材质属性面板、工具提示、节点名、
  富文本帮助）很多不在 hammer.dll 里。用本脚本聚焦提取，避免和其它 DLL
  混在一起难排查"材质编辑器有文本没翻译"。

用法：
  # 提取 met.dll 全部可翻译文本，沿用现有 zh，新串留空
  python extract_met.py

  # 指定 tools 目录（默认 config.TOOLS_DIR）
  python extract_met.py --tools <tools目录>

  # 只分析不写翻译表
  python extract_met.py --dry-run

  # 输出到指定目录（默认 scripts/ ，写 translations/met.json）
  python extract_met.py --outdir <目录>

产物：
  1) met_all_strings.json   —— met.dll 全部字符串 + 偏移 + 分类（审计/补漏）
  2) translations/met.json  —— 只含可翻译 UI 类（menu_short/tooltip_long/
                                 dialog_sentence/format_printf/rich_html_qt/misc），
                                 沿用现有 zh，新句子留空
  3) met_coverage_report.txt —— 覆盖率/缺口报告
"""
from __future__ import annotations

import argparse
import datetime
import json
import re
import sys
import time
from collections import Counter, OrderedDict, defaultdict
from pathlib import Path

try:
    _met_here = Path(__file__).resolve().parent
    for _p in (_met_here, _met_here.parent):  # scripts/ 与项目根（config.py 在上一级）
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

# 复用 extract_strings_all 的扫描/噪声/可翻译判定；classify 来自 analyze_structure
try:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from extract_strings_all import (
        scan_file_both, is_translatable_ui, _load_existing_zh,
    )
    import analyze_structure as _as
    _CLASSIFY = _as.classify
except Exception as e:  # 局部依赖缺失时内联精简兜底，避免脚本完全不可用
    def _scan_missing(path, min_len):         # 简易 ASCII-only 扫描（兜底）
        data = path.read_bytes()
        pat = re.compile(rb"[\x20-\x7e]+")
        out = []
        for m in pat.finditer(data):
            if m.end() - m.start() < min_len:
                continue
            out.append((m.start(), m.group(0).decode("latin1")))
        return out, []
    scan_file_both = _scan_missing

    def is_translatable_ui(s):                # 兜底：宽松放行可打印长串
        return len(s.strip()) >= 4 and not re.match(r"^[%{}\[\])><&|]", s)

    def _load_existing_zh(path):
        try:
            d = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return {}
        return {k: (v.get("zh", "") if isinstance(v, dict) else v)
                for k, v in d.items() if isinstance(k, str)}

    def _CLASSIFY(s):
        return "misc", "其它未分类"


# ---------------------------------------------------------------------------
# met.dll 专用噪声过滤 —— 在通用 is_translatable_ui 基础上，排除 met.dll 里
# 特有的大量符号/库/路径/魔数（它们不是 UI 文本，误翻译会破坏引擎语义）：
#   - Windows API 导入名：api-ms-win-* / ext-ms-win-*
#   - C++ 全局变量：g_xxx / v_(变量)
#   - Qt 虚函数/信号签名：1OnXxx(...) / 0Xxx(...) / 含括号的函数调用
#   - 资源/路径：tools/images/...png、materials\\...、带扩展名路径
#   - zstd/第三方库导出符号：V_ZSTD_* 等
#   - 像素格式/枚举编码：R11G11B10_FLOAT、RGBA8888_UINT 等
#   - 可打印魔数/加密块：J5J5、uPfE9Z、k;J;J 等
#   - 寄存器操作指令：Div R%d <- R%d / R%d 等脚本语言指令
# ---------------------------------------------------------------------------
_MET_NOISE = [
    re.compile(r"^api-ms-win-|^ext-ms-win-", re.I),
    re.compile(r"^g_+[A-Za-z_]"),
    re.compile(r"^[0-9][A-Za-z_]\w*(?:\(|\s*)"),       # Qt 信号/虚函数(vftable 1/2 前缀)
    re.compile(r"^[A-Za-z_]\w*\s*\("),                  # 函数签名/调用
    re.compile(r"^2SIG_|^1SIG_|^0SIG_"),
    re.compile(r"^\{"),                                 # 以 { 开头的配置/代码块
    re.compile(r"^tools/images/"),
    re.compile(r"\.(?:png|jpg|jpeg|gif|svg|ico|cur|vmat|vtex|vmdl|ttf|wav|mp3|dll)$", re.I),
    re.compile(r"^V_ZSTD_|^Z[0-9TKN]|^_Z"),
    re.compile(r"^(?:R\d+G\d+|RGBA|RGB|ARGB|BGR)\d*_?(?:FLOAT|UINT|INT|SINT|UNORM|UBNORM|SNORM|SFLOAT)\d*$"),
    re.compile(r"^(?:Div|Eq|Mul|Add|Sub|Neg|Mov|Floor|Ceil|Round|Abs|Sqrt|Pow|Min|Max|Step|Lerp|SetVar[A-Za-z]*|GetVar[A-Za-z]*)\s+R?%?\d*[A-Z]?"),
    re.compile(r"^[A-Za-z0-9_]{6,}%[A-Za-z0-9_]{6,}%@[A-Za-z0-9_]{2,}$"),
    re.compile(r"^[A-Za-z_]\w*_t$"),                     # C++ 枚举/类型名（xxx_t）
    re.compile(r"^m_[A-Za-z_]"),                        # 成员变量
    re.compile(r"_t$"),
    re.compile(r"[Jj][0-9][Jj]|^[A-Za-z0-9_$]{5,}[JjК][A-Za-z0-9_$]*[Jj]"),
]
_MET_STRUCT_DAZE = ["DigiCert", "www.digicert.com", "CN=", "O=DigiCert", "className", "item_factory", "standard_yielding"]


def _is_met_ui(s: str) -> bool:
    """最终过滤：通用可译 UI ∧ 非 met 专用噪声。"""
    if not is_translatable_ui(s):
        return False
    t = s.strip()
    if not t:
        return False
    if any(p.search(t) for p in _MET_NOISE):
        return False
    if any(x in t for x in _MET_STRUCT_DAZE):
        return False
    return True


def main() -> int:
    ap = argparse.ArgumentParser(description="材质编辑器(met.dll)文本提取")
    ap.add_argument("--tools", type=Path, default=(config.TOOLS_DIR if config else Path(
        r"D:\Steamlibrary\steamapps\common\Counter-Strike Global Offensive\game\bin\win64\tools")))
    ap.add_argument("--outdir", type=Path, default=Path(__file__).parent)
    ap.add_argument("--min-len", type=int, default=4)
    ap.add_argument("--dry-run", action="store_true", help="只统计，不写翻译表")
    args = ap.parse_args()

    met = args.tools / "met.dll"
    if not met.exists():
        print(f"[!] 找不到材质编辑器 DLL: {met}")
        print("    请确认 --tools 指向 tools 目录（含 met.dll）")
        return 2
    args.outdir.mkdir(parents=True, exist_ok=True)
    tdir = args.outdir / "translations"
    tdir.mkdir(exist_ok=True)
    print(f"[*] 大小: {met.stat().st_size:,} bytes")
    t0 = time.time()
    a_found, w_found = scan_file_both(met, args.min_len)

    # 去重合并偏移，UTF-16 来源高位标记
    txt_offsets: dict[str, list[int]] = defaultdict(list)
    for off, s in a_found:
        txt_offsets[s].append(off)
    for off, s in w_found:
        txt_offsets[s].append(off | 0x80000000)

    cat_counter = Counter()
    entries: list[dict] = []
    for s, offs in sorted(txt_offsets.items(), key=lambda kv: (-len(kv[0]), kv[0])):
        cat, desc = _CLASSIFY(s)
        cat_counter[cat] += 1
        entries.append({"text": s, "offsets": offs[:64], "cat": cat, "cat_desc": desc})
    print(f"[+] 扫描 met.dll 完成：唯一字符串 {len(entries):,} 条，用时 {time.time()-t0:.1f}s")

    # 分类统计
    print("\n===== 分类统计 =====")
    for c, n in cat_counter.most_common():
        print(f"  {c:20s} {n:>8,}")

    # 全量落地（审计）
    (args.outdir / "met_all_strings.json").write_text(
        json.dumps({met.stem: entries}, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[✓] met_all_strings.json")

    if args.dry_run:
        print("[dry-run] 不写翻译表。")
        return 0

    # 生成 translations/met.json
    # 策略：保留现有全部译文（out/met.json 等），再并入 met.dll 里新发现的
    # is_translatable_ui 可译串（新串留空）。这样既不丢已有翻译，又能补新文本。
    project_root = Path(__file__).resolve().parent.parent
    transit: list[tuple[Path, str]] = []
    if config is not None:
        transit.append((config.OUT_DIR / "met.json", "out/met.json"))          # 正式译表
        transit.append((config.CN_HOOK_OUT / "translations" / "met.json", "部署目录"))
    transit.append((tdir / "met.json", "scripts/translations"))
    existing: dict[str, str] = {}
    for p, label in transit:
        try:
            if p.exists():
                existing.update(_load_existing_zh(p))
        except Exception:
            pass

    # 1) 现有全保留（含错误/格式串，用户已翻译的）
    table: dict[str, str] = dict(existing)
    # 2) 合并 met.dll 新发现的可译串（不覆盖已有译文；新串留空）——
    #    用 _is_met_ui 排除函数签名/API/符号/路径/魔数等噪声
    for e in entries:
        s = e["text"]
        if _is_met_ui(s) and s not in table:
            table[s] = ""
    ordered = OrderedDict(sorted(table.items(), key=lambda kv: (-len(kv[0]), kv[0])))
    (tdir / "met.json").write_text(
        json.dumps(ordered, ensure_ascii=False, indent=2), encoding="utf-8")

    covered = sum(1 for v in table.values() if v and v.strip())
    new_blank = sum(1 for v in table.values() if not v or not v.strip())
    added = len(table) - len(existing)
    print(f"[✓] translations/met.json: 共 {len(table)} 条 (现有 {len(existing)} + 新补 {added}), "
          f"已有译文 {covered}, 待翻 {new_blank}")

    # 覆盖率报告
    rep = []
    rep.append("=" * 70)
    rep.append("材质编辑器 (Material Editor / met.dll) 提取报告")
    rep.append(f"  生成: {datetime.datetime.now().isoformat(timespec='seconds')}")
    rep.append(f"  模块: {met} ({met.stat().st_size:,} bytes)")
    rep.append(f"  扫描字符串(唯一): {len(entries):,}")
    rep.append("=" * 70)
    rep.append("  分类统计:")
    for c, n in cat_counter.most_common():
        pct = 100.0 * n / len(entries) if entries else 0
        rep.append(f"    {c:20s} {n:>8,}  {pct:>5.1f}%")
    rep.append("-" * 70)
    rep.append(f"  可翻译 UI 类: {len(table):,} 条")
    rep.append(f"    已翻译: {covered:,}")
    rep.append(f"    待翻译(留空): {new_blank:,}")
    rep.append("-" * 70)
    rep.append("  下一步: python llm_translate.py --stem met   翻译新串；")
    rep.append("          python pack_translations.py           打包 runtime 表；")
    rep.append("          python update_translations.py --all   同步到部署目录。")
    (args.outdir / "met_coverage_report.txt").write_text("\n".join(rep), encoding="utf-8")
    print(f"[✓] 报告: {args.outdir/'met_coverage_report.txt'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
