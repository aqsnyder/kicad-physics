"""DC rails: what a rail's copper costs in voltage and heat, and how hard it is worked.

A rail is one net's copper between the pads where current enters it (`from`) and the pads where it
leaves: either one group of pads that carry a current between them (`to` and `current_A`), or loads
that each draw their own (`loads`). The net's tracks, pours, pads and vias are solved as a resistor
network at DC (network.py builds it, solvers/dc.py solves it), which gives the drop at every load, the
resistance, the heat, the current density everywhere and the current in every via.
"""
import math
from dataclasses import dataclass, field

import numpy as np

from .. import network
from ..geometry import Copper
from ..solvers import dc
from .loop import slug

AVERAGE = 0.5           # mm: the peak current density is the highest average over a square this size
ONDERDONK = 1.1802e5    # A2 s / mm4 for each tenfold rise of (T + 234 C): Onderdonk's equation for copper,
                        # I = A * sqrt(log10((Tm - Ta) / (234 + Ta) + 1) / (33 t)), with A in circular mils
MELTS = 1083.0          # C: copper
SOFT = 260.0            # C: about where solder has melted and the laminate starts to come apart


class RailError(Exception):
    pass


@dataclass
class Solved:
    """One solved rail, as the drawings need it."""
    net: str
    network: object
    solution: object
    sources: list                   # pads
    loads: list                     # [(label, pads, amps)]
    box: tuple
    vias: list = field(default_factory=list)        # [(amps, x, y, drill)], the largest first
    peak: tuple = None              # (A/mm2, layer, x, y)
    taps: list = field(default_factory=list)        # [(label, pad)]: sense taps to mark on the drawing


def parse_pads(board, spec):
    """The pads of 'REF:PAD' or 'REF:PAD,PAD,...'. Every pad with one of the names is taken."""
    ref, sep, names = str(spec).partition(":")
    ref, names = ref.strip(), [x.strip() for x in names.split(",") if x.strip()]
    if not sep or not ref or not names:
        raise RailError(f"can't read {spec!r}: write a terminal as REF:PAD, or REF:PAD,PAD for several pads of one "
                        f"part, for example J2:2 or U1:17,18,19")
    out = []
    for name in names:
        try:
            board.pad(ref, name)
        except KeyError as e:
            raise RailError(str(e.args[0])) from None
        out += board.pads[(ref, name)]
    return out


def _extent(board, copper, net, pads):
    """The box that holds all of the net's copper."""
    xs, ys = [p.x for p in pads], [p.y for p in pads]
    for layer in board.copper:
        lc = copper.layer(net, layer)
        for g in [lc.union(), *lc.skel]:
            if not g.is_empty:
                x0, y0, x1, y1 = g.bounds
                xs += [x0, x1]
                ys += [y0, y1]
    return min(xs) - 2, min(ys) - 2, max(xs) + 2, max(ys) + 2


def _label(pad):
    return f"{pad.ref}:{pad.name}"


def _terminals(board, rl):
    """(source pads, [(label, pads, amps)]) of a [[rail]] table."""
    if "from" not in rl:
        raise RailError("the rail needs a `from` entry: the pads where current enters, for example from = [\"J2:2\"]")
    specs = [rl["from"]] if isinstance(rl["from"], str) else list(rl["from"])
    sources = [p for s in specs for p in parse_pads(board, s)]
    if ("to" in rl) == ("loads" in rl):
        raise RailError("the rail needs either `to` with `current_A` (one current, shared by the pads of `to`) or "
                        "`loads` (a table of REF:PAD = amps), not both")
    if "to" in rl:
        if "current_A" not in rl:
            raise RailError("the rail needs a `current_A` entry: the current that flows from `from` to `to`")
        specs = [rl["to"]] if isinstance(rl["to"], str) else list(rl["to"])
        loads = [(", ".join(specs), [p for s in specs for p in parse_pads(board, s)], float(rl["current_A"]))]
    else:
        if not isinstance(rl["loads"], dict) or not rl["loads"]:
            raise RailError("`loads` is a table of REF:PAD = amps, for example loads = { \"U1:14\" = 0.35 }")
        loads = [(str(s), parse_pads(board, s), float(a)) for s, a in rl["loads"].items()]
    if any(a <= 0 for _, _, a in loads):
        raise RailError("each current must be more than zero")
    return sources, loads


