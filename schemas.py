"""Descriptions and discoverable inputs for the four additional workbench tools."""

from mcp import types

S = {"type": "string"}
N = {"type": "number"}
B = {"type": "boolean"}


def enum(*choices):
    return {"type": "string", "enum": list(choices)}


def arr(item, count=None):
    r = {"type": "array", "items": item}
    if count:
        r.update(minItems=count, maxItems=count)
    return r


XY = arr(N, 2)
XYZ = arr(N, 3)
POSE = {
    "type": "object",
    "description": "yaw, pitch, tilt, gaze_x, gaze_y in degrees (positive gaze_x turns toward the model's right); blink, blink_l, blink_r, smile, A/I/U/E/O in 0..1. L/R are the avatar's own sides.",
    "additionalProperties": {"type": "number"},
}


def extend(defs):
    by = {t.name: t for t in defs}

    def props(name):
        return by[name].inputSchema["properties"]

    def add(name, desc, properties):
        defs.append(
            types.Tool(name=name, description=desc, inputSchema={"type": "object", "properties": properties})
        )

    props("project")["action"]["enum"] += ["branch", "branches", "adopt", "restore"]
    props("project").update(
        name=S,
        parts=arr(S),
        from_branches={"type": "object", "additionalProperties": arr(S)},
        branch_dir={
            "type": "string",
            "description": "Optional persistent branch folder. Default is beside the current project.",
        },
    )
    by[
        "project"
    ].description += " Named branches: branch(name), branches, restore(name), adopt(from_branches={name:[eyes/chin/hair/native part,...]}). path saves the adopted model. status includes native selection and disk state."
    props("edit").update(
        animation=B,
        protect=arr(S),
        tolerance_px={"type": "number", "minimum": 0},
        side=enum("both", "left", "right"),
        output_dir=S,
    )
    by[
        "edit"
    ].description += " Try params={'眼尾':'+0.03'}, protect=['眼距','内眼角']. Returns engine values, linked changes, actual drift, comparison sheet and a blink-comparison APNG path. Use save=true for disk readback."
    props("snap").update(pose=POSE, size={"type": "integer", "minimum": 256, "maximum": 4096})
    props("texture")["action"]["enum"] += ["pick", "stroke"]
    props("texture").update(
        compare=B,
        animation=B,
        output_dir=S,
        space=enum("portrait", "sheet"),
        xy=XY,
        points=arr(XY),
        uv={"oneOf": [XY, arr(XY)]},
        pose=POSE,
        color=S,
        width={"type": "number", "exclusiveMinimum": 0, "maximum": 256},
    )
    by[
        "texture"
    ].description += " Pick xy=[x,y] on the last single portrait (top-left origin); stroke with points or uv, width in texture pixels, #RRGGBB[AA], optional layer_id, and pose={'blink':0.5}. Returns the painted native layer and a posed frame."
    props("export_vrm").update(proof_path=S)
    by[
        "export_vrm"
    ].description += " Reloads the exported file in Unity, runs gaze, blink and all five mouth shapes, returns weights, measured pixel changes and one proof sheet."
    add(
        "compare",
        "Lock a portrait baseline and optionally align one reference face on its pupils. Returns baseline/current/overlay, optional reference panels and a switchable APNG.",
        {
            "action": enum("baseline", "reference", "compare", "clear"),
            "animation": B,
            "path": S,
            "view": S,
            "size": {"type": "integer", "minimum": 256, "maximum": 1400},
            "frame": {"type": "integer", "minimum": 0, "description": "Video frame number, starting at zero."},
            "seconds": {"type": "number", "minimum": 0},
            "crop": {
                "type": "array",
                "items": {"type": "integer"},
                "minItems": 4,
                "maxItems": 4,
                "description": "Reference crop [left,top,right,bottom] before detection.",
            },
            "pupils": {
                "type": "array",
                "items": XY,
                "minItems": 2,
                "maxItems": 2,
                "description": "Optional pupil coordinates in cropped reference pixels.",
            },
            "output_dir": S,
        },
    )
    add(
        "measure",
        "Measure eye, lip and jaw widths, both in pixels and in baseline pupil distances. Label arbitrary points on a single portrait once, then reuse native triangle/UV anchors. L/R in metric names are image left/right.",
        {
            "points": {"type": "object", "additionalProperties": XY},
            "distances": {"type": "object", "additionalProperties": arr(S, 2)},
            "save_path": S,
        },
    )
    add(
        "motion",
        "Combine head rotation, gaze, independent blinks, smile and vowels per frame. compare=true poses both the frozen original and the edited subject. Return one grid or one full-size frame. reset=true returns to neutral.",
        {
            "frame_index": {
                "type": "integer",
                "minimum": 0,
                "description": "Show one frame of the last sequence at full resolution.",
            },
            "pose": POSE,
            "frames": {"type": "array", "items": POSE, "minItems": 1, "maxItems": 32},
            "compare": B,
            "hold": B,
            "reset": B,
            "output_dir": S,
        },
    )
    add(
        "strand",
        "List, select or move one native brush hair strand or accessory. Choose an index from the list. delta is local XYZ metres, rotation is XYZ degrees. view=head_right checks a side view. Image highlights the actual projected mesh and displacement.",
        {
            "action": enum("list", "select", "move"),
            "kind": enum("strand", "accessory"),
            "query": S,
            "item": {"oneOf": [S, {"type": "integer", "minimum": 1}]},
            "start": {"type": "integer", "minimum": 0},
            "count": {"type": "integer", "minimum": 1, "maximum": 100},
            "refresh": B,
            "point": {"type": "integer", "minimum": 0},
            "delta": XYZ,
            "rotation": XYZ,
            "compare": B,
            "animation": B,
            "output_dir": S,
            "view": S,
            "save_path": S,
        },
    )
