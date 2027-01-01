推荐去https://github.com/LaplaceTor/CS2WorkshopToolsLocalizerCN
# 🎮 CS2 Tools 汉化（cs2-tools-cn）

Counter-Strike 2 **Workshop Tools**（Hammer / 粒子编辑器 / 模型文档编辑器等）的界面汉化项目。

通过**运行时 DLL 注入**（`cs2cnloc.dll`）把工具的英文 UI 替换成简体中文，包含一套完整的「**文本获取 → 文本处理 → 翻译 → 翻译文件标准化**」流水线，可增量翻译、持续维护。

> 已翻译 **118,000+ 条** UI 文本（含 Hammer 菜单/按钮、粒子编辑器节点、FGD 实体说明、公共短语等）。

---

## ✨ 特性

- **Qt5 运行时注入**：Hook Qt 绘制/文本引擎，实时替换界面为中文，不修改任何 CS2 文件
- **完整流水线**：静态提取（DLL/粒子引擎/FGD）→ 分类过滤 → LLM 增量翻译 → 打包 runtime 最小表
- **fail 跳过机制**：LLM 翻不了的串记入 `fail.json` 下次自动跳过，不反复尝试
- **FGD 临时汉化**：可选择临时替换 FGD 文件（关闭时恢复），覆盖运行时 hook 抓不到的实体说明
- **增量维护**：翻译缓存 + 已译回填，工具升级后只翻译新增文本

---

## 📦 目录结构

```
cs2-tools-cn/
├── config.py                  # 统一配置（CS2 路径 / llama-server / 翻译参数）
├── requirements.txt
├── LICENSE
├── scripts/                   # 文本流水线
│   ├── extract_strings_all.py # ① 文本获取：扫描工具 DLL（Hammer/Pet 等）+ 分类
│   ├── extract_fgd.py         # ①b 文本获取：FGD（实体定义）助读文本
│   ├── extract_particles.py   # ①c 文本获取：particles.dll 粒子节点名
│   ├── analyze_structure.py   # ② 文本处理：语义分类 / 结构分析
│   ├── llm_translate.py       # ③ 翻译：本地 LLM 增量翻译（含 fail.json 机制）
│   ├── pack_translations.py   # ④ 标准化：打包 runtime 最小表 {en: zh}
│   ├── collect_text.py        # 运行时文本收集（配合收集模式）
│   ├── dll_injector.py        # DLL 注入器
│   └── patch_fgd_temp.py      # FGD 临时汉化（备份 + 替换 + 恢复）
├── hook/                      # C++ 运行时钩子 DLL（cs2cnloc.dll）
│   ├── cs2cnloc.cpp
│   ├── CMakeLists.txt
│   ├── build.bat / build.ps1
├── launcher/                  # 启动 / 注入 / 一键脚本
│   ├── launch_hammer.py       # 普通启动 + 注入
│   ├── launch_tools_fix.py    # 带 fix(cs2fixes/metamod) 插件启动 + 注入
│   └── start_tools.ps1        # 一键（PS1）
├── translations/              # 翻译表（per-DLL / FGD / particles JSON）
├── out/                       # 打包后的 runtime 最小表（供 DLL 加载）
├── cache/                     # 翻译缓存 + fail.json
└── docs/                      # 文档
```

---

## 🚀 快速开始

### 0) 准备

- Windows 10/11 x64
- CS2（含 Workshop Tools）已安装
- [Visual Studio 2022]（含 C++ 桌面开发）用于编译 `cs2cnloc.dll`
- （可选）[llama.cpp] server 用于 LLM 翻译；不翻译可手动填 `translations/*.json` 的 `zh`

### 1) 配置

编辑 `config.py`，填对你的环境：

- `DEFAULT_CS2_ROOT`：CS2 安装根（默认 `D:\SteamLibrary\...\Counter-Strike Global Offensive`）
- `LLAMA_DIR` / `LLAMA_MODEL`：本地 llama.cpp 模型路径
- 也可用环境变量 `CS2_ROOT` 覆盖

### 2) 编译 hook DLL

```
cd hook
.\build.ps1        # 需要 VS2022 C++ 工具链（或用 build.bat）
```
产物：`hook/out/cs2cnloc.dll`

### 3) 生成翻译表（已附可跳过）

```
python scripts/extract_strings_all.py     # 提取工具 DLL 文本
python scripts/extract_fgd.py             # 提取 FGD 文本
python scripts/extract_particles.py       # 提取粒子节点（particles.dll）
```

### 4) 翻译

方式 A：本地 LLM（推荐）
```
# 先启动 llama-server（或用 start_tools.ps1 -Translate）
python scripts/llm_translate.py           # 增量翻译，缓存命中的跳过
```

方式 B：手动填 `translations/*.json` 的 `zh` 字段（空值 = 保留原文）