def _solve(board, copper, net, sources, loads, box, mesh, temp_c, plating):
    pads = sources + [p for _, ps, _ in loads for p in ps]
    n = network.build(board, copper, [net], box, mesh, sheet=True, terminals=pads)

    def nodes(ps):
        return [n.pad_node[(id(p), layer)] for p in ps for layer in p.layers]
    return n, dc.solve(n, nodes(sources), [(nodes(ps), amps) for _, ps, amps in loads], board.z, temp_c, plating)


def flat(n, s):
    """The bars that lie in a layer, as arrays: (node a, node b, runs along x, amps, mm2, mm)."""
    keep = ~s.is_via
    a = np.array([n.segs[b][0] for b in s.bar[keep]], dtype=int)
    b = np.array([n.segs[b][1] for b in s.bar[keep]], dtype=int)
    xy = np.array([(k[2], k[3]) for k in n.keys], dtype=float).reshape(-1, 2)
    along_x = np.abs(xy[a, 0] - xy[b, 0]) >= np.abs(xy[a, 1] - xy[b, 1]) if len(a) else np.zeros(0, dtype=bool)
    return a, b, along_x, np.abs(s.i[keep]), s.area[keep], np.hypot(*(xy[a] - xy[b]).T) if len(a) else np.zeros(0)


def _peak(n, s, size=AVERAGE):
    """The highest current density, averaged over squares of `size` mm: (A/mm2, layer, x, y). A sharp
    corner of a pad draws a density that climbs without end as the grid is refined; the average does not."""
    a, b, along_x, amps, area, length = flat(n, s)
    if not len(a):
        return None
    xy = np.array([(k[2], k[3]) for k in n.keys], dtype=float).reshape(-1, 2)
    layers = sorted({k[1] for k in n.keys})
    lay = np.array([layers.index(n.keys[i][1]) for i in a], dtype=int)
    mid = (xy[a] + xy[b]) / 2
    ix, iy = np.floor(mid[:, 0] / size).astype(int), np.floor(mid[:, 1] / size).astype(int)
    key = np.stack([lay, ix, iy], 1)
    bins, inv = np.unique(key, axis=0, return_inverse=True)
    inv = inv.reshape(-1)
    j = np.zeros((len(bins), 2))
    for k, sel in enumerate((along_x, ~along_x)):
        flow = np.bincount(inv[sel], amps[sel] * length[sel], len(bins))
        copper = np.bincount(inv[sel], area[sel] * length[sel], len(bins))
        j[:, k] = np.divide(flow, copper, out=np.zeros(len(bins)), where=copper > 0)
    mag = np.hypot(j[:, 0], j[:, 1])
    k = int(np.argmax(mag))
    return float(mag[k]), layers[bins[k][0]], float((bins[k][1] + 0.5) * size), float((bins[k][2] + 0.5) * size)


def _vias(board, n, s):
    """[(amps, x, y, hole)] of each via and plated hole that carries current, the largest first."""
    hole = {}
    for v in board.vias:
        hole[(round(v.x, 4), round(v.y, 4))] = v.drill
    for p in board.all_pads():
        if p.drill:
            hole[(round(p.x, 4), round(p.y, 4))] = p.drill
    amps = {}
    for b, i in zip(s.bar[s.is_via], np.abs(s.i[s.is_via])):
        k = n.keys[n.segs[b][0]]
        at = (round(k[2], 4), round(k[3], 4))
        amps[at] = max(amps.get(at, 0.0), float(i))
    return sorted(((i, x, y, hole.get((x, y), 0.0)) for (x, y), i in amps.items()), reverse=True)


def heats_to(a_mm2, seconds, start_c):
    """Where copper carrying `a_mm2` A/mm2 for `seconds` ends up, in C, if none of the heat leaves it
    (Onderdonk). Capped at the melting point."""
    decades = a_mm2 ** 2 * seconds / ONDERDONK
    return MELTS if decades > 3 else min(MELTS, (start_c + 234.0) * 10 ** decades - 234.0)


