#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
extract_strings_all.py —— 全面版字符串/文本提取（重写 collect_and_trans/extract_strings.py）

目标：解决“旧版总有文本没翻译” —— 旧版 extract_strings.py 用严格的关键词规则
(UI_KEYWORDS + is_ui_text) 过滤，结果：
  - hammer.dll 只保留 ~5.5k 条，且混入了大量 OpenSSL/protobuf/EXR 库串（没过滤干净）；
  - 真实 UI 文本（长 Tooltip、属性说明、菜单/面板标题）里有很多不满足“≥2 个 UI 关键词”
    或“标题式大小写”规则的，被误杀了。

本脚本重写逻辑：
  1) 扫描**所有** ASCII(0x20-0x7E)/UTF-16LE 字符串（含偏移），不按关键词预过滤；
  2) 用 analyze_structure.py 的 11 类分类器（menu_short/tooltip_long/dialog_sentence/
     format_printf/rich_html_qt/path_resource/tech_grammar/tokens_grammar/numeric_id/
     log_error_warning/kv3_error/misc）对每条打标签；
  3) 生成三个产物：
       strings_all_dll.json       —— 每个 DLL 的全部字符串 + 偏移 + 分类（机器可读，供审计/补漏）
       translations/<stem>.json   —— 只含“可翻译 UI 类”（menu_short/tooltip_long/
                                      dialog_sentence/format_printf/rich_html_qt/misc，
                                      排除库/资源/代码类），沿用旧翻译表的 zh，新句子留空
       strings_coverage_report.txt—— 与旧 strings_per_dll.json 对比，量化缺口

用法：
  python extract_strings_all.py [--tools <目录>] [--min-len 6] [--outdir .]
  python extract_strings_all.py --compare strings_per_dll.json   # 对比旧提取缺口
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

# ---------------------------------------------------------------------------
# 分类器：复用 analyze_structure.py 的 11 类，避免重复维护两份规则
# ---------------------------------------------------------------------------
def _import_classify():
    try:
        from analyze_structure import classify as _c, RULES as _R
        return _c, _R
    except Exception:
        # 内联一份精简兜底（仅为不崩，正式用 analyze_structure 的）
        def _fallback(text: str):
            return "misc", "其它未分类"
        return _fallback, None

_CLASSIFY, _RULES = _import_classify()

# 可翻译类（真正面向用户的 UI 文本）—— 库/路径/代码/ID类不放进翻译表
TRANSLATABLE_CATS = {
    "menu_short", "tooltip_long", "dialog_sentence",
    "format_printf", "rich_html_qt", "misc",
}
# 明确不翻译类（保留原文，只审计）
NON_TRANSLATABLE_CATS = {
    "path_resource", "tech_grammar", "tokens_grammar", "numeric_id",
    "log_error_warning", "kv3_error",
}

