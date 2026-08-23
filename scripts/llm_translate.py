"""
llm_translate.py  —  增量翻译版
--------------------------------
用本地 llama.cpp server (OpenAI 兼容 API) 翻译 UI 字符串。

核心特性：增量更新
  - 持久缓存 cache/translations_cache.json：{英文: 中文} 键值对
  - 每次运行只翻译缓存里没有的新字符串，已翻译的从缓存秒取
  - 翻译前自动备份旧文件到 translations_bak/<timestamp>/
  - 中断后重跑只翻剩余部分

目录结构：
  collect_and_trans/
  ├── cache/translations_cache.json   # 全局翻译缓存（跨 DLL 共享）
  ├── translations/                   # 提取的 {en:zh} 模板（输入）
  ├── translations_bak/               # 旧版备份（带时间戳）
  ├── out/                            # pack 产物
  ├── llm_translate.py
  └── ...

用法：
  # 0) 确保 llama-server 在跑
  #    D:\Translator\llama-cuda13\llama-server.exe -m "D:\Translator\Hy-MT2-7B-Q4_K_M.gguf" --host 127.0.0.1 --port 8080 -ngl 99 -c 8192

  # 1) 首次翻译（全量）
  python llm_translate.py --flat

  # 2) 更新了 DLL → 重新提取 → 再跑（只翻新出现的）
  python extract_strings.py
  python llm_translate.py --flat      # 只翻缓存里没有的

  # 3) 打包
  python pack_translations.py
"""
from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import os
import re
import shutil
import sys
import time
import urllib.request
import urllib.error
from pathlib import Path

# 读取项目根 config.py（统一路径配置）
try:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    import config
except Exception:
    config = None
from typing import Any

# ---------------------------------------------------------------------------
# 配置
# ---------------------------------------------------------------------------
LLAMA_DIR = Path(r"D:\Translator\llama-cuda13") if config is None else config.LLAMA_DIR
MODEL_PATH = Path(r"D:\Translator\Hy-MT2-7B-Q4_K_M.gguf") if config is None else config.LLAMA_MODEL
SERVER_EXE = LLAMA_DIR / "llama-server.exe"
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8080

SKIP_CATS = set()  # 不跳过任何类别，全部翻译
MAX_CHARS_PER_BATCH = 1500

# ---------------------------------------------------------------------------
# 分类器（内联，避免 import 开销）
# ---------------------------------------------------------------------------
def classify(text: str) -> str:
    if re.search(r"KeyValues3|\[KV3\]|KV3|pre-allocated array memory|pre-allocated table memory|Binary KV3|KV3Text", text, re.I):
        return "kv3_error"
    if re.search(r"T__\d+|TOK_|OPEN_BRACE|CLOSE_BRACE|LITERAL_|SCOPE_QUALIFIER|\bID\b|\bWS\b|\bUNRECOGNIZED\b|DOUBLE_AND|NEGATIVE_TOK", text):
        return "tokens_grammar"
    s2 = text.strip()
    if re.fullmatch(r"0x[0-9a-fA-F_]+|\d+(?:[\.:,]\d+)*|#\d+|ID_\w+|E_?[A-Z][A-Z0-9_]+|k_?[A-Z][A-Z0-9_]+", s2):
        return "numeric_id"
    if re.search(r"[A-Za-z]:[\\/]", text):
        return "path_resource"
    if re.search(r"/(?:particles|materials|models|maps|sounds|scripts|resource|game|cfg|content|addons|engine)/", text, re.I):
        return "path_resource"
    if re.search(r"\\[^\\]+\.(vmdl|vtex|vmat|vmap|vpcf|vsnd|txt|json|res|kv3|vdata|vts|vfx)$", text, re.I):
        return "path_resource"
    if re.search(r"/[^/]+\.(vmdl|vtex|vmat|vmap|vpcf|vsnd|txt|json|res|kv3|vdata|vts|vfx)$", text, re.I):
        return "path_resource"
    if re.match(r"^\s*(-{1,2}[a-z][a-z0-9_-]{2,}|[a-z0-9_]+(?:\.exe|\.bat)\s+-|Usage:\s|Syntax:\s)", text, re.I):
        return "command_cli"
    if re.match(r"^(ERROR|WARNING|WARN|ERR|FATAL|assert|Assertion failed|Failed to|Could not|Unable to|Cannot)[:\s]", text, re.I):
        return "log_error_warning"
    if re.search(r"%[-+ 0#]?(?:\d+|\*)?(?:\.(?:\d+|\*))?(?:ll?|hh?|h|l|j|z|t|q)?[diuoxXeEfFgGcCsSpn]", text):
        return "format_printf"
    if re.search(r"<\s*(br\s*/?|/b\s*|\bb\b|span|/span|i|/i|p|/p|center|/center|pre|/pre|ul|/ul|ol|/ol|li|/li|font|/font|a\b|img\b|html|body|table|tr|td|NOTE|blockquote|h[1-6])\b[^>]*>|&nbsp;|&amp;|&lt;|&gt;", text, re.I):
        return "rich_html_qt"
    if len(text) >= 200:
        return "tooltip_long"
    if len(text) <= 40 and re.fullmatch(r"[\x20-\x7E&…]+", text) and re.search(r"[A-Za-z]", text):
        return "menu_short"
    if 40 < len(text) < 200 and re.search(r"[.?!:]", text):
        return "dialog_sentence"
    return "misc"