def lasts(a_mm2, start_c, end_c=MELTS):
    """Seconds for copper at `a_mm2` A/mm2 to go from `start_c` to `end_c` with no heat leaving it."""
    return ONDERDONK * math.log10((end_c + 234.0) / (start_c + 234.0)) / a_mm2 ** 2 if a_mm2 > 0 else math.inf


def _fault(board, copper, rl, defaults, net, n, s, sources, loads, box, mesh, temp_c, plating):
    """The `fault` entry of a rail's result: where its copper ends up if `fault_A` flows for `fault_ms`."""
    amps, ms = float(rl["fault_A"]), float(rl.get("fault_ms", defaults.get("fault_ms", 0)))
    if amps <= 0 or ms <= 0:
        raise RailError("a fault needs `fault_A`, the current the fault draws, and `fault_ms`, how long the fuse "
                        "or the protection takes to stop it, both more than zero")
    limit = float(rl.get("fault_max_C", defaults.get("fault_max_C", MELTS)))
    if "fault_at" in rl:
        specs = [rl["fault_at"]] if isinstance(rl["fault_at"], str) else list(rl["fault_at"])
        pads = [p for sp in specs for p in parse_pads(board, sp)]
        if any(p.net != net for p in pads):
            raise RailError(f"`fault_at` must be on the rail's net, {net}")
        label = ", ".join(specs)
    elif len(loads) == 1:
        label, pads = loads[0][0], loads[0][1]
    else:
        raise RailError("with `loads`, say where the short is: fault_at = \"REF:PAD\"")
    if len(loads) == 1 and {id(p) for p in pads} == {id(p) for p in loads[0][1]}:
        nf, sf, scale = n, s, amps / loads[0][2]     # the same path as the rail's own current, only more of it
    else:
        lost = next((p for p in pads if not copper.joined(sources[0], p)), None)
        if lost is not None:
            raise RailError(f"no copper on {net} from {_label(sources[0])} to the fault at {_label(lost)}")
        nf, sf = _solve(board, copper, net, sources, [(label, pads, amps)], box, mesh, temp_c, plating)
        scale = 1.0
    out = {"A": amps, "ms": ms, "at": label, "start_C": temp_c, "max_C": limit}
    spots = []
    peak = _peak(nf, sf)
    if peak:
        spots.append(("copper", peak[0] * scale, {"layer": peak[1], "x": round(peak[2], 2), "y": round(peak[3], 2)}))
    vias = [(i * scale / dc.barrel_area(hole, plating), i * scale, x, y, hole)
            for i, x, y, hole in _vias(board, nf, sf) if hole > 0 and i * scale >= 0.01 * amps]
    if vias:
        j, i, x, y, hole = max(vias)
        spots.append(("via", j, {"x": round(x, 3), "y": round(y, 3), "hole_mm": hole, "A": round(i, 2)}))
    for what, j, at in spots:
        out[what] = dict(at, A_mm2=round(j, 1), end_C=round(heats_to(j, ms / 1000, temp_c)),
                         melts_after_ms=round(1000 * lasts(j, temp_c), 2))
    worst = max((out[what]["end_C"] for what, _, _ in spots), default=temp_c)
    out.update(end_C=worst, melts=worst >= MELTS,
               melts_after_ms=min((out[what]["melts_after_ms"] for what, _, _ in spots), default=None))
    return out


def fault_words(f):
    """A rail's fault result in a few words."""
    if f["melts"]:
        return f"melts after {f['melts_after_ms']:.3g} ms"
    return f"{f['end_C']:.0f} °C"


