"""Resolve natural facial edits and constrain them against projected native landmarks."""

import math
import re
from bridge import BridgeError
from tools import _find_param, _format_param_value
import vroid_zip as wire

# Stable native key fragments also work with Studio's Japanese and English labels.
FACIAL = {
    "outer_eye": (
        "Eye Sets",
        "EyeOutsideUp",
        "眼尾 眼尾高度 外眼角 外眼角高度 outer_canthus outer_corner outer_eye_height outer_corner_height",
    ),
    "inner_eye": (
        "Eye Sets",
        "EyeInsideUp",
        "内眼角 眼头 内眼角高度 inner_corner inner_eye_height inner_corner_height",
    ),
    "eye_spacing": ("Eye Sets", "EyePosOut", "眼距 瞳距 eye_distance eye_separation"),
    "eye_width": ("Eye Sets", "EyeSizeXShrink", "眼宽 眼睛宽度"),
    "eye_height": ("Eye Sets", "EyeSizeYShrink", "眼高 眼睛高度"),
    "eye_y": ("Eye Sets", "EyePosDown", "眼位 眼睛位置"),
    "jaw_narrow": ("Skin", "MandibleSize", "下颌 收下颌 下颌宽度 瘦下颌 narrow_jaw jaw jaw_width"),
    "chin_round": ("Skin", "ChinRoundness", "圆下巴 颏底 圆润颏底 下巴圆度 round_chin"),
    "chin_width": ("Skin", "ChinSharp|", "下巴宽度 颏宽 chin_tip_width"),
    "cheek_fullness": ("Skin", "ChinFullCheeked", "脸颊饱满 苹果肌 颊部 cheek_volume"),
    "cheek_height": ("Skin", "FacelineDown", "脸颊高度"),
    "lip_width": ("Mouth", "MouthNarrow|", "唇宽 嘴宽 mouth_width"),
    "iris_left": ("Irises", "左目", "左瞳 左瞳色 左眼颜色 left_iris left_eye_color"),
    "iris_right": ("Irises", "右目", "右瞳 右瞳色 右眼颜色 right_iris right_eye_color"),
}
ALIASES = {alias.casefold(): k for k, (_, _, names) in FACIAL.items() for alias in [k, *names.split()]}
SECTIONS = {
    "脸": "Face",
    "脸部": "Face",
    "五官": "Face",
    "面部": "Face",
    "头发": "Hairstyle",
    "发型": "Hairstyle",
    "服装": "Outfit",
    "衣服": "Outfit",
    "身体": "Body",
}
CATEGORIES = {
    "眼睛": "Eye Sets",
    "眼型": "Eye Sets",
    "脸型": "Skin",
    "脸部": "Face Sets",
    "皮肤": "Skin",
    "瞳孔": "Irises",
    "虹膜": "Irises",
    "眼线": "Eyeliner",
    "嘴": "Mouth",
    "嘴唇": "Lips",
    "前发": "Front",
    "刘海": "Front",
    "后发": "Back",
    "眉毛": "Eyebrows",
}


def semantic(name):
    low = str(name).strip().casefold().replace(" ", "_")
    key = ALIASES.get(low)
    if not key and len(low) > 2:
        matches = {k for a, k in ALIASES.items() if low in a}
        if len(matches) == 1:
            key = matches.pop()
    return key