### 5) 打包 + 部署

```
python scripts/pack_translations.py       # → out/*.json（runtime 最小表）
```
把 `out/*.json` 复制到 `hook/out/translations/`

### 6) 启动 + 注入

**推荐：主菜单（一键）**
```
python main.py          # 交互式菜单：1/2/3/4/5/6 / q
python main.py 1        # 直接启动
python main.py 2        # 带 fix 启动
python main.py 3        # 自动更新
python main.py 4        # 本地备份（被修改的 CS2 文件 → local_backup/）
python main.py 5        # 本地修复（从 local_backup/ 恢复）
python main.py 6        # 网络修复 CS（GitHub 下载 + steam.inf 版本校验）
```

或单独：
```
.\launcher\start_tools.ps1                # 一键：启动 Hammer + 注入
# 或
python launcher/launch_hammer.py --launch
# 或（带 fix 插件：修改 gameinfo 加载 cs2fixes/metamod，退出自动恢复）
python launcher/launch_tools_fix.py
```

**自动更新**（`python main.py 3` 或 `python update_translations.py`）：
- 默认先从 GitHub 获取，超时 30s 切换代理
- 代理也超时 → 不更新，回主菜单
- 更新完成回主菜单；更新所有 `out/*.json`（27 个翻译表）

### 7) 修复 / 备份

主菜单 `4 / 5 / 6`，或 `python scripts/cs2_fix.py`：

| 命令 | 说明 |
|---|---|
| `python main.py 4`（`--backup`）| **本地备份**：把被工具修改的 CS2 文件（gameinfo + FGD）备份到 `local_backup/` |
| `python main.py 5`（`--restore`）| **本地修复**：从 `local_backup/` 恢复被修改的 CS2 文件 |
| `python main.py 6`（`--net`）| **网络修复**：从 GitHub/代理下载修复文件，**先对比 `csgo/steam.inf` 版本**，一致才恢复；不一致提示"云端版本不一致"，不覆盖 |

> 网络修复的安全性：仅当本地 `steam.inf` 的 `ClientVersion` 与云端一致时才恢复文件，避免用错版本的 gameinfo/FGD 覆盖 CS2。

支持参数：
```
.\start_tools.ps1 -FGD        # 同时临时汉化 FGD（退出时恢复）
.\start_tools.ps1 -Collect    # 开启运行时收集模式
.\start_tools.ps1 -Translate  # 启动 llama-server + 后台翻译
python launcher/launch_tools_fix.py --dry-run   # 只验证配置
python launcher/launch_tools_fix.py --no-inject # 只启动 tools+fix，不注入
```

---

## 🔄 流水线详解

| 阶段 | 脚本 | 说明 |
|---|---|---|
| ① 文本获取 | `extract_strings_all.py` | 扫描工具 DLL，提取 ASCII/UTF-16 串，11 类语义分类 |
| ①b | `extract_fgd.py` | 提取 FGD 引号内助读文本，跳过技术字段 |
| ①c | `extract_particles.py` | 提取 `particles.dll` 粒子操作符注册名（`Drive CP...`） |
| ② 文本处理 | `analyze_structure.py` | 分类统计 / 结构报告 |
| ③ 翻译 | `llm_translate.py` | 增量翻译 + fail.json 跳过 + 翻译缓存 |
| ④ 标准化 | `pack_translations.py` | 剔除空值，输出 runtime `{en: zh}` 最小表 |

**关键机制**
- **fail.json**：LLM 翻不了的串（数字/标识符/代码）记入，下次跳过
- **翻译缓存**：`cache/translations_cache.json`，同句不重复翻
- **已译回填**：重新提取时保留已填写的 `zh`

---

## 📂 翻译文件格式

`translations/<stem>.json`（纯 `{en: zh}`，空值=保留原文）
```json
{
  "Open File": "打开文件",
  "Specifies the animation blend mode": "指定动画混合模式"
}
```

打包后 `out/<stem>.json` 只含非空翻译，供 `cs2cnloc.dll` 精确匹配替换。

---

## ⚠️ 说明

- 主编辑器 / 粒子节点已大量汉化；**部分 Qt 列表/下拉项**（添加函数选择框等）因走 `QStyledItemDelegate` 绘制路径、运行时 hook 覆盖不到，保持英文。
- 若需覆盖，可用 `patch_fgd_temp.py`（FGD 临时替换）或接受现状。
- 运行时注入需**管理员权限**（注入 cs2 进程）。

---

## 📜 许可证

MIT License（见 LICENSE）

## 🤝 贡献

欢迎提交新翻译 / 改进提取规则 / 补充未覆盖工具。见 `docs/`。

---

*由 [dsh](https://github.com/) 维护。仅供学习研究，请遵守 Valve 服务条款。*
