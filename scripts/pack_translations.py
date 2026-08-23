"""
pack_translations.py
--------------------
把「可长期维护的翻译源」打包成「runtime 最小纯 k:v」。

两种源格式（都会识别，自动合并，同名 key 用后加载的覆盖 = 允许 translations_src 与 translations 同存、translations 作热修正）：

  (1) translations_src/<stem>.json  —— 富 metadata 版（方案 C）
      适合长期维护：
      {
        "_meta": {"schema_version": 2, "stem": "hammer", "tool_hash": "sha256..."},
        "Save": {"en": "Save", "zh": "", "cat": "menu_short", "note": "",
                 "ctx": {"seen_in_dlls": ["hammer.dll"], "occurrences": 12, "length": 4},
                 "state": "todo"},
        ...
      }
      打包规则：只取 zh != "" 的条目；如果 zh 是 str 且非空白，才进 runtime 表。

  (2) translations/<stem>.json —— 纯 flat {en:zh}（方案 A，旧产物也兼容）
      适合手动急修 / 临时覆盖。空 value 不打包（即保留原文）。

产出（默认 cn_hook/out/translations，直接给 cs2cnloc.dll 读）：
  out_translations/<stem>.json  —— 纯 flat {en: zh}
  - value 留空 → **不会进入字典**（保证 cs2cnloc 命中失败 → 保留原文，避免空串覆盖成「空白文字」）
  - 同一 stem 下 key 按 **len(en) 降序 → 字典序 升序** 写 JSON（人类 diff 更友好，长 key 永远在上面，
    避免一眼看到 "A" 把 "A much longer sentence" 掩盖）。

长期更新工作流：
  1. 每出新版本 tools DLL → python extract_strings.py --rich-src
     （它会把 strings_per_dll + 分类器 结果生成/更新 translations_src/<stem>.json，
      并且保留你已填的 zh 值；新字符串默认 state=todo）
  2. 填 translations_src 各 JSON
  3. python pack_translations.py   （→ 得到最小 runtime 表）
  4. 管理员跑 run-mapping 或 dll_injector.py 注入 cs2cnloc.dll

附加：
  --collect / out_path 相同目录时，可选 --with-collect-flag 来一键切到收集模式
  --dry-run 只打印统计不落盘
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections import OrderedDict
from pathlib import Path
from typing import Any

# 读取项目根 config.py（统一路径配置；本脚本默认路径均相对脚本目录，仅作占位保持一致）
try:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    import config
except Exception:
    config = None

SCHEMA_VERSION = 2
KNOWN_STEMS = {
    "hammer", "modeldoc_editor", "sfm", "pet", "met", "postprocessingeditor",
    "cs2_item_editor", "cs2_workshop_manager", "subrecteditor", "common",
}


def load_json(path: Path) -> dict:
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def normalize_stem(name: str) -> str:
    s = name.strip().lower()
    if s.endswith(".dll"):
        s = s[:-4]
    return s


def load_flat_table(stem_path: Path) -> dict[str, str]:
    """从 flat {en: zh} JSON 里抽非空翻译"""
    data = load_json(stem_path)
    if not isinstance(data, dict):
        return {}
    out: dict[str, str] = {}
    for k, v in data.items():
        if not isinstance(k, str) or not k:
            continue
        if v is None:
            continue
        if isinstance(v, str):
            if v.strip():
                out[k] = v
        elif isinstance(v, dict):
            # flat 里不小心写成 {"zh": ...} 也兼容
            zh = v.get("zh")
            if isinstance(zh, str) and zh.strip():
                out[k] = zh
    return out


def load_rich_table(stem_path: Path) -> tuple[dict[str, str], dict[str, Any]]:
    """从 rich JSON 抽非空 zh，同时返回 meta。"""
    data = load_json(stem_path)
    if not isinstance(data, dict):
        return {}, {}
    meta = data.get("_meta", {}) if isinstance(data.get("_meta"), dict) else {}

    out: dict[str, str] = {}
    for key, entry in data.items():
        if key == "_meta" or not isinstance(key, str) or not key:
            continue
        if not isinstance(entry, dict):
            continue
        zh = entry.get("zh")
        if not isinstance(zh, str):
            continue
        zh = zh
        if not zh.strip():
            continue
        # 如果 en 字段存在且和 key 不一致，用 en 做 key
        en = entry.get("en")
        lookup_key = en if isinstance(en, str) and en else key
        out[lookup_key] = zh
    return out, meta


def sort_keys_length_desc(table: dict[str, str]) -> "OrderedDict[str, str]":
    """长 key 写在前面，便于 diff / 视觉检查：短 key 永远在长 key 之后，不会「遮蔽」长 key"""
    items = sorted(table.items(), key=lambda kv: (-len(kv[0]), kv[0]))
    return OrderedDict(items)


def summary_stats(table: dict[str, str]) -> tuple[int, int, int]:
    keys = sorted(len(k) for k in table.keys())
    if not keys:
        return 0, 0, 0
    return keys[0], keys[len(keys) // 2], keys[-1]


def main() -> int:
    ap = argparse.ArgumentParser(description="Pack maintainable translation sources into minimal runtime tables.")
    ap.add_argument("--src-dir", type=Path, default=None,
                    help="translations_src/ 目录（默认 translations_src）")
    ap.add_argument("--flat-dir", type=Path, default=None,
                    help="flat translations/ 热修目录（默认 translations；value 覆盖 src 同名 key）")
    ap.add_argument("--out-dir", type=Path, default=None,
                    help="runtime 输出目录（默认 out）")
    ap.add_argument("--with-collect-flag", action="store_true",
                    help="在 out-dir 的父目录 touch 一个 .collect 标记，用于 DLL 收集模式")
    ap.add_argument("--dry-run", action="store_true", help="不写文件，只打印会生成什么")
    ap.add_argument("--strip-empty", action="store_true", default=True,
                    help="（默认开启）剔掉 value 为空 / 空白 的条目 → 保留原文。用 --no-strip-empty 关闭。")
    ap.add_argument("--no-strip-empty", dest="strip_empty", action="store_false")
    args = ap.parse_args()

    here = Path(__file__).parent.resolve()
    args.src_dir = args.src_dir or (here / "translations_src")
    args.flat_dir = args.flat_dir or (here / "translations")
    if args.out_dir is None:
        args.out_dir = here / "out"

    # --- 收集所有候选 stem ---
    stems: set[str] = set()
    for d in (args.src_dir, args.flat_dir):
        if d.exists():
            for p in d.glob("*.json"):
                stems.add(normalize_stem(p.stem))
    if not stems:
        print(f"[!] 源目录都没有 *.json （查过 {args.src_dir} 与 {args.flat_dir}）。")
        print("    先跑：python extract_strings.py --rich-src  生成可维护源；或直接把 flat JSON 放 translations/")
        return 1

    if not args.dry_run:
        args.out_dir.mkdir(parents=True, exist_ok=True)

    grand_total_before = 0
    grand_total_after = 0
    per_stem_report: list[tuple[str, int, int, int]] = []  # (stem, rich_N, flat_N, packed_N)

    for stem in sorted(stems):
        # (a) 富维护源（基础）
        rich_path = args.src_dir / f"{stem}.json"
        rich_tbl, rich_meta = load_rich_table(rich_path) if rich_path.exists() else ({}, {})

        # (b) flat 热修（后加载覆盖）
        flat_path = args.flat_dir / f"{stem}.json"
        flat_tbl = load_flat_table(flat_path) if flat_path.exists() else {}

        merged: dict[str, str] = {}
        merged.update(rich_tbl)
        if flat_tbl:
            # flat 覆盖 rich
            merged.update(flat_tbl)

        grand_total_before += len(rich_tbl) + len(flat_tbl)

        # strip empty / 空白（按 --strip-empty；即使关了也把 None 去掉）
        packed = {}
        for k, v in merged.items():
            if not isinstance(k, str) or not k:
                continue
            if v is None:
                continue
            if args.strip_empty and isinstance(v, str) and not v.strip():
                continue
            packed[k] = v

        packed_sorted = sort_keys_length_desc(packed)
        grand_total_after += len(packed_sorted)
        per_stem_report.append((stem, len(rich_tbl), len(flat_tbl), len(packed_sorted)))

        if not args.dry_run:
            out_file = args.out_dir / f"{stem}.json"
            out_file.write_text(
                json.dumps(packed_sorted, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            # 同时写一个 .sha256：方便未来出新版时判断 DLL 侧是否需要重新加载
            h = hashlib.sha256()
            h.update(out_file.read_bytes())
            sig_file = out_file.with_suffix(out_file.suffix + ".sha256")
            sig_file.write_text(h.hexdigest() + "  " + out_file.name + "\n", encoding="utf-8")

        lo, md, hi = summary_stats(packed_sorted)
        src_tags = []
        if rich_tbl: src_tags.append("src")
        if flat_tbl: src_tags.append("flat")
        suffix = "".join(["[", "+".join(src_tags), "]"]) if src_tags else ""
        print(f"  {stem:<30s} {suffix:<10s} rich={len(rich_tbl):>5,}  flat_overrides={len(flat_tbl):>5,}  "
              f"packed={len(packed_sorted):>5,}  len(P50={md:>3}  min={lo:>3}  max={hi:>4})")

    # --- 总览 ---
    common_stem = "common" if "common" in stems else sorted(stems)[0]
    print("\n==== Pack Summary ====")
    print(f"  stems processed : {len(per_stem_report)}")
    print(f"  entries before  : {grand_total_before:,}  (rich + flat 合并前)")
    print(f"  entries packed  : {grand_total_after:,}  (非空 value 真正发给 runtime)")
    skipped = grand_total_before - grand_total_after
    print(f"  entries skipped : {skipped:,}  (空 value = 保留原文，不会入 runtime 字典)")
    if args.dry_run:
        print("  mode            : DRY-RUN (未写入)")
    else:
        print(f"  out dir         : {args.out_dir}")
        # 可选：收集模式标记
        if args.with_collect_flag:
            flag = args.out_dir.parent / ".collect"
            flag.write_text("", encoding="utf-8")
            print(f"  collect flag    : {flag}  (已创建)")

    return 0


if __name__ == "__main__":
    sys.exit(main())