def prepare(bridge, a):
    args = dict(a)
    raw = a.get("params") or {}
    rows = [{"param": k, "value": v} for k, v in raw.items()] if isinstance(raw, dict) else raw
    entries = []
    for e in rows:
        e = dict(e)
        name = e.get("param") or e.get("key") or e.get("path") or e.get("label")
        side = e.get("side", a.get("side", "both"))
        if side not in ("both", "left", "right"):
            raise BridgeError("side must be both, left or right")
        if side != "both" and str(name).lower() in ("iris", "iris_color", "瞳色", "瞳孔颜色"):
            name = "iris_" + side
        key = semantic(name)
        if key:
            cat, needle, _ = FACIAL[key]
            _, _, tab = bridge.get_tab("Face", cat)
            if key.startswith("iris_"):
                suffix = key.split("_")[-1]
                names = (needle, suffix + " eye", suffix, "l eye" if suffix == "left" else "r eye")
                matches = [v for v in tab["parameters"] if v["label"].casefold() in names]
                if len(matches) != 1:
                    raise BridgeError(f"Cannot resolve native {key} color slot")
                row = matches[0]
            else:
                row = _find_param(tab, needle)
            e.update(section="Face", category=cat, param=row["path"])
        if side != "both" and key != "iris_" + side:
            # Other native split sliders may explicitly carry a side in their labels.
            label = e.get("param", str(name)).lower()
            if ("左" if side == "left" else "右") not in label and not re.search(
                r"(?<![a-z])" + side + r"(?![a-z])", label
            ):
                raise BridgeError(
                    f"{name} is a symmetric native slider. Side-specific edits are available for iris color and surface paint."
                )
        if not (key or e.get("section") or a.get("section") or "/" in str(name)):
            e.update(section="Face", category="Face Sets")
        entries.append(e)
    if entries:
        args["params"] = entries
    return args


def native_disk(path):
    out = {}
    for rec in wire._values(wire._read_data(path), 4):
        part = wire._decode_str(wire._at(rec, 2)).split(".")[-1]
        for raw in wire._values(wire._at(rec, 3, 5, default=b""), 2):
            k = wire._decode_str(wire._at(raw, 1))
            out[part + "/" + k] = wire._scalar(raw, 2, 5, 0.0)
        for raw in wire._values(wire._at(rec, 3, 2, default=b""), 2):
            c = wire._at(raw, 3)
            if c is not None:
                k = wire._decode_str(wire._at(raw, 1))
                out[part + "/" + k] = [wire._scalar(c, j, 5, 0.0) for j in range(1, 5)]
    return out


GUARDS = {
    "eye_spacing": (["pupil_l", "pupil_r"], ["eye_spacing"]),
    "inner_corners": (["inner_l", "inner_r"], ["inner_eye", "eye_width", "eye_spacing", "eye_y"]),
    "cheek_fullness": (["face_40_l", "face_40_r"], ["cheek_fullness", "cheek_height"]),
}
GUARD_ALIAS = {
    "眼距": "eye_spacing",
    "瞳距": "eye_spacing",
    "eye_distance": "eye_spacing",
    "内眼角": "inner_corners",
    "inner_eye": "inner_corners",
    "脸颊": "cheek_fullness",
    "脸颊饱满": "cheek_fullness",
}


def _linear(a, b):
    n = len(b)
    for col in range(n):
        piv = max(range(col, n), key=lambda i: abs(a[i][col]))
        a[piv], a[col] = a[col], a[piv]
        b[piv], b[col] = b[col], b[piv]
        denom = a[col][col]
        if abs(denom) < 1e-9:
            return [0] * n
        for j in range(col, n):
            a[col][j] /= denom
        b[col] /= denom
        for i in range(n):
            if i == col:
                continue
            k = a[i][col]
            for j in range(col, n):
                a[i][j] -= k * a[col][j]
            b[i] -= k * b[col]
    return b


