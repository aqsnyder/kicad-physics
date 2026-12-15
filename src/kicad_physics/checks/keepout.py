"""Keep-outs: is an area that must stay clear of copper clear, on every layer?

An antenna needs the board under and around it free of copper on all layers, and so do a few other parts
(a crystal's pads over a quiet plane cut-out, an isolation gap, a creepage slot). KiCad's rule areas keep
the router and the zone filler out, layer by layer, where someone drew them. This check asks the question
from the other end: here is the area the data sheet wants clear, is there copper in it on any layer? The
area is given in the sidecar file as a margin around a part, as a box, or as a rule area named in the
board, and whatever copper lies inside is listed by layer and net and drawn.
"""
import fnmatch
from pathlib import Path

import numpy as np
import shapely
from shapely.geometry import Polygon, box

from .clearance import _items
from .loop import slug

KEYS = ("name", "around", "margin_mm", "box", "area", "layers", "allow_nets", "allow_parts", "max_mm2")
REACH = 20.0                                        # mm: how far outside the area the nearest copper is looked for
SLIVER = 1e-4                                       # mm2: less copper than this is a shape touching the edge


class KeepoutError(Exception):
    pass


def _number(c, key, default):
    v = c.get(key, default)
    if isinstance(v, bool) or not isinstance(v, (int, float)) or v < 0:
        raise KeepoutError(f"{key} must be a number of zero or more, not {v!r}")
    return float(v)


def _names(c, key):
    v = c.get(key, [])
    if not (isinstance(v, list) and all(isinstance(s, str) for s in v)):
        raise KeepoutError(f"{key} must be a list of names or patterns")
    return v


def area_of(board, c):
    """(the area as a shape, what it is in words, the part it is around or None) for one [[keepout]] table."""
    unknown = sorted(set(c) - set(KEYS))
    if unknown:
        raise KeepoutError(f"a [[keepout]] has no entry {unknown[0]!r} (it takes {', '.join(KEYS)})")
    given = [k for k in ("around", "box", "area") if k in c]
    if len(given) != 1:
        raise KeepoutError("give the area one way: `around` (a part), `box` (x0, y0, x1, y1 in mm) or `area` "
                           "(the name of a rule area in the board)")
    margin = _number(c, "margin_mm", 0.0)
    if "around" in c:
        ref = c["around"]
        pads = [p for (r, _), ps in board.pads.items() if r == ref for p in ps]
        if not isinstance(ref, str) or not pads:
            raise KeepoutError(f"no part {ref!r} on the board")
        from ..geometry import pad_skel
        shapes = [g.buffer(r, quad_segs=8) if r > 0 else g for g, r in map(pad_skel, pads)]
        x0, y0, x1, y1 = shapely.unary_union(shapes).bounds
        return (box(x0 - margin, y0 - margin, x1 + margin, y1 + margin),
                f"{margin:g} mm round the pads of {ref}", ref)
    if "box" in c:
        v = c["box"]
        if not (isinstance(v, list) and len(v) == 4 and all(isinstance(n, (int, float)) and not isinstance(n, bool) for n in v)):
            raise KeepoutError("box must be four numbers: x0, y0, x1, y1 in board millimetres")
        x0, x1 = sorted((v[0], v[2]))
        y0, y1 = sorted((v[1], v[3]))
        if x1 - x0 <= 0 or y1 - y0 <= 0:
            raise KeepoutError("box has no area")
        return box(x0 - margin, y0 - margin, x1 + margin, y1 + margin), "a box" + (f" widened by {margin:g} mm" if margin else ""), None
    name = c["area"]
    found = [a for a in board.areas if a.name == name]
    if not isinstance(name, str) or not found:
        named = sorted({a.name for a in board.areas if a.name})
        raise KeepoutError(f"no rule area named {name!r} in the board" + (f" (it has {', '.join(named)})" if named
                                                                         else " (none of its rule areas has a name)"))
    from ..geometry import clean
    shape = clean(shapely.unary_union([clean(Polygon(a.pts)) for a in found]))
    if margin:
        shape = shape.buffer(margin, join_style="mitre")
    return shape, f"the rule area {name}" + (f" widened by {margin:g} mm" if margin else ""), None