# ---------------------------------------------------------------------------
# 代码 / 符号噪声检测：即便分类器判成 misc/menu_short，也要从这里排除出“可翻译输出”。
# 这些是 C++ RTTI/模板实例化/导出符号/指令字节，绝不是 UI 文本。
# ---------------------------------------------------------------------------
_NOISE_PATTERNS = [
    re.compile(r"^\."),                        # .?AV.. （RTTI 类型描述） / .rdata / .text ...
    re.compile(r"\?\?|_Z[0-9TKN]|@@"),
    re.compile(r"<lambda_|<lambda|\.\.\.\.+"),
    re.compile(r"CUtlVector|CUtlSymbol|CUtlMemory|CUtlLeanVector|CUtlBlockVector|\(void\)"),
    re.compile(r"::[A-Za-z_]\w*(?:::[A-Za-z_]\w*){1,}"),
    re.compile(r"\b(?:nullptr|this|factory|singleton|vftable|std::)\b"),
    re.compile(r"^[0-9A-Za-z\$\(\\\.]{1,2}$"),  # 超短符号
]
_NOISE_HARDCODED = (
    "??", "lambda_", "CUtlVector", "CUtlMemory", "CUtlLean", "?AV", "?A0",
    "QueryBakedVertexLighting", "ProjectPolygonsOntoTriangles", "CParallel",
    "vftable", "type_info", "@@Z", "@@YA", "@@QEAA",
)
# 可信的第三方库/系统内部串（几乎不可能是面向用户的 UI）。命中即排除。
_LIB_TERMS = (
    # OpenSSL / crypto
    "PSS PARAMETERS", "SIGNATURE ALGORITHM", "smime.p7s", "p7s", "X509v3",
    "Subject Alternative Name", "Issuer:", "Serial Number", "ASN.1", "DER",
    "PEM", "cipher suite", "Cipher Suites", "ECDHE", "TLS ", "ssl3_", "tls1",
    # protobuf
    "protobuf", "Protocol Buffer", "Reflection", "FieldDescriptor",
    "MessageDescriptor", "WireFormatLite", "has required fields",
    # CRT / iostream / C++ std
    "iostream", "ios_base::", "bad_alloc", "bad_cast", "bad locale",
    "String too long", "codecvt", "localeconv",
    # EXR / image
    "openexr", "Imf::", "dataWindow", "pixelAspectRatio", "channels",
    # intl / codecvt
    "__crt", "corecrt",
    # 内部断言 / 调试日志 / 代码片段
    "CHECK failed", "GeneratedDatabase", "iGreen", "iBlue", "iRed", "a_uiRadius",
    "CRT: Not enough memory", "strerror", "lexer->", "no lexer rules",
    "FBX Node Attribute", "not an SMD", "dmedag", "unknown joint id",
    "warning! ", "Warning! ", "ERROR! ", "not enough memory",
)


# 常识性 UI 短词：即使很短的纯字母词也放行（不当作噪声）
_UI_WORD_ALLOW = {
    "OK", "Ok", "ok", "On", "Off", "Yes", "No", "None", "All", "New", "Open",
    "Save", "Close", "Delete", "Cancel", "Reset", "Apply", "Undo", "Redo",
    "Edit", "View", "Help", "File", "Tool", "Menu", "Grid", "Play", "Stop",
    "Run", "Add", "Cut", "Copy", "Paste", "Zoom", "Fit", "Up", "Down",
}


def is_code_noise(s: str) -> bool:
    if not s:
        return True
    if s.strip() in _UI_WORD_ALLOW:
        return False
    low = s.lower()
    if any(p.search(s) for p in _NOISE_PATTERNS):
        return True
    if any(h in s for h in _NOISE_HARDCODED):
        return True
    if any(t.lower() in low for t in _LIB_TERMS):
        return True

    n = len(s)

    # ---- 可打印字符表 dump（正向/反向全表，或长连续大写字母序列）----
    # 正向/反向全表片段
    if ("abcdefghijklmnopqrstuvwxyz" in low
            or "zyxwvutsrqponmlk" in low          # 反向表前缀(含被截断变体)
            or "ABCDEFGHIJKLMNOPQRSTUVWXYZ" in s
            or "ZYXWVUTSRQPONMLKJIHGFEDCBA" in s):
        return True
    if s.startswith(' !"#$%&\'()*+,-./0123456789') or s.startswith("~}|{zyxwvuts"):
        return True
    # 长连续大写序列（可打印表被截断的变体，如 ...KLLMNOPQRSTUVWXY[]_`bdefhjlnprtvz|~）
    if re.search(r"[A-Z]{8,}", s):
        return True

    # ---- 字母 / 符号占比判定 ----
    letters = sum(1 for c in s if c.isascii() and c.isalpha())
    has_space = ' ' in s

    # 纯符号串（几乎无字母）
    if n >= 2 and letters == 0:
        return True
    # 含指令字节特征（~ ` @ $ \ ^）的串 → 几乎总是指令/符号噪音
    if re.search(r"[~`@\$\\^]", s):
        # C++ 析构函数日志（~ClassName destructor / ::~Class）→ 内部调试，非 UI
        if re.search(r"::~[A-Za-z_]|~[A-Za-z_][A-Za-z0-9_]*\s*(?:destructor|\(|:)", s) and len(s) > 16:
            return True
        # 但长句里的 @（如邮箱、@符号）要放过 → 只在短串/低字母时判噪声
        if n <= 16 or letters / n < 0.50:
            return True
    # 密集符号串（如 u<g~l<it[<ntP<ot,<pt —— 指令字节）
    if not has_space and re.search(r"(?:<|>|\[|\]|\{|\}|\(|\)|&|\||\+|-){4,}", s):
        return True
    # 短串(<=12)且无空格：字母占比需很高才当作真实词条
    if n <= 12 and not has_space and letters / n < 0.70:
        return True
    # 一般：字母占比过低 → 符号/hex 噪声
    if letters / n < 0.40:
        return True
    return False