def run(board, rl, cfg, copper=None):
    """Solve one [[rail]] table `rl` of the sidecar file `cfg`. Returns (result, Solved or None)."""
    copper = copper or Copper(board)
    defaults = cfg.get("rails", {})

    def setting(key, fallback):
        return float(rl.get(key, defaults.get(key, fallback)))
    res = {"name": rl.get("name") or (rl.get("from") and f"{rl['from']}") or "?"}
    limits = {k: float(rl[k]) for k in LIMITS if k in rl}
    res.update(limits)
    try:
        sources, loads = _terminals(board, rl)
        pads = sources + [p for _, ps, _ in loads for p in ps]
        nets = sorted({p.net for p in pads})
        if "" in nets:
            p = next(p for p in pads if not p.net)
            raise RailError(f"{_label(p)} has no net")
        if len(nets) > 1:
            where = "; ".join(f"{net}: " + ", ".join(sorted({_label(p) for p in pads if p.net == net})) for net in nets)
            raise RailError(f"a rail is the copper of one net, and these pads are on {len(nets)} ({where}). Write one "
                            f"rail for each net the current passes through")
        if "max_mOhm" in limits and len(loads) > 1:
            raise RailError("max_mOhm is for a rail with one current (`to` and `current_A`); with `loads`, set "
                            "max_drop_mV")
    except RailError as e:
        res.update(status="error", detail=str(e))
        return res, None
    net = nets[0]
    mesh, temp_c, plating = setting("mesh", 0.25), setting("temp_C", 25.0), setting("plating_um", 20.0)
    res.update(net=net, current_A=round(sum(a for _, _, a in loads), 6), temp_C=temp_c, plating_um=plating,
               mesh_mm=mesh, sources=sorted({_label(p) for p in sources}))
    for label, ps, _ in loads:                       # is there copper from the supply to each load?
        lost = next((p for p in ps + sources if not copper.joined(sources[0], p)), None)
        if lost is not None:
            res.update(status="open", detail=f"no copper on {net} from {_label(sources[0])} to {_label(lost)}: the "
                                             f"board's copper does not join them. Is the net routed, and are the "
                                             f"pours filled and saved?")
            return res, None
    box = _extent(board, copper, net, pads)
    try:
        n, s = _solve(board, copper, net, sources, loads, box, mesh, temp_c, plating / 1000)
    except dc.Open as e:
        res.update(status="error", detail=f"the model lost the copper on {net} between {_label(sources[0])} and "
                                          f"{loads[e.load][0]} on a {mesh:g} mm grid, though the board does join "
                                          f"them: please report this board as a bug")
        return res, None

    # ---- what the solution says
    total = sum(a for _, _, a in loads)
    drops = [d * 1e3 for d in s.drops]
    worst = max(drops)
    res.update(drop_mV=round(worst, 3), loss_mW=round(float(s.loss.sum()) * 1e3, 2), nodes=len(n.keys))
    if len(loads) == 1:
        res["R_mOhm"] = round(worst / total, 4)
    res["loads"] = [{"pads": label, "A": amps, "drop_mV": round(d, 3)} for (label, _, amps), d in zip(loads, drops)]
    peak = _peak(n, s)
    if peak:
        res.update(peak_A_mm2=round(peak[0], 1), peak_at={"layer": peak[1], "x": round(peak[2], 2),
                                                           "y": round(peak[3], 2)})
    vias = _vias(board, n, s)
    if vias:
        res.update(via_max_A=round(vias[0][0], 3), via_at={"x": round(vias[0][1], 3), "y": round(vias[0][2], 3)},
                   vias_carrying=sum(1 for v in vias if v[0] >= 0.01 * total),
                   vias=[{"x": round(x, 3), "y": round(y, 3), "hole_mm": d, "A": round(i, 3)} for i, x, y, d in vias[:5]])
    by_node = {}
    for (pid, _), node in n.pad_node.items():
        by_node[node] = pid
    names = {id(p): _label(p) for p in pads}

    def shares(pairs):
        out = {}
        for node, amps in pairs:
            out[names[by_node[node]]] = out.get(names[by_node[node]], 0.0) + amps
        return [{"pad": k, "A": round(v, 4)} for k, v in out.items()]
    res["shares"] = {"from": shares(s.supply), "to": [x for pairs in s.loads for x in shares(pairs)]}

    # ---- how much the answer owes to the grid: the same rail on a grid twice as coarse
    notes = []
    if rl.get("mesh_check", defaults.get("mesh_check", True)):
        try:
            _, coarse = _solve(board, copper, net, sources, loads, box, 2 * mesh, temp_c, plating / 1000)
            was = max(coarse.drops) * 1e3
            pct = 100 * (was - worst) / worst if worst else 0.0
            res["mesh_check"] = {"mesh_mm": 2 * mesh, "drop_mV": round(was, 3), "moved_pct": round(pct, 1)}
            if abs(pct) > 5:
                notes.append(f"the drop moves {abs(pct):.0f} % between a {2 * mesh:g} mm and a {mesh:g} mm grid: the "
                             f"copper has detail that grid does not settle. Set mesh = {mesh / 2:g} for this rail")
        except dc.Open:
            notes.append(f"a grid of {2 * mesh:g} mm loses this rail's copper, so there is no coarser result to "
                         f"compare with")
    over = []
    if "fault_A" in rl:
        try:
            f = res["fault"] = _fault(board, copper, rl, defaults, net, n, s, sources, loads, box, mesh, temp_c,
                                      plating / 1000)
        except RailError as e:
            res.update(status="error", detail=str(e))
            return res, None
        hot = max((k for k in ("copper", "via") if k in f), key=lambda k: f[k]["end_C"], default=None)
        where = {"copper": "the hardest-worked copper", "via": "the hardest-worked via"}.get(hot, "the copper")
        if f["melts"]:
            over.append(f"a fault of {f['A']:g} A melts {where} after {f['melts_after_ms']:.3g} ms, and it lasts "
                        f"{f['ms']:g} ms")
        elif f["end_C"] > f["max_C"]:
            over.append(f"a fault of {f['A']:g} A for {f['ms']:g} ms takes {where} to {f['end_C']:.0f} °C, limit "
                        f"{f['max_C']:g}")
        elif f["end_C"] > SOFT:
            notes.append(f"the copper outlasts the fault but reaches {f['end_C']:.0f} °C: above about {SOFT:g} °C "
                         f"solder has melted and the laminate is damaged. Set fault_max_C to fail on that")
    res["notes"] = notes

    for key, value, unit in (("max_drop_mV", worst, "mV"), ("max_mOhm", res.get("R_mOhm"), "mΩ"),
                             ("max_A_mm2", res.get("peak_A_mm2"), "A/mm²"), ("max_via_A", res.get("via_max_A"), "A")):
        if key in limits and value is not None and value > limits[key]:
            what = {"max_drop_mV": "drop", "max_mOhm": "resistance", "max_A_mm2": "peak current density",
                    "max_via_A": "largest via current"}[key]
            over.append(f"{what} {value:.3g} {unit}, limit {limits[key]:g}")
    res.update(over=over, status="over" if over else "ok")
    return res, Solved(net, n, s, sources, loads, box, vias, peak)


