"""
extract_fgd.py
--------------
从 CS2 Workshop Tools 的 FGD（实体定义）文件中提取「助读文本」，按源文件生成翻译表。

FGD 是 Hammer 加载的纯文本实体定义。其中的引号字符串分为两类：
  - 助读文本（人可读，可翻译）：
      key(boolean) : "Disable shadows" : 0 : "Used to disable ..."        ← 参数显示标签 + 帮助文本
      choices[...] 里的 "Default" / "No cache = render every frame"       ← 选项标签
  - 标识符（不可翻译，改了会破坏实体关联/键值匹配/VScript）：
      @SolidClass name(info_player_terrorist) / property 名(Origin) /
      input/output 名 / choices 的数值 key / @include 路径

本脚本只提取引号里的**人可读文本**，并跳过明显是标识符/路径/占位符的候选，
按 FGD 源文件生成 translations/<stem>.json（flat {en: zh}，与 DLL 表同构），
之后可直接用 llm_translate.py 增量翻译、pack_translations.py 打包进 runtime。

用法：
  python extract_fgd.py                                # 自动探测 CS2 路径
  python extract_fgd.py --tools <tools目录> --outdir <脚本目录>
  python extract_fgd.py --dry-run                      # 只打印统计不写文件

说明：
  - 输出 stem 规则：base.fgd → base_fgd.json；csgo/tools/cs2_item_editor.fgd → cs2_item_editor_fgd.json
    （带 _fgd 后缀，避免与 DLL 表 hammer.json 冲突，也便于一眼区分来源）
  - 运行时：把打包后的 *_fgd.json 放到 cs2cnloc.dll 同目录 translations/，
    cs2cnloc 会在「模块表 → common」未命中时兜底命中 fgd 表。
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path
from collections import OrderedDict

# 读取项目根 config.py（统一路径配置）
try:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    import config
except Exception:
    config = None

# 控制台 UTF-8，避免 ✓ 等字符在 GBK 终端崩溃
if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

# 单个引号字符串候选
QUOTE_RE = re.compile(r'"([^"\r\n]{1,300})"')

# 明显是标识符/路径/占位符 → 不提取
# 注意：不要用“纯字母+空格”整体拒绝 —— FGD 里大量真实助读文本/选项标签就是
# 含空格的多词短语（如 "Removes this entity from the world." / "Disable shadows"），
# 旧版 `^[A-Za-z0-9_. -]+$` 把它们全误杀了。多词串走 is_translatable 的正向规则。
IDENT_RE = re.compile(
    r"^\d+$"                    # 纯数字
    r"|^\d+\.\d+$"              # 小数
    r"|^[A-Za-z_][A-Za-z0-9_]*$"              # 纯标识符(单词) —— class/property/input/output 名
    r"|^[A-Za-z0-9_]+(?:[\\/][A-Za-z0-9_. ]+)+$"  # 路径
    r"|^(?:[A-Za-z]+)\.[A-Za-z0-9_.]+$"        # 带点符号
)
# 单单词但确实是常见 UI 词（放行，如 OK / Off / On）
UI_WORD_ALLOW = {
    "OK", "Off", "On", "Yes", "No", "None", "All", "New", "Open", "Save",
    "Close", "Delete", "Cancel", "Reset", "Apply", "Default", "Default 1",
    "Default 2", "Auto", "Manual", "None (default)", "No light", "No sounds",
}


def is_translatable(s: str) -> bool:
    """判断引号文本是否为「人可读助读文本」而非标识符/路径。

    核心区别：
      - 标识符/类名/属性名/输入输出名：单个 token，无空格，或带点/路径。
      - 助读文本/选项标签：多为含空格的多词短语或句子(如 'Disable shadows'、
        'Removes this entity from the world.')。
    所以：**含空格的串一律算“人可读候选”**（不再被纯ASCII规则误杀）。
    """
    if not s or not s.strip():
        return False
    t = s.strip()
    if t in UI_WORD_ALLOW:
        return True
    # 含中文 → 已翻译，保留（重跑保留）
    if re.search(r"[\u4e00-\u9fff]", t):
        return True
    # 含空格 → 多词短语/句子，基本是人可读助读文本
    if " " in t:
        # 但剔除仍是路径/URL 的多词（罕见但保险）
        if IDENT_RE.fullmatch(t):
            return False
        return True
    # 无空格 → 单 token：必须是常识 UI 词，或显式在 UI_WORD_ALLOW；其余是标识符
    if IDENT_RE.fullmatch(t):
        return False
    # 以占位符/符号为主的噪声
    if re.fullmatch(r"[\s#%&*+?=<>@~^`|!\\/()[\]{};:'\"]+", t):
        return False
    # 需要至少包含一个字母/中文
    if not re.search(r"[A-Za-z\u4e00-\u9fff]", t):
        return False
    # 单单词默认当标识符，不译；除非是 UI 关键词
    return False


def stem_from_path(p: Path) -> str:
    """文件名 → 输出 stem：cs2_item_editor.fgd → cs2_item_editor_fgd"""
    return p.stem + "_fgd"


def extract_fgd(path: Path) -> list[str]:
    """提取一个 FGD 文件里的助读文本（保留首次出现顺序 + 去重）。"""
    try:
        txt = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    found: list[str] = []
    seen: set[str] = set()
    for m in QUOTE_RE.finditer(txt):
        s = m.group(1)
        if not is_translatable(s):
            continue
        if s in seen:
            continue
        seen.add(s)
        found.append(s)
    return found


def default_tools_dir() -> Path | None:
    """复用 extract_strings 的探测逻辑：Steam 注册表 → libraryfolders → appmanifest_730.acf"""
    try:
        import winreg  # type: ignore
        import vdf  # type: ignore
    except Exception:
        return None
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam") as k:
            steam, _ = winreg.QueryValueEx(k, "SteamPath")
        vdf_path = Path(steam) / "steamapps" / "libraryfolders.vdf"
        d = vdf.loads(vdf_path.read_text(encoding="utf-8", errors="ignore"))
        library = None
        for _, info in d.get("libraryfolders", {}).items():
            if "730" in (info.get("apps") or {}):
                library = info.get("path")
                break
        if not library:
            return None
        acf = Path(library) / "steamapps" / "appmanifest_730.acf"
        m = re.search(r'"installdir"\s*"([^"]+)"', acf.read_text(encoding="utf-8", errors="ignore"))
        if not m:
            return None
        root = Path(library) / "steamapps" / "common" / m.group(1)
        return root / "game"
    except Exception:
        return None


def main() -> int:
    ap = argparse.ArgumentParser(description="从 FGD 文件提取助读文本生成翻译表")
    ap.add_argument("--tools", type=Path, default=(config.CS2_GAME if config else Path(
        r"D:\SteamLibrary\steamapps\common\Counter-Strike Global Offensive\game")),
        help="CS2 game 根目录（默认 config.CS2_GAME，可用 --tools 覆盖）")
    ap.add_argument("--outdir", type=Path, default=Path(__file__).parent,
                    help="输出目录（默认脚本目录），写入其 translations/ 子目录")
    ap.add_argument("--dry-run", action="store_true", help="只打印统计不写文件")
    args = ap.parse_args()

    game = args.tools
    if game is None:
        game = default_tools_dir()
    if game is None or not game.exists():
        print("[!] 找不到 CS2 game 目录，请用 --tools 指定")
        return 2

    # 收集所有 fgd：game 下递归（排除 import_scripts 的重复副本？不，都收）
    fgd_files = sorted(game.rglob("*.fgd"))
    if not fgd_files:
        print(f"[!] {game} 下没有 *.fgd")
        return 1

    tdir = args.outdir / "translations"
    tdir.mkdir(parents=True, exist_ok=True)

    total_all = 0
    rows: list[tuple[str, str, int]] = []  # (stem, text, count) 全局去重用

    print(f"[*] 扫描目录: {game}")
    for f in fgd_files:
        texts = extract_fgd(f)
        if not texts:
            continue
        stem = stem_from_path(f)
        # 全局统计
        seen_g: set[str] = set()
        for t in texts:
            if t not in seen_g:
                seen_g.add(t)
        rows.append((stem, f.name, len(texts)))
        total_all += len(texts)
        print(f"    {f.relative_to(game)}  ->  {len(texts):>4} 条  ({stem}.json)")

    print(f"[+] 共 {len(fgd_files)} 个 fgd，提取 {total_all} 条助读文本")

    if args.dry_run:
        print("\n(dry-run) 未写文件。示例 stem: " + ", ".join(sorted({r[0] for r in rows})))
        return 0

    # 生成每文件翻译表（flat {en: zh}），保留已有译文（增量更新）
    # 预收集每个 fgd 文件的文本一次
    file_texts: dict[str, list[str]] = {}
    for f in fgd_files:
        file_texts[str(f)] = extract_fgd(f)

    for stem in sorted({r[0] for r in rows}):
        out_path = tdir / f"{stem}.json"
        old: dict[str, str] = {}
        if out_path.exists():
            try:
                import json
                old_data = json.loads(out_path.read_text(encoding="utf-8"))
                if isinstance(old_data, dict):
                    old = {k: v for k, v in old_data.items()
                           if isinstance(k, str) and isinstance(v, str) and v.strip()}
            except Exception:
                old = {}
        # 该 stem 对应的所有文件文本合并（保留顺序、去重）
        texts: list[str] = []
        for f in fgd_files:
            if stem_from_path(f) == stem:
                for t in file_texts[str(f)]:
                    if t not in texts:
                        texts.append(t)
        table: "OrderedDict[str, str]" = OrderedDict()
        for t in sorted(texts, key=lambda x: (-len(x), x)):
            table[t] = old.get(t, "")
        import json
        out_path.write_text(json.dumps(table, ensure_ascii=False, indent=2), encoding="utf-8")
        n = len(table)
        kept = sum(1 for v in table.values() if v.strip())
        print(f"  [✓] {stem}.json  {n:>4} 条 (已译 {kept})")

    print(f"\n[✓] 翻译表已写入: {tdir}")
    print("    下一步: python llm_translate.py --stem xxx_fgd  翻译；或 python llm_translate.py 全量增量")
    print("    然后:   python pack_translations.py  打包进 runtime")
    return 0


if __name__ == "__main__":
    sys.exit(main())