def is_translatable_ui(s: str) -> bool:
    """只有既落入可翻译类、又不是代码符号噪声、又不是日志/模板片段的，才进 translations 表。"""
    if is_code_noise(s):
        return False
    # 以 printf 格式符开头的串（%s %d %i %*s %lu 等）→ 日志/格式化模板片段，不是完整 UI 句子
    if re.match(r"^%[-+ 0#]*\*?\d*\.?\d*[a-zA-Z]", s):
        return False
    # 极短无空格串（<=5 字符，如 File/Save/Edit/Help/Open 等菜单词）：
    # 只有在 UI 白名单里才放行，否则视为标识符/噪声（避免 min-len 降到 4 后引入垃圾）
    stripped = s.strip()
    if len(stripped) <= 5:
        # 去空白后仍 <=5：必须是白名单内的纯词条；含内部空白/符号则拒
        if " " in stripped or not stripped.isalpha():
            return False
        return stripped in _UI_WORD_ALLOW
    cat, _ = _CLASSIFY(s)
    return cat in TRANSLATABLE_CATS


# ---------------------------------------------------------------------------
# 二进制扫描：ASCII + UTF-16LE，带偏移
# ---------------------------------------------------------------------------
ASCII_RE = re.compile(rb"[\x20-\x7e]+")
WIDE_RE = re.compile(rb"(?:[\x20-\x7e]\x00)+")


def scan_file_both(path: Path, min_len: int) -> tuple[list[tuple[int, str]], list[tuple[int, str]]]:
    data = path.read_bytes()

    ascii_found: list[tuple[int, str]] = []
    for m in ASCII_RE.finditer(data):
        if m.end() - m.start() < min_len:
            continue
        try:
            s = m.group(0).decode("latin1")
        except Exception:
            continue
        ascii_found.append((m.start(), s))

    wide_found: list[tuple[int, str]] = []
    for m in WIDE_RE.finditer(data):
        chars = (m.end() - m.start()) // 2
        if chars < min_len:
            continue
        try:
            s = m.group(0).decode("utf-16le")
        except Exception:
            continue
        wide_found.append((m.start(), s))

    return ascii_found, wide_found


# ---------------------------------------------------------------------------
# 分类：返回 (cat_key, cat_desc)
# ---------------------------------------------------------------------------
def classify(text: str) -> tuple[str, str]:
    return _CLASSIFY(text)


# ---------------------------------------------------------------------------
# 旧翻译表合并（保留已有的 zh）
# ---------------------------------------------------------------------------
def _load_existing_zh(path: Path) -> dict[str, str]:
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    out: dict[str, str] = {}
    for k, v in data.items():
        if not isinstance(k, str):
            continue
        if isinstance(v, dict):
            v = v.get("zh", "")
        if isinstance(v, str) and v.strip():
            out[k] = v.strip()
    return out