def constrain(bench, names, start, requested, tol):
    names = [GUARD_ALIAS.get(k, k) for k in names]
    protected = list(dict.fromkeys(p for k in names for p in GUARDS.get(k, ([k], []))[0]))
    if any(k not in start for k in protected):
        raise BridgeError(f"Unknown protection point. Available: {list(GUARDS)} or a named landmark")

    def residual():
        marks = bench.frame(pixels=False, marks=True)[0]["marks"]
        return [marks[k][axis] - start[k][axis] for k in protected for axis in (0, 1)]

    def distance(r):
        return max(math.hypot(*r[i : i + 2]) for i in range(0, len(r), 2))

    first = residual()
    if distance(first) <= tol:
        return {
            "met": True,
            "max_drift_px": round(distance(first), 4),
            "tolerance_px": tol,
            "requested_fraction": 1.0,
            "iterations": 0,
            "points": protected,
        }
    controls = []
    for key in dict.fromkeys(d for n in names if n in GUARDS for d in GUARDS[n][1]):
        props = prepare(bench.bridge, {"params": {key: 0}})["params"][0]
        section, category, tab = bench.bridge.get_tab(props["section"], props["category"], refresh=True)
        row = _find_param(tab, props["param"])
        if all(x["path"] != row["path"] for x in requested):
            controls.append((row, section, category))

    def put(row, sec, cat, value):
        val = _format_param_value(row, value)
        bench.native("set_sliders", ops=[{"section": sec, "category": cat, "index": row["path"], "value": val}])
        bench.bridge.invalidate_cache(sec, keep_categories=True)
        return float(val)

    vals = [float(r["value"]) for r, _, _ in controls]
    derivations = 0
    r = residual()
    for _ in range(2):
        if distance(r) <= tol or not controls:
            break
        columns = []
        for i, (row, sec, cat) in enumerate(controls):
            h = 0.025 if vals[i] + 0.025 <= row["max"] else -0.025
            put(row, sec, cat, vals[i] + h)
            trial = residual()
            columns.append([(x - y) / h for x, y in zip(trial, r)])
            put(row, sec, cat, vals[i])
        gram = [
            [sum(a * b for a, b in zip(u, v)) + (0.035 if i == j else 0) for j, v in enumerate(columns)]
            for i, u in enumerate(columns)
        ]
        rhs = [-sum(a * b for a, b in zip(c, r)) for c in columns]
        step = _linear(gram, rhs)
        previous = vals[:]
        for i, c in enumerate(controls):
            vals[i] = put(*c, vals[i] + min(0.2, max(-0.2, step[i])))
        new = residual()
        derivations += 1
        if distance(new) >= distance(r):
            for i, c in enumerate(controls):
                vals[i] = put(*c, previous[i])
            break
        r = new
    # Reduce the edit and its fitted compensators together. Each trial is one
    # native batch; accepted fractions are measured on the live mesh.
    fraction = 1.0
    if distance(r) > tol:
        entries = [(c[0], c[1], c[2], float(c[0]["value"]), v) for c, v in zip(controls, vals)]
        for rec in requested:
            if isinstance(rec["before"], (int, float)):
                _, _, tab = bench.bridge.get_tab(rec["section"], rec["category"])
                entries.append(
                    (
                        _find_param(tab, rec["path"]),
                        rec["section"],
                        rec["category"],
                        rec["before"],
                        float(rec["requested"]),
                    )
                )

        def trial(frac):
            ops = [
                {
                    "section": sec,
                    "category": cat,
                    "index": row["path"],
                    "value": _format_param_value(row, old + (end - old) * frac),
                }
                for row, sec, cat, old, end in entries
            ]
            if ops:
                bench.native("set_sliders", ops=ops)
            return residual()

        high, low = 1.0, 0.0
        candidate = min(0.9, 0.9 * tol / max(distance(r), 1e-8))
        for _ in range(6):
            tested = trial(candidate)
            if distance(tested) <= tol:
                low = candidate
            else:
                high = candidate
            if high - low < 0.008:
                break
            candidate = (high + low) / 2
        fraction = low
        r = trial(fraction)
        for _, sec, _, _, _ in entries:
            bench.bridge.invalidate_cache(sec, keep_categories=True)
    return {
        "met": distance(r) <= tol,
        "max_drift_px": round(distance(r), 4),
        "tolerance_px": tol,
        "requested_fraction": fraction,
        "iterations": derivations,
        "points": protected,
    }
