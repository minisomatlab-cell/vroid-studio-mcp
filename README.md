# VRoid Studio MCP

Windows 本地 stdio 服务。AI 可以在可编辑的 `.vroid` 副本上改眼型和纹理、测量参考帧，再由 VRoid Studio 原生导出，在独立渲染器里验货。首个适配对象是 VRoid Studio 2.16.0 日文界面与 N00 工程。

## 1.2 常驻编辑器

同一条 stdio 连接上的后台工具共用一个 Studio 进程。第一次需要编辑器时自动启动，同一份已加载的工程可以连续查询、调镜头、选款和编辑。默认空闲 **300 秒**回收，下一次调用会重新启动。不同客户端竞争同一份安装时，空闲进程会让出安装。以下调用均可在登录的 Windows 会话后台执行。

本机用雾铃工程连续调用 `view_capture(source="bridge", include_image=true)`，首次 10.57 秒，之后四次中位数 0.36 秒。每次都从 Studio 重新取帧并通过 MCP 返回图片。相同目录的缓存查询约 0.03 秒，要求编辑器重新读取时约 2.14 秒。

| 用途 | 调用 |
|---|---|
| 预热、看进程、调整空闲时长 | `bridge_session(action="warm", project_id=…)`。用 `status` 看 PID、启动次数和借用次数，用 `configure, idle_timeout_s=900` 调整，用 `close` 立即回收。启动服务时也可设置 `VROID_MCP_BRIDGE_IDLE_SECONDS`。 |
| 看缩略图选款 | 用 `catalog_list(kind="editor_presets", section=…, category=…)` 取得编号。用 `preset_preview_list(indexes=[3,1], …)` 指定款式，或 `preset_preview_range(start=1, count=4, …)` 连续浏览。两者均传 `project_id, section, category`，每次最多 12 款，默认逐张返回图片和可应用的 `preset_id`。传 `mode="file"` 仅返回 PNG 路径，也支持 `inline` 和 `both`。清空槽没有缩略图。重复翻页可用目录缓存，`refresh=true` 重新读取编辑器。 |
| 创建、导出、导入自定义物品 | `create_custom_preset(name=…, …)` 创建全局库条目。`export_custom_preset(index=…, path=…, …)` 可导出已穿或库存的物品，也可传 `preset_id`。`import_custom_preset(path=…, wear="later", …)` 只入库，`wear="now"` 同时穿上并保存工程修订。三项都传 `project_id, section, category, expected_revision, request_id`。物品文件扩展名为 `.vroidcustomitem`，导入导出使用 Hairstyle 或 Outfit。导出物品沿用上游默认值，可覆盖指定的同名物品文件。传 `overwrite=false` 可保留已有文件。 |
| 脱掉某一槽位 | `appearance_apply(action="clear", section="Outfit", category=…, …)`。也可以把目录里 `kind="clear"` 的 `preset_id` 交给 `action="preset"`。具体槽位使用当前 Studio 的类别名称。 |
| 连续移动自由相机 | `camera(project_id=…, action="angles", x=164, y=8)` 按度数转动。正面 yaw 为 180。再用 `zoom, value=0.25` 或 `pan, x=0.12, y=-0.08` 增量调整。用 `projection` 切换投影，也可传 `projection="orthographic"` 或 `"perspective"` 指定模式。每次都会回报原生机位，`include_image=true` 同时取帧，`action="probe"` 读取当前机位。 |
| 锁定可重拍的自定义机位 | `view_capture(source="bridge", action="establish", project_id=…, framing={"region":"face","angles":[164,8],"zoom":0.25,"pan":[0.12,-0.08],"projection":"perspective"})`。稍后用 `view_id` 和 `action="restore"` 重拍，机位可跨进程回收复用。 |
| 高清取帧 | 给 `view_capture(source="bridge")` 或 `bridge_session(action="configure")` 加上 `render_scale=2, msaa_samples=4`。交互默认 `1, 2`。可选倍率 1、1.5、2、3、4，可选 MSAA 0、1、2、4、8，0 和 1 都关闭 MSAA。切换档位会在同一进程重建预览，后续取帧沿用设置。帧中 `render_target` 报告实际宽、高和采样数。上游将原生预览限制在约 800 万像素。 |

### 清理 runs

MCP 工具 `runs_cleanup` 和命令行都默认预览，返回候选数量和字节数。日常回收用 `scope="scratch"`，这会处理临时模型和中间导出，保留工程修订、候选、交付文件和仍被预览引用的模型。要退役整个旧工程，用 `scope="projects"`，默认筛选 30 天前的工程并保留最近 5 个。可用 `project_ids` 指定工程，单独指定时默认不加年龄和保留数量限制。仍被其他工程依赖的父工程会保留。

