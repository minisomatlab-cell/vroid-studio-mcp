# VRoid Lite Codex

面向 AI 的 12 个 stdio MCP 工具。一个隐藏的 Windows 私有桌面运行 VRoid Studio 2.16.0，连续调用共用当前模型、肖像机位、参考图和表面标记。模型修改由原生编辑引擎保存为可继续编辑的 `.vroid`。

## 启动

本副本在 Codex 中的注册名是 `vroid-lite-a`，使用副本内的 Python 环境和 [VroidLiteCodexCompanion.dll](.host/BepInEx/plugins/VroidLiteCodexCompanion.dll)。下列命令可按相同名称重新登记。

```powershell
.\setup.ps1 -Register
```

只需重编 DLL 时运行 `.\.venv\Scripts\python.exe .\build_companion.py`。MCP 客户端也可以直接以本目录的 `.venv\Scripts\python.exe` 为命令，以 `-u -X utf8` 和 `server.py` 的绝对路径为参数启动。

默认读取 `D:\youxi\zjs\vroid-studio-mcp\.runtime\Studio-2.16.0`。其他安装用 `VROID_LITE_CODEX_STUDIO_DIR` 指定，须有相同版本的 IL2CPP 互操作程序集与 `VroidStudioMcp.dll`。Doorstop 从副本的 `.host/BepInEx` 加载插件，原软件目录提供播放器和程序集。副本独占插件 GUID、`-vroidLiteCodexPort`、动态回环端口、配置、最近文件及自定义物品库。Studio 窗口只属于私有桌面。清洁会话默认空闲 300 秒回收，有未保存的编辑时保留进程。

## 工具

| 工具 | 常用操作 |
|---|---|
| `project` | 打开、新建、保存、撤销、重做、关闭；`status` 返回目标工程路径、引擎文件路径、原生选区及保存状态；`branch / branches / restore / adopt` 管理分支。 |
| `inspect` | 查分类、当前预设及滑块，按“眼尾”、`outer_eye_height`、原生键或局部名称搜索。 |
| `browse_presets` | 将最多 16 个预设编号排在同一张图上，编号可直接交给 `edit`。 |
| `edit` | 批量应用或清除预设、改滑块和颜色。返回原生权重和颜色差异、关联滑块、保护点漂移与对照图。`save=true` 从写出的工程读取采用值。 |
| `snap` | 单张可点选肖像，或 2–6 机位拼图。支持角度、平移、缩放、透视、正交、高清及 MSAA。单图 `save_path` 保存完整分辨率，MCP 预览长边最多 1400 像素。 |
| `texture` | `pick / stroke` 从画面点到材质、三角形、UV 和图层并直接落笔。`list / export / replace / set_layer` 处理原生图层，支持可见性、透明度和混合模式。 |
| `export_vrm` | 指定版本、路径、作者、名称及减面、材质、发丝和纹理选项。重新加载导出文件，返回视线、眨眼与五个口型的形变区域、变化像素和分镜。 |
| `custom_item` | 创建、导入和导出 `.vroidcustomitem`；可选服装模板和导入后立即穿戴。 |
| `compare` | 固定机位、焦距、投影、灯光和表情，记住原版。读取图片、动图或视频帧，以两瞳做平移、等比缩放和旋转，返回并排、叠图和原位切换 APNG。 |
| `measure` | 标出双瞳、内外眼角、上下睑、嘴角、颏底及脸宽截线，报告像素、基准瞳距比例和前后差值。自定义表面标记可以跨编辑和换版复用。 |
| `motion` | 自由组合转头、俯仰、歪头、侧视、两侧单眨、微笑和 A/I/U/E/O。支持原版同动作对照、分镜、原尺寸帧、重新查看某帧及归零。 |
| `strand` | 按部位列手绘发束和独立发饰，选编号或名称，平移或旋转整束、单个控制点或单件发饰。返回青色可见轮廓、紫色独立轮廓、移动箭头和像素位移。 |

## 一次精修

以下是 MCP 工具名及 JSON 参数。第一张基准也可以由首次 `edit` 自动建立。

