"""Independent 12-tool stdio MCP for the installed VRoid Studio player."""

from __future__ import annotations

import asyncio
import base64
from pathlib import Path
import json

from mcp import types
from mcp.server import Server
from mcp.server.stdio import stdio_server

from bridge import BridgeError, StudioBridge
from imaging import to_b64_png
from workbench import Workbench
from schemas import extend

SECTION = {"type": "string", "description": "Face, Hairstyle, Body, or Outfit (case-insensitive / JP aliases supported)."}
SNAP_PROP = {
    "description": "Auto-capture preview after action: true (current view), a view string ('face', 'face_34_right', 'head_back', 'body', 'body_back', 'upper', 'legs', 'feet'), or a list of 2-6 views stitched into one grid.",
    "oneOf": [
        {"type": "boolean"},
        {"type": "string"},
        {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": 6},
    ],
}

TOOL_DEFS = [
    types.Tool(
        name="project",
        description="Manage the active VRoid Studio model & resident background session: open (.vroid), new (female/male), save (in-place or save-as), undo/redo (instant in-memory), status, or close.",
        inputSchema={
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["open", "new", "save", "undo", "redo", "status", "close"]},
                "path": {"type": "string", "description": ".vroid path (required for open; optional save-as path for save)."},
                "gender": {"type": "string", "enum": ["female", "male"], "description": "Base template for action='new'."},
                "idle_timeout_s": {"type": "integer", "minimum": 10, "maximum": 86400, "description": "Optional idle auto-close timeout (for status)."},
                "snap": SNAP_PROP,
            },
            "required": ["action"],
        },
    ),
    types.Tool(
        name="inspect",
        description="Inspect sections, categories, active preset & parameters, or fuzzy-search parameters across sections by keyword (e.g. query='eye' or 'skirt').",
        inputSchema={
            "type": "object",
            "properties": {
                "section": SECTION,
                "category": {"type": "string", "description": "Category tab name (supports EN/JP aliases & substring match)."},
                "query": {"type": "string", "description": "Keyword to search parameters/categories (works across all sections if section is omitted)."},
                "refresh": {"type": "boolean", "description": "Bypass cache and re-read from editor."},
            },
        },
    ),
    types.Tool(
        name="browse_presets",
        description="Browse presets of a category and return ONE stitched numbered Contact Sheet grid image (#index badges + names, up to 16 per call) plus item metadata.",
        inputSchema={
            "type": "object",
            "properties": {
                "section": SECTION,
                "category": {"type": "string"},
                "start": {"type": "integer", "minimum": 0, "default": 0},
                "count": {"type": "integer", "minimum": 1, "maximum": 16, "default": 12},
                "indexes": {"type": "array", "items": {"type": "integer", "minimum": 0}, "maxItems": 16},
                "source": {"type": "string", "enum": ["all", "presets", "custom"], "default": "all"},
                "text_only": {"type": "boolean", "default": False},
                "refresh": {"type": "boolean", "default": False},
            },
            "required": ["section", "category"],
        },
    ),
    types.Tool(
        name="edit",
        description="All-in-one fast in-memory edit: apply/clear 1+ presets and/or batch sliders & colors (supports relative '+0.15'/'-0.1' deltas and '#RRGGBB'), then automatically return a preview snap in one round-trip.",
        inputSchema={
            "type": "object",
            "properties": {
                "section": SECTION,
                "category": {"type": "string", "description": "Default category for shorthand preset/params."},
                "preset": {
                    "description": "Single preset: index int, name string, 'clear', or object {section?, category?, index?|name?|clear?}.",
                },
                "presets": {
                    "type": "array",
                    "description": "Multiple preset/clear operations to apply in sequence.",
                    "items": {"type": "object"},
                },
                "params": {
                    "description": "Dict of {param_name_or_path: value} or list of {section?, category?, param, value}. Numeric strings with +/- (e.g. '+0.15') adjust relative to current value.",
                    "oneOf": [{"type": "object"}, {"type": "array", "items": {"type": "object"}}],
                },
                "snap": SNAP_PROP,
                "save": {"type": "boolean", "default": False, "description": "Also save .vroid to disk after editing."},
                "save_path": {"type": "string", "description": "Optional target .vroid path when save=true."},
            },
        },
    ),
    types.Tool(
        name="snap",
        description="Capture 3D preview with free camera (region/angle/angles/zoom/pan/projection) OR stitch 2-6 named views into a single labeled multi-view grid. Supports live quality switching ('fast'/'hd' or custom scale/MSAA).",
        inputSchema={
            "type": "object",
            "properties": {
                "views": {
                    "type": "array",
                    "items": {"type": "string"},
                    "minItems": 1,
                    "maxItems": 6,
                    "description": "Multi-view collage list, e.g. ['face_front', 'face_34_right', 'body_front', 'body_back'].",
                },
                "region": {"type": "string", "enum": ["face", "head", "body", "upper", "legs", "feet"]},
                "angle": {"type": "string", "enum": ["front", "back", "left", "right", "threequarter_left", "threequarter_right"]},
                "angles": {"type": "array", "items": {"type": "number"}, "minItems": 2, "maxItems": 2, "description": "[yaw, pitch] in degrees (180=front)."},
                "zoom": {"type": "number", "description": "Zoom delta (positive zooms in)."},
                "pan": {"type": "array", "items": {"type": "number"}, "minItems": 2, "maxItems": 2, "description": "[dx, dy] pan delta."},
                "projection": {"type": "string", "enum": ["perspective", "orthographic", "toggle"]},
                "reset": {"type": "boolean"},
                "quality": {"type": "string", "enum": ["fast", "hd"], "description": "fast=(scale 1, msaa 2), hd=(scale 2, msaa 4)."},
                "render_scale": {"type": "number", "enum": [1, 1.5, 2, 3, 4]},
                "msaa_samples": {"type": "integer", "enum": [0, 1, 2, 4, 8]},
                "save_path": {"type": "string", "description": "Optional PNG path to save the capture."},
            },
        },
    ),
    types.Tool(
        name="texture",
        description="Work directly with embedded .vroid PNG texture layers: list layers, export a layer PNG (for external editing/AI image gen), replace a layer with a PNG (auto-resizes & reloads in Studio), or toggle visibility/opacity/blend.",
        inputSchema={
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["list", "export", "replace", "set_layer"]},
                "query": {"type": "string", "description": "Filter keyword for action='list' (e.g. 'iris', 'top', 'skin')."},
                "bitmap_only": {"type": "boolean", "default": True},
                "layer_id": {"type": "string"},
                "part": {"type": "string", "description": "Part name or part_id to disambiguate layer."},
                "name": {"type": "string", "description": "Layer name (fuzzy match)."},
                "output_path": {"type": "string", "description": "Destination PNG path for action='export'."},
                "image_path": {"type": "string", "description": "Source image path (PNG/JPG/WebP) for action='replace'."},
                "auto_resize": {"type": "boolean", "default": True},
                "visible": {"type": "boolean"},
                "opacity": {"type": "number", "minimum": 0, "maximum": 1},
                "blend_code": {"type": "integer"},
                "vroid_path": {"type": "string", "description": "Optional direct .vroid path (bypass resident Studio reload)."},
                "include_image": {"type": "boolean", "default": True},
                "save": {"type": "boolean", "default": False},
                "snap": SNAP_PROP,
            },
            "required": ["action"],
        },
    ),
    types.Tool(
        name="export_vrm",
        description="Export the live model directly to VRM 1.0 or VRM 0.0 in the background via native IL2CPP API (no UI clicks, no file dialog). Supports metadata and polygon/material/hair optimization.",
        inputSchema={
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Output .vrm file path."},
                "version": {"type": "string", "enum": ["1.0", "0.0"], "default": "1.0"},
                "name": {"type": "string", "description": "Avatar name / title."},
                "author": {"type": "string", "description": "Author name."},
                "model_version": {"type": "string", "description": "Metadata version string."},
                "combine_hair": {"type": "boolean", "default": True},
                "shrink_texture": {"type": "boolean", "default": False},
                "material_reduction": {"type": "string", "enum": ["none", "low", "medium", "high"], "default": "none"},
                "reduce_polygons": {
                    "description": "True for default mesh optimization, or object {hair?, face?, body?, clothing?, hair_smoothness?, delete_transparent_mesh?}.",
                    "oneOf": [{"type": "boolean"}, {"type": "object"}],
                },
            },
            "required": ["path"],
        },
    ),
    types.Tool(
        name="custom_item",
        description="Manage reusable Studio Custom-tab items (.vroidcustomitem): create (with Outfit template_index), import (wear='now'|'later'), or export.",
        inputSchema={
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["create", "import", "export"]},
                "section": SECTION,
                "category": {"type": "string"},
                "name": {"type": "string", "description": "Item name (required for create; optional rename for import; selector for export)."},
                "template_index": {"type": "integer", "minimum": 0, "default": 0, "description": "Outfit base template index for create."},
                "path": {"type": "string", "description": ".vroidcustomitem path for import/export."},
                "wear": {"type": "string", "enum": ["later", "now"], "default": "later"},
                "index": {"type": "integer", "minimum": 0, "description": "Custom preset index for export."},
                "save": {"type": "boolean", "default": True},
                "overwrite": {"type": "boolean", "default": True},
                "snap": SNAP_PROP,
            },
            "required": ["action", "section", "category"],
        },
    ),
]

