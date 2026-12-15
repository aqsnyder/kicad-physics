"""Impedance: what the routed tracks of a line come to, against what the line should be.

A track and the plane next to it are a transmission line, and its impedance is set by the track's width,
the distance to the plane, the laminate between them and whatever copper lies beside the track. A USB pair
should be 90 ohms and an antenna feed 50; a line that is not is a line that reflects.

For every line named in the sidecar file this check walks its tracks as routed and, a quarter of a
millimetre at a time, takes what is really there: the track's width, the nearest plane under it and over it
(read from the pours, through the board's own stack-up), a pour beside it on its own layer, and for a pair
the gap to the other track. Each cross-section that turns up is solved as a field problem (solvers/tline.py)
and the line is listed by how much of its length has which impedance.

What it leaves out: vias, pads and bends, and the last of a track where it runs into the hole the planes
leave round its own via; the etched slope of a track's sides; a plane that ends close beside the track
without the track leaving it. The permittivities are the stack-up's own.
"""
import fnmatch
import math
from pathlib import Path

import numpy as np
import shapely

from ..solvers import tline
from . import returns
from .loop import slug
from .rail import markdown

STEP = 0.25                 # mm: a track is walked in steps of this
SIDE = 2.0                  # mm: how far to each side of a track a pour on its own layer is looked for
NEAR = 4.0                  # and a pour counts when it is within this many plane distances of the track
APART = 1.0                 # mm: a pair further apart than this, and than five track widths, is two tracks
HOLE = 0.6                  # mm round the land of a via or a drilled pad of the line where the planes are cleared
SHOWN = 12                  # cross-sections listed one by one in a table; shorter ones are summed below them
MASK_ER = 3.3               # solder mask, where the stack-up gives its thickness and not its permittivity
NUMBERS = {"er": 4.3, "tolerance_pct": 10.0, "allow_pct": 10.0, "plane_mm2": 50.0}
KEYS = ("name", "nets", "pair", "ohm", "tolerance_pct", "allow_pct", "allow_mm")
SOLVER = "kicad-physics 2D field solver (finite differences on three grids, carried to the limit)"


class ImpedanceError(Exception):
    pass


def _number(table, key, default=None, least=0.0, above=False):
    v = table.get(key, default)
    if v is None:
        return None
    if isinstance(v, bool) or not isinstance(v, (int, float)) or v < least or (above and v <= least):
        raise ImpedanceError(f"{key} must be a number {'above' if above else 'of at least'} {least:g}, not {v!r}")
    return float(v)


def settings(cfg):
    """The [impedance] table of the sidecar file, checked, with the defaults filled in."""
    t = cfg.get("impedance", {})
    if not isinstance(t, dict):
        raise ImpedanceError("[impedance] must be a table; the lines themselves are [[line]] tables")
    known = [*NUMBERS, "planes", "mask_um", "mask_er"]
    unknown = sorted(set(t) - set(known))
    if unknown:
        raise ImpedanceError(f"[impedance] has no entry {unknown[0]!r} (it takes {', '.join(known)})")
    st = {k: _number(t, k, default) for k, default in NUMBERS.items()}
    if st["er"] < 1:
        raise ImpedanceError("er, the permittivity taken where the stack-up names none, cannot be below 1")
    st["mask_um"], st["mask_er"] = _number(t, "mask_um"), _number(t, "mask_er", least=1.0)
    v = t.get("planes")
    if v is not None and not (isinstance(v, list) and all(isinstance(s, str) for s in v)):
        raise ImpedanceError('planes must be a list of net names or patterns, such as ["GND", "+3V3"]')
    st["planes"] = v
    return st


