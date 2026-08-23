"""
analyze_structure.py
--------------------
扫描 strings_per_dll.json 与 translations/*.json、translation_template.json，
按「语义模式 / 展示位置 / 技术类型」把字符串分桶，生成一份完整的文本结构报告，
用来讨论 & 优化翻译文件结构（要不要按 category 拆分、要不要按 UI 层级拆、要不要带 meta 等）。

输出：
  text_structure_report.txt  —— 人类可读报告
  text_structure_report.json —— 机器可读，方便后续改 schema 时直接用
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Iterable

# ---------------------------------------------------------------------------
# 1. 分类规则：按顺序命中；每条规则是 (cat_key, predicate, description)
#    predicate: Callable[[str], bool] —— 为了写复合条件（长度 + 正则 + 不含模式）比正则更灵活
# ---------------------------------------------------------------------------
def _menu_short_pred(s: str) -> bool:
    # 1-40 字符、全部为 ASCII 可打印字符（含中文省略号 … 和 & 助记符），含至少一个字母，首尾非空白，且不是纯占位符
    if len(s) < 1 or len(s) > 40:
        return False
    if not re.fullmatch(r"[\x20-\x7E&…]+", s):
        return False
    if not re.search(r"[A-Za-z]", s):
        return False
    if not re.fullmatch(r"\S.*\S|\S", s):
        return False
    if re.fullmatch(r"(?:%[A-Za-z]+|\{[0-9]+\})+", s):
        return False
    return True


def _log_pred(s: str) -> bool:
    return bool(re.match(r"^(ERROR|WARNING|WARN|ERR|FATAL|assert|Assertion failed|Failed to|Could not|Unable to|Cannot)[:\s]", s, re.I))


def _format_pred(s: str) -> bool:
    # printf 占位符：至少匹配 %s %u %d %ld %0.2f %.4f %x %.*s 这类
    return bool(re.search(r"%[-+ 0#]?(?:\d+|\*)?(?:\.(?:\d+|\*))?(?:ll?|hh?|h|l|j|z|t|q)?[diuoxXeEfFgGcCsSpn]", s))


def _html_pred(s: str) -> bool:
    return bool(re.search(r"<\s*(br\s*/?|/b\s*|\bb\b|span|/span|i|/i|p|/p|center|/center|pre|/pre|ul|/ul|ol|/ol|li|/li|font|/font|a\b|img\b|html|body|table|tr|td|NOTE|blockquote|h[1-6])\b[^>]*>|&nbsp;|&amp;|&lt;|&gt;", s, re.I))


def _path_pred(s: str) -> bool:
    if re.search(r"[A-Za-z]:[\\/]", s):
        return True
    if re.search(r"/(?:particles|materials|models|maps|sounds|scripts|resource|game|cfg|content|addons|engine)/", s, re.I):
        return True
    if re.search(r"\\[^\\]+\.(vmdl|vtex|vmat|vmap|vpcf|vsnd|txt|json|res|kv3|vdata|vts|vfx)$", s, re.I):
        return True
    if re.search(r"/[^/]+\.(vmdl|vtex|vmat|vmap|vpcf|vsnd|txt|json|res|kv3|vdata|vts|vfx)$", s, re.I):
        return True
    return False


def _cli_pred(s: str) -> bool:
    return bool(re.match(r"^\s*(-{1,2}[a-z][a-z0-9_-]{2,}|[a-z0-9_]+(?:\.exe|\.bat)\s+-|Usage:\s|Syntax:\s)", s, re.I))


def _code_pred(s: str) -> bool:
    return bool(re.search(r"\b[A-Za-z_][A-Za-z0-9_:<>]*::[A-Za-z_]|\bnullptr\b|\bstd::|\btemplate\b|\bsingleton\b|\bstruct\b|\benum\b|\btypedef\b", s))


def _tokens_pred(s: str) -> bool:
    return bool(re.search(r"T__\d+|TOK_|OPEN_BRACE|CLOSE_BRACE|LITERAL_|SCOPE_QUALIFIER|\bID\b|\bWS\b|\bUNRECOGNIZED\b|DOUBLE_AND|NEGATIVE_TOK", s))


def _tooltip_long_pred(s: str) -> bool:
    return len(s) >= 200


def _numeric_pred(s: str) -> bool:
    s2 = s.strip()
    if re.fullmatch(r"0x[0-9a-fA-F_]+|\d+(?:[\.:,]\d+)*|#\d+|ID_\w+|E_?[A-Z][A-Z0-9_]+|k_?[A-Z][A-Z0-9_]+", s2):
        return True
    return False


def _dialog_pred(s: str) -> bool:
    if len(s) < 40 or len(s) > 199:
        return False
    if not re.fullmatch(r"[A-Za-z].*[A-Za-z.]", s, re.DOTALL):
        return False
    return bool(re.search(r"[.?!:]", s))


RULES: list[tuple[str, object, str]] = [
    ("kv3_error",
     re.compile(r"KeyValues3|\[KV3\]|KV3|pre-allocated array memory|pre-allocated table memory|Binary KV3|KV3Text", re.I),
     "KV3 / 资源系统错误与警告日志（多见于 Output 窗口/编译日志）"),
    ("tokens_grammar", _tokens_pred, "语法 token 枚举（KV3 grammar 等）—— 开发者界面字符串，通常不译"),
    ("tech_grammar", _code_pred, "代码/API 名称（Foo::bar / nullptr / singleton …）—— 专业术语表对照译或不译"),
    ("numeric_id", _numeric_pred, "纯数字/版本/枚举 ID（十六进制、ID_/E_/k_ 前缀）—— 基本不译"),
    ("path_resource", _path_pred, "资源/文件路径（vmdl/vmat/vmap/vpcf/vsnd…）—— 不翻译，可在备注里说明含义"),
    ("command_cli", _cli_pred, "命令行 Usage / 参数 / flag 文本"),
    ("log_error_warning", _log_pred, "错误 / 警告 / 断言日志（Output 面板用，终端用户不一定看到）"),
    ("format_printf", _format_pred, "printf 风格占位符（%s/%u/%0.2f/%.*s …）翻译不能丢占位符，顺序要严格一致"),
    ("rich_html_qt", _html_pred, "Qt 富文本（<b>NOTE</b> / <span> / <br> / <pre>）—— 翻译必须保留标签结构"),
    ("menu_short", _menu_short_pred, "短句（1-40 字符）—— 菜单项 / 按钮 / 面板标题 / 树节点 / 工具栏文本"),
    ("tooltip_long", _tooltip_long_pred, "超长文本（>=200 字符）—— 属性面板长说明 / Tooltip / 帮助文档正文"),
    ("dialog_sentence", _dialog_pred, "中等长度句子（40-199 字符）—— 对话框正文 / 属性面板中等说明"),
    ("misc", lambda s: True, "其它未分类字符串（兜底）"),
]


def classify(text: str) -> tuple[str, str]:
    for cat, pred, desc in RULES:
        if callable(pred):
            if pred(text):
                return cat, desc
        else:
            if bool(pred.search(text)):  # type: ignore[union-attr]
                return cat, desc
    return "misc", "其它未分类"


# ---------------------------------------------------------------------------
# 2. 长度聚类：用分位值给出每个 DLL 的长短句分布
# ---------------------------------------------------------------------------
def quantiles(vals: list[int], qs=(0.0, 0.25, 0.5, 0.75, 0.95, 1.0)) -> list[tuple[float, int]]:
    if not vals:
        return [(q, 0) for q in qs]
    xs = sorted(vals)
    out = []
    for q in qs:
        i = min(len(xs) - 1, max(0, int(round((len(xs) - 1) * q))))
        out.append((q, xs[i]))
    return out


# ---------------------------------------------------------------------------
# 3. main
# ---------------------------------------------------------------------------
def main() -> int:
    ap = argparse.ArgumentParser(description="分析 CS2 Workshop Tools DLL 文本结构")
    ap.add_argument("--perdll", type=Path, default=None,
                    help="strings_per_dll.json（默认 localization/ 下）")
    ap.add_argument("--tpl", type=Path, default=None,
                    help="translation_template.json（默认 localization/ 下）")
    ap.add_argument("--trdir", type=Path, default=None,
                    help="translations/ 目录（默认 localization/translations）")
    ap.add_argument("--out", type=Path, default=None,
                    help="输出目录（默认 localization/）")
    args = ap.parse_args()

    here = Path(__file__).parent.resolve()
    args.perdll = args.perdll or (here / "strings_per_dll.json")
    args.tpl = args.tpl or (here / "translation_template.json")
    args.trdir = args.trdir or (here / "translations")
    args.out = args.out or here
    args.out.mkdir(parents=True, exist_ok=True)

    # --- 读源数据 ---
    if not args.perdll.exists():
        print(f"[!] 找不到 {args.perdll}，请先跑 extract_strings.py")
        return 1

    strings_per_dll: dict[str, list[str]] = json.loads(args.perdll.read_text(encoding="utf-8"))
    # 把 dll_suffix 去掉做 stem 别名
    stem_to_dll: dict[str, str] = {}
    for fname in strings_per_dll.keys():
        stem = fname.lower()
        if stem.endswith(".dll"):
            stem = stem[:-4]
        stem_to_dll[stem] = fname

    template: dict[str, dict] = {}
    if args.tpl.exists():
        template = json.loads(args.tpl.read_text(encoding="utf-8"))

    # --- 全局统计 ---
    overall_counts: Counter[str] = Counter()
    overall_by_cat: dict[str, list[tuple[str, str]]] = defaultdict(list)
    per_stem_stats: dict[str, dict] = {}
    lengths_all: list[int] = []

    for fname, arr in strings_per_dll.items():
        stem = fname.lower()
        if stem.endswith(".dll"):
            stem = stem[:-4]
        lengths = [len(s) for s in arr]
        lengths_all.extend(lengths)

        cat_counter: Counter[str] = Counter()
        cat_samples: dict[str, list[str]] = defaultdict(list)
        for s in arr:
            cat, _ = classify(s)
            cat_counter[cat] += 1
            if len(cat_samples[cat]) < 5:
                cat_samples[cat].append(s)
            overall_counts[cat] += 1
            if len(overall_by_cat[cat]) < 12:
                overall_by_cat[cat].append((fname, s))

        per_stem_stats[stem] = {
            "dll_filename": fname,
            "total_unique": len(arr),
            "category_counts": dict(cat_counter.most_common()),
            "category_samples": dict(cat_samples),
            "length_quantiles": quantiles(lengths),
        }

    # --- 翻译模板 meta 分析：跨 DLL 共享字符串比例、重复次数 ---
    cross_dll = 0
    single_dll = 0
    dll_membership_hist = Counter()
    for k, v in template.items():
        ctx = v.get("context", {})
        n = len(ctx.get("seen_in_dlls", []))
        if n <= 1:
            single_dll += 1
        else:
            cross_dll += 1
        dll_membership_hist[n] += 1

    # --- 当前 translations 目录 vs 原模板的 schema 差异对比 ---
    schema_compare: dict = {}
    if args.trdir.exists():
        schema_compare["legacy_template_shape"] = {
            "top_level_key": "original English string",
            "value_fields": "dict {translation: str, context: {seen_in_dlls, occurrence_count, length}}",
            "pro": "完整元数据，可以做上下文过滤",
            "con": "runtime 体积大：加载要遍历 context；JSON 体积 ~x3；翻译时注意力分散",
        }
        schema_compare["current_runtime_shape"] = {
            "files": list(sorted(p.name for p in args.trdir.glob("*.json"))),
            "top_level_key": "original English string",
            "value_fields": "string (translation only；空串=保留原文)",
            "pro": "极简：DLL 加载极快；填 value 就是翻译，心智成本低",
            "con": "无任何上下文 metadata，翻译人员面对长句要猜来源",
        }

    # --- 建议的 3 种候选 schema ---
    proposals: list[dict] = [
        {
            "name": "A. 保持现状（flat per-DLL plain {en:zh}）",
            "use_when": "翻译团队是小团体，或者直接由你自己填；追求最小 runtime 开销",
            "files": "translations/<stem>.json",
            "schema": '{"Save": "保存", "File": "文件", "…": "…"}',
            "recommended_runtime": "直接用当前 cs2cnloc.cpp 的 ParseDictInto，无需改代码",
            "notes": "value 留空 = 保留原文；不支持 category 过滤，但可以配合 collect_text.py 精准翻译",
        },
        {
            "name": "B. 按分类拆分文件（推荐给外包翻译场景）",
            "use_when": "要外包给翻译，需要按类型给不同译者（菜单/按钮 vs 错误日志 vs Tooltip 长说明）",
            "files": (
                "translations/<stem>.<category>.json  如 hammer.menu_short.json / hammer.tooltip_long.json / hammer.log_error_warning.json\n"
                "或 translations/<stem>/<category>.json"
            ),
            "schema": '{"Original": {"zh": "", "comment": "", "status": "todo|done|review"}}',
            "recommended_runtime": (
                "DLL 加载时把同 stem 的所有 *.<cat>.json 合并成同一张表；分类信息只在编辑期有用，"
                "runtime 只关心 key->zh。需要在 LoadAllTranslations 加一个 scan pattern：`hammer.*.json`"
            ),
            "notes": "category 就是本脚本给出的 11 类（menu_short / tooltip_long / dialog_sentence / kv3_error / log_error_warning / format_printf / rich_html_qt / path_resource / command_cli / tech_grammar / tokens_grammar / numeric_id / misc）",
        },
        {
            "name": "C. 富 metadata PO/gettext 风格（推荐做长期维护 + TMS 对接）",
            "use_when": "要对接 Lokalise/Crowdin/Weblate 这类翻译管理平台；要保留元数据（来源 DLL、出现次数、上下文备注、状态机）",
            "files": "translations/<stem>.json  但升级为 nested 对象",
            "schema": (
                '{\n'
                '  "_meta": {"$schema_version": 2, "source_dll": "hammer.dll", "generated_at": "2026-08-22", "strings_version": "sha256(perdll+template)"},\n'
                '  "Save": {\n'
                '    "en": "Save",\n'
                '    "zh": "",\n'
                '    "cat": "menu_short",\n'
                '    "ctx": {"seen_in": ["hammer.dll"], "occurrences": 12, "max_len": 4},\n'
                '    "note": "菜单 / 工具栏按钮，不要超过 6 个汉字",\n'
                '    "state": "todo"\n'
                '  }\n'
                '}'
            ),
            "recommended_runtime": (
                "在发布前跑一个 pack_translations.py 工具：把 C 风格 JSON 扁平回 A 风格的 pure {en:zh} 再部署。\n"
                "优点：你维护 C 版，运行时跑 A 版；不用改 cs2cnloc.cpp，也不用在 runtime 付 metadata 的内存。"
            ),
            "notes": "如果未来要引入机器翻译预翻译 + 人工润色，这个版本是唯一能完整保留状态的。",
        },
    ]

    # --- 写入 JSON 版（机器可读） ---
    cat_desc_map = {cat: desc for cat, _, desc in RULES}
    json_out = {
        "schema_compare": schema_compare,
        "proposed_schemas": proposals,
        "overall": {
            "total_unique_strings": sum(len(v) for v in strings_per_dll.values()),
            "categories": dict(overall_counts.most_common()),
            "category_descriptions": cat_desc_map,
            "length_quantiles_all": quantiles(lengths_all),
            "category_samples_overall": {
                k: [{"dll": dll, "text": s} for dll, s in samples] for k, samples in overall_by_cat.items()
            },
            "template_meta": {
                "total_keys_in_template": len(template),
                "shared_across_2plus_dlls": cross_dll,
                "single_dll_only": single_dll,
                "membership_hist": {str(k): v for k, v in sorted(dll_membership_hist.items())},
            },
        },
        "per_dll": per_stem_stats,
    }
    (args.out / "text_structure_report.json").write_text(
        json.dumps(json_out, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    # --- 写 txt 版（人类可读） ---
    lines: list[str] = []
    lines.append("=" * 78)
    lines.append("CS2 Workshop Tools 9 个 DLL 文本结构分析报告")
    lines.append(f"  生成时间: {__import__('datetime').datetime.now().isoformat(timespec='seconds')}")
    lines.append(f"  源文件  : {args.perdll.name} / {args.tpl.name}")
    lines.append("=" * 78)

    total = sum(len(v) for v in strings_per_dll.values())
    lines.append(f"\n[总体] 唯一字符串: {total:,} 条，跨 {len(strings_per_dll)} 个 DLL")
    lines.append(f"       长度分位值: " + " | ".join(f"P{int(q*100):>3}={v:>4}" for q, v in quantiles(lengths_all)))

    lines.append("\n[分类统计] 全局")
    lines.append(f"  {'category':20s} {'条数':>8s} {'占比':>6s}  说明")
    for cat, n in overall_counts.most_common():
        _, desc = next((c, d) for (c, _, d) in RULES if c == cat) if cat in [r[0] for r in RULES] else (cat, "")
        pct = 100.0 * n / total if total else 0
        lines.append(f"  {cat:20s} {n:>8,} {pct:>5.1f}%  {desc}")

    lines.append("\n[样例] 每个分类的真实字符串（全局，最多 10 条）")
    for cat, _ in overall_counts.most_common():
        _, desc = next((c, d) for (c, _, d) in RULES if c == cat)
        lines.append(f"\n  ---- {cat}  ({desc}) ----")
        samples = overall_by_cat[cat]
        for idx, (dll, s) in enumerate(samples[:10]):
            shown = s if len(s) <= 120 else s[:117] + "..."
            lines.append(f"   #{idx:02d} [{dll}] {shown!r}")

    lines.append("\n" + "-" * 78)
    lines.append("每个 DLL 的详细分类")
    for stem, info in sorted(per_stem_stats.items()):
        lines.append("\n" + "*" * 60)
        lines.append(f"DLL: {info['dll_filename']}  (stem = {stem})")
        lines.append(f"  唯一字符串数   : {info['total_unique']:,}")
        qv = info["length_quantiles"]
        lines.append("  长度分位值     : " + " | ".join(f"P{int(q*100):>3}={v:>4}" for q, v in qv))
        lines.append(f"  分类明细:")
        lines.append(f"    {'category':20s} {'条数':>8s} {'占比':>6s}")
        for cat, n in Counter(info["category_counts"]).most_common():
            pct = 100.0 * n / info["total_unique"]
            lines.append(f"    {cat:20s} {n:>8,} {pct:>5.1f}%")
            samples = info["category_samples"].get(cat, [])
            for s in samples[:3]:
                shown = s if len(s) <= 90 else s[:87] + "..."
                lines.append(f"        · {shown!r}")

    if template:
        lines.append("\n" + "=" * 78)
        lines.append("translation_template 元数据分析（cross-DLL 共享度，决定 common.json 该多肥）")
        lines.append(f"  模板内 key 数             : {len(template):,}")
        lines.append(f"  只出现在 1 个 DLL (可放各自 stem) : {single_dll:>6,}")
        lines.append(f"  出现在 ≥2 DLL (放 common 更省)    : {cross_dll:>6,}")
        lines.append("  出现 DLL 个数直方图:")
        for k in sorted(dll_membership_hist.keys()):
            bar = "#" * min(60, int(60 * dll_membership_hist[k] / max(dll_membership_hist.values())))
            lines.append(f"    N={k:<2d}  {dll_membership_hist[k]:>7,}  {bar}")

    lines.append("\n" + "=" * 78)
    lines.append("现有两种翻译文件结构对比（来自仓库）：")
    for name, info in schema_compare.items():
        lines.append(f"\n  [{name}]")
        for k, v in info.items():
            lines.append(f"      {k:<25s}: {v}")

    lines.append("\n" + "=" * 78)
    lines.append("我推荐的 3 种升级路径（可讨论后再改 extract_strings.py / runtime 解析）：")
    for i, p in enumerate(proposals, 1):
        lines.append(f"\n  方案 {i}: {p['name']}")
        lines.append(f"      适用场景: {p['use_when']}")
        lines.append(f"      文件组织: {p['files']}")
        lines.append(f"      Schema:")
        for ln in p["schema"].splitlines():
            lines.append(f"        {ln}")
        lines.append(f"      Runtime 侧建议: {p['recommended_runtime']}")
        lines.append(f"      备注: {p['notes']}")

    lines.append("\n" + "=" * 78)
    lines.append("分析结论速览（按现状 hammer 的文本给你拍脑袋的判断）：")
    lines.append("  1) menu_short + dialog_sentence 是「Hammer 真正面向用户的 UI」，占 30%-50%；这是首要翻译对象。")
    lines.append("  2) tooltip_long 是大头（>=200 字符的长段）：给外包一定要单独分包 + 给翻译备注，否则错译率极高。")
    lines.append("  3) path_resource / tech_grammar / tokens_grammar / numeric_id：建议默认不翻译，在 translator 工作流里用注释标记。")
    lines.append("  4) format_printf：必须用 方案 B/C 强制做格式字符串校验；%s/%u 顺序错了游戏会崩。")
    lines.append("  5) rich_html_qt：建议在 loader 侧做「标签闭合哈希」校验，避免中文翻译时不小心删掉 <b>NOTE</b> 标签。")
    lines.append("  6) kv3_error / log_error_warning：如果用户只是做地图制作（不是给终端玩家），可以只给英文/或者放 common.json 一起翻译。")

    (args.out / "text_structure_report.txt").write_text("\n".join(lines), encoding="utf-8")

    print(f"[OK] JSON report: {args.out / 'text_structure_report.json'}")
    print(f"[OK] TXT  report: {args.out / 'text_structure_report.txt'}")
    print(f"     unique strings total: {total:,} ; categories: {len(overall_counts)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
