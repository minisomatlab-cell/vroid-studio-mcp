"""Native brush-strand records found in the N00 layout."""

from native_file import at, fields, one, put_float, replace, scalar, string, values, require, number


def vec(raw):
    return [scalar(raw, i, 5, 0.0) for i in (1, 2, 3)]


def strands(data, part):
    section = part["_path"] + [3, 4, 2]
    raw = at(data, *section, default=b"")
    rows = []
    for g, wrap in enumerate(values(raw, 4)):
        group = at(wrap, 1)
        if not group:
            continue
        gid = string(at(group, 1))
        for j, wrapper in enumerate(values(group, 5)):
            strand = at(wrapper, 3, 1)
            if not strand:
                continue
            kind = string(at(strand, 7, 2, 1))
            sid = string(at(strand, 1))
            if not sid or "BrushHair" not in kind:
                continue
            path = section + [(4, g), 1, (5, j), 3, 1]
            controls = []
            for p in values(strand, 4):
                v = at(p, 1)
                if v is None or any(f.key not in (1, 2, 3) or f.wire != 5 for f in fields(v)):
                    controls = []
                    break
                controls.append(vec(v))
            if controls:
                rows.append(
                    {
                        "part_id": part["part_id"],
                        "group_id": gid,
                        "group": string(at(group, 10, 4)),
                        "strand_id": sid,
                        "name": string(at(strand, 7, 4)),
                        "type": "brush_hair_strand",
                        "control_points": controls,
                        "unit": "native group-local XYZ",
                        "_path": path,
                    }
                )
    return rows


def move_point(data, parts, a):
    part = one(parts, part_id=a["part_id"])
    strand = one(strands(data, part), strand_id=a["strand_id"], group_id=a.get("group_id"))
    index = a["point_index"]
    require(
        type(index) is int and 0 <= index < len(strand["control_points"]), "BAD_CONTROL_POINT", str(index)
    )
    path = strand["_path"] + [(4, index), 1]
    old = strand["control_points"][index]
    delta = a["delta"]
    require(len(delta) == 3, "BAD_DELTA", "Supply group-local XYZ")
    new = [v + number(d, -0.25, 0.25) for v, d in zip(old, delta)]
    record = at(data, *path)
    for k, v in enumerate(new):
        record = put_float(record, k + 1, v)
    return replace(data, path, record), {
        "type": "brush_hair_strand",
        "part_id": part["part_id"],
        "strand_id": strand["strand_id"],
        "group_id": strand["group_id"],
        "point_index": index,
        "before": old,
        "after": new,
        "unit": "native group-local XYZ",
        "viewport_effect": "requires_native_export_check",
    }
