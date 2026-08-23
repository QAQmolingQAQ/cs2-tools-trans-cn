# cs2cnloc.dll 编译与部署

`cs2cnloc.dll` 是运行时汉化钩子（C++/MinHook），需要 VS2022 工具链编译。

## 依赖

- Visual Studio 2022（含「使用 C++ 的桌面开发」工作负载）
- CMake + Ninja（VS 自带）
- MinHook（`hook/third_party/minhook`，build 脚本会自动下载）

## 编译

```powershell
cd hook
.\build.ps1          # 自动定位 VS 工具链 + CMake configure + build
# 或
.\build.bat
```

产物：`hook/out/cs2cnloc.dll`

## 参数

`build.ps1` 支持开关：
```
.\build.ps1 -Collect   # 在 out/ 创建 .collect 标记（开启运行时收集模式）
.\build.ps1 -NoMinHookDL # 不自动下载 MinHook（需手动放到 third_party/minhook）
```

## 部署

`build.ps1` 会把：
- `cs2cnloc.dll` → `hook/out/`
- `translations/*.json` → `hook/out/translations/`

之后用 `launcher/launch_hammer.py`（或 `start_tools.ps1`）启动并注入。

---

## hook 覆盖的 API

| 类别 | 入口 |
|---|---|
| Qt 绘制 | `QPainter::drawText`（8 个重载）|
| Qt 布局 | `QTextEngine::itemize` |
| Qt 缓存文本 | `QPainter::drawStaticText`（QPointF/QPoint）|
| Qt tr() | `QCoreApplication::translate` |
| GDI | `ExtTextOutW` / `TextOutW` / `DrawTextW` |
| 调试 | `OutputDebugStringW` |
| 收集 | 以上全部（收集模式下捕获文本）|

> 注意：`QStyledItemDelegate::paint`（列表/下拉项）因偏移不稳定会导致 access violation，已在稳定版中**禁用**。相关文本保持英文。