def _stack(board, st, notes):
    """The dielectrics between each copper layer and the next one down, [[(mm, permittivity, type), ...]],
    and the solder mask of each outer layer, {layer: (mm, permittivity)}."""
    if not board.stack:
        raise ImpedanceError("the board has no stack-up saved in it, and a track's impedance depends on it: set "
                             "the layers in KiCad under Board Setup, Physical Stackup")
    gaps, cur, missing = [], None, []
    for entry in board.stack:
        if entry["name"] in board.copper:
            if cur is not None:
                gaps.append(cur)
            cur = []
        elif cur is not None and entry["thickness"] > 0:
            if not entry["epsilon_r"]:
                missing.append(entry["name"])
            cur.append((entry["thickness"], entry["epsilon_r"] or st["er"], entry["type"]))
    if len(gaps) != len(board.copper) - 1 or not all(gaps):
        raise ImpedanceError("the stack-up in the board has no dielectric between two of its copper layers")
    if missing:
        notes.append(f"the stack-up gives no permittivity for {', '.join(missing)}: {st['er']:g} was taken")
    mask = {}
    for layer in (board.copper[0], board.copper[-1]):
        mm, er = board.mask.get(layer, (0.0, None))
        if st["mask_um"] is not None:
            mm = st["mask_um"] / 1e3
        if mm > 0:
            mask[layer] = (mm, st["mask_er"] or er or MASK_ER)
    if not mask:
        notes.append("no solder mask over the outer layers was counted: the stack-up names none")
    elif st["mask_er"] is None and any(board.mask.get(layer, (0, None))[1] is None for layer in mask):
        notes.append(f"the stack-up gives the solder mask's thickness and not its permittivity: {MASK_ER:g} was taken")
    return gaps, mask


def _away(board, gaps, k, ref, d):
    """The dielectrics from copper layer k to the plane on layer `ref`, going down (d = 1) or up (d = -1):
    ((mm, permittivity), ...). With no plane (ref < 0) they run to the board's face, and open air follows.
    A copper layer on the way has no plane at this spot, so its height is resin."""
    out, i = [], k
    while 0 <= i + d < len(board.copper):
        g = gaps[min(i, i + d)]
        out += [(mm, er) for mm, er, _ in (g if d > 0 else g[::-1])]
        i += d
        if i == ref:
            break
        out.append((board.t[board.copper[i]], out[-1][1]))
    merged = []
    for mm, er in out:
        if merged and merged[-1][1] == er:
            merged[-1] = (merged[-1][0] + mm, er)
        else:
            merged.append((mm, er))
    return tuple(merged) + (((None, 1.0),) if i != ref else ())


def _reach(side):
    return sum(mm for mm, _ in side) if side[-1][0] is not None else math.inf


def _section(board, gaps, mask, k, below, above, w, gap=None, side=None):
    """The cross-section of a track on copper layer k, with its planes on layers `below` and `above`
    (-1: none). Copper foil stands on a core and is pressed into the prepreg, so on an inner layer the
    track's own height lies in the prepreg side; on an outer layer it lies in the air, under the mask."""
    layer = board.copper[k]
    t = board.t[layer]
    down, up = _away(board, gaps, k, below, 1), _away(board, gaps, k, above, -1)
    inner = 0 < k < len(board.copper) - 1
    if k == len(board.copper) - 1 or (inner and gaps[k][0][2] == "prepreg" and gaps[k - 1][-1][2] != "prepreg"):
        base, cover = up, down
    else:
        base, cover = down, up
    coat = None
    if cover[0][0] is None:
        coat = mask.get(layer)
    else:
        cover = ((cover[0][0] + t, cover[0][1]),) + cover[1:]
    return tline.Section(w, t, base, cover, gap=gap, side=side, coat=coat)


def _under(planes, layer, own, cache):
    """The plane copper of a layer that a line's tracks can lean on: every plane piece not on the line's
    own nets, as one prepared shape, or None."""
    key = (layer, own)
    if key not in cache:
        pl, shape = planes.get(layer), None
        if pl is not None:
            if not any(n in own for n in pl.nets):
                shape = pl.union
            else:
                rest = [g for g, n in zip(pl.pieces, pl.nets) if n not in own]
                if rest:
                    shape = shapely.unary_union(rest)
                    shapely.prepare(shape)
        cache[key] = shape
    return cache[key]


AT_A_HOLE = (-2, -2, 0.0, None, ())


def _quantum(v, q):
    return round(round(v / q) * q, 4)


