"""Return paths: where the current that comes back under a track cannot follow it.

A signal's return current runs in the plane next to its track, right under it. Where that plane has a
slot, a gap between two pours or an edge under the track, the return has to go round, and the loop that
opens there is what radiates, picks up noise and couples into its neighbours. This check finds those
places from the copper alone. It solves nothing: it is a screen that says where to look, and the loop
check can then put a number on the worst of them.

For every track it finds the stretches with no plane copper under them on the copper layer above or the
one below, and says what kind each is:

    split   the track leaves one piece of plane and comes down over another: the return has no way across
    gap     it crosses a hole in one piece of plane: the return goes round the hole (`way_mm`)
    off     it runs off the plane's edge and stays off
    via     it changes layer, and nothing close by lets the return change plane with it: a via of the
            planes' net where both planes are on one net, a part between the two nets (a capacitor)
            where they are not
"""
import fnmatch
import math
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import shapely
from shapely.geometry import Point

EPS = 1e-4          # mm: a run ends on a plane's edge when it is this close to it
SLIVER = 0.02       # mm: a shorter run is rounding, not a gap
PROBE = 1.0         # mm beyond a via's land within which a plane counts as the one beside the via
NUMBERS = {"plane_mm2": 50.0, "min_way_mm": 2.0, "min_run_mm": 2.0, "via_reach_mm": 5.0}
LISTS = ("planes", "nets", "ignore", "accept")
ORDER = {"split": 0, "gap": 1, "off": 2, "via": 3}
KINDS = {"split": "crosses a split", "gap": "crosses a gap", "off": "runs off the plane",
         "via": "changes layer with no return path close by"}
COUNTED = {"split": ("crossing of a split", "crossings of a split"), "gap": ("crossing of a gap", "crossings of a gap"),
           "off": ("run off the plane", "runs off the plane"),
           "via": ("layer change with no return path close by", "layer changes with no return path close by")}


class ReturnsError(Exception):
    pass


def settings(cfg):
    """The [returns] table of the sidecar file, checked, with the defaults filled in."""
    t = cfg.get("returns", {})
    if not isinstance(t, dict):
        raise ReturnsError("[returns] must be a table")
    unknown = sorted(set(t) - set(NUMBERS) - set(LISTS) - {"max_listed"})
    if unknown:
        raise ReturnsError(f"[returns] has no entry {unknown[0]!r} (it takes {', '.join([*LISTS, *NUMBERS, 'max_listed'])})")
    st = {}
    for k in LISTS:
        v = t.get(k)
        if v is not None and not (isinstance(v, list) and all(isinstance(s, str) for s in v)):
            raise ReturnsError(f"{k} must be a list of net names or patterns, such as [\"GND\", \"/usb/*\"]")
        st[k] = v
    for k, default in NUMBERS.items():
        v = t.get(k, default)
        if isinstance(v, bool) or not isinstance(v, (int, float)) or v < 0:
            raise ReturnsError(f"{k} must be a number of zero or more, not {v!r}")
        st[k] = float(v)
    v = t.get("max_listed")
    if v is not None and (isinstance(v, bool) or not isinstance(v, int) or v < 0):
        raise ReturnsError(f"max_listed must be a whole number of zero or more, not {v!r}")
    st["max_listed"] = v
    return st


def _match(net, patterns):
    return any(fnmatch.fnmatchcase(net, p) for p in patterns)


@dataclass
class Plane:
    """The return planes of one copper layer: each piece of poured copper that counts as one."""
    layer: str
    pieces: list            # polygons
    nets: list              # the net of each
    union: object           # all of them as one shape
    rings: object           # every edge of every piece, the holes' too
    ring_piece: object      # the piece each ring belongs to
    ring_tree: object
    piece_tree: object

    def name(self, k):
        return f"{self.nets[k]} on {self.layer}"


