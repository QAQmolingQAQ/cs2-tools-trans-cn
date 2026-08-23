#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
collect_text.py —— 重写版
--------------------------
把汉化 DLL 在「收集模式」下抓到的运行时真实显示文本（collected_texts.jsonl）
合并 + 去重 + 按工具/分类汇总，生成翻译模板。

相比旧版修复的关键点：
  1. 完整识别 cs2cnloc.cpp Hook 发出的**全部 8 类** cat（不再是只认 4 个 GDI/ODS）：
       eto=ExtTextOutW,  to=TextOutW,  dt=DrawTextW,  ods=OutputDebugString,
       qt5=QPainter::drawText,  itm=QTextEngine::itemize,  qst=QPainter::drawStaticText,
       qtr=QCoreApplication::translate()（tr() 最上游）
     旧版只列了 eto/to/dt/ods，Qt 抓到的几类虽然有进兜底统计但没突出、也没提示
     —— 用户以为“Qt 文本没被抓”，实际上是被抓了只是没标出来。
  2. 新增 --merge-back：把收集到的（游戏里真实显示、但静态表/主翻译表里没有的）文本
     合并回 translations/<stem>.json，供 llm_translate.py 增量翻译。这是解决
     “游戏里能看到英文、但翻译表里根本没有这条 key”的关键一步。
  3. 收紧 noise 过滤：剔除 RTTI/模板/路径/纯符号，只保留像 UI 的文本。

用法：
  # 跑完一次收集模式（至少点几下 Workshop Manager、Hammer 各一个窗口）后：
  python collect_text.py --merge-back

  # 指定多个 jsonl 文件 / 多次运行合并：
  python collect_text.py --jsonl a.jsonl b.jsonl --outdir .
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

KNOW_STEMS_NOTE = """已知 stems: hammer/modeldoc_editor/sfm/pet/met/postprocessingeditor/cs2_item_editor/cs2_workshop_manager/subrecteditor"""
# cs2cnloc.cpp 发出来的全部 cat 及其含义
CATS_PRINT = {
    "qtr": "QCoreApplication::translate()  tr() 最上游",
    "itm": "QTextEngine::itemize()        布局前文本",
    "qt5": "QPainter::drawText()          Qt 直接绘制",
    "qst": "QPainter::drawStaticText()    缓存绘制文本",
    "eto": "ExtTextOutW          (GDI 文本绘制)",
    "to":  "TextOutW             (GDI 文本绘制)",
    "dt":  "DrawTextW            (USER32 控件文本)",
    "ods": "OutputDebugString    (调试日志)",
}
_CODE_NOISE_RE = re.compile(
    r"^\.[A-Za-z0-9]|\?\?|lambda_|CUtl|@@"
)
_PATH_RE = re.compile(
    r"[A-Za-z]:[\\/]|/(?:particles|materials|models|maps|sounds|scripts|resource|game|cfg|content|addons|engine)/"
    r"|\.(?:vmdl|vtex|vmat|vmap|vpcf|vsnd|txt|json|res|kv3|vdata|vts|vfx)$",
    re.I,
)


def read_jsonl(path: Path) -> list[dict]:
    """jsonl 可能是 UTF-16LE（DLL 默认写出）或 UTF-8，做自动判断。"""
    raw = path.read_bytes()
    if len(raw) >= 2 and raw[:2] == b"\xff\xfe":
        txt = raw.decode("utf-16-le")
    elif len(raw) >= 2 and raw[1:2] == b"\x00" and not raw[:1] == b"\x00":
        try:
            txt = raw.decode("utf-16-le")
        except Exception:
            txt = raw.decode("utf-8", errors="ignore")
    else:
        txt = raw.decode("utf-8", errors="ignore")
    rows: list[dict] = []
    for line in txt.splitlines():
        line = line.strip().lstrip("\ufeff")
        if not line:
            continue
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return rows


