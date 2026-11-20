"""vroid-mcp-lite v2.0: Ultra-lightweight, AI-friendly background MCP server for VRoid Studio (11 tools)."""

from __future__ import annotations

import asyncio
import json

from mcp import types
from mcp.server import Server
from mcp.server.stdio import stdio_server

from bridge import BridgeError, StudioBridge
from imaging import to_b64_png
from tools import LiteTools

SECTION = {"type": "string", "description": "Face, Hairstyle, Body, or Outfit (case-insensitive / JP aliases supported)."}
SNAP_PROP = {
    "description": "Auto-capture preview: true (current/locked view), a view string ('face', 'face_34_right', 'head_back', 'body', 'body_back', 'upper', 'legs', 'feet'), or a list of 2-6 views stitched into one grid.",
    "oneOf": [
        {"type": "boolean"},
        {"type": "string"},
        {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": 6},
    ],
}

TOOL_DEFS = [
    types.Tool(
        name="project",
        description="Manage model lifecycle, rich live status, instant in-memory undo/redo, and lightweight KB-sized branches with partial part-level merging into native .vroid.",
        inputSchema={
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["open", "new", "save", "undo", "redo", "status", "close", "branch_save", "branch_list", "branch_load", "branch_merge"],
                },
                "path": {"type": "string", "description": ".vroid path (for open, or save-as path for save)."},
                "gender": {"type": "string", "enum": ["female", "male"], "description": "Base template for action='new'."},
                "idle_timeout_s": {"type": "integer", "minimum": 10, "maximum": 86400},
                "branch": {"type": "string", "description": "Branch name for branch_save / branch_load (e.g. 'eyes_v2')."},
                "sections": {"type": "array", "items": {"type": "string"}, "description": "Sections to snapshot in branch_save (default all 4)."},
                "include_textures": {"type": "boolean", "default": False, "description": "Also snapshot .vroid for texture layer merging in branch_save."},
                "parts": {
                    "type": "array",
                    "description": "For branch_merge: list of {branch, section, categories?: [...], apply_presets?: bool, texture_parts?: [...]}",
                    "items": {"type": "object"},
                },
                "save": {"type": "boolean", "default": False},
                "save_path": {"type": "string"},
                "snap": SNAP_PROP,
            },
            "required": ["action"],
        },
    ),
    types.Tool(
        name="inspect",
        description="Inspect sections, categories, active preset & parameters, cross-section fuzzy search (query='eye'), or live Unity expressions/scene (kind='expressions'|'scene').",
        inputSchema={
            "type": "object",
            "properties": {
                "kind": {"type": "string", "enum": ["expressions", "scene"], "description": "Optional: list live BlendShapes or full Unity scene/camera/lights status."},
                "section": SECTION,
                "category": {"type": "string", "description": "Category tab name (supports EN/JP aliases & substring match)."},
                "query": {"type": "string", "description": "Fuzzy keyword search across categories/parameters."},
                "refresh": {"type": "boolean", "default": False},
            },
        },
    ),
    types.Tool(
        name="browse_presets",
        description="Browse presets of a category and return ONE stitched numbered Contact Sheet grid image (#index badges + names, up to 16 per call).",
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
        description="All-in-one fast in-memory edit: apply/clear presets, batch sliders/colors (supports relative '+0.15'/'-0.1'), report VRoid linked-parameter changes (diff_linked=true), run fast in-memory constrained geometric fitting (targets + protected), and auto-snap or compare against a baseline.",
        inputSchema={
            "type": "object",
            "properties": {
                "section": SECTION,
                "category": {"type": "string"},
                "preset": {"description": "Single preset: index, name, 'clear', or {section?, category?, index?|name?|clear?}."},
                "presets": {"type": "array", "items": {"type": "object"}},
                "params": {
                    "description": "Dict {param: value} or list of {section?, category?, param, value}. Strings like '+0.15'/'-0.1' adjust relative to current value.",
                    "oneOf": [{"type": "object"}, {"type": "array", "items": {"type": "object"}}],
                },
                "diff_linked": {"type": "boolean", "default": False, "description": "Scan section before/after to report any VRoid auto-linked parameter changes."},
                "targets": {
                    "type": "array",
                    "description": "Constrained geometric fit goals: [{landmark, delta_x?, delta_y?}]. Uses 3D-anchored landmarks from `measure`.",
                    "items": {"type": "object"},
                },
                "protected": {"type": "array", "items": {"type": "string"}, "description": "Landmarks to keep fixed during constrained fit (e.g. ['left.inner_canthus','right.inner_canthus','pupil_distance'])."},
                "candidate_parameters": {"type": "array", "description": "Parameters to solve during constrained fit (paths or {section, category, param})."},
                "landmark_set": {"type": "string", "default": "default"},
                "target_unit": {"type": "string", "enum": ["px", "baseline_pupil_distance"], "default": "px"},
                "tolerance_px": {"type": "number"},
                "max_iterations": {"type": "integer", "minimum": 1, "maximum": 8, "default": 4},
                "keep_best": {"type": "boolean", "default": True},
                "compare_to": {"type": "string", "description": "Saved baseline/ref name to return a 3-panel [Base | Overlay | Current] strip + toggle APNG."},
                "alpha": {"type": "number", "minimum": 0, "maximum": 1, "default": 0.5},
                "crop": {"type": "array", "items": {"type": "integer"}, "minItems": 4, "maxItems": 4},
                "snap": SNAP_PROP,
                "save": {"type": "boolean", "default": False},
                "save_path": {"type": "string"},
            },
        },
    ),
    types.Tool(
        name="snap",
        description="Free camera, multi-view grid, lock camera/projection/lighting/expression, load reference image or video frame with two-pupil alignment, and output 3-panel [Base/Ref | Semi-Transparent Overlay | Current] + animated toggle APNG.",
        inputSchema={
            "type": "object",
            "properties": {
                "views": {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": 6},
                "region": {"type": "string", "enum": ["face", "head", "body", "upper", "legs", "feet"]},
                "angle": {"type": "string", "enum": ["front", "back", "left", "right", "threequarter_left", "threequarter_right"]},
                "angles": {"type": "array", "items": {"type": "number"}, "minItems": 2, "maxItems": 2},
                "zoom": {"type": "number"},
                "pan": {"type": "array", "items": {"type": "number"}, "minItems": 2, "maxItems": 2},
                "projection": {"type": "string", "enum": ["perspective", "orthographic", "toggle"]},
                "reset": {"type": "boolean"},
                "light": {"type": "object", "description": "Lock/set scene directional light: {euler?:[x,y,z], intensity?, color?, ambient_intensity?}."},
                "pose": {"type": "object", "description": "Optional expression/pose to lock or capture with."},
                "lock": {"type": "boolean", "description": "Lock this camera/projection/lighting/pose for repeatable before/after comparisons."},
                "unlock": {"type": "boolean"},
                "save_baseline": {"type": "string", "description": "Store captured/aligned frame under this name (e.g. 'orig' or 'ref')."},
                "compare_to": {"type": "string", "description": "Compare current capture against a saved baseline/ref (outputs Side-by-Side + Overlay + toggle APNG)."},
                "ref_path": {"type": "string", "description": "Reference image or video file path."},
                "time_s": {"type": "number", "description": "Timestamp in seconds when ref_path is a video."},
                "frame_number": {"type": "integer", "description": "Frame index when ref_path is a video."},
                "ref_pupils": {"type": "array", "items": {"type": "array", "items": {"type": "number"}}, "description": "Reference [left_pupil_xy, right_pupil_xy] for two-pupil alignment."},
                "base_pupils": {"type": "array", "items": {"type": "array", "items": {"type": "number"}}, "description": "Optional override for model pupils (auto-projected from eye bones if omitted)."},
                "alpha": {"type": "number", "minimum": 0, "maximum": 1, "default": 0.5},
                "crop": {"type": "array", "items": {"type": "integer"}, "minItems": 4, "maxItems": 4},
                "toggle_path": {"type": "string", "description": "Optional path to save the animated toggle APNG."},
                "quality": {"type": "string", "enum": ["fast", "hd"]},
                "render_scale": {"type": "number", "enum": [1, 1.5, 2, 3, 4]},
                "msaa_samples": {"type": "integer", "enum": [0, 1, 2, 4, 8]},
                "save_path": {"type": "string"},
            },
        },
    ),
    types.Tool(
        name="pose",
        description="Test live expressions & head/gaze motions right inside Unity (head_yaw/pitch/roll, gaze_yaw/pitch, blink/blinkLeft/blinkRight, happy/angry/sad/surprised, aa/ih/ou/ee/oh). Supports single pose, multi-frame sequences, keyframes, Old|New paired comparison, and 1-click reset to zero.",
        inputSchema={
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["run", "apply", "reset"], "default": "run"},
                "poses": {"type": "array", "items": {"type": "object"}, "description": "List of poses: [{name?, head_yaw?, head_pitch?, head_roll?, gaze_yaw?, gaze_pitch?, weights?:{blink:1,...} or top-level blink:1, aa:0.8}]."},
                "keyframes": {"type": "array", "items": {"type": "object"}, "description": "Timed keyframes with time_s for smooth interpolation."},
                "fps": {"type": "integer", "default": 30},
                "sample_frames": {"type": "array", "items": {"type": "integer"}},
                "head_yaw": {"type": "number"},
                "head_pitch": {"type": "number"},
                "head_roll": {"type": "number"},
                "gaze_yaw": {"type": "number"},
                "gaze_pitch": {"type": "number"},
                "weights": {"type": "object", "additionalProperties": {"type": "number"}},
                "view": {"type": "string", "description": "Optional camera view shorthand before capturing."},
                "restore": {"type": "boolean", "description": "Auto-restore zero expression & rest pose after capture (default true for run, false for apply)."},
                "save_baseline": {"type": "string", "description": "Save this pose sequence as a named baseline for Old|New comparison."},
                "compare_to": {"type": "string", "description": "Run the same poses on current model and stitch paired (Old | New) comparison grid."},
                "save_path": {"type": "string"},
                "snap": SNAP_PROP,
            },
        },
    ),
    types.Tool(
        name="measure",
        description="Zero-drift 3D mesh-anchored facial measurements: mark landmarks once (pupils auto-projected from eye bones), then re-measure after edits or on another model version. Reports eye width/height, lip width, pupil distance, and lower-face silhouette widths at multiple heights in px & D0 ratios.",
        inputSchema={
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["mark", "measure", "clear"], "default": "measure"},
                "name": {"type": "string", "default": "default", "description": "Landmark set name."},
                "points": {
                    "type": "object",
                    "description": "For action='mark': dict of {landmark_name: [x, y]}, e.g. left.outer_canthus, left.inner_canthus, right.outer_canthus, right.inner_canthus, mouth_left, mouth_right, chin_bottom.",
                },
                "lower_face_ratios": {
                    "type": "array",
                    "items": {"type": "number"},
                    "default": [0.25, 0.5, 0.75],
                    "description": "Height fractions from mouth to chin at which to measure lower-face width.",
                },
            },
        },
    ),
    types.Tool(
        name="texture",
        description="3D surface picking (returns hit part/material/UV/matched layer), direct screen-space or texture-space brush stroke with instant Open/Half/Closed blink check, plus whole-layer PNG list/export/replace/set_layer.",
        inputSchema={
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["pick", "stroke", "list", "export", "replace", "set_layer"]},
                "point": {"type": "array", "items": {"type": "number"}, "minItems": 2, "maxItems": 2, "description": "Screen pixel [x, y] for action='pick'."},
                "points": {"type": "array", "items": {"type": "array", "items": {"type": "number"}}, "description": "Polyline points [[x,y], ...] for action='stroke'."},
                "coordinate_space": {"type": "string", "enum": ["screen_px", "texture_px"], "default": "screen_px"},
                "material": {"type": "string", "description": "Optional material name filter for screen_px stroke."},
                "color": {"type": "string", "default": "#1a1418"},
                "width": {"type": "number", "default": 6.0},
                "hardness": {"type": "number", "minimum": 0, "maximum": 1, "default": 0.85},
                "opacity": {"type": "number", "minimum": 0, "maximum": 1, "default": 1.0},
                "mirror": {"type": "boolean", "default": False},
                "blink_check": {"type": "boolean", "default": True, "description": "For action='stroke': immediately capture Open / Half-Closed / Closed 3-panel blink check."},
                "query": {"type": "string"},
                "bitmap_only": {"type": "boolean", "default": True},
                "layer_id": {"type": "string"},
                "part": {"type": "string"},
                "name": {"type": "string"},
                "output_path": {"type": "string"},
                "image_path": {"type": "string"},
                "auto_resize": {"type": "boolean", "default": True},
                "visible": {"type": "boolean"},
                "blend_code": {"type": "integer"},
                "vroid_path": {"type": "string"},
                "include_image": {"type": "boolean", "default": True},
                "save": {"type": "boolean", "default": False},
                "snap": SNAP_PROP,
            },
            "required": ["action"],
        },
    ),
    types.Tool(
        name="hair_accessory",
        description="List, visually inspect (highlighting selected strand curve + numbered control points + colored +X/+Y/+Z direction arrows), and move individual brush hair strands (whole strand or control points with smooth Gaussian falloff) or individual accessories, returning Front+Side views to check clipping.",
        inputSchema={
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["list", "inspect", "move_strand", "move_accessory"]},
                "query": {"type": "string"},
                "include_points": {"type": "boolean", "default": False},
                "index": {"type": "integer", "minimum": 0, "description": "Strand index (or accessory index for move_accessory)."},
                "strand_id": {"type": "string"},
                "name": {"type": "string"},
                "point_index": {"type": "integer", "minimum": 0, "description": "Single control point to move (omit to move entire strand)."},
                "point_indices": {"type": "array", "items": {"type": "integer", "minimum": 0}},
                "falloff_radius": {"type": "integer", "minimum": 0, "default": 0, "description": "Smooth Gaussian falloff onto neighboring control points when moving a single point."},
                "accessory_index": {"type": "integer", "minimum": 0},
                "part_id": {"type": "string"},
                "delta": {"type": "array", "items": {"type": "number"}, "minItems": 3, "maxItems": 3, "description": "[dx, dy, dz] displacement."},
                "views": {"type": "array", "items": {"type": "string"}, "description": "Views to render with highlight overlay (default ['head_front', 'head_right'])."},
                "save": {"type": "boolean", "default": False},
            },
            "required": ["action"],
        },
    ),
    types.Tool(
        name="export_vrm",
        description="Export live model directly to VRM 1.0 or 0.0 via native IL2CPP API (no dialogs/UI clicks) and optionally reload the exported .vrm from disk in Unity (UniVRM10) to test real gaze, blink, single blinks, and 5 mouth shapes with a 15-frame verification storyboard.",
        inputSchema={
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Target (or existing) .vrm file path."},
                "version": {"type": "string", "enum": ["1.0", "0.0"], "default": "1.0"},
                "name": {"type": "string"},
                "author": {"type": "string"},
                "model_version": {"type": "string"},
                "combine_hair": {"type": "boolean", "default": True},
                "shrink_texture": {"type": "boolean", "default": False},
                "material_reduction": {"type": "string", "enum": ["none", "low", "medium", "high"], "default": "none"},
                "reduce_polygons": {"oneOf": [{"type": "boolean"}, {"type": "object"}]},
                "verify": {"type": "boolean", "default": True, "description": "Reload the exported .vrm from disk via UniVRM10 and test gaze/blink/mouth shapes."},
                "verify_only": {"type": "boolean", "default": False, "description": "Skip exporting and only reload/verify an existing .vrm file at `path`."},
                "verify_size": {"type": "integer", "minimum": 256, "maximum": 1024, "default": 448},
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
                "name": {"type": "string"},
                "template_index": {"type": "integer", "minimum": 0, "default": 0},
                "path": {"type": "string"},
                "wear": {"type": "string", "enum": ["later", "now"], "default": "later"},
                "index": {"type": "integer", "minimum": 0},
                "save": {"type": "boolean", "default": True},
                "overwrite": {"type": "boolean", "default": True},
                "snap": SNAP_PROP,
            },
            "required": ["action", "section", "category"],
        },
    ),
]