def find_planes(board, copper, st):
    """layer -> Plane, for the layers that have one. With `planes` in the sidecar file, the pours of those
    nets; without, every pour of at least plane_mm2."""
    nets_on = {}
    for f in board.fills:
        if f.net:
            nets_on.setdefault(f.layer, set()).add(f.net)
    out = {}
    for layer in board.copper:
        pieces, nets = [], []
        for net in sorted(nets_on.get(layer, ())):
            if st["planes"] is not None and not _match(net, st["planes"]):
                continue
            u = copper.layer(net, layer).union()
            for g in getattr(u, "geoms", [u]):
                if g.geom_type == "Polygon" and g.area >= (1.0 if st["planes"] is not None else st["plane_mm2"]):
                    pieces.append(g)
                    nets.append(net)
        if not pieces:
            continue
        rings, owner = [], []
        for k, g in enumerate(pieces):
            for ring in [g.exterior, *g.interiors]:
                rings.append(ring)
                owner.append(k)
        union = shapely.unary_union(pieces)
        shapely.prepare(union)
        out[layer] = Plane(layer, pieces, nets, union, np.array(rings + [None], dtype=object)[:-1], np.array(owner),
                           shapely.STRtree(rings), shapely.STRtree(pieces))
    return out


def _components(geoms):
    """The stretches of track in `geoms` as connected groups of lines: [(lines, tips)], where a tip is an
    end that nothing else in the group joins."""
    merged = shapely.line_merge(shapely.unary_union(geoms))
    chains = [g for g in getattr(merged, "geoms", [merged]) if g.geom_type == "LineString" and g.length > 0]
    parent = list(range(len(chains)))

    def root(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i
    at = {}
    ends = []
    for i, c in enumerate(chains):
        pair = [(round(x, 6), round(y, 6)) for x, y in (c.coords[0], c.coords[-1])]
        ends.append(pair)
        for p in pair:
            if p in at:
                parent[root(i)] = root(at[p])
            else:
                at[p] = i
    groups = {}
    for i in range(len(chains)):
        groups.setdefault(root(i), []).append(i)
    out = []
    for members in groups.values():
        count = Counter(p for i in members for p in ends[i])
        out.append(([chains[i] for i in members], [p for p, n in count.items() if n == 1]))
    return out


def _exits(tips, refs):
    """For each tip that lies on the edge of a plane: (point, [(plane, ring index)])."""
    out = []
    for p in tips:
        pt = Point(p)
        rings = [(pl, int(k)) for pl in refs for k in pl.ring_tree.query(pt, predicate="dwithin", distance=EPS)]
        if rings:
            out.append((pt, rings))
    return out


def _judge(exits):
    """What a stretch with no plane under it is, from the plane edges it ends on. Returns
    (kind, way round in mm or None, [the pieces of plane at its ends])."""
    if len(exits) < 2:
        return "off", None, [pl.name(pl.ring_piece[k]) for _, rings in exits for pl, k in rings[:1]]
    best = None
    for i in range(len(exits)):
        for j in range(i + 1, min(len(exits), 6)):
            (pa, ra), (pb, rb) = exits[i], exits[j]
            ways = []
            for pl, ka in ra:
                for pl2, kb in rb:
                    if pl is pl2 and pl.ring_piece[ka] == pl.ring_piece[kb]:
                        if ka == kb:
                            ring = pl.rings[ka]
                            d = abs(ring.project(pa) - ring.project(pb))
                            ways.append((min(d, ring.length - d), pl.name(pl.ring_piece[ka])))
                        else:
                            ways.append((math.inf, pl.name(pl.ring_piece[ka])))
            if ways:
                way, name = min(ways)
                cand = (1, way, "gap", [name])
            else:
                a, b = (pl.name(pl.ring_piece[k]) for pl, k in (ra[0], rb[0]))
                cand = (2, 1.0 if a.split(" on ")[0] != b.split(" on ")[0] else 0.0, "split", [a, b])
            if best is None or cand[:2] > best[:2]:
                best = cand
    _, way, kind, names = best
    return kind, (way if kind == "gap" and math.isfinite(way) else None), names


def _what(kind, names, f):
    if kind == "gap":
        return f"over a gap in {names[0]}"
    if kind == "split":
        a, b = names
        if a == b:
            return f"between two pieces of {a}"
        return f"from {a} to {b}"
    if kind == "off":
        return f"off the edge of {names[0]}" if names else "with no plane near it"
    return f


def _crossings(board, planes, wanted, st, notes):
    """Every stretch of screened track with no plane under it. Returns (per-layer rows, findings, drawing
    data per layer)."""
    layers, found, draw = [], [], {}
    for k, layer in enumerate(board.copper):
        tracks = [t for t in board.tracks if t.layer == layer and wanted(t.net)
                  and math.hypot(t.x2 - t.x1, t.y2 - t.y1) > 1e-6]
        if not tracks:
            continue
        lines = shapely.linestrings([[(t.x1, t.y1), (t.x2, t.y2)] for t in tracks])
        total = float(shapely.length(lines).sum())
        refs = [planes[board.copper[i]] for i in (k - 1, k + 1) if 0 <= i < len(board.copper)
                and board.copper[i] in planes]
        if not refs:
            notes.append(f"{layer} has no plane on a layer next to it, so its {total:.0f} mm of track were not screened")
            continue
        under = refs[0].union
        if len(refs) > 1:
            under = shapely.unary_union([r.union for r in refs])
            shapely.prepare(under)
        bare = ~shapely.covers(under, lines)
        by_net = {}
        for t, g in zip([t for t, b in zip(tracks, bare) if b], shapely.difference(lines[bare], under)):
            if not g.is_empty:
                by_net.setdefault(t.net, []).append(g)
        off, runs = 0.0, []
        for net in sorted(by_net):
            for chains, tips in _components(by_net[net]):
                run = sum(c.length for c in chains)
                if run < SLIVER:
                    continue
                off += run
                kind, way, names = _judge(_exits(tips, refs))
                geom = chains[0] if len(chains) == 1 else shapely.MultiLineString(chains)
                listed = (kind == "split" or (kind == "gap" and (way is None or way >= st["min_way_mm"]))
                          or (kind == "off" and run >= st["min_run_mm"]))
                runs.append((geom, listed))
                if not listed:
                    continue
                mid = max(chains, key=lambda c: c.length).interpolate(0.5, normalized=True)
                f = {"kind": kind, "net": net, "layer": layer, "x": round(mid.x, 3), "y": round(mid.y, 3),
                     "run_mm": round(run, 2), "what": _what(kind, names, None)}
                if kind == "gap" and way is not None:
                    f["way_mm"] = round(way, 1)
                if kind == "split":
                    f["other_net"] = names[0].split(" on ")[0] != names[1].split(" on ")[0]
                found.append(f)
        layers.append({"layer": layer, "planes": [r.layer for r in refs], "track_mm": round(total, 1),
                       "off_mm": round(off, 1)})
        draw[layer] = {"refs": refs, "lines": lines, "runs": runs}
    return layers, found, draw


def _layer_changes(board, planes, wanted, st):
    """Vias where a screened net changes layer and its return cannot change plane close by. Returns
    ({judged: how many layer changes needed a return path, median_mm and worst_mm: how far theirs is},
    findings)."""
    from scipy.spatial import cKDTree
    index = {name: k for k, name in enumerate(board.copper)}
    ends = {}
    for t in board.tracks:
        if wanted(t.net):
            ends.setdefault(t.layer, []).append((t.x1, t.y1, t.net))
            ends.setdefault(t.layer, []).append((t.x2, t.y2, t.net))
    trees = {layer: (cKDTree([(x, y) for x, y, _ in pts]), [n for _, _, n in pts]) for layer, pts in ends.items()}
    stitch = {}                             # net -> [(x, y, first layer index, last layer index)]
    for v in board.vias:
        if v.layers[0] in index and v.layers[1] in index:
            i, j = sorted((index[v.layers[0]], index[v.layers[1]]))
            stitch.setdefault(v.net, []).append((v.x, v.y, i, j))
    for p in board.all_pads():
        if p.drill > 0 and p.layers:
            ks = [index[name] for name in p.layers if name in index]
            if ks:
                stitch.setdefault(p.net, []).append((p.x, p.y, min(ks), max(ks)))
    stitch = {net: np.array(rows) for net, rows in stitch.items()}
    by_part = {}
    for (ref, _), pads in board.pads.items():
        by_part.setdefault(ref, []).extend(pads)
    between = {}                            # (net, net) -> [(x, y, ref)]: parts with pads on just those two nets
    for ref, pads in by_part.items():
        pair = sorted({p.net for p in pads})
        if len(pair) == 2 and all(pair):
            between.setdefault(tuple(pair), []).append(
                (sum(p.x for p in pads) / len(pads), sum(p.y for p in pads) / len(pads), ref))

    def beside(layer, pt, reach):
        """The pieces of plane next to `layer` at the via: {(plane layer, piece index): net}."""
        k = index[layer]
        out = {}
        for i in (k - 1, k + 1):
            pl = planes.get(board.copper[i]) if 0 <= i < len(board.copper) else None
            if pl is not None:
                for piece in pl.piece_tree.query(pt, predicate="dwithin", distance=reach):
                    out[(pl.layer, int(piece))] = pl.nets[int(piece)]
        return out
    judged, found, reach = 0, [], []
    for v in board.vias:
        if not wanted(v.net) or v.layers[0] not in index or v.layers[1] not in index:
            continue
        touched = []
        for layer in board.layers_between(*v.layers):
            if layer in trees:
                tree, nets = trees[layer]
                if any(nets[i] == v.net for i in tree.query_ball_point((v.x, v.y), v.size / 2 + EPS)):
                    touched.append(layer)
        if len(touched) < 2:
            continue
        la, lb = touched[0], touched[-1]
        pt = Point(v.x, v.y)
        ra, rb = beside(la, pt, v.size / 2 + PROBE), beside(lb, pt, v.size / 2 + PROBE)
        if not ra or not rb or set(ra) & set(rb):
            continue                        # nothing to judge, or the same plane serves both layers
        judged += 1
        common = sorted(set(ra.values()) & set(rb.values()))
        f = {"kind": "via", "net": v.net, "layer": f"{la} to {lb}", "x": round(v.x, 3), "y": round(v.y, 3)}
        if not common:
            a, b = sorted(set(ra.values())), sorted(set(rb.values()))
            best, ref = math.inf, None
            for pair in {tuple(sorted((x, y))) for x in a for y in b}:
                for px, py, name in between.get(pair, ()):
                    d = math.hypot(px - v.x, py - v.y)
                    if d < best:
                        best, ref = d, name
            reach.append(best)
            if best <= st["via_reach_mm"]:
                continue
            f["what"] = f"its planes are {' and '.join(a)} on one side and {' and '.join(b)} on the other, and "
            if ref is None:
                f["what"] += "no part joins them"
            else:
                f.update(far_mm=round(best, 1))
                f["what"] += f"the nearest part between them, {ref}, is {best:.1f} mm away"
            found.append(f)
            continue
        best = math.inf
        for net in common:
            la_planes = [index[layer] for (layer, _), n in ra.items() if n == net]
            lb_planes = [index[layer] for (layer, _), n in rb.items() if n == net]
            lo, hi = min(la_planes + lb_planes), max(la_planes + lb_planes)
            rows = stitch.get(net)
            if rows is None:
                continue
            ok = (rows[:, 2] <= lo) & (rows[:, 3] >= hi)
            if ok.any():
                best = min(best, float(np.hypot(rows[ok, 0] - v.x, rows[ok, 1] - v.y).min()))
        reach.append(best)
        if best <= st["via_reach_mm"]:
            continue
        name = " or ".join(common)
        if math.isfinite(best):
            f.update(far_mm=round(best, 1), what=f"the nearest {name} via is {best:.1f} mm away")
        else:
            f["what"] = f"no {name} via joins the planes on the two sides"
        found.append(f)
    near = sorted(d for d in reach if math.isfinite(d))
    stats = {"judged": judged}
    if near:
        stats.update(median_mm=round(float(np.median(near)), 1), worst_mm=round(near[-1], 1))
    return stats, found


def run(board, copper, cfg):
    """Screen the board. Returns (result, drawing data)."""
    try:
        st = settings(cfg)
    except ReturnsError as e:
        return {"status": "error", "detail": str(e), "findings": [], "listed": 0}, {}
    planes = find_planes(board, copper, st)
    if not planes:
        why = ("no pour on the board is on a net named in `planes`" if st["planes"] is not None else
               f"no pour on the board is as large as plane_mm2 = {st['plane_mm2']:g}; name the plane nets in `planes`")
        return {"status": "error", "detail": why, "findings": [], "listed": 0}, {}
    plane_nets = {n for pl in planes.values() for n in pl.nets}
    nets, ignore, accept = st["nets"] or ["*"], st["ignore"] or [], st["accept"] or []

    def wanted(net):
        return bool(net) and net not in plane_nets and _match(net, nets) and not _match(net, ignore)
    notes = []
    layers, found, draw = _crossings(board, planes, wanted, st, notes)
    changes, far = _layer_changes(board, planes, wanted, st)
    found += far
    found.sort(key=lambda f: (ORDER[f["kind"]], not f.get("other_net", False),
                              -(f.get("way_mm") or f.get("far_mm") or f.get("run_mm") or 1e9), f["net"], f["x"], f["y"]))
    for n, f in enumerate(found, 1):
        f["n"] = n
        f["accepted"] = _match(f["net"], accept)
    listed = sum(not f["accepted"] for f in found)
    track = sum(row["track_mm"] for row in layers)
    off = sum(row["off_mm"] for row in layers)
    if not layers:
        notes.append("no track was screened: every track is on a plane's own net, left out by `nets` or `ignore`, or "
                     "on a layer with no plane next to it")
    res = {"status": "over" if st["max_listed"] is not None and listed > st["max_listed"] else "ok",
           "track_mm": round(track, 1), "off_mm": round(off, 1), "layers": layers,
           "planes": [{"layer": pl.layer, "net": net, "pieces": pl.nets.count(net),
                       "mm2": round(sum(g.area for g, n in zip(pl.pieces, pl.nets) if n == net), 1)}
                      for pl in planes.values() for net in sorted(set(pl.nets))],
           "findings": found, "listed": listed, "accepted": len(found) - listed,
           "counts": {k: sum(f["kind"] == k for f in found) for k in ORDER},
           "layer_changes": changes, "max_listed": st["max_listed"],
           "settings": {k: st[k] for k in NUMBERS}, "notes": notes}
    return res, draw


def _where(f):
    return f"{f['x']:.1f}, {f['y']:.1f}"


HEAD = ["#", "Net", "Layer", "It", "No plane for (mm)", "Way round (mm)", "At (mm)"]


def rows(found):
    out = []
    for f in found:
        what = f"{KINDS[f['kind']]}: {f['what']}" + (" (accepted)" if f["accepted"] else "")
        out.append([str(f["n"]), f["net"], f["layer"], what, f"{f['run_mm']:.1f}" if "run_mm" in f else "–",
                    f"{f['way_mm']:.0f}" if "way_mm" in f else "–", _where(f)])
    return out


def headline(res):
    if res["status"] == "error":
        return f"The return paths could not be screened: {res['detail']}"
    n, lim = res["listed"], res["max_listed"]
    if not res["layers"]:
        return "No track was screened, so there is nothing to say about the return paths"
    if not res["findings"]:
        return "Every screened track has a plane under it, and every layer change has a return path close by"
    parts = [f"{c} {COUNTED[k][c != 1]}" for k, c in res["counts"].items() if c]
    text = f"{len(res['findings'])} place{'s' if len(res['findings']) != 1 else ''} to look at: " + ", ".join(parts)
    if res["accepted"]:
        text += f"; {res['accepted']} accepted"
    if lim is None:
        return text + ". No limit is set, so this is a list, not a failure"
    return text + (f". Over the limit of {lim}" if n > lim else f". Within the limit of {lim}")


def _changes(res):
    c = res["layer_changes"]
    text = f"{c['judged']} layer change{'s' if c['judged'] != 1 else ''} need{'s' if c['judged'] == 1 else ''} a return path"
    if "median_mm" in c:
        text += f" (the nearest is {c['median_mm']:g} mm away at the median, {c['worst_mm']:g} mm at worst)"
    return text


def table(res, most=30):
    """The result as text: a line of totals, then the worst `most` places as a Markdown table."""
    if res["status"] == "error":
        return f"Return paths: ERROR: {res['detail']}"
    pct = 100 * res["off_mm"] / res["track_mm"] if res["track_mm"] else 0
    out = [f"Return paths: {res['track_mm']:,.0f} mm of track screened on {len(res['layers'])} layer"
           f"{'s' if len(res['layers']) != 1 else ''}, {res['off_mm']:,.1f} mm ({pct:.0f} %) with no plane under it; "
           f"{_changes(res)}.", headline(res) + "."]
    found = res["findings"]
    if found:
        out += ["", "| " + " | ".join(HEAD) + " |", "|" + "---|" * len(HEAD)]
        out += ["| " + " | ".join(r) + " |" for r in rows(found[:most])]
        if len(found) > most:
            out.append(f"\nand {len(found) - most} more in the study record.")
    return "\n".join(out)


def _key(f):
    return f["kind"], f["net"], f["layer"]


def since(prev, res, board_sha):
    """What changed since the record `prev` (an earlier summary.json, or None): the places that are new and
    the ones that are gone, counted by kind, net and layer."""
    old = (prev or {}).get("returns")
    if not old or "findings" not in old:
        return None
    was, now = Counter(_key(f) for f in old["findings"]), Counter(_key(f) for f in res["findings"])

    def listing(c):
        return [{"kind": k, "net": n, "layer": layer, "count": c[(k, n, layer)]} for k, n, layer in sorted(c)]
    return {"record": prev.get("generated"), "board_changed": (prev.get("board") or {}).get("sha256") != board_sha,
            "new": listing(now - was), "gone": listing(was - now), "was_listed": old.get("listed")}


def since_lines(s):
    from .. import report
    if s is None:
        return []
    if not s["new"] and not s["gone"]:
        return [f"The same places are listed as in {report.since_head(s)}."]

    def say(row):
        return (f"{row['net']} on {row['layer']}: {KINDS[row['kind']]}"
                + (f", {row['count']} times" if row["count"] > 1 else ""))
    return [f"Since {report.since_head(s)}:"] + [f"- new: {say(r)}" for r in s["new"]] + [
        f"- gone: {say(r)}" for r in s["gone"]]


def write_record(folder, board, res, draw, prov, sidecar=None, moved=None):
    """Write the study record of a screen. Returns the path of report.html."""
    from .. import plot, report
    rec = report.Record(folder)
    if sidecar:
        rec.save("inputs/" + Path(sidecar).name, Path(sidecar).read_text(encoding="utf-8"))
    ok = res["status"] == "ok"
    blocks = [("status", ok, headline(res))]
    if res["status"] != "error":
        st = res["settings"]
        pct = 100 * res["off_mm"] / res["track_mm"] if res["track_mm"] else 0
        blocks += [("p", "A signal's return current runs in the plane next to its track, right under it. Where the "
                         "plane has a gap or an edge under the track, the return has to go round, and the loop that "
                         "opens is what radiates and picks up noise. This is a screen of the copper, not a solution "
                         "of it: it says where to look."),
                   ("p", f"{res['track_mm']:,.0f} mm of track were screened, and {res['off_mm']:,.1f} mm of it "
                         f"({pct:.0f} %) have no plane under them on the layer above or below. Most of that is "
                         f"usually the clearance round a via or a pad, which is left out: a gap is listed when the "
                         f"way round it is {st['min_way_mm']:g} mm or more, a run off the plane when it is "
                         f"{st['min_run_mm']:g} mm or more, a split always, and a layer change when the nearest "
                         f"return path is more than {st['via_reach_mm']:g} mm away."),
                   ("p", f"{_changes(res)[0].upper()}{_changes(res)[1:]}. That is a via that takes a signal "
                         f"between two layers whose planes are not the same piece of copper, so its return has to "
                         f"change plane as well: through a via of the planes' net where both are on one net, and "
                         f"through a part between the two nets, a decoupling capacitor, where they are not.")]
        lines = since_lines(moved)
        if lines:
            blocks.append(("p", lines[0]))
            if len(lines) > 1:
                blocks.append(("list", [line[2:] for line in lines[1:]]))
        if res["findings"]:
            blocks.append(("table", HEAD, rows(res["findings"])))
        res["plots"] = []
        for row in res["layers"]:
            layer = row["layer"]
            here = [f for f in res["findings"] if f["layer"] == layer or (
                f["kind"] == "via" and layer in f["layer"].split(" to "))]
            name = f"returns_{''.join(c if c.isalnum() else '_' for c in layer)}.png"
            plot.returns(board, row, draw[layer], here, rec.dir / name)
            res["plots"].append(name)
            blocks += [("h", layer), ("img", name, f"{layer}: the planes next to it, its tracks, and the stretches "
                                                   f"with no plane under them")]
        blocks += [("h", "What was screened"),
                   ("table", ["Layer", "Its planes are on", "Track screened (mm)", "No plane under (mm)"],
                    [[r["layer"], ", ".join(r["planes"]), f"{r['track_mm']:,.0f}", f"{r['off_mm']:,.1f}"]
                     for r in res["layers"]]),
                   ("h", "What was taken as a plane"),
                   ("table", ["Layer", "Net", "Pieces", "Area (mm²)"],
                    [[p["layer"], f"`{p['net']}`", str(p["pieces"]), f"{p['mm2']:,.0f}"] for p in res["planes"]])]
        if res["notes"]:
            blocks.append(("list", res["notes"]))
    blocks += [("h", "Where this came from"),
               ("table", ["", ""], [list(r) for r in report.provenance_rows(prov)])]
    if board.notes:
        blocks += [("h", "Reader notes"), ("list", board.notes)]
    summary = dict(prov, check="returns", status="ok" if ok else "fail", returns=res)
    if moved is not None:
        summary["returns_since"] = moved
    return rec.write(f"Return paths: {board.path.stem}", blocks, summary)
