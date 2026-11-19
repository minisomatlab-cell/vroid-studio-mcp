"""Public MCP contracts. Fields used by an optional action are described on that tool."""


def obj(props=None, required=(), extra=False):
    return {
        "type": "object",
        "properties": props or {},
        "required": list(required),
        "additionalProperties": extra,
    }


def arr(items):
    return {"type": "array", "items": items}


def enum(*xs):
    return {"type": "string", "enum": list(xs)}


def doc(schema, text):
    return {**schema, "description": text}


S = {"type": "string"}
I = {"type": "integer"}
N = {"type": "number"}
B = {"type": "boolean"}
V = arr(N)
M = {"type": "object", "additionalProperties": N}
A = {"type": "object"}
P = {"project_id": S}
W = {**P, "request_id": S, "expected_revision": I}
REV = ("project_id", "request_id", "expected_revision")
E = {
    "verify_reopen": doc(
        B, "Default true. False stages an offline candidate and keeps the current revision."
    ),
    "name": S,
}
pose = obj(
    {
        "time_s": N,
        "name": S,
        "weights": M,
        **{k: N for k in ("head_yaw", "head_roll", "head_pitch", "gaze_yaw", "gaze_pitch")},
    }
)
camera = obj(
    {"width": I, "height": I, "ortho_height": N, "center": V, "distance": N, "angle_deg": N, "fov_deg": N}
)
seq = {
    **P,
    "path": S,
    "source": enum("vrm", "studio"),
    "compare_path": S,
    "poses": arr(pose),
    "keyframes": arr(pose),
    "sample_frames": arr(I),
    "fps": I,
    "camera": camera,
    "expected_sha256": S,
    "async_job": B,
    "request_id": S,
    "structure_only": B,
}
edit = obj(
    {
        "key": S,
        "value": N,
        "mode": enum("absolute", "relative"),
        "side": enum("both", "left", "right"),
        "part": S,
        "part_id": S,
    },
    ("key", "value"),
)
section = enum("Face", "Hairstyle", "Body", "Outfit")
slot = {"section": section, "category": S}
quality = {
    "render_scale": {"type": "number", "enum": [1, 1.5, 2, 3, 4]},
    "msaa_samples": {"type": "integer", "enum": [0, 1, 2, 4, 8]},
}
pair = {**arr(N), "minItems": 2, "maxItems": 2}
region = enum("face", "head", "body", "upper", "legs", "feet")
angle = enum("front", "back", "left", "right", "threequarter_left", "threequarter_right")
projection = enum("orthographic", "perspective")
native_edit = obj(
    {
        "section": section,
        "category": S,
        "key": doc(S, "address returned by editor_parameters"),
        "value": {"oneOf": [N, S]},
    },
    ("section", "category", "key", "value"),
)
definitions = {}


def tool(name, description, properties, required=()):
    definitions[name] = (
        description,
        obj(
            {
                **properties,
                "background_only": doc(
                    B,
                    "Reject operations that would take the user's interactive desktop. Private bridge and headless work remain available.",
                ),
            },
            required,
        ),
    )


tool(
    "bridge_session",
    "查询、预热、设置空闲回收时间或释放此 MCP 连接的常驻 Studio。warm 可同时预载工程。",
    {
        **P,
        "action": enum("status", "warm", "configure", "close"),
        "idle_timeout_s": {"type": "integer", "minimum": 1, "maximum": 86400},
        **quality,
    },
)
for preview in ("preset_preview_list", "preset_preview_range"):
    by_list = preview.endswith("_list")
    tool(
        preview,
        "按原生目录编号取得真实预设缩略图和可直接应用的 preset_id。默认返回每张图片。",
        {
            **P,
            **slot,
            **(
                {"indexes": {**arr({"type": "integer", "minimum": 0}), "minItems": 1, "maxItems": 12}}
                if by_list
                else {
                    "start": {"type": "integer", "minimum": 0},
                    "count": {"type": "integer", "minimum": 1, "maximum": 12},
                }
            ),
            "include_image": B,
            "mode": doc(
                enum("inline", "file", "both"), "file returns the managed PNG paths without inline images."
            ),
        },
        ("project_id", "section", "category", *(("indexes",) if by_list else ())),
    )
for custom in ("create_custom_preset", "import_custom_preset", "export_custom_preset"):
    options = {
        "create_custom_preset": {
            "name": S,
            "template_index": doc(
                {"type": "integer", "minimum": 0},
                "Clothing base template index in Studio order, default 0 in slots with a template picker.",
            ),
        },
        "import_custom_preset": {"path": S, "name": S, "wear": enum("later", "now")},
        "export_custom_preset": {
            "path": S,
            "index": {"type": "integer", "minimum": 0},
            "preset_id": S,
            "save": B,
            "overwrite": {**B, "default": True},
        },
    }[custom]
    tool(
        custom,
        "Studio 全局自定义库操作。import 的 wear=now 同时将物品穿上并保存工程修订。",
        {
            **W,
            **slot,
            "section": section if custom.startswith("create") else enum("Hairstyle", "Outfit"),
            **options,
        },
        (*REV, "section", "category", "name" if custom.startswith("create") else "path"),
    )