def _walk(board, planes, own, k, tracks, partner, cache, near, holes):
    """Walk the tracks of one net on copper layer k. Returns one row per step: its place, its direction,
    its length, and what is there: (below, above, width, gap or None, (clearance to a pour beside it or
    None, ...)): one clearance for a pair, at its outer edges, and one for each side of a single track.
    near(below, above) is the distance to the nearer plane, which says how far away a pour still counts.
    A step with no plane at all that lies by one of `holes`, the line's own vias and drilled pads as rows
    of (x, y, radius), is the end of a track in the planes' clearance: it comes back as AT_A_HOLE."""
    seg = []
    for t in tracks:
        length = math.hypot(t.x2 - t.x1, t.y2 - t.y1)
        if length < 1e-6:
            continue
        n = max(1, math.ceil(length / STEP))
        f = (np.arange(n) + 0.5) / n
        ux, uy = (t.x2 - t.x1) / length, (t.y2 - t.y1) / length
        seg.append(np.column_stack([t.x1 + f * (t.x2 - t.x1), t.y1 + f * (t.y2 - t.y1), np.full(n, ux),
                                    np.full(n, uy), np.full(n, length / n), np.full(n, t.w)]))
    if not seg:
        return []
    x, y, ux, uy, ds, w = np.concatenate(seg).T
    nx, ny = -uy, ux

    def plane(layers):
        ref = np.full(len(x), -1)
        for j in layers:
            shape = _under(planes, board.copper[j], own, cache)
            todo = np.flatnonzero(ref < 0)
            if shape is None or not len(todo):
                continue
            ref[todo[shapely.contains_xy(shape, x[todo], y[todo])]] = j
        return ref
    below, above = plane(range(k + 1, len(board.copper))), plane(range(k - 1, -1, -1))
    bare = (below < 0) & (above < 0)
    if bare.any() and len(holes):
        d = np.hypot(x[bare, None] - holes[None, :, 0], y[bare, None] - holes[None, :, 1]) - holes[None, :, 2]
        bare[bare] = d.min(axis=1) <= HOLE
    else:
        bare[:] = False
    side = np.full((len(x), 2), np.nan)
    pours = _under(planes, board.copper[k], own, cache)
    if pours is not None:
        for c, s in enumerate((1.0, -1.0)):
            ex, ey = x + s * nx * w / 2, y + s * ny * w / 2
            rays = shapely.linestrings(np.stack([np.column_stack([ex, ey]),
                                                 np.column_stack([ex + s * nx * SIDE, ey + s * ny * SIDE])], axis=1))
            side[:, c] = shapely.distance(shapely.points(ex, ey), shapely.intersection(rays, pours))
    gap = np.full(len(x), np.nan)
    if partner:
        lines = shapely.linestrings([[(t.x1, t.y1), (t.x2, t.y2)] for t in partner])
        widths = np.array([t.w for t in partner])
        pts = shapely.points(x, y)
        which = shapely.STRtree(lines).nearest(pts)
        to = shapely.get_coordinates(shapely.shortest_line(pts, lines[which])).reshape(-1, 2, 2)[:, 1, :]
        w2 = (w + widths[which]) / 2
        g = np.hypot(to[:, 0] - x, to[:, 1] - y) - w2
        coupled = (g > 1e-3) & (g <= np.maximum(APART, 5 * w2))
        gap[coupled] = g[coupled]
        w = np.where(coupled, w2, w)
        outer = np.where((to[:, 0] - x) * nx + (to[:, 1] - y) * ny > 0, side[:, 1], side[:, 0])
        side[coupled] = outer[coupled, None]
    out = []
    for i in range(len(x)):
        g = None if math.isnan(gap[i]) else _quantum(gap[i], 0.01 if gap[i] < 0.5 else 0.05)
        far = NEAR * near(int(below[i]), int(above[i]))
        s = [None if math.isnan(v) or v > far else _quantum(max(v, 0.025), 0.025) for v in side[i]]
        s = s[:1] if g is not None else sorted(s, key=lambda v: math.inf if v is None else v)
        what = AT_A_HOLE if bare[i] else (int(below[i]), int(above[i]), round(float(w[i]), 3), g, tuple(s))
        out.append((x[i], y[i], ux[i], uy[i], ds[i], what))
    return out