# ---------------------------------------------------------------------------
# 读取旧 strings_per_dll.json（对比缺口用）
# ---------------------------------------------------------------------------
def _load_old_perdll(path: Path) -> dict[str, set[str]]:
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    out: dict[str, set[str]] = {}
    for k, arr in data.items():
        if isinstance(k, str) and isinstance(arr, list):
            out[k] = {str(x) for x in arr}
    return out


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------
def main() -> int:
    ap = argparse.ArgumentParser(description="全面版 CS2 Workshop Tools DLL 文本提取")
    ap.add_argument("--tools", type=Path, default=(config.TOOLS_DIR if config else Path(
        r"D:\Steamlibrary\steamapps\common\Counter-Strike Global Offensive\game\bin\win64\tools")))
    ap.add_argument("--outdir", type=Path, default=Path(__file__).parent)
    ap.add_argument("--min-len", type=int, default=4,
                    help="最短字符串长度（默认 4）。设成 4 能抓到 File/Save/Edit 等短菜单词；"
                         "短串会经 _UI_WORD_ALLOW 白名单把关，垃圾不会进表")
    ap.add_argument("--compare", type=Path, default=None,
                    help="旧的 strings_per_dll.json，用于输出缺口对比报告")
    args = ap.parse_args()

    if not args.tools.exists():
        print(f"[!] tools 目录不存在：{args.tools}")
        return 2
    args.outdir.mkdir(parents=True, exist_ok=True)
    tdir = args.outdir / "translations"
    tdir.mkdir(exist_ok=True)

    dlls = sorted(p for p in args.tools.glob("*.dll"))
    if not dlls:
        print("[!] 没有 DLL")
        return 1

    per_dll_full: dict[str, list[dict]] = {}   # stem -> [{text, offsets:[..], cat, cat_desc}]
    per_dll_cat: dict[str, Counter] = defaultdict(Counter)
    agg: Counter[str] = Counter()
    occurrences: dict[str, set[str]] = defaultdict(set)

    t0 = time.time()
    for dll in dlls:
        stem = dll.name[:-4]
        print(f"  扫描 {dll.name} ... ", end="", flush=True)
        a_found, w_found = scan_file_both(dll, args.min_len)

        # 去重文本，合并偏移
        txt_offsets: dict[str, list[int]] = defaultdict(list)
        for off, s in a_found:
            txt_offsets[s].append(off)
        for off, s in w_found:
            txt_offsets[s].append(off | 0x80000000)  # 高位标记 UTF-16 来源

        entries = []
        for s, offs in sorted(txt_offsets.items(), key=lambda kv: (-len(kv[0]), kv[0])):
            cat, desc = classify(s)
            entries.append({"text": s, "offsets": offs[:64], "cat": cat, "cat_desc": desc})
            per_dll_cat[stem][cat] += 1
            agg[s] += 1
            occurrences[s].add(dll.name)

        per_dll_full[stem] = entries
        print(f"{len(entries)} 条")

    print(f"[+] 扫描完成，唯一字符串 {len(agg):,} 条，用时 {time.time()-t0:.1f}s")

    # ---- 1) strings_all_dll.json（全量 + 分类 + 偏移）----
    (args.outdir / "strings_all_dll.json").write_text(
        json.dumps(per_dll_full, ensure_ascii=False, indent=2), encoding="utf-8")

    # ---- 2) translations/<stem>.json（只含可翻译 UI 类 ∩ 非代码噪声，保留旧 zh）----
    for stem, entries in per_dll_full.items():
        old = _load_existing_zh(tdir / f"{stem}.json")
        table: dict[str, str] = {}
        for e in entries:
            if not is_translatable_ui(e["text"]):
                continue
            table[e["text"]] = old.get(e["text"], "")
        ordered = OrderedDict(sorted(table.items(), key=lambda kv: (-len(kv[0]), kv[0])))
        (tdir / f"{stem}.json").write_text(
            json.dumps(ordered, ensure_ascii=False, indent=2), encoding="utf-8")

    # common.json：跨 2+ DLL 的可翻译且非代码噪声串
    common_old = _load_existing_zh(tdir / "common.json")
    common_tbl: dict[str, str] = {}
    multi = {s for s, dlls in occurrences.items() if len(dlls) >= 2}
    for s in multi:
        if not is_translatable_ui(s):
            continue
        common_tbl[s] = common_old.get(s, "")
    common_tbl = OrderedDict(sorted(common_tbl.items(), key=lambda kv: (-len(kv[0]), kv[0])))
    (tdir / "common.json").write_text(json.dumps(common_tbl, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"[✓] strings_all_dll.json: {(args.outdir/'strings_all_dll.json')}")
    print(f"[✓] translations/*.json (可翻译 UI 类): {tdir}")

    # ---- 3) 分类统计（控制台）----
    print("\n===== 分类统计（全部字符串） =====")
    allcat: Counter = Counter()
    for st, cc in per_dll_cat.items():
        for c, n in cc.most_common():
            allcat[c] += n
    for c, n in allcat.most_common():
        pct = 100.0 * n / len(agg) if agg else 0
        print(f"  {c:20s} {n:>8,}  {pct:>5.1f}%")

    # ---- 4) 缺口对比报告 ----
    report_lines: list[str] = []
    report_lines.append("=" * 78)
    report_lines.append("CS2 Workshop Tools 文本覆盖率对比报告（旧 vs 本脚本）")
    report_lines.append(f"  生成时间: {datetime.datetime.now().isoformat(timespec='seconds')}")
    report_lines.append("=" * 78)
    if args.compare and args.compare.exists():
        old_perdll = _load_old_perdll(args.compare)
        report_lines.append(f"\n旧提取来源: {args.compare} ({len(old_perdll)} 个模块)")
        report_lines.append(f"\n{'DLL':26s} {'旧提取':>8s} {'新全量':>8s} {'旧-新缺':>8s}  说明")
        tot_old = tot_new = tot_miss = 0
        for stem in sorted(per_dll_full.keys()):
            old_fn = next((k for k in old_perdll if k.lower().split('.')[0] == stem), stem + ".dll")
            old_n = len(old_perdll.get(old_fn, set()))
            # 新的“可翻译 + 保留了库串也被抓到的”全量
            new_n = len(per_dll_full[stem])
            missing = 0
            # 旧里抓到、但新全量里没有（理论上不该发生；仅当 min-len 差异时才可能）
            new_set = {e["text"] for e in per_dll_full[stem]}
            # “缺口”= 新全量比旧多出的、且属于可翻译 UI 类的
            old_set = set(old_perdll.get(old_fn, set()))
            only_new_ui = len({s for s in new_set - old_set if is_translatable_ui(s)})
            report_lines.append(
                f"  {stem:24s} {old_n:>8,} {new_n:>8,} {only_new_ui:>8,}  新补可译+{only_new_ui}")
            tot_old += old_n
            tot_new += new_n
            tot_miss += only_new_ui
        report_lines.append("-" * 78)
        report_lines.append(f"  合计     {tot_old:>8,} {tot_new:>8,} {tot_miss:>8,}")
        report_lines.append("\n说明: '新补可译' = 旧提取没有、但本脚本抓到、且属于可翻译UI类并剔除代码符号噪声的字符串数。")
        report_lines.append("      这是旧版'文本没翻译'的直接来源之一（根本没进翻译表）。")
    else:
        report_lines.append("\n未提供旧 strings_per_dll.json，跳过缺口对比（用 --compare 传入）。")
    report_lines.append("\n提示:")
    report_lines.append("  1) 先跑本脚本得到全量+分类；")
    report_lines.append("  2) translations/*.json 已只含可翻译 UI 类并沿用旧 zh；")
    report_lines.append("  3) 再跑 llm_translate.py --flat 增量翻译，最后 pack_translations.py 输出 runtime 表。")
    (args.outdir / "strings_coverage_report.txt").write_text("\n".join(report_lines), encoding="utf-8")
    print(f"\n[✓] 覆盖率报告: {(args.outdir/'strings_coverage_report.txt')}")

    return 0


if __name__ == "__main__":
    sys.exit(main())