# ---------------------------------------------------------------------------
# 缓存管理
# ---------------------------------------------------------------------------
def load_cache(cache_path: Path) -> dict[str, str]:
    """加载翻译缓存 {en: zh}"""
    if cache_path.exists():
        try:
            data = json.loads(cache_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return {k: v for k, v in data.items() if isinstance(k, str) and isinstance(v, str) and v.strip()}
        except (json.JSONDecodeError, OSError):
            pass
    return {}


def save_cache(cache_path: Path, cache: dict[str, str]) -> None:
    """保存缓存（原子写：先写 .tmp 再 rename）"""
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = cache_path.with_suffix(".tmp")
    tmp.write_text(json.dumps(cache, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")
    tmp.replace(cache_path)


def backup_translations(src_dir: Path, bak_root: Path) -> Path | None:
    """备份 translations/ 到 translations_bak/<timestamp>/"""
    if not src_dir.exists() or not any(src_dir.glob("*.json")):
        return None
    ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    bak_dir = bak_root / ts
    bak_dir.mkdir(parents=True, exist_ok=True)
    for f in src_dir.glob("*.json"):
        shutil.copy2(f, bak_dir / f.name)
    # 写一个说明文件
    (bak_dir / "_backup_info.txt").write_text(
        f"备份时间: {datetime.datetime.now().isoformat()}\n"
        f"源目录: {src_dir}\n"
        f"文件数: {len(list(bak_dir.glob('*.json')))}\n",
        encoding="utf-8",
    )
    return bak_dir


# ---------------------------------------------------------------------------
# LLM 调用
# ---------------------------------------------------------------------------
def call_llm(server_url: str, messages: list[dict], temperature: float = 0.3,
             max_tokens: int = 2048, timeout: int = 30) -> str | None:
    payload = {
        "model": "local",
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
        "stream": False,
    }
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        f"http://{server_url}/v1/chat/completions",
        data=data,
        headers={"Content-Type": "application/json; charset=utf-8"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8")
            obj = json.loads(body)
            return obj.get("choices", [{}])[0].get("message", {}).get("content", "")
    except urllib.error.URLError as e:
        print(f"  [!] LLM 调用失败: {e}")
        return None
    except (json.JSONDecodeError, KeyError, IndexError) as e:
        print(f"  [!] LLM 返回解析失败: {e}")
        return None


SYS_PROMPT = (
    "你是一个专业的软件本地化翻译引擎，负责将英文 UI 文本翻译成简体中文。规则：\n"
    "1. 只输出翻译结果，不要加任何解释、注释、前缀。\n"
    "2. 必须保留所有 printf 格式占位符（%s %d %u %0.2f %.*s 等），位置和数量不能变。\n"
    "3. 必须保留所有 HTML 标签（<br> <b> </b> <span> <pre> <font> 等），只翻译标签外的文本。\n"
    "4. 代码标识符（类名::方法名、nullptr、std::、enum 等）不翻译。\n"
    "5. 菜单/按钮文本尽量简短（不超过 6 个汉字优先）。\n"
    "6. 如果不确定，保留原文。\n"
)


def build_batch_prompt(items: list[tuple[int, str]]) -> str:
    lines = ["请把下面 JSON 数组里每个英文字符串翻译成简体中文，返回相同长度、相同顺序的 JSON 数组，只包含中文翻译字符串。"]
    lines.append("```json")
    arr = [s for _, s in items]
    lines.append(json.dumps(arr, ensure_ascii=False, indent=2))
    lines.append("```")
    lines.append(f"\n共 {len(arr)} 条。返回格式：[\"中文1\", \"中文2\", ...]")
    return "\n".join(lines)


def build_single_prompt(text: str) -> str:
    return f"请把下面这段英文 UI 文本翻译成简体中文，只输出翻译结果：\n\n{text}"


def parse_batch_response(resp: str, expected_count: int) -> list[str] | None:
    try:
        arr = json.loads(resp.strip())
        if isinstance(arr, list) and len(arr) == expected_count:
            return [str(x) for x in arr]
    except json.JSONDecodeError:
        pass
    m = re.search(r"```(?:json)?\s*\n?(.*?)\n?```", resp, re.DOTALL)
    if m:
        try:
            arr = json.loads(m.group(1).strip())
            if isinstance(arr, list) and len(arr) == expected_count:
                return [str(x) for x in arr]
        except json.JSONDecodeError:
            pass
    start = resp.find("[")
    end = resp.rfind("]")
    if start >= 0 and end > start:
        try:
            arr = json.loads(resp[start:end + 1])
            if isinstance(arr, list) and len(arr) == expected_count:
                return [str(x) for x in arr]
        except json.JSONDecodeError:
            pass
    return None


# ---------------------------------------------------------------------------
# 主翻译逻辑
# ---------------------------------------------------------------------------
def translate_table_incremental(
    path: Path,
    cache: dict[str, str],
    cache_path: Path,
    server_url: str,
    batch_size: int,
    temp: float,
    max_tokens: int,
    limit: int,
    delay: float,
    cache_flush_interval: int,
    fail_set: set[str],
) -> tuple[int, int, int, int]:
    """
    增量翻译单个 JSON 表。
    返回 (translated_new, from_cache, skipped, failed)
    """
    raw = path.read_text(encoding="utf-8")
    doc = json.loads(raw)
    if not isinstance(doc, dict):
        print(f"  [{path.stem}] 格式不对，跳过")
        return 0, 0, 0, 0

    # 收集所有需要处理的 key + 当前 value
    entries: list[tuple[str, Any]] = []
    for k, v in doc.items():
        if not isinstance(k, str) or not k:
            continue
        entries.append((k, v))

    # 分类 + 分流：从缓存取 / 需要翻译 / 跳过
    from_cache = 0
    skip_count = 0
    todo: list[tuple[str, str, str]] = []  # (key, text, cat)
    updates: dict[str, str] = {}  # 需要写回的翻译

    for key, val in entries:
        cat = classify(key)
        if cat in SKIP_CATS:
            skip_count += 1
            continue
        # 跳过已知翻译失败（LLM 翻不了/返回原文）的 key，避免反复尝试
        if key in fail_set:
            skip_count += 1
            continue
        # 检查缓存
        if key in cache and cache[key].strip():
            updates[key] = cache[key]
            from_cache += 1
            continue
        # 检查现有 value 是否已有翻译（非空）
        existing_zh = ""
        if isinstance(val, str):
            existing_zh = val
        elif isinstance(val, dict):
            existing_zh = val.get("zh", "")
        if existing_zh and existing_zh.strip() and existing_zh != key:
            # 已有翻译，加入缓存
            cache[key] = existing_zh
            updates[key] = existing_zh
            from_cache += 1
            continue
        # 需要翻译
        todo.append((key, key, cat))

    if limit > 0:
        todo = todo[:limit]

    if not todo and from_cache == 0 and skip_count == 0:
        print(f"  [{path.stem}] 空表，跳过")
        return 0, 0, 0, 0

    print(f"  [{path.stem}] 缓存命中={from_cache}  待翻译={len(todo)}  跳过={skip_count}")

    if not todo:
        # 全部从缓存来，直接写回
        _apply_updates(doc, updates, path)
        return 0, from_cache, skip_count, 0

    # 分批翻译
    translated = 0
    failed = 0
    last_cache_flush = 0
    i = 0

    while i < len(todo):
        batch: list[tuple[str, str, str]] = []
        total_chars = 0
        while i < len(todo):
            key, text, cat = todo[i]
            if cat in ("tooltip_long", "rich_html_qt", "format_printf", "dialog_sentence", "misc"):
                if batch:
                    break
                batch.append((key, text, cat))
                i += 1
                break
            else:
                if total_chars + len(text) > MAX_CHARS_PER_BATCH or len(batch) >= batch_size:
                    break
                batch.append((key, text, cat))
                total_chars += len(text)
                i += 1

        if not batch:
            i += 1
            continue

        is_single_long = len(batch) == 1 and batch[0][2] in ("tooltip_long", "rich_html_qt", "format_printf", "dialog_sentence", "misc")

        if is_single_long:
            key, text, cat = batch[0]
            prompt = build_single_prompt(text)
            messages = [{"role": "system", "content": SYS_PROMPT}, {"role": "user", "content": prompt}]
            resp = call_llm(server_url, messages, temperature=temp, max_tokens=max_tokens)
            if resp and resp.strip():
                zh = resp.strip().strip('"')
                if zh and zh != text:
                    cache[key] = zh
                    updates[key] = zh
                    translated += 1
                else:
                    fail_set.add(key)  # LLM 返回原文/空 → 记入 fail
                    failed += 1
            else:
                fail_set.add(key)
                failed += 1
        else:
            items = [(idx, text) for idx, (_, text, _) in enumerate(batch)]
            prompt = build_batch_prompt(items)
            messages = [{"role": "system", "content": SYS_PROMPT}, {"role": "user", "content": prompt}]
            resp = call_llm(server_url, messages, temperature=temp, max_tokens=min(max_tokens, 4096), timeout=40)
            if resp:
                results = parse_batch_response(resp, len(batch))
                if results:
                    for j, (key, text, cat) in enumerate(batch):
                        zh = results[j].strip()
                        if zh and zh != text:
                            cache[key] = zh
                            updates[key] = zh
                            translated += 1
                        else:
                            fail_set.add(key)
                            failed += 1
                else:
                    failed += len(batch)
                    # 回退单条
                    for key, text, cat in batch:
                        prompt = build_single_prompt(text)
                        messages = [{"role": "system", "content": SYS_PROMPT}, {"role": "user", "content": prompt}]
                        resp = call_llm(server_url, messages, temperature=temp, max_tokens=max_tokens)
                        if resp and resp.strip():
                            zh = resp.strip().strip('"')
                            if zh and zh != text:
                                cache[key] = zh
                                updates[key] = zh
                                translated += 1
                            else:
                                fail_set.add(key)
                                failed += 1
                        else:
                            fail_set.add(key)
                            failed += 1
            else:
                for key, text, cat in batch:
                    fail_set.add(key)
                failed += len(batch)

        # 定期写回 + 刷缓存
        if translated - last_cache_flush >= cache_flush_interval:
            _apply_updates(doc, updates, path)
            save_cache(cache_path, cache)
            last_cache_flush = translated
            elapsed_pct = (translated + from_cache) / (len(todo) + from_cache + skip_count) * 100 if (len(todo) + from_cache + skip_count) > 0 else 0
            print(f"    进度 {translated + from_cache}/{len(todo) + from_cache + skip_count} ({elapsed_pct:.0f}%)  新翻={translated} 缓存={from_cache}")

        if delay > 0:
            time.sleep(delay)

    # 最终写回
    _apply_updates(doc, updates, path)
    save_cache(cache_path, cache)
    print(f"  [{path.stem}] 完成: 新翻={translated}  缓存命中={from_cache}  跳过={skip_count}  失败={failed}")
    return translated, from_cache, skip_count, failed


def _apply_updates(doc: dict, updates: dict[str, str], path: Path) -> None:
    """把翻译结果写回 JSON 文档"""
    for key, zh in updates.items():
        if key in doc:
            val = doc[key]
            if isinstance(val, dict):
                val["zh"] = zh
                if "state" in val:
                    val["state"] = "llm"
            elif isinstance(val, str):
                doc[key] = zh
    path.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")


def check_server(server_url: str) -> bool:
    try:
        req = urllib.request.Request(f"http://{server_url}/health")
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status == 200
    except Exception:
        return False


def start_server(host: str, port: int) -> int | None:
    if not SERVER_EXE.exists():
        print(f"[!] 找不到 {SERVER_EXE}")
        return None
    if not MODEL_PATH.exists():
        print(f"[!] 找不到模型 {MODEL_PATH}")
        return None
    cmd = [str(SERVER_EXE), "-m", str(MODEL_PATH), "--host", host, "--port", str(port), "-ngl", "99", "-c", "8192", "--temp", "0.3", "--top-p", "0.9"]
    print(f"[*] 启动 llama-server: {' '.join(cmd)}")
    import subprocess
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, creationflags=0x00000008)
    print(f"    PID={proc.pid}")
    for _ in range(60):
        time.sleep(2)
        if check_server(f"{host}:{port}"):
            print(f"    server 就绪 @ http://{host}:{port}")
            return proc.pid
    print("    [!] server 60s 内未就绪")
    return proc.pid


def main() -> int:
    ap = argparse.ArgumentParser(description="增量翻译：缓存已翻译文本，只翻新出现的")
    ap.add_argument("--host", default=DEFAULT_HOST)
    ap.add_argument("--port", type=int, default=DEFAULT_PORT)
    ap.add_argument("--src-dir", type=Path, default=None, help="翻译源目录（默认 translations）")
    ap.add_argument("--cache-dir", type=Path, default=None, help="缓存目录（默认 cache/）")
    ap.add_argument("--bak-dir", type=Path, default=None, help="备份目录（默认 translations_bak/）")
    ap.add_argument("--stem", default=None, help="只翻译指定 DLL（如 hammer）")
    ap.add_argument("--batch-size", type=int, default=8)
    ap.add_argument("--temp", type=float, default=0.3)
    ap.add_argument("--max-tokens", type=int, default=2048)
    ap.add_argument("--limit", type=int, default=0, help="限制每个 DLL 最多翻译 N 条（0=不限）")
    ap.add_argument("--delay", type=float, default=0.1)
    ap.add_argument("--cache-flush", type=int, default=10, help="每翻译 N 条刷一次缓存到磁盘（默认 10）")
    ap.add_argument("--no-backup", action="store_true", help="跳过备份步骤")
    ap.add_argument("--start-server", action="store_true", help="自动启动 llama-server")
    args = ap.parse_args()

    here = Path(__file__).parent.resolve()
    src_dir = args.src_dir or (here / "translations")
    cache_dir = args.cache_dir or (here / "cache")
    bak_dir = args.bak_dir or (here / "translations_bak")
    cache_path = cache_dir / "translations_cache.json"
    server_url = f"{args.host}:{args.port}"

    if not src_dir.exists():
        print(f"[!] 源目录不存在: {src_dir}")
        print("    先跑: python extract_strings.py  生成翻译模板")
        return 1

    # ① 备份
    if not args.no_backup:
        bak = backup_translations(src_dir, bak_dir)
        if bak:
            print(f"[*] 旧文件已备份到: {bak}")
        else:
            print("[*] 无旧文件需要备份")

    # ② 加载缓存
    cache = load_cache(cache_path)
    print(f"[*] 缓存: {cache_path}  已缓存 {len(cache)} 条翻译")

    # ②.5 加载失败集合（LLM 翻不了的 key，跳过避免反复尝试）
    fail_path = cache_dir / "fail.json"
    fail_set: set[str] = set()
    if fail_path.exists():
        try:
            _fd = json.loads(fail_path.read_text(encoding="utf-8"))
            if isinstance(_fd, list):
                fail_set = {str(x) for x in _fd}
            elif isinstance(_fd, dict):
                fail_set = {str(x) for x in _fd.keys()}
        except Exception:
            fail_set = set()
    print(f"[*] 失败集合(fail.json): {len(fail_set)} 条（将跳过）")

    # ③ 检查 server
    if not check_server(server_url):
        if args.start_server:
            pid = start_server(args.host, args.port)
            if pid is None:
                return 2
        else:
            print(f"[!] llama-server 未在 http://{server_url} 运行")
            print(f"    请先启动: {SERVER_EXE} -m \"{MODEL_PATH}\" --host {args.host} --port {args.port} -ngl 99 -c 8192")
            print(f"    或加 --start-server 自动启动")
            return 2
    else:
        print(f"[*] llama-server 已在 http://{server_url} 运行")

    # ④ 选择文件
    if args.stem:
        files = [src_dir / f"{args.stem}.json"]
        files = [f for f in files if f.exists()]
        if not files:
            print(f"[!] 找不到 {src_dir / f'{args.stem}.json'}")
            return 1
    else:
        files = sorted(src_dir.glob("*.json"))
    if not files:
        print(f"[!] {src_dir} 下没有 *.json")
        return 1

    print(f"[*] 将处理 {len(files)} 个文件: {[f.name for f in files]}")
    print(f"    batch_size={args.batch_size}  temp={args.temp}  limit={args.limit}  cache_flush={args.cache_flush}")

    # ⑤ 逐文件翻译
    total_new = 0
    total_cache = 0
    total_skip = 0
    total_fail = 0
    t0 = time.time()
    for path in files:
        print(f"\n[{path.name}]")
        n, c, s, f = translate_table_incremental(
            path, cache, cache_path, server_url,
            args.batch_size, args.temp, args.max_tokens,
            args.limit, args.delay, args.cache_flush,
            fail_set,
        )
        total_new += n
        total_cache += c
        total_skip += s
        total_fail += f

    # ⑥ 最终刷缓存
    save_cache(cache_path, cache)

    # ⑥.5 保存失败集合（LLM 翻不了的 key，下次跳过）
    if fail_set:
        _tmp = fail_path.with_suffix(".tmp")
        _tmp.write_text(
            json.dumps(sorted(fail_set), ensure_ascii=False, indent=2), encoding="utf-8")
        _tmp.replace(fail_path)
        print(f"[*] 已保存失败集合: {fail_path}  ({len(fail_set)} 条，下次跳过)")

    elapsed = time.time() - t0
    print(f"\n{'=' * 60}")
    print(f"全部完成!  新翻译={total_new}  缓存命中={total_cache}  跳过={total_skip}  失败={total_fail}  用时={elapsed:.1f}s")
    if total_new > 0:
        print(f"平均 {elapsed / total_new:.2f}s/条（新翻译部分）")
    if total_cache > 0:
        print(f"缓存节省了约 {total_cache * 2.5:.0f}s（按 2.5s/条估算）")
    print(f"缓存总条目: {len(cache)}  → {cache_path}")
    print(f"\n下一步: python pack_translations.py  打包成 runtime 最小表")
    return 0


if __name__ == "__main__":
    sys.exit(main())