def _sections(board, gaps, mask, k, what):
    """The cross-sections to solve for what a step found: one, or two where a single track has a pour at
    a different clearance on each side."""
    below, above, w, gap, side = what
    return [_section(board, gaps, mask, k, below, above, w, gap, s) for s in dict.fromkeys(side)]


def _solve(board, gaps, mask, k, what, pair):
    """The impedance of one cross-section as walked: (ohms or None, the solver's answer or None, why not).
    A pair's ohms are differential, also where its tracks run apart."""
    try:
        got = [tline.impedance(sec) for sec in _sections(board, gaps, mask, k, what)]
    except tline.LineError as e:
        return None, None, str(e)
    if what[3] is not None:
        return got[0]["Zdiff"], got[0], None
    one = got[0] if len(got) == 1 else tline.blend(*got)
    return (2 if pair else 1) * one["Z0"], one, None


def _fit(sections, target, key):
    """The width at which the cross-section meets the target: the mean over its two sides where they differ."""
    found = [tline.width_for(sec, target, key) for sec in sections]
    return None if any(f is None for f in found) else sum(found) / len(found)


def _line(board, planes, gaps, mask, st, entry, cache):
    """One [[line]] of the sidecar file. Returns (result, drawing data or None)."""
    name = str(entry.get("name", "")).strip() or "(unnamed)"
    res = {"name": name, "status": "error"}
    try:
        unknown = sorted(set(entry) - set(KEYS))
        if unknown:
            raise ImpedanceError(f"a [[line]] has no entry {unknown[0]!r} (it takes {', '.join(KEYS)})")
        pair, nets = entry.get("pair"), entry.get("nets")
        if (pair is None) == (nets is None):
            raise ImpedanceError('give either nets = ["NET", ...] for single tracks or pair = ["NET_P", "NET_N"]')
        names = pair if pair is not None else nets
        if not (isinstance(names, list) and names and all(isinstance(s, str) and s for s in names)):
            raise ImpedanceError("nets and pair are lists of net names")
        if pair is not None and (len(pair) != 2 or pair[0] == pair[1]):
            raise ImpedanceError("pair takes the two nets of one pair; give each pair its own [[line]]")
        target = _number(entry, "ohm", above=True)
        tol = _number(entry, "tolerance_pct", st["tolerance_pct"])
        allow_pct, allow_mm = _number(entry, "allow_pct", st["allow_pct"]), _number(entry, "allow_mm")
        on_board = sorted({t.net for t in board.tracks if t.net})
        own = sorted(n for n in on_board if any(fnmatch.fnmatchcase(n, p) for p in names)) if pair is None else pair
        for n in (names if pair is None else pair):
            if not any(fnmatch.fnmatchcase(t, n) for t in on_board):
                raise ImpedanceError(f"no track on the board is on a net named {n!r}")
    except ImpedanceError as e:
        res["detail"] = str(e)
        return res, None
    res.update(kind="pair" if pair else "single", nets=own, target_ohm=target, tolerance_pct=tol)
    own_set = frozenset(own)
    reach = {}

    def near(k):
        def of(below, above):
            if (k, below, above) not in reach:
                reach[(k, below, above)] = min(_reach(_away(board, gaps, k, below, 1)),
                                               _reach(_away(board, gaps, k, above, -1)))
            return reach[(k, below, above)]
        return of
    vias = [v for v in board.vias if v.net in own_set]
    holes = np.array([(v.x, v.y, v.size / 2) for v in vias] + [
        (p.x, p.y, max(p.w, p.h) / 2) for p in board.all_pads() if p.net in own_set and p.drill > 0]).reshape(-1, 3)
    steps, per_net = [], {}
    for k, layer in enumerate(board.copper):
        for net in own:
            mine = [t for t in board.tracks if t.net == net and t.layer == layer]
            other = [t for t in board.tracks if t.net == pair[pair[0] == net] and t.layer == layer] if pair else []
            walked = _walk(board, planes, own_set, k, mine, other, cache, near(k), holes)
            per_net[net] = per_net.get(net, 0.0) + sum(step[4] for step in walked)
            steps += [(k, *step) for step in walked]
    share = 0.5 if pair else 1.0
    lengths, at_holes = {}, 0.0
    for k, *_, ds, what in steps:
        if what is AT_A_HOLE:
            at_holes += ds * share
        else:
            lengths[(k, what)] = lengths.get((k, what), 0.0) + ds * share
    if not lengths:
        res.update(status="error", detail="its tracks are all within a via's or a pad's clearance: nothing to solve")
        return res, None
    first = {}
    for k, x, y, *_, what in steps:
        first.setdefault((k, what), shapely.Point(x, y))

    def net_at(j, spot):
        """The net of the plane piece on copper layer j that lies at `spot`."""
        pl = planes[board.copper[j]]
        nets = {pl.nets[int(i)] for i in pl.piece_tree.query(spot, predicate="intersects")} - own_set
        return ", ".join(sorted(nets))
    rows, solved = [], {}
    for (k, what), length in sorted(lengths.items(), key=lambda kv: -kv[1]):
        z, got, why = _solve(board, gaps, mask, k, what, bool(pair))
        solved[(k, what)] = z
        below, above, w, gap, side = what
        row = {"n": len(rows) + 1, "layer": board.copper[k], "width_mm": w, "length_mm": round(length, 2),
               "planes": [{"layer": board.copper[j], "net": net_at(j, first[(k, what)]), "side": word,
                           "mm": round(_reach(_away(board, gaps, k, j, d)), 4)}
                          for j, word, d in ((above, "above", -1), (below, "below", 1)) if j >= 0]}
        if pair:
            row["gap_mm"] = gap
        if any(v is not None for v in side):
            row["pour_mm"] = list(side)
        if z is None:
            row.update(ohm=None, why=why)
        else:
            row.update(ohm=round(z, 2), er_eff=round(got["er_eff"], 3), ps_mm=round(got["ps_mm"], 3))
        if target:
            row["off_pct"] = None if z is None else round(100 * (z / target - 1), 1)
            row["on_target"] = z is not None and abs(z / target - 1) <= tol / 100 + 1e-9
        rows.append((row, k, what))
    total = sum(lengths.values()) + at_holes
    res.update(length_mm=round(total, 2), rows=[r for r, *_ in rows], vias=len(vias), notes=[])
    if at_holes:
        res["at_holes_mm"] = round(at_holes, 2)
    timed = [r for r, *_ in rows if r["ohm"] is not None]
    res["ohm"] = rows[0][0]["ohm"]
    if timed:
        res.update(delay_ps=round(sum(r["length_mm"] * r["ps_mm"] for r in timed), 1),
                   low_ohm=min(r["ohm"] for r in timed), high_ohm=max(r["ohm"] for r in timed))
    bare = sum(r["length_mm"] for r, *_ in rows if r["ohm"] is None)
    if bare:
        res["no_plane_mm"] = round(bare, 2)
    if pair:
        a, b = (per_net.get(n, 0.0) for n in pair)
        res.update(net_mm={pair[0]: round(a, 2), pair[1]: round(b, 2)}, skew_mm=round(abs(a - b), 2))
        if timed:
            res["skew_ps"] = round(abs(a - b) * timed[0]["ps_mm"], 1)
    if target:
        off = sum(r["length_mm"] for r, *_ in rows if not r["on_target"])
        allowed = allow_mm if allow_mm is not None else allow_pct / 100 * total
        res.update(off_mm=round(off, 2), allowed_mm=round(allowed, 2),
                   status="over" if off > allowed + 1e-6 else "ok")
        for row, k, what in rows if res["status"] == "over" else []:    # the longest stretch that is off:
            if row["ohm"] is not None and not row["on_target"]:         # what width would do there?
                coupled = what[3] is not None
                fit = _fit(_sections(board, gaps, mask, k, what), target if coupled else target / (2 if pair else 1),
                           "Zdiff" if coupled else "Z0")
                if fit is not None:
                    res["fit"] = {"row": row["n"], "width_mm": round(fit, 3)}
                break
    else:
        res["status"] = "ok"
    row, k, what = rows[0]
    sec = _sections(board, gaps, mask, k, what)[0]
    draw = {"steps": [(x, y, ux, uy, ds, "hole" if w is AT_A_HOLE else solved[(k_, w)], board.copper[k_])
                      for k_, x, y, ux, uy, ds, w in steps],
            "section": sec, "row": row, "top_is_base": sec.base == _away(board, gaps, k, what[1], -1),
            "vias": [(v.x, v.y) for v in vias],
            "pads": [(p.x, p.y, ref) for (ref, _), pads in board.pads.items() for p in pads if p.net in own_set]}
    return res, draw