tool(
    "camera",
    "在当前原生机位上连续调整。angles 用度，zoom 为增量，pan 为原生增量。projection 可切换或指定模式。",
    {
        **P,
        "action": enum("probe", "reset", "frame", "angles", "zoom", "pan", "projection"),
        "x": N,
        "y": N,
        "value": N,
        "region": region,
        "angle": angle,
        "projection": projection,
        "include_image": B,
    },
    ("project_id", "action"),
)
tool(
    "runs_cleanup",
    "预估或清理 runs 的临时工作文件或整个旧工程。默认 dry_run=true。容量以字节返回。",
    {
        "scope": enum("scratch", "projects"),
        "dry_run": B,
        "min_age_days": {"type": "number", "minimum": 0},
        "keep_latest": {"type": "integer", "minimum": 0},
        "project_ids": {**arr(S), "minItems": 1},
    },
)
tool(
    "studio_status",
    "查询 Studio 窗口、后端能力、工程版本或异步作业进度。observe_window 可读取已识别的可见面板数值。",
    {**P, "job_id": S, "observe_window": B, "pid": I},
)
tool(
    "project_open",
    "从磁盘工程建立工作副本。bind 需要准确的 pid 和 expected_title，经原生另存捕获可见状态。new 使用基础体型。",
    {
        "action": enum("open", "bind", "new"),
        "path": S,
        "pid": I,
        "expected_title": S,
        "body_type": enum("female", "male"),
        "backend": doc(enum("auto", "bridge", "studio"), "Applies to action=new."),
        "request_id": S,
        **E,
    },
    ("request_id",),
)
tool(
    "project_save",
    "保存当前工作版本到新路径，或原生重开验收后发布指定候选。已有目标会报告冲突。",
    {**W, **E, "target_path": S, "candidate_id": S, "backend": enum("auto", "bridge", "studio")},
    REV,
)
tool(
    "history_manage",
    "列出历史、建立检查点或子工程、撤销／重做或恢复。写操作需要 request_id 和 expected_revision。",
    {
        **W,
        "action": enum("list", "checkpoint", "branch", "undo", "redo", "stroke_undo", "restore"),
        "checkpoint_id": S,
        "name": S,
    },
    ("project_id",),
)
tool(
    "catalog_list",
    "分页读部位、参数、图层、画布和颜色。editor_categories / editor_parameters / editor_presets 由私有桌面中的编辑器返回实际类别、属性和预设。",
    {
        **P,
        "kind": enum(
            "parts",
            "semantic",
            "parameters",
            "layers",
            "colors",
            "canvases",
            "metadata",
            "presets",
            "editor_categories",
            "editor_parameters",
            "editor_presets",
        ),
        "section": section,
        "category": S,
        "part": S,
        "search": S,
        "refresh": doc(B, "Read the native editor again, including library changes made outside this MCP."),
        "offset": I,
        "limit": I,
    },
    ("project_id",),
)
tool(
    "appearance_apply",
    "修改原生颜色或应用预设。action=clear 或 preset_id=(clear) 可清空原生槽位，需提供 section 和 category。",
    {
        **W,
        **E,
        "action": enum("color", "preset", "clear", "import", "export", "look"),
        "part_id": S,
        "color_id": S,
        "property": S,
        "rgba": V,
        "path": S,
        "preset_id": S,
        "index": I,
        "wear": enum("later", "now"),
        "save": B,
        "overwrite": B,
        "section": section,
        "category": S,
    },
    REV,
)
tool(
    "view_capture",
    "source=bridge 是用于连续试调的后台 Studio 原生画面。source=project 按导出指纹复用或生成 VRM，供独立渲染。也可读图层、参考图、视频和现有窗口。",
    {
        **P,
        "source": enum("vrm", "project", "studio", "bridge", "image", "video", "layer"),
        "action": enum("capture", "establish", "restore", "release"),
        "view_id": S,
        "camera": camera,
        "export_policy": doc(
            enum("prefer_verified", "verified_only", "fresh"),
            "source=project only. Reuse a hash-verified VRM for this native file, require one, or export anew.",
        ),
        "framing": obj(
            {
                "region": region,
                "angle": angle,
                "angles": pair,
                "zoom": N,
                "pan": pair,
                "projection": projection,
            }
        ),
        **quality,
        "path": S,
        "pid": I,
        "layer_id": S,
        "part_id": S,
        "time_s": N,
        "frame_number": I,
        "include_image": B,
    },
)
tool(
    "reference_compare",
    "以双瞳对齐一张参考图，或沿用之前的 alignment_id。双瞳均按角色自身 left、right 的顺序。输出原图、叠图和同尺度并排图。",
    {
        **P,
        "baseline_frame_id": S,
        "frame_id": S,
        "reference_pupils": arr(V),
        "baseline_pupils": arr(V),
        "alignment_id": S,
        "alpha": N,
        "crop": arr(I),
        "include_image": B,
    },
    ("baseline_frame_id", "frame_id"),
)
tool(
    "landmarks_measure",
    "原图像素标点。points 以 left.pupil、right.outer_canthus 等为键，值为 [x,y] 或含 xy、visible、reason 的对象。提供基准测量可跟踪并手工纠正。",
    {
        **P,
        "frame_id": S,
        "points": A,
        "baseline_measurement_id": S,
        "track": B,
        "skin_contour": arr(V),
        "include_image": B,
    },
    ("frame_id",),
)
tool(
    "parameters_set",
    "支持三项语义眼部参数，以及 editor_parameters 目录中实际属性的 native_edits 批量写入。后台几何拟合使用 source=bridge 的原始帧和标点。",
    {
        **W,
        **E,
        "edits": arr(edit),
        "native_edits": {**arr(native_edit), "minItems": 1, "maxItems": 32},
        "backend": enum("auto", "studio", "bridge", "file"),
        "side": enum("both", "left", "right"),
        "targets": arr(obj({"landmark": S, "delta_x": N, "delta_y": N}, ("landmark",))),
        "protected": arr(S),
        "baseline_frame_id": S,
        "baseline_measurement_id": S,
        "view_id": S,
        "tolerance_px": N,
        "target_unit": enum("baseline_pupil_distance", "px"),
        "commit_policy": enum("save_copy_on_pass", "trial_only"),
        "candidate_parameters": arr(S),
        "max_iterations": I,
        "async_job": B,
    },
    REV,
)
tool(
    "surface_pick",
    "从独立 VRM 原图像素返回深度顺序、材质、UV、纹理尺寸与透明度。从原生纹理帧查询同画布候选图层。",
    {**P, "frame_id": S, "point": V, "calibrate_layer_id": S, "part_id": S, "material": S},
    ("frame_id", "point"),
)
tool(
    "surface_stroke",
    "在已识别的原生位图层上按原始纹理像素落一笔，保留其他图层。支持宽度、硬度、不透明度和镜像。",
    {
        **W,
        **E,
        "layer_id": S,
        "part_id": S,
        "frame_id": S,
        "coordinate_space": enum("texture_px", "screen_px"),
        "points": arr(V),
        "width": doc(N, "Brush diameter in original native texture pixels."),
        "material": S,
        "color": S,
        "hardness": N,
        "opacity": N,
        "mirror": B,
    },
    (*REV, "layer_id", "coordinate_space", "points"),
)
tool(
    "preview_sequence",
    "独立加载成品，按固定机位和固定步长渲染 poses 或 keyframes。weights 为 0–1。gaze_yaw 正向角色左，gaze_pitch 正向上，角度单位为度。",
    {**seq, "include_image": B},
    ("path",),
)
tool(
    "hair_edit",
    "枚举发型部件、配饰模板及图案层。translate 可调整已知模板的原生 XYZ 平移。",
    {
        **W,
        **E,
        "action": enum("list", "translate", "highlight", "control_point"),
        "part_id": S,
        "strand_id": S,
        "group_id": S,
        "point_index": I,
        "delta": V,
    },
    ("project_id",),
)
tool(
    "parts_merge",
    "从有共同检查点的工程分支按原生标识三方合并。先 preview 查阅被带入项和共享依赖冲突，再 apply。",
    {
        **W,
        **E,
        "action": enum("preview", "apply"),
        "base_project_id": S,
        "base_checkpoint": S,
        "donor_project_id": S,
        "parts": arr(S),
    },
    ("project_id", "base_project_id", "donor_project_id", "parts"),
)
tool(
    "vrm_export",
    "由专用 Studio 实例从当前修订新导出 VRM。可选全新 target_path，默认沿用工程元数据。耗时作业支持 async_job。",
    {
        **W,
        "version": enum("1.0", "0.0"),
        "backend": enum("auto", "bridge", "studio"),
        "metadata": A,
        "optimization": A,
        "target_path": S,
        "async_job": B,
    },
    REV,
)
tool(
    "vrm_verify",
    "验收磁盘 VRM 及其哈希、结构和真实动作。默认渲染四向注视、半闭、闭眼、左右单眨和五口型。structure_only 只读结构。",
    {**seq, "include_image": B},
    ("path",),
)
tool("job_cancel", "请求取消指定作业，可通过 studio_status 查询退出和恢复结果。", {"job_id": S}, ("job_id",))
