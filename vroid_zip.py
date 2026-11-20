"""Lightweight .vroid (v1model/data.bin protobuf wire) texture layer editor + VRM GLB header reader.

Untouched protobuf fields and unrelated ZIP entries are preserved byte-for-byte.
"""

from __future__ import annotations

from dataclasses import dataclass
import io
import json
from pathlib import Path
import struct
import zipfile
from PIL import Image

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
                            "_path": canvas_path + [(3, g), (1, order)],
                        }
                    )
    return layers


def _public(row: dict) -> dict:
    return {k: v for k, v in row.items() if not k.startswith("_")}


def _resolve_layer(layers: list[dict], layer_id: str | None = None, part: str | None = None, name: str | None = None) -> dict:
    cand = layers
    if layer_id:
        cand = [r for r in cand if r["layer_id"] == layer_id]
    if part:
        pf = part.casefold()
        exact = [r for r in cand if pf in (r["part_id"].casefold(),r["part"].casefold())]
        cand = exact or [r for r in cand if pf in r["part_id"].casefold()]
    if name:
        nf = name.casefold()
        cand = [r for r in cand if nf == r["name"].casefold()] or [r for r in cand if nf in r["name"].casefold()]
    if len(cand) == 1:
        return cand[0]
    if not cand:
        raise ValueError(f"No matching texture layer (layer_id={layer_id}, part={part}, name={name})")
    sample = [{"part": r["part"], "part_id": r["part_id"], "layer_id": r["layer_id"], "name": r["name"]} for r in cand[:10]]
    raise ValueError(f"Ambiguous texture layer ({len(cand)} matches). Specify layer_id or part. Matches: {sample}")


def list_layers(vroid_path: Path, query: str | None = None, bitmap_only: bool = True) -> list[dict]:
    data = _read_data(vroid_path)
    rows = _scan_layers(data)
    if bitmap_only:
        rows = [r for r in rows if r["bitmap"]]
    if query:
        q = query.casefold()
        rows = [
            r for r in rows
            if q in r["part"].casefold()
            or q in r["part_id"].casefold()
            or q in r["name"].casefold()
            or q in r["layer_id"].casefold()
        ]
    return [_public(r) for r in rows]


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


def inspect_vrm_header(vrm_path: Path) -> dict:
    """Fast pure-Python GLB/VRM header inspection (zero external dependencies)."""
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