def load_per_dll_index(strings_per_dll_path: Path) -> dict[str, set[str]]:
    """strings_all_dll.json / strings_per_dll.json -> {stem_lower: set(句子)}"""
    if not strings_per_dll_path.exists():
        return {}
    data = json.loads(strings_per_dll_path.read_text(encoding="utf-8"))
    out: dict[str, set[str]] = {}
    for fname, arr in data.items():
        stem = Path(fname).stem.lower()
        if isinstance(arr, list):
            texts = set()
            for it in arr:
                if isinstance(it, str):
                    texts.add(it)
                elif isinstance(it, dict) and isinstance(it.get("text"), str):
                    texts.add(it["text"])
            out[stem] = texts
    return out


def classify_to_stems(text: str, static_idx: dict[str, set[str]]) -> list[str]:
    hits = [stem for stem, s in static_idx.items() if text in s]
    if len(hits) == 1:
        return hits
    if len(hits) > 1:
        return ["common"] + hits
    return ["common"]


def is_ui_text(text: str) -> bool:
    s = text.strip()
    if not s or len(s) < 2:
        return False
    # 含中文 → 已是被 hook 翻译过的文本（hook 反馈），不是英文源文本，不应再收集
    # （否则会把"翻译后的中文"当新文本回灌，污染收集/翻译表）
    import re as _re
    if _re.search(r"[\u4e00-\u9fff]", s):
        return False
    if len(s) > 2000:
        return False
    if _CODE_NOISE_RE.search(s):
        return False
    if _PATH_RE.search(s):
        return False
    if s.count("\\") >= 3 or s.count("/") >= 3:
        return False
    letters = sum(1 for c in s if c.isascii() and c.isalpha())
    if letters < 2:
        return False
    if letters / max(1, len(s)) < 0.45:
        return False
    return True


def merge_back(merge_dir: Path, stem_tables: dict[str, dict[str, int]]):
    """把运行时收集到的、但主翻译表 translations/<stem>.json 里没有的 key 补进去（值留空待译）。
    保留已有译文；只新增缺失 key。merge_dir = translations/ 所在目录（通常为 outdir）。"""
    mt_dir = merge_dir / "translations"
    mt_dir.mkdir(exist_ok=True)
    total_added = 0
    for target, table in stem_tables.items():
        mt_path = mt_dir / f"{target}.json"
        existing: dict[str, str] = {}
        if mt_path.exists():
            try:
                ed = json.loads(mt_path.read_text(encoding="utf-8"))
                if isinstance(ed, dict):
                    for k, v in ed.items():
                        existing[str(k)] = v if isinstance(v, str) else ""
            except (json.JSONDecodeError, OSError):
                pass
        added = 0
        for text in table:
            if text not in existing:
                existing[text] = ""
                added += 1
        if added:
            ordered = dict(sorted(existing.items(), key=lambda kv: (-len(kv[0]), kv[0])))
            mt_path.write_text(json.dumps(ordered, ensure_ascii=False, indent=2), encoding="utf-8")
            print(f"    [+] {target}.json 补入 {added} 条新文本")
            total_added += added
    print(f"[✓] 已合并回 translations/，共补入 {total_added} 条（待 llm_translate.py 增量翻译）")