LIMITS = ("max_drop_mV", "max_mOhm", "max_A_mm2", "max_via_A")


def _limited(r):
    return any(k in r for k in LIMITS) or "fault" in r


def _num(r, key, fmt):
    return format(r[key], fmt) if r.get(key) is not None else "–"


def _word(r):
    if r["status"] == "ok":
        return "ok" if _limited(r) else "measured"
    if r["status"] == "over":
        return "OVER LIMIT: " + "; ".join(r["over"])
    return f"{r['status'].upper()}: {r.get('detail', '')}"


HEAD = ["Rail", "Net", "I (A)", "R (mΩ)", "Drop (mV)", "Loss (mW)", "Peak (A/mm²)", "Largest via (A)", "Result"]
FAULT = "After the fault"


def head(results):
    """The table's columns: one more when a rail has a fault declared."""
    return HEAD[:-1] + [FAULT] + HEAD[-1:] if any("fault" in r for r in results) else HEAD


def rows(results):
    faults = any("fault" in r for r in results)
    return [[r["name"], f"`{r['net']}`" if r.get("net") else "–", _num(r, "current_A", "g"), _num(r, "R_mOhm", ".2f"),
             _num(r, "drop_mV", ".1f"), _num(r, "loss_mW", ".0f"), _num(r, "peak_A_mm2", ".0f"),
             _num(r, "via_max_A", ".2f") if r.get("vias_carrying") else "–",
             *([fault_words(r["fault"]) if "fault" in r else "–"] if faults else []), _word(r)] for r in results]


def markdown(columns, lines):
    out = ["| " + " | ".join(columns) + " |", "|" + "---|" * len(columns)]
    return "\n".join(out + ["| " + " | ".join(str(c).replace("|", "\\|") for c in row) + " |" for row in lines])


def table(results):
    return markdown(head(results), rows(results))


def _count(n, what):
    return f"{n} {what}{'s' if n != 1 else ''}"