extend(TOOL_DEFS)
service = Server("vroid-lite-codex",version="2.0.0",instructions=(
    "Open a model with project. compare sets a baseline or image/video reference. "
    "edit accepts Chinese/English semantic names, constraints and relative deltas. "
    "measure, texture, motion and strand share the active model, portrait and markers. "
    "project branches are small native deltas. export_vrm returns actual reloaded-avatar tests."
))

bridge = StudioBridge()
tools = Workbench(bridge)


@service.list_tools()
async def list_tools():
    return TOOL_DEFS


@service.call_tool()
async def call_tool(name: str, arguments: dict):
    try:
        data, image = await asyncio.to_thread(tools.call, name, arguments or {})
    except BridgeError as exc:
        return types.CallToolResult(
            content=[types.TextContent(type="text", text=f"Error ({name}): {exc}")],
            isError=True,
        )
    except Exception as exc:
        return types.CallToolResult(
            content=[types.TextContent(type="text", text=f"Unexpected error ({name}): {type(exc).__name__}: {exc}")],
            isError=True,
        )

    blocks: list[types.TextContent | types.ImageContent] = [
        types.TextContent(type="text", text=json.dumps(data, ensure_ascii=False))
    ]
    if image is not None:
        b64, size = to_b64_png(image, max_side=1400)
        blocks.append(types.ImageContent(type="image", mimeType="image/png", data=b64))
        blocks.append(types.TextContent(type="text", text=f"Image {size[0]}x{size[1]}"))
    if arguments.get("animation"):
        switch=data.get("comparison",data).get("switch_path")
        if switch:
            blocks.append(types.ImageContent(type="image",mimeType="image/png",data=base64.b64encode(Path(switch).read_bytes()).decode("ascii")))
    return types.CallToolResult(content=blocks, isError=False)


async def main():
    try:
        async with stdio_server() as (reader, writer):
            await service.run(reader, writer, service.create_initialization_options())
    finally:
        bridge.close()


if __name__ == "__main__":
    asyncio.run(main())
