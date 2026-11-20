"""Lightweight .vroid (v1model/data.bin protobuf wire) editor + VRM GLB header reader.

Handles:
- Embedded PNG texture layers (list, export, replace, brush stroke, visible/opacity/blend, layer copy)
- N00 brush hair strands (list, single/multi/whole-strand move with smooth falloff)
- Accessory template XYZ translation
- Pure-Python VRM 0.0/1.0 GLB header inspection

Untouched protobuf fields and unrelated ZIP entries are preserved byte-for-byte.
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import io
import json
import math
from pathlib import Path
import struct
import zipfile

from PIL import Image, ImageChops, ImageColor, ImageDraw, ImageFilter

DATA_ENTRY = "v1model/data.bin"


@dataclass
class _Field:
    key: int
    wire: int
    value: object
    raw: bytes


def _varint(buf: bytes, i: int) -> tuple[int, int]:
    n = 0
    for shift in range(0, 70, 7):
        if i >= len(buf):
            break
        b = buf[i]
        i += 1
        n |= (b & 127) << shift
        if b < 128:
            return n, i
    raise ValueError("Invalid protobuf varint")


def _encode_varint(n: int) -> bytes:
    out = bytearray()
    while n >= 128:
        out.append((n & 127) | 128)
        n >>= 7
    out.append(n)
    return bytes(out)


def _fields(buf: bytes):
    i = 0
    n = len(buf)
    while i < n:
        start = i
        tag, i = _varint(buf, i)
        key, wire = tag >> 3, tag & 7
        if wire == 0:
            val, i = _varint(buf, i)
        elif wire == 2:
            size, i = _varint(buf, i)
            val = buf[i : i + size]
            i += size
        elif wire in (1, 5):
            size = 8 if wire == 1 else 4
            val = buf[i : i + size]
            i += size
        else:
            raise ValueError(f"Unsupported protobuf wire type {wire}")
        yield _Field(key, wire, val, buf[start:i])


def _make_field(key: int, wire: int, value) -> bytes:
    prefix = _encode_varint((key << 3) | wire)
    if wire == 2:
        return prefix + _encode_varint(len(value)) + value
    if wire == 0:
        return prefix + _encode_varint(int(value))
    return prefix + value


def _values(buf: bytes, key: int, wire: int = 2) -> list:
    return [f.value for f in _fields(buf) if f.key == key and f.wire == wire]


def _at(buf: bytes, *path, default=None):
    for step in path:
        k, idx = step if isinstance(step, tuple) else (step, 0)
        vs = _values(buf, k)
        if len(vs) <= idx:
            return default
        buf = vs[idx]
    return buf


def _scalar(buf: bytes, key: int, wire: int, default):
    vs = _values(buf, key, wire)
    if not vs:
        return default
    return struct.unpack("<f", vs[0])[0] if wire == 5 else vs[0]


def _replace(buf: bytes, path: list, value: bytes) -> bytes:
    if not path:
        return value
    k, wanted = path[0] if isinstance(path[0], tuple) else (path[0], 0)
    out = bytearray()
    count = 0
    found = False
    for f in _fields(buf):
        if f.key == k and f.wire == 2:
            if count == wanted:
                out.extend(_make_field(k, 2, _replace(f.value, path[1:], value)))
                found = True
                count += 1
                continue
            count += 1
        out.extend(f.raw)
    if not found:
        raise KeyError(f"Wire path not found: {path}")
    return bytes(out)


def _put_scalar(buf: bytes, key: int, wire: int, value) -> bytes:
    raw_val = struct.pack("<f", float(value)) if wire == 5 else int(value)
    replacement = _make_field(key, wire, raw_val)
    fs = list(_fields(buf))
    matched = False
    out = bytearray()
    for f in fs:
        if f.key == key:
            out.extend(replacement)
            matched = True
        else:
            out.extend(f.raw)
    if not matched:
        out.extend(replacement)
    return bytes(out)


def _read_data(vroid_path: Path) -> bytes:
    with zipfile.ZipFile(vroid_path, "r") as z:
        return z.read(DATA_ENTRY)


def _write_data(source: Path, dest: Path, data: bytes) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".tmp")
    try:
        with zipfile.ZipFile(source, "r") as src, zipfile.ZipFile(tmp, "w") as out:
            out.comment = src.comment
            for info in src.infolist():
                out.writestr(info, data if info.filename == DATA_ENTRY else src.read(info.filename))
        tmp.replace(dest)
    finally:
        tmp.unlink(missing_ok=True)


def _decode_str(raw: bytes | None) -> str:
    return raw.decode("utf-8", errors="replace") if raw is not None else ""


def _public(row: dict) -> dict:
    return {k: v for k, v in row.items() if not k.startswith("_")}


# ======================================================================
# Texture Layers
# ======================================================================


def _scan_layers(data: bytes) -> list[dict]:
    layers = []
    for i, item in enumerate(_values(data, 4)):
        typename = _decode_str(_at(item, 2))
        part = typename.rsplit(".", 1)[-1]
        native_id = _decode_str(_at(item, 1, 2))
        part_id = f"{part}/{native_id}"
        material = _at(item, 3, 2, default=b"")
        for j, slot in enumerate(_values(material, 5)):
            cid = _decode_str(_at(slot, 1))
            canvas = _at(slot, 6)
            if not canvas:
                continue
            size = [_scalar(canvas, n, 0, 0) for n in (1, 2)]
            canvas_path = [(4, i), 3, 2, (5, j), 6]
            for g, group in enumerate(_values(canvas, 3)):
                for order, layer in enumerate(_values(group, 1)):
                    blob = _at(layer, 7, 2, default=b"")
                    is_png = blob.startswith(b"\x89PNG\r\n\x1a\n")
                    layers.append(
                        {
                            "part": part,
                            "part_id": part_id,
                            "canvas_id": cid,
                            "layer_id": _decode_str(_at(layer, 1)),
                            "name": _decode_str(_at(layer, 2)),
                            "size": size,
                            "group": g,
                            "order": order,
                            "visible": bool(_scalar(layer, 5, 0, 0)),
                            "opacity": round(float(_scalar(layer, 3, 5, 1.0)), 4),
                            "blend_code": int(_scalar(layer, 4, 0, 0)),
                            "bitmap": is_png,
                            "sha256": hashlib.sha256(blob).hexdigest()[:16] if is_png else None,
                            "_path": canvas_path + [(3, g), (1, order)],
                        }
                    )
    return layers


def _resolve_layer(
    layers: list[dict],
    layer_id: str | None = None,
    part: str | None = None,
    name: str | None = None,
) -> dict:
    cand = layers
    if layer_id:
        exact = [r for r in cand if r["layer_id"] == layer_id]
        if len(exact) == 1:
            return exact[0]
        if exact:
            cand = exact
    if part:
        pf = part.casefold()
        sub = (
            [r for r in cand if pf == r["part_id"].casefold() or pf == r["part"].casefold()]
            or [r for r in cand if pf in r["part_id"].casefold() or pf in r["part"].casefold()]
        )
        if sub:
            cand = sub
    if name:
        nf = name.casefold()
        sub = [r for r in cand if nf == r["name"].casefold()] or [r for r in cand if nf in r["name"].casefold()]
        if sub:
            cand = sub
    if len(cand) == 1:
        return cand[0]
    if not cand:
        raise ValueError(f"No matching texture layer (layer_id={layer_id}, part={part}, name={name})")
    sample = [{"part": r["part"], "layer_id": r["layer_id"], "name": r["name"], "size": r["size"]} for r in cand[:10]]
    raise ValueError(f"Ambiguous texture layer ({len(cand)} matches). Specify layer_id or part. Matches: {sample}")


def list_layers(vroid_path: Path, query: str | None = None, bitmap_only: bool = True) -> list[dict]:
    rows = _scan_layers(_read_data(vroid_path))
    if bitmap_only:
        rows = [r for r in rows if r["bitmap"]]
    if query:
        q = query.casefold()
        rows = [
            r
            for r in rows
            if q in r["part"].casefold()
            or q in r["part_id"].casefold()
            or q in r["name"].casefold()
            or q in r["layer_id"].casefold()
        ]
    return [_public(r) for r in rows]


def match_layers_for_part_guess(vroid_path: Path, part_guess: str, material_name: str = "") -> list[dict]:
    """Suggest the best matching embedded .vroid layers for a 3D surface pick hit."""
    rows = [r for r in _scan_layers(_read_data(vroid_path)) if r["bitmap"]]
    keywords = {
        "Eyeliner": ("eyeline", "eyeliner"),
        "Eyelash": ("eyelash",),
        "Eyebrow": ("eyebrow",),
        "Iris": ("iris", "eye"),
        "EyeHighlight": ("highlight",),
        "Sclera": ("eyewhite", "sclera"),
        "Mouth": ("mouth", "lip"),
        "FaceSkin": ("faceskin", "face", "cheek", "skin"),
        "BodySkin": ("bodyskin", "body"),
        "Hair": ("hair",),
        "Outfit": ("tops", "bottoms", "onepiece", "dress", "shoe", "sock", "cloth"),
        "Accessory": ("accessory", "cap", "glasses"),
    }.get(part_guess, (part_guess.lower(),))

    matched = [
        _public(r)
        for r in rows
        if any(k in r["part"].lower() or k in r["name"].lower() for k in keywords)
    ]
    if not matched and material_name:
        tokens = [t for t in material_name.lower().replace("-", "_").split("_") if len(t) >= 3]
        matched = [
            _public(r)
            for r in rows
            if any(t in r["part"].lower() or t in r["name"].lower() for t in tokens)
        ]
    return matched[:12]


def export_layer(
    vroid_path: Path,
    output_path: Path,
    *,
    layer_id: str | None = None,
    part: str | None = None,
    name: str | None = None,
) -> tuple[dict, Image.Image]:
    data = _read_data(vroid_path)
    row = _resolve_layer(_scan_layers(data), layer_id=layer_id, part=part, name=name)
    if not row["bitmap"]:
        raise ValueError(f"Layer '{row['name']}' has no embedded PNG bitmap")
    blob = _at(data, *row["_path"], 7, 2)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_bytes(blob)
    with Image.open(io.BytesIO(blob)) as im:
        img = im.convert("RGBA")
    return {**_public(row), "exported_path": str(output_path), "bytes": len(blob)}, img


def replace_layer(
    vroid_path: Path,
    image_path: Path,
    dest_path: Path | None = None,
    *,
    layer_id: str | None = None,
    part: str | None = None,
    name: str | None = None,
    auto_resize: bool = True,
) -> dict:
    data = _read_data(vroid_path)
    row = _resolve_layer(_scan_layers(data), layer_id=layer_id, part=part, name=name)
    if not row["bitmap"]:
        raise ValueError(f"Layer '{row['name']}' is not an embedded PNG bitmap layer")

    target_w, target_h = row["size"]
    with Image.open(image_path) as src:
        im = src.convert("RGBA")
        if (im.width, im.height) != (target_w, target_h):
            if not auto_resize:
                raise ValueError(f"Image size {im.size} does not match layer size {(target_w, target_h)}")
            im = im.resize((target_w, target_h), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        im.save(buf, "PNG")
        png_bytes = buf.getvalue()

    updated = _replace(data, row["_path"] + [7, 2], png_bytes)
    out = dest_path or vroid_path
    _write_data(vroid_path, out, updated)
    return {
        **_public(row),
        "saved_vroid": str(out),
        "replaced_bytes": len(png_bytes),
        "sha256": hashlib.sha256(png_bytes).hexdigest()[:16],
    }


def paint_stroke(
    vroid_path: Path,
    segments_px: list[list[tuple[float, float]]],
    dest_path: Path | None = None,
    *,
    layer_id: str | None = None,
    part: str | None = None,
    name: str | None = None,
    color: str = "#1a1418",
    width: float = 6.0,
    hardness: float = 0.85,
    opacity: float = 1.0,
    mirror: bool = False,
) -> dict:
    """Paint one or more smooth brush polyline segments directly onto an embedded .vroid PNG layer."""
    data = _read_data(vroid_path)
    row = _resolve_layer(_scan_layers(data), layer_id=layer_id, part=part, name=name)
    if not row["bitmap"]:
        raise ValueError(f"Layer '{row['name']}' is not an embedded PNG bitmap layer")

    blob_path = row["_path"] + [7, 2]
    with Image.open(io.BytesIO(_at(data, *blob_path))) as src:
        im = src.convert("RGBA")
    w, h = im.size
    bw = max(1, min(256, round(float(width))))
    hard = max(0.0, min(1.0, float(hardness)))
    opac = max(0.0, min(1.0, float(opacity)))
    rgba = ImageColor.getcolor(color, "RGBA")

    mask = Image.new("L", (w, h), 0)
    draw = ImageDraw.Draw(mask)
    lines = [
        [(round(max(0, min(w - 1, x))), round(max(0, min(h - 1, y)))) for x, y in seg]
        for seg in segments_px
        if seg
    ]
    if not lines:
        raise ValueError("No valid stroke points to draw")
    if mirror:
        lines = lines + [[(w - 1 - x, y) for x, y in ln] for ln in lines]

    r = (bw - 1) / 2.0
    for ln in lines:
        if len(ln) >= 2:
            draw.line(ln, fill=255, width=bw, joint="curve")
        for x, y in (ln[0], ln[-1]):
            draw.ellipse((x - r, y - r, x + r, y + r), fill=255)
    if hard < 1.0:
        mask = mask.filter(ImageFilter.GaussianBlur((1.0 - hard) * bw / 3.0))

    ink = Image.new("RGBA", (w, h), rgba)
    ink.putalpha(mask.point(lambda a: round(a * opac * rgba[3] / 255.0)))
    painted = Image.alpha_composite(im, ink)
    bbox = ImageChops.difference(im, painted).getbbox()

    buf = io.BytesIO()
    painted.save(buf, "PNG")
    png_bytes = buf.getvalue()
    updated = _replace(data, blob_path, png_bytes)
    out = dest_path or vroid_path
    _write_data(vroid_path, out, updated)
    return {
        **_public(row),
        "saved_vroid": str(out),
        "bounds_px": list(bbox) if bbox else None,
        "segments_drawn": len(lines),
        "color": color,
        "width": bw,
    }


def update_layer(
    vroid_path: Path,
    dest_path: Path | None = None,
    *,
    layer_id: str | None = None,
    part: str | None = None,
    name: str | None = None,
    visible: bool | None = None,
    opacity: float | None = None,
    blend_code: int | None = None,
) -> dict:
    data = _read_data(vroid_path)
    row = _resolve_layer(_scan_layers(data), layer_id=layer_id, part=part, name=name)
    layer_raw = _at(data, *row["_path"])
    if visible is not None:
        layer_raw = _put_scalar(layer_raw, 5, 0, 1 if visible else 0)
    if opacity is not None:
        if not (0.0 <= opacity <= 1.0):
            raise ValueError("opacity must be between 0.0 and 1.0")
        layer_raw = _put_scalar(layer_raw, 3, 5, float(opacity))
    if blend_code is not None:
        layer_raw = _put_scalar(layer_raw, 4, 0, int(blend_code))
    updated = _replace(data, row["_path"], layer_raw)
    out = dest_path or vroid_path
    _write_data(vroid_path, out, updated)
    return {
        **_public(row),
        "visible": row["visible"] if visible is None else bool(visible),
        "opacity": row["opacity"] if opacity is None else float(opacity),
        "blend_code": row["blend_code"] if blend_code is None else int(blend_code),
        "saved_vroid": str(out),
    }


def copy_layers(donor_vroid: Path, target_vroid: Path, dest_path: Path, part_filters: list[str]) -> list[dict]:
    """Copy embedded bitmap PNGs for matching part names from donor_vroid into target_vroid."""
    donor_data = _read_data(donor_vroid)
    target_data = _read_data(target_vroid)
    d_layers = {(r["part"], r["layer_id"]): r for r in _scan_layers(donor_data) if r["bitmap"]}
    t_layers = _scan_layers(target_data)
    flts = [f.casefold() for f in part_filters]
    copied = []
    for tr in t_layers:
        if not tr["bitmap"]:
            continue
        if flts and not any(f in tr["part"].casefold() or f in tr["name"].casefold() for f in flts):
            continue
        dr = d_layers.get((tr["part"], tr["layer_id"]))
        if not dr or dr["sha256"] == tr["sha256"] or dr["size"] != tr["size"]:
            continue
        blob = _at(donor_data, *dr["_path"], 7, 2)
        target_data = _replace(target_data, tr["_path"] + [7, 2], blob)
        copied.append({"part": tr["part"], "layer_id": tr["layer_id"], "name": tr["name"]})
    if copied:
        _write_data(target_vroid, dest_path, target_data)
    return copied


# ======================================================================
# Hair Strands & Accessories (N00 protobuf records)
# ======================================================================


def _vec3(raw: bytes) -> list[float]:
    return [round(float(_scalar(raw, k, 5, 0.0)), 5) for k in (1, 2, 3)]


def _scan_hair_strands(data: bytes) -> list[dict]:
    out = []
    for i, item in enumerate(_values(data, 4)):
        typename = _decode_str(_at(item, 2))
        part = typename.rsplit(".", 1)[-1]
        if "Hair" not in part:
            continue
        native_id = _decode_str(_at(item, 1, 2))
        part_id = f"{part}/{native_id}"
        section = [(4, i), 3, 4, 2]
        raw = _at(data, *section, default=b"")
        for g, wrap in enumerate(_values(raw, 4)):
            group = _at(wrap, 1)
            if not group:
                continue
            gid = _decode_str(_at(group, 1))
            gname = _decode_str(_at(group, 10, 4))
            for j, wrapper in enumerate(_values(group, 5)):
                strand = _at(wrapper, 3, 1)
                if not strand:
                    continue
                kind = _decode_str(_at(strand, 7, 2, 1))
                sid = _decode_str(_at(strand, 1))
                if not sid or "BrushHair" not in kind:
                    continue
                controls = []
                for p in _values(strand, 4):
                    v = _at(p, 1)
                    if v is None or any(f.key not in (1, 2, 3) or f.wire != 5 for f in _fields(v)):
                        controls = []
                        break
                    controls.append(_vec3(v))
                if controls:
                    cx = round(sum(c[0] for c in controls) / len(controls), 5)
                    cy = round(sum(c[1] for c in controls) / len(controls), 5)
                    cz = round(sum(c[2] for c in controls) / len(controls), 5)
                    out.append(
                        {
                            "index": len(out),
                            "part": part,
                            "part_id": part_id,
                            "group_id": gid,
                            "group": gname,
                            "strand_id": sid,
                            "name": _decode_str(_at(strand, 7, 4)),
                            "point_count": len(controls),
                            "centroid": [cx, cy, cz],
                            "control_points": controls,
                            "_path": section + [(4, g), 1, (5, j), 3, 1],
                        }
                    )
    return out


def _scan_accessories(data: bytes) -> list[dict]:
    out = []
    for i, item in enumerate(_values(data, 4)):
        typename = _decode_str(_at(item, 2))
        part = typename.rsplit(".", 1)[-1]
        if "Accessory" not in part and part != "BaseballCap":
            continue
        native_id = _decode_str(_at(item, 1, 2))
        part_id = f"{part}/{native_id}"
        tpath = [(4, i), 3, 4, 1, 2, 1, 2, 1]
        vec = _at(data, *tpath)
        trans = None
        if vec is not None and set((f.key, f.wire) for f in _fields(vec)).issubset({(1, 5), (2, 5), (3, 5)}):
            trans = _vec3(vec)
        out.append(
            {
                "index": len(out),
                "part": part,
                "part_id": part_id,
                "translation": trans,
                "movable": trans is not None,
                "_path": tpath if trans is not None else None,
            }
        )
    return out


def list_hair_and_accessories(vroid_path: Path, query: str | None = None, include_points: bool = False) -> dict:
    data = _read_data(vroid_path)
    strands = _scan_hair_strands(data)
    accs = _scan_accessories(data)
    if query:
        q = query.casefold()
        strands = [
            s
            for s in strands
            if q in s["part"].casefold()
            or q in s["group"].casefold()
            or q in s["name"].casefold()
            or q in s["strand_id"].casefold()
        ]
        accs = [a for a in accs if q in a["part"].casefold() or q in a["part_id"].casefold()]
    pub_strands = []
    for s in strands:
        d = _public(s)
        if not include_points:
            d.pop("control_points", None)
        pub_strands.append(d)
    return {"strands": pub_strands, "accessories": [_public(a) for a in accs]}


def find_strand(vroid_path: Path, strand_id: str | None = None, index: int | None = None, name: str | None = None) -> dict:
    data = _read_data(vroid_path)
    strands = _scan_hair_strands(data)
    if index is not None:
        if 0 <= index < len(strands):
            return _public(strands[index])
        raise ValueError(f"Strand index {index} out of range (0..{len(strands) - 1})")
    if strand_id:
        m = [s for s in strands if s["strand_id"] == strand_id]
        if len(m) == 1:
            return _public(m[0])
    if name:
        q = name.casefold()
        m = [s for s in strands if q in s["name"].casefold() or q in s["group"].casefold()]
        if len(m) == 1:
            return _public(m[0])
    raise ValueError(f"Strand not uniquely found (index={index}, strand_id={strand_id}, name={name}). Total strands: {len(strands)}")


def move_hair_strand(
    vroid_path: Path,
    dest_path: Path,
    delta: list[float],
    *,
    strand_id: str | None = None,
    index: int | None = None,
    name: str | None = None,
    point_index: int | None = None,
    point_indices: list[int] | None = None,
    falloff_radius: int = 0,
) -> dict:
    """Translate a brush hair strand (whole strand, specific points, or 1 point with smooth Gaussian falloff)."""
    if len(delta) != 3:
        raise ValueError("delta must be [dx, dy, dz]")
    dx, dy, dz = [max(-0.35, min(0.35, float(v))) for v in delta]
    data = _read_data(vroid_path)
    strands = _scan_hair_strands(data)
    if index is not None:
        if not (0 <= index < len(strands)):
            raise ValueError(f"Strand index {index} out of range")
        strand = strands[index]
    elif strand_id:
        m = [s for s in strands if s["strand_id"] == strand_id]
        if len(m) != 1:
            raise ValueError(f"Strand '{strand_id}' not found")
        strand = m[0]
    elif name:
        q = name.casefold()
        m = [s for s in strands if q in s["name"].casefold() or q in s["group"].casefold()]
        if len(m) != 1:
            raise ValueError(f"Strand name '{name}' matched {len(m)} strands")
        strand = m[0]
    else:
        raise ValueError("Provide strand `index`, `strand_id`, or `name`")

    n = len(strand["control_points"])
    weights = [0.0] * n
    if point_index is not None:
        if not (0 <= point_index < n):
            raise ValueError(f"point_index {point_index} out of range (0..{n - 1})")
        if falloff_radius > 0:
            sigma = max(1.0, falloff_radius / 1.5)
            for i in range(n):
                dist = abs(i - point_index)
                if dist <= falloff_radius:
                    weights[i] = math.exp(-0.5 * (dist / sigma) ** 2)
        else:
            weights[point_index] = 1.0
    elif point_indices is not None:
        for pi in point_indices:
            if not (0 <= pi < n):
                raise ValueError(f"point index {pi} out of range (0..{n - 1})")
            weights[pi] = 1.0
    else:
        weights = [1.0] * n  # Whole strand move

    new_points = []
    for i, old in enumerate(strand["control_points"]):
        w = weights[i]
        if w > 0.0:
            nxt = [old[0] + dx * w, old[1] + dy * w, old[2] + dz * w]
            p_path = strand["_path"] + [(4, i), 1]
            rec = _at(data, *p_path)
            for k, v in enumerate(nxt):
                rec = _put_scalar(rec, k + 1, 5, v)
            data = _replace(data, p_path, rec)
            new_points.append([round(v, 5) for v in nxt])
        else:
            new_points.append(old)

    _write_data(vroid_path, dest_path, data)
    new_centroid = [
        round(sum(c[0] for c in new_points) / len(new_points), 5),
        round(sum(c[1] for c in new_points) / len(new_points), 5),
        round(sum(c[2] for c in new_points) / len(new_points), 5),
    ]
    return {
        **_public(strand),
        "centroid": new_centroid,
        "control_points": new_points,
        "applied_delta": [dx, dy, dz],
        "affected_points": [i for i, w in enumerate(weights) if w > 0],
        "saved_vroid": str(dest_path),
    }


def move_accessory(
    vroid_path: Path,
    dest_path: Path,
    delta: list[float],
    *,
    part_id: str | None = None,
    index: int | None = None,
) -> dict:
    if len(delta) != 3:
        raise ValueError("delta must be [dx, dy, dz]")
    dx, dy, dz = [max(-1.0, min(1.0, float(v))) for v in delta]
    data = _read_data(vroid_path)
    all_accs = _scan_accessories(data)
    movable_accs = [a for a in all_accs if a["movable"]]
    if not movable_accs:
        raise ValueError("No movable accessory template record found in this .vroid")
    if index is not None:
        if not (0 <= index < len(all_accs)):
            raise ValueError(f"Accessory index {index} out of range (0..{len(all_accs) - 1})")
        acc = all_accs[index]
        if not acc["movable"]:
            raise ValueError(f"Accessory index {index} ({acc['part']}) has no movable transform; movable indices: {[a['index'] for a in movable_accs]}")
    elif part_id:
        m = [a for a in movable_accs if a["part_id"] == part_id or a["part"].casefold() == part_id.casefold()]
        if len(m) != 1:
            raise ValueError(f"Movable accessory '{part_id}' matched {len(m)} records")
        acc = m[0]
    elif len(movable_accs) == 1:
        acc = movable_accs[0]
    else:
        raise ValueError(f"Multiple movable accessories found; specify `index` or `part_id`: {[_public(a) for a in movable_accs]}")

    old = acc["translation"]
    nxt = [round(old[0] + dx, 5), round(old[1] + dy, 5), round(old[2] + dz, 5)]
    rec = _at(data, *acc["_path"])
    for k, v in enumerate(nxt):
        rec = _put_scalar(rec, k + 1, 5, v)
    data = _replace(data, acc["_path"], rec)
    _write_data(vroid_path, dest_path, data)
    return {**_public(acc), "before": old, "after": nxt, "saved_vroid": str(dest_path)}


# ======================================================================
# Pure-Python VRM GLB Header Inspection
# ======================================================================


def inspect_vrm_header(vrm_path: Path) -> dict:
    blob = vrm_path.read_bytes()
    if len(blob) < 20:
        raise ValueError("VRM file too small")
    magic, glb_ver, total_len = struct.unpack_from("<4sII", blob, 0)
    if magic != b"glTF" or glb_ver != 2 or total_len != len(blob):
        raise ValueError("Invalid GLB container header")
    json_len, json_tag = struct.unpack_from("<I4s", blob, 12)
    if json_tag != b"JSON":
        raise ValueError("First GLB chunk is not JSON")
    gltf = json.loads(blob[20 : 20 + json_len])
    ext = gltf.get("extensions", {})
    if "VRMC_vrm" in ext:
        vrm_ver = ext["VRMC_vrm"].get("specVersion", "1.0")
        meta = ext["VRMC_vrm"].get("meta", {})
    elif "VRM" in ext:
        vrm_ver = "0.0"
        meta = ext["VRM"].get("meta", {})
    else:
        raise ValueError("No VRM extension found in GLB")
    triangles = 0
    for mesh in gltf.get("meshes", []):
        for prim in mesh.get("primitives", []):
            acc_idx = prim["indices"] if "indices" in prim else prim["attributes"]["POSITION"]
            count = gltf["accessors"][acc_idx]["count"]
            mode = prim.get("mode", 4)
            triangles += count // 3 if mode == 4 else max(count - 2, 0) if mode in (5, 6) else 0
    return {
        "vrm_version": vrm_ver,
        "bytes": len(blob),
        "meshes": len(gltf.get("meshes", [])),
        "materials": len(gltf.get("materials", [])),
        "textures": len(gltf.get("textures", [])),
        "triangles": triangles,
        "meta": {k: v for k, v in meta.items() if k in ("name", "title", "authors", "author", "version")},
    }