def run(board, copper, cfg, only=None):
    """Every [[line]] of the sidecar file (those whose name contains a text of `only`). Returns
    [(result, drawing data or None)]."""
    lines = cfg.get("line", [])
    if only:
        lines = [e for e in lines if any(t.lower() in str(e.get("name", "")).lower() for t in only)]
    notes = []
    try:
        st = settings(cfg)
        gaps, mask = _stack(board, st, notes)
        planes = returns.find_planes(board, copper, {"planes": st["planes"], "plane_mm2": st["plane_mm2"]})
        if not planes:
            raise ImpedanceError("the board has no pour large enough to be a plane; name the plane nets in "
                                 "`planes` under [impedance]")
    except ImpedanceError as e:
        return [({"name": str(entry.get("name", "")).strip() or "(unnamed)", "status": "error", "detail": str(e)}, None)
                for entry in lines]
    cache, out = {}, []
    for entry in lines:
        res, draw = _line(board, planes, gaps, mask, st, entry, cache)
        if res["status"] != "error":
            res["notes"] = notes + res["notes"]
        out.append((res, draw))
    return out


HEAD = ["Line", "Target (Ω)", "Routed at (Ω)", "Off by (%)", "Length (mm)", "Off target (mm)", "Allowed (mm)", "Result"]
WORDS = {"ok": "ok", "over": "OVER", "error": "ERROR"}