~~~powershell
.\.venv\Scripts\python.exe runs_cleanup.py
.\.venv\Scripts\python.exe runs_cleanup.py --scope scratch --apply
.\.venv\Scripts\python.exe runs_cleanup.py --scope projects --min-age-days 30 --keep-latest 5
~~~

MCP 应用清理用 `dry_run=false`。命令行用 `--apply`，两者都遵循 `VROID_MCP_HOME`。完整工作流的复测命令是 `.\.venv\Scripts\python.exe session_acceptance.py`。[1.2 实测结果](verification/resident-bridge/release.json)

创建衣装遇到基础版型选择时，默认使用该槽位第 0 个模板。可给 `create_custom_preset` 传入 `template_index`，回执会携带实际模板名称和该槽的模板数量。创建发型或衣装只新增库条目。Studio 自动试穿时，Bridge 会恢复工程原有穿搭。

## 后台工作流

本机已配置独立 Studio 副本。编辑与取帧使用第三方 `brainrom/vroid-studio-mcp` 的编辑器内接口。工作会话拥有一个 Win32 私有桌面，各次调用依次使用同一编辑器。最终导出使用该桌面里的 Studio 原生导出表单。主 MCP 管理修订、检查点、幂等和独立验货。

在 Codex 中可以直接说“全程使用 `background_only=true`。打开雾铃副本，以 `source=bridge` 锁定正脸，保护双侧内眼角和瞳距，只抬眼尾。通过后用 `vrm_export` 新导出，再用 `vrm_verify` 给我看动作分镜。”

| 需求 | 调用 |
|---|---|
| 确认当前机器的能力 | `studio_status` 的 `background_editor.available`、`background_native_export` 分别表示编辑与双格式导出通过了本机验证。 |
| 真实编辑器画面与几何拟合 | `view_capture(source="bridge", action="establish", project_id=…)` 建立原始帧。标点后调用 `parameters_set(backend="bridge", targets=…)`。同一事务里调参、抓帧、保存、按保存的实际字节重开复测。 |
| 查询和成批写入其他滑块 | `catalog_list(kind="editor_categories", section="Face")` 读取本机真实类别。再用 `kind="editor_parameters"` 和返回的 `category` 获取 `address`。在 `parameters_set.native_edits` 中逐项提供 `section`、`category`、`key=address`、`value`。整批先验范围和重复项，默认执行原生重开回读。 |
| 选衣装或其他预设 | `catalog_list(kind="editor_presets", section="Outfit", category=…)` 返回当前修订和原生目录对应的预设 ID。用 `appearance_apply(action="preset")` 传回同一组 `section`、`category` 和 `preset_id`。修订变化后重新查询。 |
| 复拍已有成品 | `view_capture(source="project", export_policy="verified_only")` 只使用能同时核对工程和成品指纹的 VRM 1.0。缺失或文件被替换会返回原因。默认 `prefer_verified` 在没有可用成品时新导出，`fresh` 强制重新导出。 |
| 交付新 VRM | `vrm_export(backend="bridge", version="1.0")` 或 `version="0.0"` 均生成全新文件，随后可传其路径和 SHA-256 给 `vrm_verify`。此命令始终执行原生导出。 |

每个工具都接受 `background_only=true`。需要用户当前桌面的旧 Win32 操作会返回 `FOREGROUND_DISABLED` 或明确的能力限制。也可以在启动服务前设置 `VROID_MCP_BACKGROUND_ONLY=1`。桥接编辑已验证在窗口最小化下运行，导出时可在**私有桌面**显示导出表单。当前验收条件为已登录的 Windows 图形会话。

[后台精修工程、两份新 VRM 和同机位对照](示例交付/雾铃_后台眼角精修/精修报告.md) · [1.1 升级验收](verification/bridge-upgrade/release.json)

雾铃的本机后台用例以 158 px 瞳距为基准，双侧眼尾目标各上移 4.74 px。四轮试调与复测共用一个 Studio 工作进程，期间导出 VRM 为零次。成品阶段另行导出两个格式，每个格式分别通过独立渲染的 14 帧检查。另有两项虹膜参数原生批量回读、上衣预设重开确认、取消、旧目标路径冲突及近期记录保护的回归。可运行 `bridge_regression.py`，运行 `bridge_regression.py fresh_exports` 可核对新导出的实际加载指纹。常驻 Studio 的连续原生导出可能出现浮点末位差异并改变文件哈希，该回归还会对照旧样本的结构、元数据和同机位动作帧。