def headline(results, senses=()):
    """One sentence for the top of the record."""
    n, both = len(results), list(results) + list(senses)
    broken = [r for r in both if r["status"] in ("open", "error")]
    over = [r for r in both if r["status"] == "over"]
    limited = [r for r in results if _limited(r)] + [r for r in senses if "max_error_pct" in r]
    what = " and ".join(_count(len(x), name) for x, name in ((results, "rail"), (senses, "sense tap")) if x)
    if broken or over:
        parts = ([f"{len(over)} over {'its limit' if len(over) == 1 else 'their limits'}"] if over else []) + (
            [f"{len(broken)} not solved"] if broken else [])
        return f"Of {what}: " + ", ".join(parts)
    if senses:
        if len(limited) == len(both):
            return f"{what[0].upper()}{what[1:]}: all within their limits"
        return f"{what[0].upper()}{what[1:]}: all solved" + (
            f", and the {len(limited)} with limits are within them" if limited else
            "; no limits are set, so the values are measurements only")
    if n == 1:
        return "The rail is within its limits" if limited else "The rail is solved; no limit is set for it"
    if len(limited) == n:
        return f"All {n} rails are within their limits"
    if not limited:
        return f"All {n} rails are solved; no limits are set, so the values are measurements only"
    return f"All {n} rails are solved, and the {len(limited)} with limits are within them"


WORDS = {"ok": "ok", "over": "over a limit", "open": "open", "error": "in error"}


def since(prev, results, board_sha):
    """What moved since the record `prev` (the summary.json of an earlier run, or None): for each rail its
    earlier drop and result, and whether the drop moved by 1 % or the result changed."""
    if not prev or "rails" not in prev:
        return None
    old = {r.get("name"): r for r in prev["rails"]}
    out = []
    for r in results:
        o = old.pop(r["name"], None)
        if o is None:
            out.append({"name": r["name"], "change": "new"})
            continue
        a, b = r.get("drop_mV"), o.get("drop_mV")
        moved = r["status"] != o.get("status") or (a is None) != (b is None) or (
            a is not None and abs(a - b) > 0.01 * max(abs(a), abs(b)))
        out.append({"name": r["name"], "change": "moved" if moved else "same", "was_drop_mV": b,
                    "was_status": o.get("status")})
    return {"record": prev.get("generated"), "board_changed": (prev.get("board") or {}).get("sha256") != board_sha,
            "rails": out, "removed": sorted(n for n in old if n)}


def since_lines(s, results):
    """The `since` entry as lines of text."""
    from .. import report
    if s is None:
        return []
    now = {r["name"]: r for r in results}
    out = []
    for row in s["rails"]:
        r = now[row["name"]]
        if row["change"] == "new":
            out.append(f"{row['name']}: new, not in that record")
        elif row["change"] == "moved":
            parts = []
            a, b = r.get("drop_mV"), row["was_drop_mV"]
            if a is not None and b is not None and abs(a - b) > 0.01 * max(abs(a), abs(b)):
                parts.append(f"drop {a:.1f} mV, was {b:.1f} ({100 * (a - b) / b:+.0f} %)" if b else f"drop {a:.1f} mV")
            if r["status"] != row["was_status"]:
                parts.append(f"now {WORDS.get(r['status'], r['status'])}, was "
                             f"{WORDS.get(row['was_status'], row['was_status'])}")
            out.append(f"{row['name']}: " + "; ".join(parts))
    out += [f"{name}: in that record, not in the sidecar file now" for name in s["removed"]]
    if not out:
        return [f"No rail has moved since {report.since_head(s)}."]
    return [f"Since {report.since_head(s)}:"] + [f"- {line}" for line in out]