def _limited(r):
    return r["status"] != "error" and r.get("target_ohm") is not None


def rows(results):
    out = []
    for r in results:
        if r["status"] == "error":
            out.append([r["name"], "–", "–", "–", "–", "–", "–", f"ERROR: {r['detail']}"])
            continue
        z, target = r["ohm"], r.get("target_ohm")
        out.append([r["name"] + (" (pair)" if r["kind"] == "pair" else ""), f"{target:g}" if target else "–",
                    "no plane" if z is None else f"{z:.1f}",
                    f"{100 * (z / target - 1):+.1f}" if target and z is not None else "–", f"{r['length_mm']:.1f}",
                    f"{r['off_mm']:.1f}" if target else "–", f"{r['allowed_mm']:.1f}" if target else "–",
                    WORDS[r["status"]] if target else "no target"])
    return out


def table(results):
    return markdown(HEAD, rows(results))


def headline(results):
    n = len(results)
    broken = [r for r in results if r["status"] == "error"]
    over = [r for r in results if r["status"] == "over"]
    limited = [r for r in results if _limited(r)]
    lines = "line" if n == 1 else "lines"
    if broken or over:
        parts = ([f"{len(over)} off {'its' if len(over) == 1 else 'their'} target over more length than allowed"]
                 if over else []) + ([f"{len(broken)} not solved"] if broken else [])
        return f"Of {n} {lines}: " + ", ".join(parts)
    if len(limited) == n:
        return "The line is on its target" if n == 1 else f"All {n} lines are on their targets"
    if not limited:
        return (f"{'The line is' if n == 1 else f'All {n} lines are'} solved; no target is set, so the impedances "
                f"are a list, not a result")
    return f"All {n} lines are solved, and the {len(limited)} with a target are on it"


def since(prev, results, board_sha):
    """What moved since the record `prev` (an earlier summary.json, or None): for each line its earlier
    impedance and result, and whether the impedance moved by 1 % or the result changed."""
    if not prev or "impedance" not in prev:
        return None
    old = {r.get("name"): r for r in prev["impedance"]}
    out = []
    for r in results:
        o = old.pop(r["name"], None)
        if o is None:
            out.append({"name": r["name"], "change": "new"})
            continue
        a, b = r.get("ohm"), o.get("ohm")
        moved = r["status"] != o.get("status") or (a is None) != (b is None) or (
            a is not None and abs(a - b) > 0.01 * max(abs(a), abs(b)))
        out.append({"name": r["name"], "change": "moved" if moved else "same", "was_ohm": b,
                    "was_status": o.get("status")})
    return {"record": prev.get("generated"), "board_changed": (prev.get("board") or {}).get("sha256") != board_sha,
            "impedance": out, "removed": sorted(n for n in old if n)}