## 在 Codex 中使用

本机登记名为 **vroid-studio**。在 Codex 聊天里可以直接给出这样的指令。

> 用 vroid-studio 打开雾铃原版的工作副本，读出眼尾高度和眼距，给我看正脸。  
> 保持双侧内眼角和瞳距，将两侧外眼角上移基准瞳距的 3%，容许误差 2 像素。通过后保存副本，导出 VRM 1.0，给我看半闭和全闭的对照。

直接调用时，先用 `studio_status` 查看能力，再用 `project_open` 取得 `project_id` 和 `revision`。

~~~json
{
  "name": "project_open",
  "arguments": {
    "action": "open",
    "path": "D:/youxi/zjs/雾铃/雾铃.vroid",
    "request_id": "wuling-open-01"
  }
}
~~~

新聊天可从 `studio_status` 的 `recent_projects` 选择已有工程，用 `history_manage` 的 `list` 查询快照、候选和分支。其他 MCP 客户端可以将 stdio 命令设为项目内的 `.venv\Scripts\python.exe`，参数为 `-u -X utf8` 和 `server.py` 的绝对路径。

## 工具与工作流

| 场景 | 调用方式与结果 |
|---|---|
| 工程、保存与历史 | `project_open` 从磁盘建立工作副本、从基础体型新建，或按 PID 和完整标题对当前文档原生另存。`project_save` 把修订另存到新路径。`history_manage` 支持检查点、独立分支、撤销、重做和恢复。 |
| 眼型、脸型和配色 | `catalog_list` 枚举部位和原生记录。`kind=semantic` 给出双侧眼尾高度、眼睛纵宽和向外为正的眼距。`parameters_set` 支持绝对、相对和批量值。三个语义滑块可走 Studio 数值框。`appearance_apply` 根据原生目录修改颜色槽和具名材质属性。 |
| 参考与测量 | `view_capture` 读取图片、视频指定帧、纹理或 Studio 客户区。`source=project` 从当前修订导出并建立固定机位。`reference_compare` 输出双瞳对齐变换、并排图、透明叠图、原位切换图和裁切。`landmarks_measure` 支持人工标点、光流跟踪及修正，返回像素值与相对同一基准瞳距的数值。 |
| 带保护项的改参 | 先用 `source=project` 建立原始帧，标定双方瞳孔和眼角。把 `view_id`、`baseline_frame_id`、目标位移和保护项交给 `parameters_set`。服务实际试调、导出、测量，再按阈值决定是否发布。 |
| 图层与笔画 | `catalog_list(kind=layers)` 返回图层、父对象、尺寸和 PNG 指纹。`view_capture(source=layer)` 返回图层原图。`surface_stroke` 的 `texture_px` 路径支持颜色、宽度、硬度、透明度和镜像，保存后逐像素回读。 |
| 表面拾取 | `surface_pick` 从独立 VRM 的原图返回当前姿态的三角面命中、深度、材质、UV、纹理尺寸和采样透明度。可在另一个副本上绘制不对称探针并原生导出，标定目标材质与原生图层的对应关系。`screen_px` 笔画按材质和三角面邻接分段，笔宽以原始纹理像素计。 |
| 试镜与验货 | `preview_sequence` 接受单帧姿态或时间剧本，可在同一机位逐帧对照两份 VRM。`vrm_export` 原生导出 0.0 或 1.0。`vrm_verify` 从目标路径重新读取字节，并分别验证文件结构、实际形变与眼骨旋转。 |
| 发型、配饰与合并 | `hair_edit` 枚举已识别的手绘发束、控制点、配饰及其图案层。`parts_merge` 按共同基线、当前工程、采纳工程三方比较。可解释的参数与位图记录可以合并，共享画布、双侧修改及未知依赖有冲突清单。 |
| 异步作业 | 给试镜、验货、几何拟合或导出设置 `async_job=true` 和 `request_id`。`studio_status(job_id)` 查看作业结果，`job_cancel` 在可恢复步骤间请求取消。 |

旧 Win32 适配器仍用于绑定用户已打开的可见文档、读取旧的面部预设缩略图，以及显式选择 `backend="studio"` 的操作。这些写入需要当前桌面焦点。`studio_status(observe_window=true)` 可读取已显示的适配面板。缺乏观察来源的模式、选层和脏状态会显示为 `unknown`。

## 修订、证据与恢复

