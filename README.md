# vroid-mcp-lite

极轻量化、面向 AI 使用体验设计的 **VRoid Studio 后台 MCP 服务**（仅 8 个高频工具，全程在隐藏 Win32 私有桌面运行，不抢焦点、不弹窗）。

- **零重型依赖**：不需要 Playwright、Edge/Chromium、Node.js、Three.js、FFmpeg、OpenCV、SQLite 或多 GB 历史副本库；仅依赖 `mcp` + `Pillow` + `pywin32` + `psutil` + 约 16 KB 的 C# 伴生 DLL。
- **零样板参数**：自动维护当前打开的模型上下文，无需每次传递 `project_id`、`request_id`、`expected_revision` 或 24 位哈希 `preset_id`。
- **复用已有环境**：默认复用 `D:\youxi\zjs\vroid-studio-mcp\.runtime\Studio-2.16.0`（可通过 `VROID_LITE_STUDIO_DIR` 指定其他已装 BepInEx + `VroidStudioMcp.dll` 的目录）。伴生插件 `VroidLiteCompanion.dll` 仅在携带 `-vroidLitePort` 启动时生效，与原有 `vroid-studio` 互不干扰。

## 8 个工具一览

| # | 工具 | 核心用途 |
|---|---|---|
| 1 | `project` | `open` / `new` / `save` / `undo` / `redo` / `status` / `close`（内存态即时撤回与常驻空闲回收） |
| 2 | `inspect` | 查大类/标签/参数/当前预设，支持**跨分类关键词模糊搜索**与中英文分类别名 |
| 3 | `browse_presets` | 一次最多 16 款预设拼成**单张带 `#编号` 水印的 Contact Sheet 网格图**（支持清空槽占位） |
| 4 | `edit` | **万能高频工具**：单次同时选/清多个预设 + 批量改滑块/颜色（支持 `"+0.15"`/`"-0.1"` 相对增量）+ 自动返图 |
| 5 | `snap` | 自由相机（角度/缩放/平移/投影切换）+ **2–6 视角拼图**（如四宫格）+ 实时高清档位（`fast`/`hd`/自定义倍率与 MSAA） |
| 6 | `texture` | `.vroid` 内嵌 PNG 图层 `list` / `export` / `replace`（自动转 RGBA 与缩放并热重载回 Studio） / `set_layer`（显隐/透明度/混合模式） |
| 7 | `export_vrm` | 后台 C# IL2CPP 直调原生 VRM 1.0 / 0.0 导出（无界面找图、无保存框、支持元数据/减面/材质与发丝合并选项） |
| 8 | `custom_item` | `.vroidcustomitem` 自定义物品 `create`（含服装 `template_index`）/ `import`（`wear="now"|"later"`）/ `export` |

## 安装与注册到 Codex

已在项目目录完成依赖与 `VroidLiteCompanion.dll` 编译；如需在 Codex 中登记为 `vroid-lite`（不覆盖原 `vroid-studio`）：

```powershell
powershell -ExecutionPolicy Bypass -File .\setup.ps1 -Register
```

或直接在 `~/.codex/config.toml` 中添加：

```toml
[mcp_servers.vroid-lite]
command = 'C:\Users\codex2\.gemini\antigravity\scratch\vroid-mcp-lite\.venv\Scripts\python.exe'
args = ["-u", "-X", "utf8", 'C:\Users\codex2\.gemini\antigravity\scratch\vroid-mcp-lite\server.py']

[mcp_servers.vroid-lite.env]
VROID_LITE_STUDIO_DIR = 'D:\youxi\zjs\vroid-studio-mcp\.runtime\Studio-2.16.0'
VROID_LITE_IDLE_SEC = "300"
```
