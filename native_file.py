"""VRoid v1 wire records. Untouched fields are copied byte-for-byte, including unknown fields."""

from __future__ import annotations

import hashlib
import io
import json
import math
import struct
import zipfile
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageColor, ImageDraw, ImageFilter

DATA = "v1model/data.bin"
VERSION = "2.16.0"
EYES = {
    "outer_eye_height": ("EyeShape", "eyeOutsideUp", "eyeOutsideDown", "眼尾高度"),
    "eye_height": ("EyePosition", "eyeSizeY", "eyeSizeYShrink", "眼睛纵宽"),
    "eye_spacing": ("EyePosition", "eyePosOut", "eyePosIn", "眼距（向外为正）"),
}
EXTRA = {
    "eyeInsideUp",
    "eyeInsideDown",
    "eyeCenterUp",
    "eyeCenterDown",
    "eyeSizeX",
    "eyeSizeXShrink",
    "chinSlim",
    "chinSharp",
    "chinUp",
    "chinDown",
    "mandibleSize",
}
WRITABLE = {key for _, pos, neg, _ in EYES.values() for key in (pos, neg)} | EXTRA


class Fault(Exception):
    def __init__(self, reason, message, status="failed", **details):
        super().__init__(message)
        self.reason, self.status, self.details = reason, status, details