编辑请求带 `request_id` 与 `expected_revision`。相同请求返回原回执。服务校验工作文件指纹，通过 SQLite 事务串行提交，在同卷写入新文件并保留旧修订。`verify_reopen=false` 会生成离线候选，随后可把 `candidate_id` 交给 `project_save` 做原生验收并发布。

`runs` 中的每个工程都有 `manifest.json`、`operations.jsonl`、`work`、`evidence` 和 `exports`。保留整个 `runs` 可在服务重启后接续。预览帧记录相机、动作、来源、尺寸和 SHA-256。`resources/read` 读取返回的 `vroid://evidence/...` 能取得原始 PNG，`include_image=true` 可随支持该选项的工具返回缩略图。后续坐标均按原图尺寸计算。

左右按角色自身，像素原点为左上。视线水平正值向角色左，垂直正值向上。零表情表示所有权重归零，`neutral` 可单独驱动。闭眼漏白、发束穿模和口型质量可在原始证据帧上放大复核。

## 本机实测

已验证从正在编辑且带有未保存改动的 Studio 窗口另存并接续。用户随后手工再调滑块时，旧修订请求会返回冲突。工程副本还通过了面部预设、瞳色修改、撤销重做和按部位三方合并。雾铃的一束刘海控制点在重开后保持新坐标，正面及 45° 视图能观察到变化。测试记录同时保留了侧面原图。

两种 VRM 格式都保留了独立加载的文件指纹与 14 张动作帧。窗口写入使用 2.16.0 日文控件样本，图层笔画使用经过原生回读验证的位图记录。

[可编辑工程、VRM 1.0 和精修报告](示例交付/雾铃_固定眼距抬眼尾/精修报告.md) · [各场景实测和回执目录](verification/acceptance.json) · [本机注册命令的端到端检查](verification/release-check.json)

## 环境与复测

需要 Python 3.12、Node/npm、FFmpeg、FFprobe，以及 Edge 或 Chromium。Python 直接依赖及前端包已有版本锁定。独立预览使用本地 Three.js 与 three-vrm，模型和截图留在本机。

~~~powershell
# 在本目录复建依赖。加 -Register 可登记到 Codex
.\setup.ps1

# 文件、参考图和独立动作验收
.\.venv\Scripts\python.exe acceptance.py core render

# 原生编辑、重开、分支和双格式导出验收
.\.venv\Scripts\python.exe acceptance.py edit stroke geometry merge export0
~~~

`VROID_MCP_HOME` 可指定运行目录，`VROID_STUDIO_EXE` 可指定编辑器路径，`VROID_BROWSER` 可指定 Chromium 可执行文件。新的验收会建立工作副本和证据文件。

在同版本的 Windows 安装上复建后台运行环境，可运行 `setup.ps1 -WithBridge -StudioDir 'D:\gongju\setup'`。脚本把 Studio 复制到项目的 `.runtime`，校验固定版本的社区插件、BepInEx 和 Unity 基础库，实测编辑后用 .NET SDK 构建本项目的导出表单组件，再分别验证 VRM 0.0 和 1.0。用户的原安装与实时会话保持独立。工作进程会在结束时清理自己加入的临时最近文件记录，遇到其他进程同时改动时保留其他条目。临时停用桥接可设置 `VROID_MCP_BRIDGE=off`。

后台适配借鉴了 Blender MCP 的进程内读写和批次会话。编辑器调用使用第三方正式版 v1.1.0 提供的主线程工具和相机。私有导出使用本项目的窄用途 Unity 控件组件，沿用原生导出表单、元数据回读和新文件校验。本项目测试的是本机 2.16.0 组合。上游发布包声明的适配版本为 2.14.0。[上游发布与许可证](https://github.com/brainrom/vroid-studio-mcp/releases/tag/v1.1.0) · [上游接口说明](https://github.com/brainrom/vroid-studio-mcp/blob/v1.1.0/docs/external-api.md)

## 适配边界

Studio 实时三维笔刷、程序发组生成参数、全部 Look 与导出优化开关仍需逐项适配。VRM 导出沿用 Studio 当前优化设置，可覆盖角色名和作者，返回实际许可元数据。已有 VRM 目标路径返回冲突。其他 Studio 版本或原生布局按可识别程度提供元数据读取与整份工程快照。

[MCP 本地传输规范](https://modelcontextprotocol.io/specification/2025-11-25/basic/transports) · [MCP 工具结果](https://modelcontextprotocol.io/specification/2025-11-25/server/tools) · [pixiv three-vrm](https://github.com/pixiv/three-vrm) · [VRoid 导出说明](https://vroid.pixiv.help/hc/en-us/articles/15760756822297-I-want-to-learn-more-about-the-VRM-export-feature)