def since_lines(s, results):
    from .. import report
    if s is None:
        return []
    now = {r["name"]: r for r in results}
    out = []
    for row in s["impedance"]:
        r = now[row["name"]]
        if row["change"] == "new":
            out.append(f"{row['name']}: new, not in that record")
        elif row["change"] == "moved":
            parts = []
            a, b = r.get("ohm"), row["was_ohm"]
            if a is not None and b is not None and abs(a - b) > 0.01 * max(abs(a), abs(b)):
                parts.append(f"{a:.1f} Ω, was {b:.1f}")
            elif (a is None) != (b is None):
                parts.append("now has no plane" if a is None else f"{a:.1f} Ω, had no plane")
            if r["status"] != row["was_status"]:
                parts.append(f"now {WORDS.get(r['status'], r['status']).lower()}, was "
                             f"{WORDS.get(row['was_status'], str(row['was_status'])).lower()}")
            out.append(f"{row['name']}: " + "; ".join(parts))
    out += [f"{name}: in that record, not in the sidecar file now" for name in s["removed"]]
    if not out:
        return [f"No line has moved since {report.since_head(s)}."]
    return [f"Since {report.since_head(s)}:"] + [f"- {line}" for line in out]


def _planes(row):
    if not row["planes"]:
        return "none"
    return ", ".join(f"{p['layer']} (`{p['net']}`) {p['mm']:g} mm {p['side']}" for p in row["planes"])


def _pour(row):
    """How far the pour beside the track is from its edge, in words for a table."""
    sides = [s for s in row.get("pour_mm", []) if s is not None]
    if not sides:
        return "–"
    if len(row["pour_mm"]) == 2 and len(sides) == 1:
        return f"{sides[0]:g} on one side"
    return " and ".join(f"{s:g}" for s in sorted(set(sides)))


def row_table(r, most=SHOWN):
    """The cross-sections a line was found to have, longest first: (head, rows). The first `most` of half a
    millimetre or more are listed one by one, and the rest are summed in a last row."""
    pair, target = r["kind"] == "pair", r.get("target_ohm")
    head = ["#", "Layer", "Its plane", "Width (mm)"] + (["Gap (mm)"] if pair else []) + [
        "Pour beside it (mm)", "Length (mm)", "Ω differential" if pair else "Ω"] + (["Off target (%)"] if target else [])
    shown = [row for row in r["rows"] if row["length_mm"] >= 0.5 or row["n"] <= 3][:most]
    rest = r["rows"][len(shown):]
    out = []
    for row in shown:
        line = [str(row["n"]), row["layer"], _planes(row), f"{row['width_mm']:g}"]
        if pair:
            line.append("apart" if row["gap_mm"] is None else f"{row['gap_mm']:g}")
        line += [_pour(row), f"{row['length_mm']:.1f}", "no plane" if row["ohm"] is None else f"{row['ohm']:.1f}"]
        if target:
            line.append("–" if row["off_pct"] is None else f"{row['off_pct']:+.1f}" + ("" if row["on_target"] else " ✗"))
        out.append(line)
    if rest:
        ohms = [row["ohm"] for row in rest if row["ohm"] is not None]
        line = ["", f"{len(rest)} shorter", "", ""] + ([""] if pair else []) + [
            "", f"{sum(row['length_mm'] for row in rest):.1f}",
            (f"{min(ohms):.0f} to {max(ohms):.0f}" if ohms else "no plane")]
        if target:
            off = sum(row["length_mm"] for row in rest if not row["on_target"])
            line.append(f"{off:.1f} mm of them ✗" if off else "")
        out.append(line)
    return head, out


