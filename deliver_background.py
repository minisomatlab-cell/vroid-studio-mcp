"""Deliver a successfully measured native-bridge fit through the public MCP under background-only policy."""

import argparse
import asyncio
from datetime import timedelta
import json
from pathlib import Path
import shutil
import sys
import tempfile

from PIL import Image, ImageDraw, ImageFont, ImageOps
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from storage import ADAPTER_VERSION, file_sha, now, write_json

ROOT = Path(__file__).resolve().parent


async def deliver(fit_path):
    fit = json.loads(fit_path.read_text("utf8"))
    obs = fit["observations"]
    assert (
        fit["status"] == "ok"
        and fit["commit_state"] == "saved"
        and obs["backend"] == "private native editor bridge"
    )
    native = Path(obs["project"]["path"])
    digest = file_sha(native)
    assert digest == obs["project"]["sha256"]
    folder = ROOT / "示例交付/雾铃_后台眼角精修"
    evidence = folder / "证据"
    evidence.mkdir(parents=True, exist_ok=True)
    native_file = folder / "雾铃_后台眼角精修.vroid"
    prefix = "bridge-example-" + digest[:18] + "-"
    out = {}
    mru = Path.home() / "AppData/LocalLow/pixiv/VRoid Studio/file_access_history.json"
    before_history = mru.read_bytes() if mru.is_file() else None
    params = StdioServerParameters(
        command=sys.executable,
        args=["-u", "-X", "utf8", str(ROOT / "server.py")],
        cwd=tempfile.gettempdir(),
        env={"PYTHONUTF8": "1", "VROID_MCP_HOME": str(ROOT / "runs"), "VROID_MCP_BACKGROUND_ONLY": "1"},
    )
    async with (
        stdio_client(params) as (r, w),
        ClientSession(r, w, read_timeout_seconds=timedelta(minutes=5)) as c,
    ):
        hello = await c.initialize()
        assert hello.serverInfo.version == ADAPTER_VERSION

        async def call(name, args):
            reply = await c.call_tool(name, {**args, "background_only": True})
            result = reply.structuredContent
            assert result and result["status"] == "ok", (name, result.get("reason"), result.get("message"))
            return result

        opened = await call(
            "project_open", {"path": str(native), "request_id": prefix + "open", "name": "雾铃后台眼角精修"}
        )
        args = {"project_id": opened["project_id"], "expected_revision": 0}
        saved = await call(
            "project_save",
            {
                **args,
                "backend": "bridge",
                "verify_reopen": True,
                "request_id": prefix + "save",
                "target_path": str(native_file),
            },
        )
        assert saved["observations"]["sha256"] == file_sha(native_file) == digest
        for version in ("1.0", "0.0"):
            path = folder / ("雾铃_后台眼角精修_VRM" + version + ".vrm")
            exported = await call(
                "vrm_export",
                {
                    **args,
                    "backend": "bridge",
                    "version": version,
                    "request_id": prefix + "vrm" + version,
                    "target_path": str(path),
                },
            )
            exp = exported["observations"]
            assert exp["backend"] == "private Studio export form" and exp["project_sha256"] == digest
            verified = await call(
                "vrm_verify",
                {
                    "path": str(path),
                    "expected_sha256": exp["sha256"],
                    "camera": {"width": 640, "height": 640},
                },
            )
            view = verified["observations"]
            frames = view["frames"]
            assert len(frames) == 14 and view["loaded_sha256"] == exp["sha256"] == file_sha(path)
            assert verified["verification"]["actions"] == "pass"
            board = evidence / ("VRM" + version + "_动作分镜.png")
            shutil.copyfile(view["storyboard"]["path"], board)
            if version == "1.0":
                for f in frames:
                    fp = evidence / ("动作_" + f["name"] + ".png")
                    shutil.copyfile(f["frame"]["path"], fp)
                    assert file_sha(fp) == f["frame"]["sha256"]
            out[version] = {
                "file": path.name,
                "sha256": exp["sha256"],
                "loaded_sha256": view["loaded_sha256"],
                "metadata": exp["metadata"],
                "backend": exp["backend"],
                "actions": verified["verification"],
                "storyboard": "证据/" + board.name,
                "frames": len(frames),
            }
            print("PUBLIC EXPORT", version, path.name, exp["sha256"], flush=True)
    base = obs["baseline_frame"]
    final = obs["trials"][-1]
    state = native.parents[2]
    measurement = json.loads((state / "evidence" / (final["measurement_id"] + ".json")).read_text("utf8"))
    for frame, name in (
        (base, "原版正脸"),
        (final["frame"], "重开后正脸"),
        (measurement["annotated"], "重开后标点"),
    ):
        assert file_sha(frame["path"]) == frame["sha256"]
        shutil.copyfile(frame["path"], evidence / (name + ".png"))
    xy = [r["xy"] for k, r in measurement["points"].items() if k.endswith("canthus")]
    xs, ys = zip(*xy)
    rect = (int(min(xs)) - 37, int(min(ys)) - 62, int(max(xs)) + 38, int(max(ys)) + 61)
    board = Image.new("RGB", (980, 264), "#f4f2f3")
    draw = ImageDraw.Draw(board)
    font = ImageFont.truetype("C:/Windows/Fonts/msyh.ttc", 20)
    for i, name in enumerate(("原版正脸", "重开后正脸")):
        x = 16 + i * 486
        draw.text((x, 13), name, font=font, fill="#302d35")
        with Image.open(evidence / (name + ".png")) as im:
            detail = ImageOps.contain(im.crop(rect), (456, 166), Image.Resampling.LANCZOS)
            board.paste(detail, (x, 54))
    err = obs["reopened_errors_px"]
    draw.text(
        (16, 220),
        f"基准瞳距 {obs['D0']:.0f} px     目标上移 {obs['D0']*.03:.2f} px     瞳距变化 {err['pupil_distance']:.2f} px",
        font=font,
        fill="#504953",
    )
    board.save(evidence / "后台同机位眼部对照.png")
    report = {
        "tested_at": now(),
        "adapter": ADAPTER_VERSION,
        "project_id": opened["project_id"],
        "project_sha256": digest,
        "source": obs["project"]["source"],
        "fit_receipt": str(fit_path),
        "native_repeat_error_px": obs["repeat_error_px"],
        "D0": obs["D0"],
        "reopened_errors_px": err,
        "reopened_displacements": measurement["drift"],
        "fit_workers": len({t["worker_pid"] for t in obs["trials"]}),
        "fit_steps": len(obs["trials"]),
        "intermediate_vrm_exports": sum("export_sha256" in t for t in obs["trials"]),
        "native_fields": saved["verification"]["reopened_parameters"],
        "exports": out,
        "public_calls_background_only": True,
        "recent_list_identical": before_history is not None and before_history == mru.read_bytes(),
    }
    write_json(folder / "后台验收记录.json", report)
    txt = f"""# 雾铃后台精修

在私有 Windows 桌面中使用 VRoid Studio 2.16.0 的编辑器参数调节双侧外眼角。{report['fit_steps']} 轮试调与重开复测共用 {report['fit_workers']} 个 Studio 进程，试调期间导出 VRM 共 {report['intermediate_vrm_exports']} 次。

基准瞳距为 {obs['D0']:.2f} 像素，目标为双侧各上移 {obs['D0']*.03:.2f} 像素。重开后左、右外眼角的目标误差分别为 {err['target.left.outer_canthus']:.2f} 和 {err['target.right.outer_canthus']:.2f} 像素，内眼角最大位移为 {max(err['left.inner_canthus'],err['right.inner_canthus']):.2f} 像素，瞳距变化为 {err['pupil_distance']:.2f} 像素。各项容差均为 2 像素。

[可编辑工程]({native_file.name}) · [同机位对照](证据/后台同机位眼部对照.png) · [验收数值与指纹](后台验收记录.json)

| 成品 | 原生导出与独立验货 |
|---|---|
| [VRM 1.0]({out['1.0']['file']}) | [14 帧动作分镜](证据/VRM1.0_动作分镜.png) |
| [VRM 0.0]({out['0.0']['file']}) | [14 帧动作分镜](证据/VRM0.0_动作分镜.png) |

两份成品由 Studio 各自新导出，独立渲染器重读磁盘后分别核对 SHA-256，并测试眨眼、视线和五个口型。眼角测量取自编辑器的固定机位。动作图取自成品的独立渲染器。
"""
    (folder / "精修报告.md").write_text(txt, encoding="utf8")
    print(folder, flush=True)
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fit_receipt", type=Path)
    asyncio.run(deliver(parser.parse_args().fit_receipt.resolve(strict=True)))