def require(condition, reason, message, status="failed", **extra):
    if not condition:
        raise Fault(reason, message, status, **extra)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def file_sha(path):
    with open(path, "rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def number(value, lo=None, hi=None):
    require(type(value) in (int, float) and math.isfinite(value), "BAD_NUMBER", "Expected a finite number")
    require(
        (lo is None or value >= lo) and (hi is None or value <= hi),
        "OUT_OF_RANGE",
        f"{value} outside supported range [{lo}, {hi}]",
    )
    return float(value)


def varint(buf, i):
    n = 0
    for shift in range(0, 70, 7):
        if i >= len(buf):
            break
        octet = buf[i]
        i += 1
        n |= (octet & 127) << shift
        if octet < 128:
            return n, i
    raise ValueError("Invalid wire varint")


def encode(n):
    data = bytearray()
    while n >= 128:
        data.append((n & 127) | 128)
        n >>= 7
    data.append(n)
    return bytes(data)


@dataclass
class Field:
    key: int
    wire: int
    value: object
    raw: bytes


def fields(buf):
    i = 0
    while i < len(buf):
        start = i
        tag, i = varint(buf, i)
        key, wire = tag >> 3, tag & 7
        if not 0 < key < (1 << 29):
            raise ValueError("Invalid wire tag")
        if wire == 0:
            value, i = varint(buf, i)
        else:
            if wire == 2:
                size, i = varint(buf, i)
            elif wire in (5, 1):
                size = 4 if wire == 5 else 8
            else:
                raise ValueError(f"Unsupported wire type {wire}")
            if i + size > len(buf):
                raise ValueError("Truncated wire field")
            value = buf[i : i + size]
            i += size
        yield Field(key, wire, value, buf[start:i])


def field(k, w, value):
    prefix = encode(k * 8 + w)
    if w == 2:
        return prefix + encode(len(value)) + value
    return prefix + (encode(value) if w == 0 else value)


def values(buf, tag, wire=2):
    return [f.value for f in fields(buf) if f.key == tag and f.wire == wire]


def at(buf, *path, default=None):
    for step in path:
        k, n = step if isinstance(step, tuple) else (step, 0)
        entries = values(buf, k)
        if len(entries) <= n:
            return default
        buf = entries[n]
    return buf


def scalar(buf, k, wire, default):
    vs = values(buf, k, wire)
    if len(vs) > 1:
        raise ValueError(f"Ambiguous scalar field {k}")
    if not vs:
        return default
    return struct.unpack("<f", vs[0])[0] if wire == 5 else vs[0]


def replace(buf, path, value):
    if not path:
        return value
    k, wanted = path[0] if isinstance(path[0], tuple) else (path[0], 0)
    out, count, found = bytearray(), 0, False
    for f in fields(buf):
        if f.key == k and f.wire == 2:
            if count == wanted:
                out.extend(field(k, 2, replace(f.value, path[1:], value)))
                found = True
                count += 1
                continue
            count += 1
        out.extend(f.raw)
    if not found:
        raise ValueError(f"Missing wire path {path}")
    return bytes(out)


def put_float(buf, k, value):
    fs = list(fields(buf))
    matches = [f for f in fs if f.key == k]
    require(len(matches) <= 1 and all(f.wire == 5 for f in matches), "UNRECOGNIZED_FIELD", str(k))
    raw = field(k, 5, struct.pack("<f", value))
    return b"".join(raw if f.key == k else f.raw for f in fs) + (b"" if matches else raw)


def string(raw):
    return raw.decode("utf-8") if raw is not None else ""


def metadata(path):
    with zipfile.ZipFile(path) as z:
        names = z.namelist()
        require(len(names) == len(set(names)), "AMBIGUOUS_ARCHIVE", "Duplicate ZIP entries")
        top = json.loads(z.read("meta.json"))
        model = json.loads(z.read("v1model/meta.json")) if "v1model/meta.json" in names else {}
    version = ".".join(str(top.get("updateVroidVersion" + s, "?")) for s in ("Major", "Minor", "Patch"))
    ok = model.get("modelSchemaVersion") == 1 and model.get("modelBinEncodingVersion") == 1 and DATA in names
    return {
        "studio_version": version,
        "base_model": top.get("baseModelId"),
        "variant": top.get("modelVariantType"),
        "outer": top,
        "model": model,
        "entries": names,
        "records_readable": ok,
        "candidate_writes": ok and version == VERSION and top.get("baseModelId") == "N00",
    }


def read_data(path, write=False):
    meta = metadata(path)
    require(
        meta["candidate_writes" if write else "records_readable"],
        "UNSUPPORTED_NATIVE_LAYOUT",
        "This model supports whole-file snapshots and outer metadata only for this operation",
        "unsupported",
        format=meta,
    )
    with zipfile.ZipFile(path) as archive:
        return archive.read(DATA)


def write_archive(source, dest, data):
    with zipfile.ZipFile(source) as src, zipfile.ZipFile(dest, "x") as out:
        out.comment = src.comment
        for entry in src.infolist():
            out.writestr(entry, data if entry.filename == DATA else src.read(entry.filename))
    with zipfile.ZipFile(source) as src, zipfile.ZipFile(dest) as out:
        require(
            out.testzip() is None and out.read(DATA) == data and out.namelist() == src.namelist(),
            "ZIP_READBACK_FAILED",
            str(dest),
        )
        for name in src.namelist():
            if name != DATA:
                require(out.read(name) == src.read(name), "UNRELATED_ENTRY_CHANGED", name)


def catalog(data):
    rows = {"parts": [], "parameters": [], "layers": [], "colors": [], "canvases": []}
    for i, item in enumerate(values(data, 4)):
        typename = string(at(item, 2))
        part = typename.rsplit(".", 1)[-1]
        native = string(at(item, 1, 2))
        pid = part + "/" + native
        root = [(4, i)]
        base = {"part": part, "part_id": pid}
        rows["parts"].append(dict(base, native_id=native, native_type=typename, _path=root))
        for j, p in enumerate(values(at(item, 3, 5, default=b""), 2)):
            key = string(at(p, 1))
            rows["parameters"].append(
                dict(
                    base,
                    key=key,
                    value=scalar(p, 2, 5, 0.0),
                    unit="native_weight",
                    candidate_writable=key in WRITABLE,
                    side="both",
                    _path=root + [3, 5, (2, j)],
                )
            )
        material = at(item, 3, 2, default=b"")
        color_roles = {}
        for mat in values(material, 1):
            for prop in values(mat, 10):
                slot_id = string(at(prop, 2, 4, 1))
                if slot_id:
                    color_roles.setdefault(slot_id, []).append(
                        {"property": string(at(prop, 1)), "material_id": string(at(mat, 1))}
                    )
        for j, slot in enumerate(values(material, 2)):
            color = at(slot, 3)
            if color is not None:
                rgba = [scalar(color, n, 5, 0.0) for n in range(1, 5)]
                slot_id = string(at(slot, 1))
                rows["colors"].append(
                    dict(
                        base,
                        color_id=slot_id,
                        rgba=rgba,
                        material_properties=color_roles.get(slot_id, []),
                        _path=root + [3, 2, (2, j), 3],
                    )
                )
        for j, slot in enumerate(values(material, 5)):
            cid = string(at(slot, 1))
            canvas = at(slot, 6)
            canvas_path = root + [3, 2, (5, j), 6]
            rows["canvases"].append(
                dict(
                    base,
                    canvas_id=cid,
                    storage="embedded" if canvas else "reference",
                    reference=string(at(slot, 5, 1, 2)),
                    _path=canvas_path,
                )
            )
            if not canvas:
                continue
            size = [scalar(canvas, n, 0, 0) for n in (1, 2)]
            for g, group in enumerate(values(canvas, 3)):
                for order, layer in enumerate(values(group, 1)):
                    blob = at(layer, 7, 2, default=b"")
                    lid = string(at(layer, 1))
                    png = blob.startswith(b"\x89PNG\r\n\x1a\n")
                    rows["layers"].append(
                        dict(
                            base,
                            layer_id=lid,
                            name=string(at(layer, 2)),
                            canvas_id=cid,
                            size=size,
                            group=g,
                            order=order,
                            visible=bool(scalar(layer, 5, 0, 0)),
                            opacity=scalar(layer, 3, 5, 0.0),
                            blend_code=scalar(layer, 4, 0, 0),
                            content_sha256=sha(blob) if png else None,
                            bitmap=png,
                            editable="texture_pixels" if png else None,
                            _path=canvas_path + [(3, g), (1, order)],
                        )
                    )
    return rows


def public(row):
    return {k: v for k, v in row.items() if not k.startswith("_")}


def one(rows, **criteria):
    selected = [r for r in rows if all(r.get(k) == v for k, v in criteria.items() if v is not None)]
    require(
        len(selected) == 1,
        "AMBIGUOUS_OR_MISSING_TARGET",
        str(criteria),
        "conflict",
        candidates=[public(r) for r in selected[:20]],
    )
    return selected[0]


def changes(data, edits):
    rows = catalog(data)["parameters"]
    touched, updates = set(), []
    require(bool(edits), "EMPTY_EDIT", "Specify at least one parameter")
    for e in edits:
        key = e["key"]
        require(
            e.get("side", "both") == "both",
            "SIDE_UNSUPPORTED",
            "Supported parameter sides: both",
            "unsupported",
        )
        semantic = EYES.get(key)
        if semantic:
            part, positive, negative, _ = semantic
            pos = one(rows, key=positive, part=part)
            neg = one(rows, key=negative, part=part)
            old = pos["value"] - neg["value"]
            new = number(number(e["value"]) + (old if e.get("mode") == "relative" else 0), -1, 1)
            pairs = [(pos, max(0.0, new)), (neg, max(0.0, -new))]
        else:
            require(key in WRITABLE, "PARAMETER_READ_ONLY", key, "unsupported")
            row = one(rows, key=key, part=e.get("part"), part_id=e.get("part_id"))
            new = number(number(e["value"]) + (row["value"] if e.get("mode") == "relative" else 0), 0, 1)
            pairs = [(row, new)]
        require(e.get("mode", "absolute") in ("absolute", "relative"), "BAD_MODE", str(e.get("mode")))
        for row, new_value in pairs:
            ident = (row["part_id"], row["key"])
            require(ident not in touched, "OVERLAPPING_EDIT", str(ident), "conflict")
            touched.add(ident)
            this = at(data, *row["_path"])
            if row["value"] != new_value:
                data = replace(data, row["_path"], put_float(this, 2, new_value))
            updates.append(
                dict(
                    part=row["part"],
                    key=row["key"],
                    before=row["value"],
                    requested=new_value,
                    disk=scalar(at(data, *row["_path"]), 2, 5, 0.0),
                )
            )
    return data, {
        "fields": updates,
        "ui_value": None,
        "unrequested_field_changes": [],
        "visual_drift": "not_measured",
        "source": "v1model/data.bin",
    }


def stroke(data, spec, segments=None):
    row = one(catalog(data)["layers"], layer_id=spec["layer_id"], part_id=spec.get("part_id"))
    require(row["bitmap"] and row["visible"], "LAYER_NOT_PAINTABLE", row["name"], "unsupported")
    require(
        spec.get("coordinate_space") == "texture_px",
        "PROJECTION_UNAVAILABLE",
        "Supply original texture pixels, origin top-left. 3D screen-to-native-layer mapping is unverified.",
        "unsupported",
    )
    points = spec["points"]
    require(1 <= len(points) <= 10000, "BAD_PATH", "Expected 1–10000 texture points")
    path = row["_path"] + [7, 2]
    with Image.open(io.BytesIO(at(data, *path))) as source:
        im = source.convert("RGBA")
    w, h = im.size
    require([w, h] == row["size"], "CANVAS_SIZE_MISMATCH", row["name"])
    width = round(number(spec.get("width", 3), 1, 256))
    hardness = number(spec.get("hardness", 1.0), 0, 1)
    opacity = number(spec.get("opacity", 1.0), 0, 1)
    color = ImageColor.getcolor(spec.get("color", "#000000"), "RGBA")
    mask = Image.new("L", im.size)
    draw = ImageDraw.Draw(mask)
    lines = [
        [(round(number(x, 0, w - 1)), round(number(y, 0, h - 1))) for x, y in segment]
        for segment in (segments or [points])
    ]
    if spec.get("mirror"):
        lines += [[(w - 1 - x, y) for x, y in line] for line in lines]
    for line in lines:
        draw.line(line, fill=255, width=width, joint="curve")
        for x, y in (line[0], line[-1]):
            r = (width - 1) / 2
            draw.ellipse((x - r, y - r, x + r, y + r), fill=255)
    if hardness < 1:
        mask = mask.filter(ImageFilter.GaussianBlur((1 - hardness) * width / 3))
    ink = Image.new("RGBA", im.size, color)
    ink.putalpha(mask.point(lambda x: round(x * opacity * color[3] / 255)))
    painted = Image.alpha_composite(im, ink)
    from PIL import ImageChops

    bbox = ImageChops.difference(im, painted).getbbox(alpha_only=False)
    if not bbox:
        return data, {"layer": public(row), "bounds_px": None, "pixel_change": False}
    out = io.BytesIO()
    painted.save(out, "PNG")
    blob = out.getvalue()
    return replace(data, path, blob), {
        "layer": public(row),
        "bounds_px": bbox,
        "after_sha256": sha(blob),
        "pixel_change": True,
        "brush_backend": "native bitmap record, offline",
        "origin": "top_left",
    }


def recolor(data, spec):
    palette = catalog(data)["colors"]
    if spec.get("property"):
        palette = [
            r for r in palette if any(m["property"] == spec["property"] for m in r["material_properties"])
        ]
    require(
        spec.get("color_id") or spec.get("property"),
        "COLOR_TARGET_REQUIRED",
        "Select a color_id or native material property",
    )
    row = one(palette, color_id=spec.get("color_id"), part_id=spec["part_id"])
    vals = spec["rgba"]
    require(len(vals) == 4, "BAD_COLOR", "Expected four normalized native RGBA components")
    record = at(data, *row["_path"])
    for i, val in enumerate(vals):
        record = put_float(record, i + 1, number(val, 0, 1))
    return replace(data, row["_path"], record), {"slot": public(row), "after_rgba": vals}