service = Server(
    "vroid-lite",
    version="2.0.0",
    instructions=(
        "Lightweight background VRoid Studio MCP v2.0 (11 tools). Studio stays resident inside a hidden private desktop "
        "without disturbing the user. No project_id/request_id/revision boilerplate is needed. "
        "Typical flow: project(open|new) -> snap(lock=true, region='face', save_baseline='orig') -> optional snap(ref_path=..., ref_pupils=...) "
        "-> measure(mark) -> edit(params/presets/targets, diff_linked=true, compare_to='orig') -> pose(run/compare_to) "
        "-> texture(pick/stroke with blink_check=true / export/replace) -> hair_accessory(list/inspect/move_strand/move_accessory) "
        "-> project(branch_save/branch_merge) -> export_vrm(verify=true)."
    ),
)

bridge = StudioBridge()
tools = LiteTools(bridge)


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
        b64, size = to_b64_png(image, max_side=1440)
        blocks.append(types.ImageContent(type="image", mimeType="image/png", data=b64))
        blocks.append(types.TextContent(type="text", text=f"Image {size[0]}x{size[1]}"))
    return types.CallToolResult(content=blocks, isError=False)


async def main():
    try:
        async with stdio_server() as (reader, writer):
            await service.run(reader, writer, service.create_initialization_options())
    finally:
        bridge.close()


if __name__ == "__main__":
    asyncio.run(main())