def main() -> int:
    ap = argparse.ArgumentParser(description="合并运行时收集文本，生成按 DLL 分类的翻译模板")
    ap.add_argument("--jsonl", nargs="*", type=Path, help="collected_texts.jsonl 文件列表")
    ap.add_argument("--perdll", type=Path, default=None,
                    help="strings_all_dll.json 或 strings_per_dll.json 路径")
    ap.add_argument("--outdir", type=Path, default=None, help="输出目录（默认脚本目录）")
    ap.add_argument("--merge-back", action="store_true",
                    help="把收集到但翻译表里没有的 key 补进 translations/*.json")
    args = ap.parse_args()

    here = Path(__file__).parent.resolve()
    if args.outdir is None:
        args.outdir = here
    if args.perdll is None:
        cand = [here / "strings_all_dll.json", here / "strings_per_dll.json"]
        args.perdll = next((p for p in cand if p.exists()), None)

    jsonl_files: list[Path] = []
    if args.jsonl:
        jsonl_files = [p.resolve() for p in args.jsonl if p.exists()]
    else:
        candidates = [
            here / "cn_hook" / "out" / "collected_texts.jsonl",
            here / "cn_hook" / "build" / "collected_texts.jsonl",
            here / "collected_texts.jsonl",
        ]
        jsonl_files = [p for p in candidates if p.exists()]
    if not jsonl_files:
        print("[!] 没找到 collected_texts.jsonl")
        print("    提示：cs2cnloc.cpp 的收集模式在『部署目录没有非空 translations/*.json』")
        print("         或 DLL 同目录存在空 .collect 文件 时开启。打开各窗口后退出再跑。")
        return 1

    static_idx: dict[str, set[str]] = {}
    if args.perdll and args.perdll.exists():
        static_idx = load_per_dll_index(args.perdll)
        print(f"[*] 静态索引已加载（{len(static_idx)} 模块, {args.perdll.name}）")
    else:
        print("[!] 未找到静态索引，分类只能标 common")

    agg: Counter[str] = Counter()
    cat_counter: dict[str, Counter[str]] = defaultdict(Counter)
    first_ms: dict[str, int] = {}
    last_ms: dict[str, int] = {}

    for j in jsonl_files:
        rows = read_jsonl(j)
        print(f"   读取 {j.name} ... {len(rows)} 行")
        for r in rows:
            t = str(r.get("t", "")).strip()
            if not t or not is_ui_text(t):
                continue
            cat = str(r.get("cat", "?"))
            ms = int(r.get("ms") or 0)
            agg[t] += 1
            cat_counter[cat][t] += 1
            if t not in first_ms or ms < first_ms[t]:
                first_ms[t] = ms
            if ms and (t not in last_ms or ms > last_ms[t]):
                last_ms[t] = ms

    if len(agg) == 0:
        print("[!] 收集文件里没有有效 UI 文本（都太短 / 纯符号 / 路径）")
        return 2

    stem_tables: dict[str, dict[str, int]] = defaultdict(dict)
    text_stems: dict[str, list[str]] = {}
    for text, cnt in agg.most_common():
        stems = classify_to_stems(text, static_idx)
        text_stems[text] = stems
        for stem in stems:
            stem_tables[stem][text] = cnt

    args.outdir.mkdir(parents=True, exist_ok=True)
    report = {}
    for text, cnt in agg.most_common():
        cat_stats = {c: cc[text] for c, cc in cat_counter.items() if text in cc}
        report[text] = {
            "count": cnt,
            "categories": cat_stats,
            "classified_stems": text_stems[text],
            "source": "runtime",
            "first_seen_ms": first_ms.get(text),
            "last_seen_ms": last_ms.get(text),
        }
    (args.outdir / "runtime_strings.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    rdir = args.outdir / "runtime_translations"
    rdir.mkdir(exist_ok=True)
    for stem, table in sorted(stem_tables.items()):
        ordered = dict(sorted(table.items(), key=lambda kv: (-kv[1], -len(kv[0]), kv[0])))
        (rdir / f"{stem}.json").write_text(
            json.dumps({k: "" for k in ordered}, ensure_ascii=False, indent=2), encoding="utf-8")

    print("\n===== 运行时收集统计 =====")
    print(f"  唯一 UI 字符串 : {len(agg):,}")
    print(f"  jsonl 源      : {len(jsonl_files)} 个文件")
    print("  按 Hook 分类（8 类来源）:")
    total_events = 0
    for c, cc in cat_counter.items():
        tot = sum(cc.values())
        total_events += tot
        print(f"    {CATS_PRINT.get(c, c):52s} : {tot:>8,} 次 / {len(cc):>6,} 条唯一")
    print(f"    {'合计':52s} : {total_events:>8,}")
    print("  按 DLL: ")
    for stem, table in sorted(stem_tables.items(), key=lambda kv: -len(kv[1])):
        print(f"    {stem:25s} : {len(table):>6,} 条")

    print(f"\n[✓] 分析报告     : {args.outdir / 'runtime_strings.json'}")
    print(f"[✓] 空翻译表目录 : {rdir}")
    if args.merge_back:
        merge_back(args.outdir, stem_tables)
    else:
        print("  -> 加 --merge-back 会把运行时新文本补回 translations/ 再走 llm 翻译")
    return 0


if __name__ == "__main__":
    sys.exit(main())