def write_record(folder, board, sidecar, solved, prov, moved=None):
    """Write the study record of a run: `solved` is [(result, drawing data or None)]; `moved` is what
    since() returned. Returns the path of report.html."""
    from .. import plot, report
    rec = report.Record(folder)
    rec.save("inputs/" + Path(sidecar).name, Path(sidecar).read_text(encoding="utf-8"))
    results = [r for r, _ in solved]
    bad = [r for r in results if r["status"] != "ok"]
    blocks = [("status", not bad, headline(results)),
              ("p", "Each line's tracks were walked as routed, a quarter of a millimetre at a time, and every "
                    "cross-section found on the way was solved as a field problem: the track's width and "
                    "thickness, the nearest plane under and over it through the board's own stack-up, a pour "
                    "beside it on its own layer, the solder mask, and for a pair the gap to its other track. Vias, "
                    "pads and bends are not in it, and the permittivities are the ones the stack-up gives."),
              ("table", HEAD, rows(results))]
    notes = list(dict.fromkeys(n for r in results for n in r.get("notes", [])))
    if notes:
        blocks.append(("list", notes))
    lines = since_lines(moved, results)
    if lines:
        blocks.append(("p", lines[0]))
        if len(lines) > 1:
            blocks.append(("list", [line[2:] for line in lines[1:]]))
    for k, (r, draw) in enumerate(solved, 1):
        blocks.append(("h", r["name"]))
        if draw is None:
            blocks.append(("p", f"ERROR: {r.get('detail', 'not solved')}"))
            continue
        stem = f"line{k}_{slug(r['name'])[:48]}"
        plot.impedance(board, r, draw, rec.dir / f"{stem}.png")
        r["plot"] = f"{stem}.png"
        blocks.append(("img", f"{stem}.png", f"{r['name']}: where it runs, and the cross-section most of it has"))
        pair, target = r["kind"] == "pair", r.get("target_ohm")
        facts = [["Nets", ", ".join(f"`{n}`" for n in r["nets"])]]
        if target:
            facts += [["Target", f"{target:g} Ω{' differential' if pair else ''}, within {r['tolerance_pct']:g} %"],
                      ["Off target", f"{r['off_mm']:.1f} mm of {r['length_mm']:.1f} mm; {r['allowed_mm']:.1f} mm "
                                     f"are allowed"]]
        else:
            facts.append(["Length", f"{r['length_mm']:.1f} mm"])
        if r["ohm"] is not None:
            facts.append(["Delay", f"{r['delay_ps']:.0f} ps along the tracks"])
        if pair:
            a, b = r["nets"]
            facts.append(["Length of each track", f"`{a}` {r['net_mm'][a]:.2f} mm, `{b}` {r['net_mm'][b]:.2f} mm: "
                          f"{r['skew_mm']:.2f} mm apart" + (f", {r['skew_ps']:.1f} ps" if "skew_ps" in r else "")])
        if r["vias"] or r.get("at_holes_mm"):
            facts.append(["Vias", f"{r['vias']}, not in the numbers" + (
                f"; nor are {r['at_holes_mm']:.1f} mm of track that end in the clearance the planes leave round "
                f"the line's own vias and drilled pads" if r.get("at_holes_mm") else "")])
        if "fit" in r:
            row = r["rows"][r["fit"]["row"] - 1]
            facts.append(["To meet the target", f"row {row['n']}, the longest stretch that is off it, would be "
                          f"{target:g} Ω at a width of {r['fit']['width_mm']:.2f} mm instead of "
                          f"{row['width_mm']:g} mm, with all else as it is"])
        blocks.append(("table", ["", ""], facts))
        head, body = row_table(r)
        blocks.append(("table", head, body))
        if r.get("no_plane_mm"):
            blocks.append(("p", f"{r['no_plane_mm']:.1f} mm of it has no plane under or over it on any layer, away "
                                f"from its own vias and pads. A track like that has no impedance to speak of; the "
                                f"return-path screen shows where its return current goes."))
    blocks += [("h", "Where this came from"),
               ("table", ["", ""], [list(r) for r in report.provenance_rows(prov)] + [["Solver", SOLVER]])]
    if board.notes:
        blocks += [("h", "Reader notes"), ("list", board.notes)]
    summary = dict(prov, check="impedance", solver=SOLVER, status="fail" if bad else "ok", impedance=results)
    if moved is not None:
        summary["impedance_since"] = moved
    return rec.write(f"Impedance: {board.path.stem}", blocks, summary)
