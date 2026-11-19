"""Three-way merge of identified scalar/bitmap records. Each merge starts at the current side."""

from collections import defaultdict
from native_file import at, catalog, one, public, put_float, replace, require, WRITABLE


def plan(base, current, donor, parts):
    require(parts, "EMPTY_PARTS", "Specify native part names or part IDs")
    b, c, d = [catalog(data) for data in (base, current, donor)]
    available = {r[k] for r in b["parts"] for k in ("part", "part_id")}
    require(not (set(parts) - available), "UNKNOWN_PART", str(set(parts) - available))
    selected = lambda r: r["part"] in parts or r["part_id"] in parts
    changes = []
    conflicts = []
    shared = []
    unchanged = []
    merged = current
    for kind, id_keys in (
        ("parameters", ("part_id", "key")),
        ("layers", ("part_id", "canvas_id", "layer_id")),
    ):
        lists = []
        for source in (b, c, d):
            m = {}
            for row in source[kind]:
                key = tuple(row[k] for k in id_keys)
                if selected(row):
                    require(key not in m, "AMBIGUOUS_NATIVE_ID", str(key), "conflict")
                    m[key] = row
            lists.append(m)
        for key in sorted(set(lists[0]) | set(lists[1]) | set(lists[2])):
            rows = [m.get(key) for m in lists]
            if not all(rows):
                conflicts.append({"identity": key, "reason": "addition_deletion_or_changed_native_id"})
                continue
            prop = "value" if kind == "parameters" else "content_sha256"
            x, y, z = [r[prop] for r in rows]
            if x == z:
                continue
            item = {"identity": key, "kind": kind, "baseline": x, "current": y, "donor": z}
            br, cr, dr = rows
            dep = []
            if kind == "layers":
                dep = [
                    public(r)
                    for r in c["canvases"]
                    if r["canvas_id"] == cr["canvas_id"] and r["part_id"] != cr["part_id"]
                ]
                if dep:
                    item["shared_dependencies"] = dep
                    shared.extend(dep)
            if y == z:
                unchanged.append(item)
                continue
            if x != y:
                conflicts.append(dict(item, reason="both_changed"))
                continue
            if kind == "parameters":
                if cr["key"] not in WRITABLE:
                    conflicts.append(dict(item, reason="unvalidated_parameter"))
                    continue
                updated = put_float(at(merged, *cr["_path"]), 2, z)
                merged = replace(merged, cr["_path"], updated)
            else:
                if dep:
                    conflicts.append(dict(item, reason="shared_canvas", dependencies=dep))
                    continue
                if not all(r["bitmap"] for r in rows) or not br["size"] == cr["size"] == dr["size"]:
                    conflicts.append(dict(item, reason="layer_layout_changed"))
                    continue
                merged = replace(merged, cr["_path"] + [7, 2], at(donor, *dr["_path"], 7, 2))
            changes.append(item)
    # A whole-part request must never silently omit a donor change in an opaque field.
    base_parts = {r["part_id"]: r for r in b["parts"] if selected(r)}
    for name, side in (("current", c), ("donor", d)):
        for removed in base_parts.keys() - {r["part_id"] for r in side["parts"]}:
            conflicts.append({"identity": removed, "reason": "selected_part_missing", "side": name})
    for dr in filter(selected, d["parts"]):
        br = base_parts.get(dr["part_id"])
        if not br:
            conflicts.append({"identity": dr["part_id"], "reason": "part_added"})
            continue
        patched = at(donor, *dr["_path"])
        if patched == at(base, *br["_path"]):
            continue
        for kind, id_key, extra in (("parameters", "key", []), ("layers", "layer_id", [7, 2])):
            old = {r[id_key]: r for r in b[kind] if r["part_id"] == br["part_id"]}
            for r in d[kind]:
                if r["part_id"] != dr["part_id"] or r[id_key] not in old:
                    continue
                bp = old[r[id_key]]
                dp = r["_path"][len(dr["_path"]) :] + extra
                if kind == "layers" and (not r["bitmap"] or not bp["bitmap"]):
                    continue
                original = at(base, *bp["_path"], *extra)
                if kind == "parameters":
                    # Keep any unknown children/additions in the donor record visible to this check.
                    from native_file import fields

                    prior = at(donor, *r["_path"])
                    strip = lambda x: b"".join(f.raw for f in fields(x) if f.key != 2)
                    if strip(prior) != strip(original):
                        continue
                patched = replace(patched, dp, original)
        if patched != at(base, *br["_path"]):
            conflicts.append(
                {"identity": dr["part_id"], "reason": "unexplained_donor_record_or_dependency_change"}
            )
    return merged, {
        "changes": changes,
        "already_applied": unchanged,
        "conflicts": conflicts,
        "shared": shared,
        "scope": "same-baseline known scalar and embedded layer records",
    }
