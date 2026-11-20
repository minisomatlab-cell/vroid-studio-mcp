"""One shared native base, compact named deltas, and N00 part-level adoption."""

import base64
import difflib
import json
from pathlib import Path
import re
import zlib

import vroid_zip as wire

SPLIT = re.compile(b"[\x00-\x03][\x00-\x03]")
REGIONS = {
    "眼睛": "eyes",
    "眼型": "eyes",
    "下巴": "chin",
    "下颌": "chin",
    "脸型": "face",
    "头发": "hair",
    "发饰": "accessory",
    "嘴": "mouth",
    "皮肤": "skin",
}


def _chunks(blob):
    start = 0
    while start < len(blob):
        match = SPLIT.search(blob, start + 2048, start + 32768)
        end = match.end() if match else min(start + 32768, len(blob))
        yield blob[start:end]
        start = end


def delta(base, version):
    a, b = list(_chunks(base)), list(_chunks(version))
    offsets = [0]
    for c in a:
        offsets.append(offsets[-1] + len(c))
    ops = []

    def literal(data):
        if data:
            ops.append(base64.b64encode(data).decode("ascii"))

    for kind, i, j, m, n in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if kind == "equal":
            ops.append([offsets[i], offsets[j]])
        else:
            src, dst = base[offsets[i] : offsets[j]], b"".join(b[m:n])
            # Preserve short matching edges inside a changed block.
            stop = min(len(src), len(dst))
            left = 0
            while left < stop and src[left] == dst[left]:
                left += 1
            right = 0
            while right < stop - left and src[-right - 1] == dst[-right - 1]:
                right += 1
            if left:
                ops.append([offsets[i], offsets[i] + left])
            literal(dst[left : len(dst) - right])
            if right:
                ops.append([offsets[j] - right, offsets[j]])
    return zlib.compress(json.dumps(ops, separators=(",", ":")).encode(), 3)


def restore(base, patch):
    return b"".join(
        base[x[0] : x[1]] if isinstance(x, list) else base64.b64decode(x)
        for x in json.loads(zlib.decompress(patch))
    )


def _text(data, *path):
    return wire._decode_str(wire._at(data, *path))


def _kind(record):
    return _text(record, 2).split(".")[-1]


def _chosen(part, regions):
    name = part.lower()
    for region in regions:
        if region == name:
            return True
        if region == "eyes" and (
            name.startswith(("eye", "iris", "sclera", "gaze")) and not name.startswith("eyebrow")
        ):
            return True
        if region in ("chin", "face") and name == "faceshape":
            return True
        if region == "hair" and (name.startswith("hair") or name == "basehair"):
            return True
        if region == "mouth" and name.startswith(("mouth", "lip", "tooth")):
            return True
        if region == "skin" and "skin" in name:
            return True
        if region == "accessory" and (
            "accessory" in name or name in ("baseballcap", "ribbon", "glasses", "catears")
        ):
            return True
    return False


def _chin(current, donor):
    def selected(k):
        return k.startswith(("chin", "mandible")) and k != "chinFullCheeked"

    path = [3, 5]
    a, b = wire._at(current, *path), wire._at(donor, *path)
    if a is None or b is None:
        raise ValueError("This FaceShape record has no native jaw parameters")
    keep = [f.raw for f in wire._fields(a) if not (f.key == 2 and f.wire == 2 and selected(_text(f.value, 1)))]
    keep += [f.raw for f in wire._fields(b) if f.key == 2 and f.wire == 2 and selected(_text(f.value, 1))]
    return wire._replace(current, path, b"".join(keep))