def _kinds(whats):
    """'a pour, 2 tracks and pad C4:1' from the pieces' own names."""
    count = {}
    for w in whats:
        count[w] = count.get(w, 0) + 1
    words = []
    for w, n in count.items():
        if n == 1 or w.startswith("pad "):
            words.append(w)
        else:
            words.append(f"{n} {w[2:]}s" if w.startswith("a ") else f"{n} of {w}")
    return ", ".join(words[:-1]) + (" and " if len(words) > 1 else "") + words[-1]


def _one(board, copper, c, items):
    """One [[keepout]] table. Returns (result, what to draw)."""
    name = c.get("name")
    if not isinstance(name, str) or not name:
        raise KeepoutError("a [[keepout]] needs a name")
    area, what, ref = area_of(board, c)
    patterns = _names(c, "layers") or ["*"]
    layers = [layer for layer in board.copper if any(fnmatch.fnmatchcase(layer, p) for p in patterns)]
    if not layers:
        raise KeepoutError(f"no copper layer of the board is named in layers = {patterns}")
    allow_nets, allow_parts = _names(c, "allow_nets"), _names(c, "allow_parts") + ([ref] if ref else [])
    limit = _number(c, "max_mm2", 0.0)
    rows, drawn, notes = [], {}, []
    for layer in layers:
        shape, r, of, pad, kind, part, nets = items(layer)
        inside, allowed, near = {}, [], None
        if len(shape):
            gap = shapely.distance(shape, area) - r
            for i in np.flatnonzero(gap < REACH):
                net = nets[of[i]]
                ok = (bool(net) and any(fnmatch.fnmatchcase(net, p) for p in allow_nets)) or (
                    pad[i] and any(fnmatch.fnmatchcase(part[i], p) for p in allow_parts))
                if gap[i] > 0:
                    if not ok:
                        near = gap[i] if near is None else min(near, gap[i])
                    continue
                solid = shape[i].buffer(r[i], quad_segs=8) if r[i] > 0 else shape[i]
                piece = solid.intersection(area)
                if piece.area <= SLIVER:
                    if not ok:
                        near = 0.0 if near is None else min(near, 0.0)
                    continue
                if ok:
                    allowed.append(piece)
                else:
                    inside.setdefault(net, []).append((piece, kind[i]))
        found = []
        for net in sorted(inside):
            pieces = shapely.unary_union([p for p, _ in inside[net]])
            found.append({"net": net, "mm2": round(float(pieces.area), 3), "what": _kinds([k for _, k in inside[net]])})
        found.sort(key=lambda f: -f["mm2"])                 # the most copper first
        every = shapely.unary_union([p for ps in inside.values() for p, _ in ps]) if inside else Polygon()
        row = {"layer": layer, "copper_mm2": round(float(every.area), 3), "copper": found}
        if not found and near is not None:
            row["nearest_mm"] = round(float(near), 3)
        rows.append(row)
        drawn[layer] = (every, shapely.unary_union(allowed) if allowed else Polygon())
    total = round(sum(row["copper_mm2"] for row in rows), 3)
    x0, y0, x1, y1 = area.bounds
    res = {"name": name, "status": "over" if total > limit + SLIVER else "ok", "what": what,
           "box": [round(v, 3) for v in (x0, y0, x1, y1)], "area_mm2": round(float(area.area), 2),
           "copper_mm2": total, "max_mm2": limit, "layers": rows, "notes": notes}
    if ref:
        res["around"] = ref
        notes.append(f"the area is drawn from the pads of {ref}: a part whose body reaches beyond its pads needs the "
                     "margin measured from the pads, or a `box`")
    if allow_nets or c.get("allow_parts"):
        res["allowed"] = {"nets": allow_nets, "parts": _names(c, "allow_parts")}
    return res, (area, drawn)


