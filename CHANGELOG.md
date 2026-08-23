# Changelog

本项目所有值得记录的变更。

## [1.0.0] - 2026-08-23

### 新增
- **完整汉化流水线**：文本获取（工具 DLL / FGD / particles.dll）→ 文本处理（分类过滤）→ 翻译（LLM 增量）→ 翻译文件标准化（打包 runtime 表）
- **运行时汉化钩子** `cs2cnloc.dll`（Qt5 + GDI hook，实时替换界面为中文）
- **FGD 临时汉化**：`patch_fgd_temp.py`（备份 + 替换 + 关闭时恢复）
- **粒粒子节点汉化**：`extract_particles.py` 提取 `particles.dll` 操作符名（Drive CP / Remap CP 等）
- **fail.json 机制**：LLM 翻不了的串自动跳过，不反复尝试
- **增量维护**：翻译缓存 + 已译回填，工具升级只翻新增

### 翻译覆盖
- **118,213 条** UI 文本（27 个翻译表）
- Hammer 编辑器菜单/按钮/工具提示
- 粒子编辑器操作符节点名（含 `particles.dll` 引擎模块）
- FGD 实体定义助读文本
- 公共短语（common）

### 已知限制
- 主编辑器/粒子节点已汉化；部分 Qt 列表/下拉项（添加函数选择框等）因 `QStyledItemDelegate` 绘制路径无法安全 hook，保持英文。
