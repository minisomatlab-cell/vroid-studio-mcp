"""Package the successful outer-eye acceptance run, using MCP for native Save As and export."""

import asyncio
from datetime import timedelta
import json
from pathlib import Path
import sys

from PIL import Image, ImageDraw, ImageFont
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from storage import file_sha, write_json

ROOT = Path(__file__).resolve().parent


async def main():
    suite = json.loads((ROOT / "verification/acceptance.json").read_text("utf8"))["cases"]["geometry"]
    if suite["outcome"] != "pass":
        raise ValueError("Geometry acceptance must pass before packaging")
    run = json.loads((Path(suite["receipts"]) / "geometry-result.json").read_text("utf8"))
    obs = run["observations"]
    p = obs["project"]
    pid = p["project_id"]
    folder = ROOT / "示例交付" / "雾铃_固定眼距抬眼尾"
    folder.mkdir(parents=True, exist_ok=True)
    native = folder / "雾铃_眼角精修.vroid"
    vrm = folder / "雾铃_眼角精修.vrm"
    params = StdioServerParameters(
        command=sys.executable, args=["-u", str(ROOT / "server.py")], cwd=str(ROOT), env={"PYTHONUTF8": "1"}
    )
    async with (
        stdio_client(params) as (r, w),
        ClientSession(r, w, read_timeout_seconds=timedelta(minutes=5)) as c,
    ):
        await c.initialize()

        async def call(name, args):
            resp = await c.call_tool(name, args)
            v = resp.structuredContent
            if v["status"] != "ok":
                raise RuntimeError(str((v["status"], v.get("reason"), v.get("message"))))
            return v

        args = {"project_id": pid, "expected_revision": p["revision"]}
        prefix = pid + "-example-"
        saved = await call(
            "project_save", {**args, "request_id": prefix + "save", "target_path": str(native)}
        )
        exported = await call(
            "vrm_export", {**args, "request_id": prefix + "export", "target_path": str(vrm), "version": "1.0"}
        )
        ref = exported["observations"]
        check = await call(
            "vrm_verify",
            {
                "project_id": pid,
                "path": str(vrm),
                "expected_sha256": ref["sha256"],
                "camera": {
                    k: v
                    for k, v in obs["baseline_frame"]["camera"].items()
                    if k in ("width", "height", "ortho_height", "center", "distance", "angle_deg")
                },
            },
        )
    tested = check["observations"]
    assert file_sha(native) == saved["observations"]["sha256"] and file_sha(vrm) == tested["loaded_sha256"]
    evidence = folder / "证据"
    evidence.mkdir(exist_ok=True)

    def png(src, name):
        with Image.open(src) as im:
            im.save(evidence / name)

    png(obs["baseline_frame"]["path"], "01_修改前.png")
    png(tested["frames"][0]["frame"]["path"], "02_成品正脸.png")
    samples = obs["trials"]
    final = samples[-1]
    measurement = json.loads((ROOT / "runs/evidence" / (final["measurement_id"] + ".json")).read_text("utf8"))
    png(measurement["annotated"]["path"], "03_重开后标点.png")
    png(tested["storyboard"]["path"], "05_动作分镜.png")
    for f in tested["frames"]:
        png(f["frame"]["path"], "动作_" + f["name"] + ".png")
    before = Image.open(evidence / "01_修改前.png").convert("RGB")
    after = Image.open(evidence / "02_成品正脸.png").convert("RGB")
    board = Image.new("RGB", (970, 272), "#f4f2f3")
    draw = ImageDraw.Draw(board)
    font = ImageFont.truetype("C:/Windows/Fonts/msyh.ttc", 20)
    for i, (label, im) in enumerate([("原版", before), ("精修后", after)]):
        x = 18 + i * 478
        draw.text((x, 15), label, font=font, fill="#322c36")
        crop = im.crop((296, 432, 728, 610))
        board.paste(crop.resize((450, 185), Image.Resampling.LANCZOS), (x, 62))
    board.save(evidence / "04_同机位眼部对照.png")
    details = {
        "project_id": pid,
        "revision": p["revision"],
        "source": p["source"],
        "project_sha256": file_sha(native),
        "export_sha256": file_sha(vrm),
        "independent_load_sha256": tested["loaded_sha256"],
        "baseline": obs["baseline_frame"],
        "repeat_error_px": obs["repeat_error_px"],
        "D0": obs["D0"],
        "threshold_px": obs["tolerance_px"],
        "requested_dy_px": -0.03 * obs["D0"],
        "reopened_errors_px": obs["reopened_errors_px"],
        "reopened_displacement": measurement["drift"],
        "delta_px": measurement["delta_px"],
        "native_parameters": run["verification"]["reopened_parameters"],
        "action_verification": check["verification"],
        "renderer": tested["source"],
        "camera": tested["camera"],
        "lighting": tested["light"],
        "restoration": tested["restoration"],
        "sample_frames": [
            {
                "name": f["name"],
                "sha256": f["frame"]["sha256"],
                "pose": f["frame"]["pose"],
                "observed_bindings": f["actual"],
                "draw_calls": f["calls"],
                "file": "证据/动作_" + f["name"] + ".png",
                "changed_morphs": f["changed_morph_influences"],
                "changed_eye_bones": f["changed_eye_bones"],
            }
            for f in tested["frames"]
        ],
        "receipts": suite["receipts"],
        "manifest": str(Path(p["path"]).parents[1] / "manifest.json"),
    }
    followup_path = ROOT / "verification/delivered-native-editability.json"
    if followup_path.is_file():
        followup = json.loads(followup_path.read_text("utf8"))
        if followup["sha256"] == details["project_sha256"]:
            details["subsequent_native_edit_on_copy"] = followup
    write_json(folder / "修改记录.json", details)
    drift = measurement["drift"]
    err = obs["reopened_errors_px"]
    report = f"""# 雾铃眼角精修记录

将雾铃原版的双侧外眼角上移约 {abs(details['requested_dy_px']):.2f} 像素。测量使用 1024 × 1024 的正交渲染，原始瞳距 {obs['D0']:.2f} 像素，容差 2 像素。基准点由人工按角色左右标定，后续位置由局部光流估计。三次静止渲染的重复定位误差为 {obs['repeat_error_px']:.3f} 像素。

| 重开后测量 | 左眼 | 右眼 |
|---|---:|---:|
| 外眼角实际向上位移 | {-drift['left.outer_canthus']['dy']:.2f} px | {-drift['right.outer_canthus']['dy']:.2f} px |
| 外眼角目标误差 | {err['target.left.outer_canthus']:.2f} px | {err['target.right.outer_canthus']:.2f} px |
| 内眼角位移 | {err['left.inner_canthus']:.2f} px | {err['right.inner_canthus']:.2f} px |

瞳距变化的绝对值为 {err['pupil_distance']:.2f} 像素。拟合同时使用了眼尾高度和眼距滑块。重开后读出的语义值分别为 {obs['best_values']['outer_eye_height']:.4f} 和 {obs['best_values']['eye_spacing']:.4f}。

[可编辑工程](雾铃_眼角精修.vroid) · [VRM 1.0 成品](雾铃_眼角精修.vrm) · [同机位眼部对照](证据/04_同机位眼部对照.png) · [动作分镜](证据/05_动作分镜.png)

Studio 完成了原生重开、另存和导出。独立预览器从交付目录重新加载 VRM，在睁眼、半闭、双闭、左右单眨、四向视线及五个口型下分别保存了原图。每帧的驱动观测和完整 SHA-256 见[修改记录](修改记录.json)。遮挡、漏白或穿模可以在证据目录逐帧放大复核。
"""
    if "subsequent_native_edit_on_copy" in details:
        tested_edit = details["subsequent_native_edit_on_copy"]
        report += f"\n另外从交付工程建立了验收副本。在 Studio 的原生数值框把眼尾高度调到 {tested_edit['requested']:.3f}，另存并重开后，界面仍显示 {tested_edit['reopened_ui']['text']}。撤销后，副本与交付工程的 SHA-256 一致。\n"
    (folder / "精修报告.md").write_text(report, encoding="utf8")
    print(folder)


if __name__ == "__main__":
    asyncio.run(main())
