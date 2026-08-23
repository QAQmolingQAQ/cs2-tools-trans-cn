"""
cs2-tools-cn 配置中心
=====================
统一存放所有可自定义的路径/参数。发布版用户只需改本文件即可适配自己的环境。

所有脚本都从这里读取配置；也可用命令行参数覆盖（见各脚本 --help）。
"""
from __future__ import annotations

from pathlib import Path

# ---------------------------------------------------------------------------
# 1. CS2 安装路径
# ---------------------------------------------------------------------------
# 项目根（本目录的上一级）
PROJECT_ROOT = Path(__file__).resolve().parent

# 优先读环境变量 CS2_ROOT，否则用默认路径
def _cs2_root() -> Path:
    import os
    env = os.environ.get("CS2_ROOT")
    if env:
        return Path(env)
    return Path(r"D:\SteamLibrary\steamapps\common\Counter-Strike Global Offensive")

# CS2 游戏根目录
DEFAULT_CS2_ROOT = _cs2_root()

# CS2 game 子目录（含 game/、content/）
CS2_GAME = DEFAULT_CS2_ROOT / "game"

# 工具 DLL 目录（Hammer/Pet 等编辑器的 DLL 在这）
TOOLS_DIR = CS2_GAME / "bin" / "win64" / "tools"

# 引擎核心模块目录（particles.dll 在这 —— 粒子节点名的来源）
BIN_WIN64 = CS2_GAME / "bin" / "win64"

# FGD（实体定义）文件所在目录
FGD_GAME_DIR = CS2_GAME

# ---------------------------------------------------------------------------
# 2. llama-server / LLM 翻译配置
# ---------------------------------------------------------------------------
# 本地 llama.cpp server（OpenAI 兼容 API）。发布版建议用户自己提供。
LLAMA_DIR = Path(r"D:\Translator\llama-cuda13")
LLAMA_SERVER_EXE = LLAMA_DIR / "llama-server.exe"
LLAMA_MODEL = Path(r"D:\Translator\Hy-MT2-7B-Q4_K_M.gguf")

LLAMA_HOST = "127.0.0.1"
LLAMA_PORT = 8080
LLAMA_CONTEXT = 8192
LLAMA_GPU_LAYERS = 99

# 翻译默认参数
TRANSLATE_BATCH_SIZE = 4
TRANSLATE_TEMP = 0.3
TRANSLATE_MAX_TOKENS = 512
TRANSLATE_DELAY = 0.05

# ---------------------------------------------------------------------------
# 3. 翻译表 / 部署目录
# ---------------------------------------------------------------------------
# 主翻译表（提取/翻译后的源表，per-DLL/FGD JSON）
TRANSLATIONS_DIR = PROJECT_ROOT / "translations"

# 打包后的 runtime 最小表（供 cs2cnloc.dll 加载）
OUT_DIR = PROJECT_ROOT / "out"

# 部署目录（cs2cnloc.dll 同目录的 translations/）
CN_HOOK_OUT = PROJECT_ROOT / "hook" / "out"

# 缓存目录（翻译缓存 + fail.json）
CACHE_DIR = PROJECT_ROOT / "cache"

# ---------------------------------------------------------------------------
# 4. 运行时收集
# ---------------------------------------------------------------------------
# 收集数据文件（收集模式时 cs2cnloc.dll 写入）
COLLECTED_JSONL = CN_HOOK_OUT / "collected_texts.jsonl"