def run(board, copper, cfg):
    """Every [[keepout]] of the sidecar file. Returns [(result, what to draw or None)]."""
    nets = copper.nets() + [""]
    cache = {}

    def items(layer):
        if layer not in cache:
            cache[layer] = (*_items(copper, layer, nets), nets)
        return cache[layer]
    out = []
    for n, c in enumerate(cfg.get("keepout", []), 1):
        try:
            out.append(_one(board, copper, c, items))
        except KeepoutError as e:
            name = c.get("name") if isinstance(c.get("name"), str) and c.get("name") else f"keepout {n}"
            out.append(({"name": name, "status": "error", "detail": str(e), "layers": [], "notes": []}, None))
    return out


HEAD = ["Keep-out", "Area", "Size (mm)", "Layers", "Copper inside, all layers (mm²)", "Where", "Nearest copper outside (mm)",
        "Result"]
LISTED = 6                                          # nets named for a layer in the record; the rest are counted
WORDS = {"ok": "ok", "over": "COPPER INSIDE", "error": "ERROR"}


def _where(r):
    hit = [row for row in r["layers"] if row["copper"]]
    if not hit:
        return "–"
    return "; ".join(f"{row['layer']}: " + (", ".join(f"`{c['net'] or '(no net)'}` ({c['what']})" for c in row["copper"])
                                            if len(row["copper"]) <= 2 else f"{len(row['copper'])} nets")
                     for row in hit)


def _nearest(r):
    near = [(row["nearest_mm"], row["layer"]) for row in r["layers"] if "nearest_mm" in row]
    if not near:
        return "–" if r["copper_mm2"] else f"none within {REACH:g}"
    mm, layer = min(near)
    return f"{mm:.2f} on {layer}"


def rows(results):
    out = []
    for r in results:
        if r["status"] == "error":
            out.append([r["name"], "–", "–", "–", "–", "–", "–", f"ERROR: {r['detail']}"])
            continue
        x0, y0, x1, y1 = r["box"]
        result = WORDS[r["status"]]
        if r["status"] == "ok" and r["copper_mm2"]:
            result = f"ok: within {r['max_mm2']:g} mm²"
        out.append([r["name"], r["what"], f"{x1 - x0:.1f} × {y1 - y0:.1f}", str(len(r["layers"])), f"{r['copper_mm2']:.2f}",
                    _where(r), _nearest(r), result])
    return out


def headline(results):
    bad = [r for r in results if r["status"] != "ok"]
    n = len(results)
    if not bad:
        return f"{'The keep-out is' if n == 1 else f'All {n} keep-outs are'} clear of copper on every layer asked"
    return f"{len(bad)} of {n} keep-out{'s' if n != 1 else ''} {'has' if len(bad) == 1 else 'have'} copper inside or could not be checked"


def table(results):
    from .rail import markdown
    return markdown(HEAD, rows(results))


def since(prev, results, board_sha):
    """What moved since the record `prev` (an earlier summary.json, or None): each keep-out's earlier
    copper and result."""
    if not prev or "keepouts" not in prev:
        return None
    old = {r.get("name"): r for r in prev["keepouts"]}
    out = []
    for r in results:
        o = old.pop(r["name"], None)
        if o is None:
            out.append({"name": r["name"], "change": "new"})
            continue
        a, b = r.get("copper_mm2"), o.get("copper_mm2")
        moved = r["status"] != o.get("status") or (a is None) != (b is None) or (a is not None and abs(a - b) > 0.005)
        out.append({"name": r["name"], "change": "moved" if moved else "same", "was_copper_mm2": b,
                    "was_status": o.get("status")})
    return {"record": prev.get("generated"), "board_changed": (prev.get("board") or {}).get("sha256") != board_sha,
            "keepouts": out, "removed": sorted(n for n in old if n)}