```text
project {"action":"open","path":"D:/models/雾铃.vroid"}
compare {"action":"baseline","view":"face","size":800}
compare {"path":"D:/refs/角色.mp4","frame":12}
edit    {"params":{"眼尾":"+0.035"},"protect":["眼距","内眼角"]}
measure {}
project {"action":"branch","name":"眼型版"}
edit    {"params":{"下颌":"+0.04","圆下巴":"+0.06"},"protect":["脸颊饱满"]}
project {"action":"branch","name":"脸型版"}
project {"action":"adopt","from_branches":{"眼型版":["eyes"],"脸型版":["chin"]},"path":"D:/models/雾铃-组合.vroid"}
```

- 数字是绝对值，带正负号的字符串是增量。可用 `tolerance_px` 指定保护容差。响应中的 `met`、`requested_fraction` 和 `max_drift_px` 表示约束是否满足、实际保留的步幅及最大漂移。眼型滑块受原生对称性约束；单侧瞳色可传 `{"params":[{"param":"瞳色","side":"left","value":"#5942AA"}]}`。
- 视频的 `frame` 从 0 起，也可给 `seconds`。多人物、并排参考或眼睛被遮挡时可给 `crop=[左,上,右,下]`，也可用 `pupils` 指定裁剪后的两瞳坐标。只有读取视频调用系统已有的 ffmpeg。
- `texture {"action":"pick","xy":[x,y]}` 使用单张肖像的左上角像素坐标。点对照拼图的 Current 格时加 `"space":"sheet"`。随后可直接 `texture {"action":"stroke","color":"#342437","width":4,"pose":{"blink":0.5}}`，也可传 `points` 或 `uv` 折线。宽度以贴图像素计。合成皮肤可贡献多个原生层，工具会列候选层、采样透明度和当前选择。着色底图的笔色会经过 Studio 本身的肤色映射。
- `motion {"compare":true,"frames":[{},{"yaw":12,"tilt":-8,"gaze_x":15,"blink_l":1,"smile":0.3,"A":0.5}]}` 返回同动作分镜。`{"frame_index":1,"compare":false}` 单看第二帧，`{"reset":true}` 回中性。头部和视线以度计，表情以 0–1 计。单眨左右按人物自身，测量点的 `_l / _r` 按画面。
- `strand {"query":"刘海"}` 后传 `{"action":"move","item":1,"delta":[0,-0.004,0]}`。发饰可用 `{"action":"list","kind":"accessory"}`，移动时加 `"view":"head_right"`。位移是引导面或父骨局部米数，旋转是 XYZ 度数。遮挡轮廓用于人工观察穿插。
- `export_vrm {"version":"1.0","path":"D:/models/雾铃.vrm","name":"雾铃","author":"作者","shrink_texture":true,"proof_path":"D:/models/雾铃-复测.png"}`。两版均由同一隐藏 Unity 进程读取成品。0.0 文件经 UniVRM 的 0.x 迁移入口进行动作复测，响应同时给出磁盘格式和所用加载器。[UniVRM 加载接口](https://vrm.dev/en/api/runtime-import/UniVRM10_Vrm10/)

## 存储与实测

滑块、画笔、发束和动作在内存迭代。分支目录默认在工程旁的 `.<工程名>.branches`，也可用 `branch_dir` 指定。每个分支目录共用一份压缩的原生模型数据，新分支写字节差量。局部采纳按原生部件和预设成员关系组合，`chin` 只取颏部与下颌权重。恢复、采纳和显式打开工程时，Studio 会载入一次工程。固定机位与命名标记在当前 MCP 会话中复用。对照 APNG 默认在会话临时目录，传 `output_dir` 可保留，传 `animation=true` 可随 MCP 响应取回动画。

[实机验收数据](verification/results.json) · [参考对齐](verification/reference-video.png) · [眼型切换](verification/eye-switch.apng) · [丝带双侧对照](verification/ribbon-two-sides.png) · [VRM 1.0 复测](verification/vrm1-test.png) · [VRM 0.0 复测](verification/vrm0-test.png)

可用 `.\.venv\Scripts\python.exe .\verify.py "D:\models\角色.vroid"` 从 stdio 入口复测。脚本使用临时工程与独立测试资料目录。

