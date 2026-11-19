from __future__ import annotations

import asyncio
import base64
import io
import json
from pathlib import Path
from jsonschema import Draft202012Validator

from mcp import types
from mcp.server import Server
from mcp.server.lowlevel.helper_types import ReadResourceContents
from mcp.server.stdio import stdio_server

from app import App
from schema import definitions
from storage import ADAPTER_VERSION, receipt

service = Server(
    "vroid-studio",
    version=ADAPTER_VERSION,
    instructions=(
        "Start with studio_status, then project_open on a .vroid. Use immutable project revisions and unique request_id "
        "for writes. Use catalog_list before picking a parameter or layer. Evidence is available through the returned "
        "vroid://evidence/ URI. Pixel coordinates always refer to the full-resolution frame. "
        "For non-interactive work pass background_only=true. Prefer view_capture(source=bridge) for "
        "fast constraint fitting, editor_categories/editor_parameters/editor_presets for native catalogs, "
        "and vrm_export followed by vrm_verify for final delivery. The editor is reused until idle. "
        "Use preset_preview_list or preset_preview_range, custom preset tools, camera, bridge_session and runs_cleanup as needed."
    ),
)
app = App()
validators = {name: Draft202012Validator(schema) for name, (_, schema) in definitions.items()}
receipt_schema = {
    "type": "object",
    "properties": {
        "status": {"type": "string"},
        "commit_state": {"type": "string"},
        "revision_before": {"type": ["integer", "null"]},
        "revision_after": {"type": ["integer", "null"]},
    },
    "required": ["status", "commit_state", "revision_before", "revision_after"],
    "additionalProperties": True,
}


@service.list_tools()
async def list_tools():
    return [
        types.Tool(name=name, description=desc, inputSchema=schema, outputSchema=receipt_schema)
        for name, (desc, schema) in definitions.items()
    ]


@service.call_tool(validate_input=False)
async def call_tool(name, arguments):
    validation = next(validators[name].iter_errors(arguments), None) if name in validators else None
    if validation:
        result = receipt(
            "failed",
            reason="INVALID_ARGUMENTS",
            message=validation.message,
            observations={"field_path": list(validation.path)},
        )
    else:
        result = await asyncio.to_thread(app.call, name, arguments)
    status = result.get("status", "failed")
    summary = f"{name} · {status}"
    if result.get("revision_after") is not None:
        summary += f" · revision {result['revision_after']}"
    for k in ("reason", "message"):
        if result.get(k):
            summary += " · " + str(result[k])
    # A text fallback keeps results usable with MCP clients without structuredContent support.
    blocks = [
        types.TextContent(
            type="text", text=summary + "\n" + json.dumps(result, ensure_ascii=False, allow_nan=False)
        )
    ]
    thumbnails = name in ("preset_preview_list", "preset_preview_range")
    if arguments.get("include_image", thumbnails and arguments.get("mode") != "file") and result.get("evidence"):
        target = result["evidence"][0]
        if name == "reference_compare":
            target = result["observations"]["frames"]["overlay"]
        for target in (result["evidence"] if thumbnails else [target]):
            if not isinstance(target, dict) or "frame_id" not in target:
                continue
            info, im = app.ev.read(target["frame_id"])
            if thumbnails:
                blocks.append(types.TextContent(type="text", text=f'[{info["index"]}] {info["name"]}'))
                png = Path(info["path"]).read_bytes()
            else:
                im.thumbnail((1000, 1000))
                buf = io.BytesIO()
                im.save(buf, "PNG")
                png = buf.getvalue()
            blocks.append(
                types.ImageContent(
                    type="image", mimeType="image/png", data=base64.b64encode(png).decode("ascii")
                )
            )
            blocks.append(
                types.TextContent(
                    type="text", text=f"Preview {im.size}, original {info['size']}. {info['uri']}"
                )
            )
    return types.CallToolResult(
        content=blocks, structuredContent=result, isError=status in ("conflict", "failed", "unsupported")
    )


@service.list_resource_templates()
async def resource_templates():
    return [
        types.ResourceTemplate(
            name="Original full-resolution frame",
            uriTemplate="vroid://evidence/{frame_id}",
            mimeType="image/png",
        )
    ]


@service.list_resources()
async def resources():
    return []


@service.read_resource()
async def resource(uri):
    from urllib.parse import urlsplit
    from runs_cleanup import activity_lock

    parsed = urlsplit(str(uri))
    if parsed.scheme != "vroid" or parsed.netloc != "evidence":
        raise ValueError("Unknown evidence resource")
    with activity_lock(app.store.root):
        frame, _ = app.ev.read(parsed.path.lstrip("/"))
        return [ReadResourceContents(content=Path(frame["path"]).read_bytes(), mime_type="image/png")]


async def main():
    try:
        async with stdio_server() as (reader, writer):
            await service.run(reader, writer, service.create_initialization_options())
    finally:
        app.pool.close("stdio_closed")


if __name__ == "__main__":
    asyncio.run(main())