def since_lines(s, results):
    from .. import report
    if s is None:
        return []
    now = {r["name"]: r for r in results}
    out = []
    for row in s["keepouts"]:
        r = now[row["name"]]
        if row["change"] == "new":
            out.append(f"{row['name']}: new, not in that record")
        elif row["change"] == "moved":
            parts = []
            a, b = r.get("copper_mm2"), row["was_copper_mm2"]
            if a is not None and b is not None and abs(a - b) > 0.005:
                parts.append(f"{a:.2f} mm² of copper inside, was {b:.2f}")
            if r["status"] != row["was_status"]:
                parts.append(f"now {WORDS.get(r['status'], r['status']).lower()}, was "
                             f"{WORDS.get(row['was_status'], str(row['was_status'])).lower()}")
            out.append(f"{row['name']}: " + "; ".join(parts))
    out += [f"{name}: in that record, not in the sidecar file now" for name in s["removed"]]
    if not out:
        return [f"No keep-out has changed since {report.since_head(s)}."]
    return [f"Since {report.since_head(s)}:"] + [f"- {line}" for line in out]


LAYER_HEAD = ["Layer", "Copper inside (mm²)", "What", "Nearest copper outside (mm)"]


def layer_rows(r):
    out = []
    for row in r["layers"]:
        what = "; ".join(f"`{c['net'] or '(no net)'}`: {c['what']}, {c['mm2']:.2f} mm²" for c in row["copper"][:LISTED]) or "nothing"
        if len(row["copper"]) > LISTED:
            what += f"; and {len(row['copper']) - LISTED} more nets with less"
        near = f"{row['nearest_mm']:.2f}" if "nearest_mm" in row else ("–" if row["copper"] else f"none within {REACH:g}")
        out.append([row["layer"], f"{row['copper_mm2']:.2f}", what, near])
    return out


def write_record(folder, board, copper, solved, prov, sidecar, moved=None):
    """Write the study record. Returns the path of report.html."""
    from .. import plot, report
    rec = report.Record(folder)
    rec.save("inputs/" + Path(sidecar).name, Path(sidecar).read_text(encoding="utf-8"))
    results = [r for r, _ in solved]
    ok = all(r["status"] == "ok" for r in results)
    blocks = [("status", ok, headline(results)),
              ("p", "Each keep-out is an area that must hold no copper: tracks, pads, vias and pours of any net, and "
                    "copper with no net, on every copper layer unless `layers` names fewer. Copper of the nets and "
                    "the pads of the parts it allows does not count, and neither do the pads of the part the area "
                    "is drawn around."),
              ("table", HEAD, rows(results))]
    lines = since_lines(moved, results)
    if lines:
        blocks.append(("p", lines[0]))
        if len(lines) > 1:
            blocks.append(("list", [line[2:] for line in lines[1:]]))
    for n, (r, draw) in enumerate(solved, 1):
        if r["status"] == "error":
            continue
        blocks += [("h", r["name"]),
                   ("p", f"The area is {r['what']}: from ({r['box'][0]:.2f}, {r['box'][1]:.2f}) to ({r['box'][2]:.2f}, "
                         f"{r['box'][3]:.2f}) mm, {r['area_mm2']:g} mm²."
                         + (f" Allowed inside: {', '.join(f'`{x}`' for x in r['allowed']['nets'] + r['allowed']['parts'])}."
                            if "allowed" in r else "")),
                   ("table", LAYER_HEAD, layer_rows(r))]
        name = f"keepout{n}_{slug(r['name'])[:48]}.png"
        if plot.keepout(board, copper, r, draw, rec.dir / name):
            r["plot"] = name
            blocks.append(("img", name, f"{r['name']}: the copper on each layer, and what of it lies inside the area"))
        if r["notes"]:
            blocks.append(("list", r["notes"]))
    blocks += [("h", "Where this came from"),
               ("table", ["", ""], [list(row) for row in report.provenance_rows(prov)])]
    if board.notes:
        blocks += [("h", "Reader notes"), ("list", board.notes)]
    summary = dict(prov, check="keepout", status="ok" if ok else "fail", keepouts=results)
    if moved is not None:
        summary["keepouts_since"] = moved
    return rec.write(f"Keep-outs: {board.path.stem}", blocks, summary)
