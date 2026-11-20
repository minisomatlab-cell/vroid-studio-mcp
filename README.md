# vroid-mcp-lite v2.0

面向 AI 使用体验设计的 **极轻量、全能力 VRoid Studio 后台 MCP 服务**（**仅 11 个高内聚工具**，全程隐藏 Win32 私有桌面后台运行，不抢焦点、不弹前台窗）。

- **极简依赖与体积**：依然只需 `mcp` + `Pillow` + `pywin32` + `psutil`（`.venv` 约 70 MB）+ 单个约 89 KB 的 C# IL2CPP 伴生插件 `VroidLiteCompanion.dll`；**零 Playwright / Chromium / Node.js / Three.js / OpenCV / SQLite / numpy**（仅视频抽帧按需调用系统 `ffmpeg`）。
- **零调用样板**：隐式维护当前模型、锁定机位/灯光、参考基线、3D 锚定标点和轻量分支，免传 `project_id` / `request_id` / `expected_revision` / 哈希 ID。
- **引擎内直驱提速**：3D 表面点选、零漂移标点投影、实时表情/骨骼试镜、VRM 1.0/0.0 导出及**重载导出 `.vrm` 实测动作**全部直接运行在常驻 Unity 进程内。

## 11 个工具与 8 项高阶能力对应关系

| # | 工具 | 覆盖能力与 AI 顺手特性 |
|---|---|---|
| 1 | `project` | `open`/`new`/`save`/`undo`/`redo`/`close` + **真实实时状态**（文件/当前模式与部位/未保存标记/可撤销状态）+ **KB 级轻量分支与局部按部位合并**（`branch_save`/`branch_list`/`branch_load`/`branch_merge`，覆盖 100% 原生滑块，可选附带贴图层合并） |
| 2 | `inspect` | 大类/分类/参数与当前预设查询、跨大类关键词模糊搜索、中英文分类别名，以及 `kind="expressions"\|"scene"` 查实时 BlendShape/骨骼/灯光 |
| 3 | `browse_presets` | 最多 16 款预设拼成**单张带 `#编号` / `★` / `✓` 水印的 Contact Sheet 网格图** |
| 4 | `edit` | 一站式内存编辑：单/多预设选择与清空 + 批量滑块/颜色（支持 `"+0.15"`/`"-0.1"` 相对增量）+ **`diff_linked=true` 自动报告 VRoid 联动参数** + **内存态快速约束拟合**（`targets`+`protected`，支持任意五官滑块）+ 自动返图或 `compare_to` 即时叠图对比 |
| 5 | `snap` | 自由相机 + 2–6 视角拼图 + **固定机位/焦距/投影/灯光/表情（`lock=true`）** + **参考图/视频抽帧双瞳自动对齐**（自动投影模型眼骨瞳心）+ **三联对照图 `[基线/参考 \| 半透明叠图 \| 当前]` 与原位切换动图 APNG** + 实时高清切换 |
| 6 | `pose` | 引擎内直接组合 **转头/歪头/侧视/左右单眨/微笑/五口型** 单帧、序列或关键帧动画；支持 **`compare_to` 原版/新版同动作双栏对照**；自动/一键 `reset` 回零表情 |
| 7 | `measure` | **Unity 3D 三角面重心锚定标点（零光流漂移）** + 眼骨瞳心自动投影；一次标定可跨版本复用，输出眼宽高、唇宽、瞳距、以及**口到颏底多高度下半脸轮廓宽度**（像素值与 `D0` 比例）+ 标注图 |
| 8 | `texture` | **Unity `BakeMesh` 实时 3D 表面点选**（直接返回命中部位/材质/UV/匹配图层，免导 VRM 与探针标定）+ 沿屏幕/纹理路径画笔 + **画完立刻 3 帧睁/半闭/全闭 `blink_check` 验贴合** + 整张 PNG 导出/替换与图层属性修改 |
| 9 | `hair_accessory` | 枚举手绘发束与发饰；**`inspect` 在画面中直接高亮发束曲线、编号控制点与彩色 `+X/+Y/+Z` 移动方向箭头**；支持整束/多点/单点平滑高斯衰减（`falloff_radius`）移动及发饰平移，自动返回正面+侧面图检查穿模 |
| 10 | `export_vrm` | 原生 IL2CPP 后台直调导出 VRM 1.0/0.0（支持元数据/减面/材质与发丝合并），默认 `verify=true` 通过引擎内置 `UniVRM10` **从磁盘真实重载导出的 `.vrm`** 实测 15 帧视线/眨眼/单眨/五口型/微笑并输出分镜图与形变/眼骨报告（也支持 `verify_only=true` 单独验任意 `.vrm`） |
| 11 | `custom_item` | `.vroidcustomitem` 自定义物品 `create`（含服装 `template_index`）/ `import`（`wear="now"\|"later"`）/ `export` |

## 典型 AI 工作流示例

1. **固定镜头 + 参考对齐边改边看**：
   - `project(action="open", path=".../avatar.vroid")`
   - `snap(region="face", angle="front", projection="orthographic", lock=true, save_baseline="orig")`
   - `snap(ref_path=".../ref.mp4", time_s=8.5, ref_pupils=[[310,240],[455,240]], save_baseline="ref")`
   - `edit(section="Face", category="Eye Sets", params={"EyeOutsideUp": "+0.12"}, diff_linked=true, compare_to="orig")`
2. **标点测量 + 约束精修**：
   - `measure(action="mark", points={"left.outer_canthus":[...], "left.inner_canthus":[...], "mouth_left":[...], "mouth_right":[...], "chin_bottom":[...]})`
   - `edit(targets=[{"landmark":"left.outer_canthus","delta_y":-4.5}], protected=["left.inner_canthus","pupil_distance"], candidate_parameters=["Face/目セット/目尻の高さ","Face/目セット/目の距離"])`
3. **表面选点画眼线 + 立刻闭眼验证**：
   - `texture(action="pick", point=[x, y])`
   - `texture(action="stroke", points=[[x0,y0],[x1,y1],[x2,y2]], color="#1a1216", width=5, blink_check=true)`
4. **动作神态对照 + 分支合并 + 导出重载验货**：
   - `pose(poses=[{"name":"wink_smile","head_yaw":12,"head_roll":8,"blinkLeft":1,"happy":0.7},{"name":"talk_a","aa":1}], save_baseline="p0")`
   - `project(action="branch_save", branch="eyes_v2", sections=["Face"])`
   - `project(action="branch_merge", parts=[{"branch":"eyes_v2","section":"Face","categories":["Eye Sets"]},{"branch":"chin_v1","section":"Face","categories":["Face Sets"]}])`
   - `export_vrm(path=".../out.vrm", version="1.0", name="Avatar", author="Me", verify=true)`