def write_record(folder, board, copper, sidecar, solved, prov, moved=None, senses=()):
    """Write the study record of a run: `solved` is [(result, Solved or None)] for the rails, `senses`
    [(result, [(side index, Solved)] or None)] for the sense taps; `moved` is what since() returned. Returns the
    path of report.html."""
    from pathlib import Path

    from .. import plot, report
    from . import sense
    rec = report.Record(folder)
    rec.save("inputs/" + Path(sidecar).name, Path(sidecar).read_text(encoding="utf-8"))
    results, taps = [r for r, _ in solved], [r for r, _ in senses]
    bad = [r for r in results + taps if r["status"] != "ok"]
    blocks = [("status", not bad, headline(results, taps)),
              ("p", "DC drop in the copper: each rail's net is solved as it is drawn in the board file, with its "
                    "tracks, pours and vias, for the current the sidecar file gives it. Connectors, wires and the "
                    "parts themselves come on top.")]
    if results:
        blocks.append(("table", head(results), rows(results)))
    if taps:
        blocks.append(("table", sense.HEAD, sense.rows(taps)))
    lines = since_lines(moved, results)
    if lines:
        blocks.append(("p", lines[0]))
        if len(lines) > 1:
            blocks.append(("list", [line[2:] for line in lines[1:]]))
    for k, (r, sv) in enumerate(solved, 1):
        blocks.append(("h", r["name"]))
        if sv is None:
            blocks.append(("p", f"{r['status'].upper()}: {r.get('detail', 'not solved')}"))
            continue
        stem = f"rail{k}_{slug(r['name'])[:48]}"
        plot.rail(board, copper, sv, r, rec.dir / f"{stem}.png")
        r["plot"] = f"{stem}.png"
        blocks.append(("img", f"{stem}.png", f"{r['name']}: current density and voltage drop in the copper of "
                                              f"{r['net']}"))
        if r["status"] == "over":
            blocks.append(("p", "Over the limit: " + "; ".join(r["over"]) + "."))
        facts = [["Net", f"`{r['net']}`"],
                 ["Current in at", ", ".join(f"`{x}`" for x in r["sources"])]]
        if len(r["loads"]) == 1:
            facts.append(["Current out at", f"`{r['loads'][0]['pads']}`, {r['current_A']:g} A"])
            facts.append(["Resistance", f"{r['R_mOhm']:.3f} mΩ"])
            facts.append(["Drop", f"{r['drop_mV']:.2f} mV"])
        else:
            facts.append(["Loads", f"{len(r['loads'])}, {r['current_A']:g} A together"])
            facts.append(["Largest drop", f"{r['drop_mV']:.2f} mV"])
        facts.append(["Heat in the copper", f"{r['loss_mW']:.1f} mW"])
        if "peak_A_mm2" in r:
            at = r["peak_at"]
            facts.append(["Peak current density", f"{r['peak_A_mm2']:.0f} A/mm² on {at['layer']} near "
                                                  f"({at['x']:.1f}, {at['y']:.1f}) mm, averaged over {AVERAGE:g} mm"])
        if "via_max_A" in r:
            k = r["vias_carrying"]
            facts.append(["Vias", f"{k} {'carries' if k == 1 else 'carry'} 1 % of the current or more; the largest "
                                  f"carries {r['via_max_A']:.2f} A at ({r['via_at']['x']:.2f}, "
                                  f"{r['via_at']['y']:.2f}) mm" if k else
                          "None carries 1 % of the current or more"])
        facts.append(["Copper taken at", f"{r['temp_C']:g} °C; plated holes with a {r['plating_um']:g} µm wall"])
        check = r.get("mesh_check")
        facts.append(["Grid", f"{r['mesh_mm']:g} mm, {r['nodes']} nodes" + (
            f"; on a {check['mesh_mm']:g} mm grid the drop is {check['drop_mV']:.2f} mV ({check['moved_pct']:+.1f} %)"
            if check else "")])
        blocks.append(("table", ["", ""], facts))
        if len(r["loads"]) > 1:
            blocks.append(("table", ["Load", "Current (A)", "Drop (mV)"],
                           [[f"`{x['pads']}`", f"{x['A']:g}", f"{x['drop_mV']:.2f}"] for x in r["loads"]]))
        for side, title in (("from", "How the current divides between the pads it enters at"),
                            ("to", "How the current divides between the pads it leaves at")):
            if len(r["shares"][side]) > len(r["loads"] if side == "to" else [0]):
                blocks.append(("table", [title, "A"], [[f"`{x['pad']}`", f"{x['A']:.3f}"] for x in r["shares"][side]]))
        if r.get("vias") and r["via_max_A"] >= 0.01 * r["current_A"]:
            blocks.append(("table", ["Via or plated hole at (mm)", "Hole (mm)", "Current (A)"],
                           [[f"({v['x']:.2f}, {v['y']:.2f})", f"{v['hole_mm']:g}", f"{v['A']:.2f}"] for v in r["vias"]
                            if v["A"] >= 0.01 * r["current_A"]]))
        if "fault" in r:
            f = r["fault"]
            blocks.append(("p", f"Fault: {f['A']:g} A to `{f['at']}` for {f['ms']:g} ms, with the copper at "
                                f"{f['start_C']:g} °C when it starts and none of the heat leaving it (Onderdonk's "
                                f"equation), so the copper ends no hotter than this."))
            lines = []
            for key, what in (("copper", "Hardest-worked copper"), ("via", "Hardest-worked via")):
                if key in f:
                    q = f[key]
                    where = (f"{q['layer']} near ({q['x']:.1f}, {q['y']:.1f}) mm" if key == "copper" else
                             f"{q['hole_mm']:g} mm hole at ({q['x']:.2f}, {q['y']:.2f}) mm, {q['A']:g} A")
                    lines.append([what, where, f"{q['A_mm2']:.0f}",
                                  "melts" if q["end_C"] >= MELTS else f"{q['end_C']:.0f}", f"{q['melts_after_ms']:.3g}"])
            blocks.append(("table", ["", "Where", "A/mm²", "Ends at (°C)", "Would melt after (ms)"], lines))
        if r["notes"]:
            blocks.append(("list", r["notes"]))
    for k, (r, sides) in enumerate(senses, 1):
        blocks.append(("h", r["name"]))
        if sides is None:
            blocks.append(("p", f"{r['status'].upper()}: {r.get('detail', 'not solved')}"))
            continue
        if r["status"] == "over":
            blocks.append(("p", "Over the limit: " + "; ".join(r["over"]) + "."))
        blocks.append(("p", f"The amplifier sees the drop of {r['resistor']} plus the drop in whatever power copper "
                            f"lies between each tap and the pad of {r['resistor']}. A tap carries no current, so "
                            f"the pad it ends on is at the voltage of the place where it joins that copper."))
        blocks.append(("table", ["", ""], [
            ["Resistor", f"`{r['resistor']}`, {r['mOhm']:g} mΩ"],
            ["Current", f"{r['current_A']:g} A"],
            ["The resistor's own drop", f"{r['ideal_mV']:.3f} mV"],
            ["Copper between the taps adds", f"{r['error_mV']:.3f} mV"],
            ["The reading is off by", f"{r['error_pct']:+.2f} %"],
            ["The resistor reads as", f"{r['reads_as_mOhm']:.4f} mΩ"]]))
        blocks.append(("table", ["Side", "Tap ends on", "All the copper on this side (mΩ)",
                                 "Of it, inside the tap (mΩ)", "which adds (mV)"],
                       [[f"`{x['net']}`", f"`{x['tap']}`",
                         f"{x['path_mOhm']:.3f}" if x.get("path_mOhm") is not None else "–",
                         f"{x['error_mV'] / r['current_A']:.3f}", f"{x['error_mV']:.3f}"] for x in r["sides"]]))
        for i, sv in sides:
            x = r["sides"][i]
            stem = f"sense{k}{'ab'[i]}_{slug(r['name'])[:44]}"
            plot.rail(board, copper, sv, x["rail"], rec.dir / f"{stem}.png")
            x["plot"] = x["rail"]["plot"] = f"{stem}.png"
            blocks.append(("img", f"{stem}.png", f"{r['name']}: the copper of {x['net']}, with the tap at {x['tap']}"))
        if r["notes"]:
            blocks.append(("list", r["notes"]))
    blocks += [("h", "Where this came from"),
               ("table", ["", ""], [list(row) for row in report.provenance_rows(dict(prov, solvers=[SOLVER]))])]
    if board.notes:
        blocks += [("h", "Reader notes"), ("list", board.notes)]
    summary = dict(prov, check="rails", solver=SOLVER, status="ok" if not bad else "fail", rails=results)
    if taps:
        summary["senses"] = taps
    if moved is not None:
        summary["rails_since"] = moved
    return rec.write(f"DC rails: {board.path.stem}", blocks, summary)


SOLVER = "built in: the copper as a resistor network, solved directly (SciPy)"
