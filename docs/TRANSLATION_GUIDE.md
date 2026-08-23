# 翻译维护指南

本项目的翻译流程围绕「**文本获取 → 文本处理 → 翻译 → 翻译文件标准化**」四阶段。

---

## 一、文本获取

| 来源 | 脚本 | 输出 |
|---|---|---|
| 工具 DLL（Hammer/Pet/MET 等 9 个） | `scripts/extract_strings_all.py` | `strings_all_dll.json` + `translations/<stem>.json` |
| FGD 实体定义（19 个 .fgd） | `scripts/extract_fgd.py` | `translations/*_fgd.json` |
| 粒子节点（particles.dll） | `scripts/extract_particles.py` | `translations/particles.json` |

**关键点**
- CS2 文本分布在三处：tools 目录的编辑器 DLL、`bin/win64/particles.dll`（粒子操作符名）、FGD 文件。
- 提取时按「可翻译 UI 类」（menu_short / tooltip_long / dialog_sentence / format_printf / rich_html_qt / misc）过滤，
  并剔除库串/路径/代码/指令字节噪声。

## 二、文本处理

`scripts/analyze_structure.py` 对提取结果做 11 类语义分类与统计，生成结构报告。

## 三、翻译

**方式 A：本地 LLM（推荐）**
```
# 先在背后启动 llama-server（config.py 里配置模型路径）
python scripts/llm_translate.py              # 增量翻译全部
python scripts/llm_translate.py --stem hammer # 只翻 hammer
python scripts/llm_translate.py --stem particles # 翻粒子节点
```

**机制**
- **翻译缓存** `cache/translations_cache.json`：同句不重复翻
- **fail.json**：LLM 翻不了的串（数字/标识符/代码）记入 `cache/fail.json`，下次自动跳过
- **增量**：工具升级后重新提取，只翻译新增文本

**方式 B：手动填** `translations/*.json` 的 `zh` 字段（空值 = 保留原文）

## 四、翻译文件标准化

```
python scripts/pack_translations.py   # → out/*.json（runtime 最小表）
```
- 剔除空值（`zh=""` 不打包）
- 按 key 长度降序排序（便于 diff）
- 生成 `.sha256` 校验

把 `out/*.json` 复制到 `hook/out/translations/`，重启工具即生效。

---

## 更新流程（工具升级后）

1. `python scripts/extract_strings_all.py`（+ extract_fgd / extract_particles）
2. `python scripts/llm_translate.py`（增量，只翻新的）
3. `python scripts/pack_translations.py`
4. 复制 `out/*.json` → `hook/out/translations/`
5. 重新编译/部署 `cs2cnloc.dll` 并重启

---

## 常见问题

**Q：为什么主编辑器翻译了但某些选择框/下拉是英文？**
这些 Qt 列表/下拉项绘制走 `QStyledItemDelegate` 路径，运行时 hook 无法安全覆盖（尝试过且易崩溃）。主编辑器/粒子节点已汉化。

**Q：单个字符串翻译哪里改？**
直接编辑对应 `translations/<stem>.json`（如 `hammer.json`、`particles.json`）的 `zh` 值，重新 pack。

**Q：LLM 翻不了的怎么办？**
自动进 `fail.json`；如需人工翻译，手动填入 `translations/*.json` 的非空 `zh`，pack 会带上。