def adopt(current, donor, regions):
    regions = {REGIONS.get(r, r).lower() for r in regions}
    parts = lambda data: [(_kind(r), _text(r, 1, 2), r) for r in wire._values(data, 4)]
    old, new = parts(current), parts(donor)
    oldids = {i for p, i, _ in old if _chosen(p, regions)}
    newids = {i for p, i, _ in new if _chosen(p, regions)}
    if not oldids and not newids:
        raise ValueError(f"No matching native parts for {sorted(regions)}")
    replacements = {i: r for _, i, r in new if i in newids}
    if "chin" in regions and not regions.intersection(("face", "faceshape")):
        for part, ident, r in old:
            if part == "FaceShape":
                d = next((x for p, _, x in new if p == part), None)
                if d is None:
                    raise ValueError("Donor has no FaceShape")
                # Jaw weights belong to the current FaceShape even if the donor used another preset.
                replacements = {i: x for i, x in replacements.items() if _kind(x) != "FaceShape"}
                replacements[ident] = _chin(r, d)

    def refs(group):
        return {_text(r, 2) for r in wire._values(group, 4)}

    dg = list(wire._values(donor, 5))
    used = set()
    wrote = set()
    output = []
    for f in wire._fields(current):
        if f.key == 4 and f.wire == 2 and _text(f.value, 1, 2) in oldids:
            ident = _text(f.value, 1, 2)
            if ident in replacements:
                output.append(wire._make_field(4, 2, replacements[ident]))
                wrote.add(ident)
        elif f.key == 5 and f.wire == 2 and refs(f.value) & oldids:
            group = f.value
            candidates = [
                (i, g)
                for i, g in enumerate(dg)
                if i not in used
                and (_text(g, 1, 2) == _text(group, 1, 2) or (_kind(g) == _kind(group) and refs(g) & newids))
            ]
            exact = [x for x in candidates if _text(x[1], 1, 2) == _text(group, 1, 2)]
            candidates = exact or candidates
            if not candidates and refs(group) <= oldids:
                continue
            if len(candidates) != 1:
                raise ValueError(f"Cannot uniquely match mixed preset group {_kind(group)}")
            index, g = candidates[0]
            used.add(index)
            if refs(group) <= oldids and refs(g) <= newids and "chin" not in regions:
                group = g
            elif refs(group) != refs(g):

                def keep_fields(src, ids, take):
                    return [
                        x.raw
                        for x in wire._fields(src)
                        if x.key in (4, 5) and ((_text(x.value, 2) in ids) == take)
                    ]

                group = b"".join(
                    [x.raw for x in wire._fields(group) if x.key not in (4, 5)]
                    + keep_fields(group, oldids, False)
                    + keep_fields(g, newids, True)
                )
            output.append(wire._make_field(5, 2, group))
        else:
            output.append(f.raw)
    output.extend(wire._make_field(4, 2, r) for i, r in replacements.items() if i not in wrote)
    output.extend(
        wire._make_field(5, 2, g) for i, g in enumerate(dg) if i not in used and refs(g) and refs(g) <= newids
    )
    return b"".join(output)


class Branches:
    def __init__(self, folder):
        self.folder = Path(folder)
        self.basefile = self.folder / "base.z"

    def path(self, name):
        if not name or any(c in name for c in '<>:"/\\|?*') or name.rstrip(" .") != name:
            raise ValueError("Choose a simple branch name")
        return self.folder / (name + ".vbranch")

    def capture(self, name, data):
        path = self.path(name)
        self.folder.mkdir(parents=True, exist_ok=True)
        if not self.basefile.exists():
            packed = zlib.compress(data, 3)
            temp = self.basefile.with_suffix(".tmp")
            temp.write_bytes(packed)
            temp.replace(self.basefile)
        patch = delta(zlib.decompress(self.basefile.read_bytes()), data)
        tmp = path.with_suffix(".tmp")
        tmp.write_bytes(patch)
        tmp.replace(path)
        return {
            "name": name,
            "delta_bytes": len(patch),
            "shared_base_bytes": self.basefile.stat().st_size,
            "folder": str(self.folder),
        }

    def read(self, name):
        return restore(zlib.decompress(self.basefile.read_bytes()), self.path(name).read_bytes())

    def names(self):
        return [p.stem for p in sorted(self.folder.glob("*.vbranch"))]
