"""Loop inductance: one current loop on the board as a FastHenry filament model.

A loop is one part where the loop is opened (the port) and the other parts around it, each shorted
from one pad to the other. Everything between the parts is the board's real copper on the nets the
loop touches: all its tracks and vias, and the poured copper (meshed as a grid of filaments) around
the loop's pads. FastHenry then gives the impedance seen at the port.
"""
import math
import re
from dataclasses import dataclass, field
from pathlib import Path

from .. import network
from ..geometry import Copper

SIGMA_CU = 5.8e4        # S/mm
MIN_MESH = 0.1          # mm; the grid is not refined below this on its own
_STEP = re.compile(r"^\s*([^:\s]+)\s*:\s*([^-\s]+)\s*-\s*([^-\s]+)\s*$")


class LoopError(Exception):
    pass


@dataclass
class Model:
    text: str           # FastHenry input
    filaments: int
    nets: list
    region: tuple       # x0, y0, x1, y1: the box the pours are meshed in
    length: float       # mm of jumpers + rough path through the parts' pads
    margin: float = 0.0     # mm, as used (it is raised when the copper that closes the loop lies further out)
    mesh: float = 0.0       # mm, as used (it is refined when the grid loses a connection)
    pads: list = field(default_factory=list)      # [(pad in, pad out)] per step, the port first
    notes: list = field(default_factory=list)


def parse_step(s):
    m = _STEP.match(s)
    if not m:
        raise LoopError(f"can't read {s!r}: write a step as REF:PAD-PAD, for example C14:2-1")
    return m.groups()


def build(board, port, path, freq=1e7, margin=4.0, mesh=0.5, copper=None):
    """FastHenry model of the loop: `port` and each item of `path` are 'REF:PAD-PAD' steps, in the
    order the current goes round. Returns a Model."""
    copper = copper or Copper(board)
    steps = [parse_step(port)] + [parse_step(s) for s in path]
    if len(steps) < 2:
        raise LoopError("a loop needs the port and at least one more part")
    # resolve pads; pads that share a name resolve to the one nearest the previous step
    pads, near = [], None
    for ref, a, c in steps:
        try:
            pa = board.pad(ref, a, near)
            pc = board.pad(ref, c, (pa.x, pa.y))
        except KeyError as e:
            raise LoopError(str(e.args[0])) from None
        pads.append((pa, pc))
        near = (pc.x, pc.y)
    hops = [(pc, pads[(k + 1) % len(pads)][0]) for k, (_, pc) in enumerate(pads)]
    for pc, nxt in hops:
        if pc.net != nxt.net:
            raise LoopError(f"{pc.ref} pad {pc.name} is on {pc.net or 'no net'} but the next step starts at "
                            f"{nxt.ref} pad {nxt.name} on {nxt.net or 'no net'}: the steps don't form a loop")
    nets = sorted({p.net for pr in pads for p in pr})
    if "" in nets:
        raise LoopError("a pad in the loop has no net")
    for pc, nxt in hops:                              # is there copper between each part and the next?
        if not copper.joined(pc, nxt):
            raise LoopError(f"no copper on {pc.net} from {pc.ref} pad {pc.name} to {nxt.ref} pad {nxt.name}: the "
                            f"board's copper does not join them. Is the net routed, and are the pours filled and "
                            f"saved?")
    allp = [p for pr in pads for p in pr]
    notes, margin0, mesh0 = [], margin, mesh

    def pn(n, p):
        return n.pad_node[(id(p), p.layers[0])]

    # ---- build the network; widen the box or refine the grid until it joins what the copper joins
    while True:
        box = (min(p.x for p in allp) - margin, min(p.y for p in allp) - margin,
               max(p.x for p in allp) + margin, max(p.y for p in allp) + margin)
        n = network.build(board, copper, nets, box, mesh)
        root = n.groups()
        lost = [(pc, nxt) for pc, nxt in hops if root(pn(n, pc)) != root(pn(n, nxt))]
        if not lost:
            break
        pc, nxt = lost[0]
        if not n.joined_exactly(pc, nxt) and margin < 1000:
            margin = math.ceil(max(margin * 1.5, margin + 1) * 2) / 2     # the pour that joins them is outside the box
        elif mesh / 2 >= MIN_MESH - 1e-9:
            mesh = mesh / 2                           # the copper is there, but finer than the grid
        else:
            raise LoopError(f"the model lost the copper on {pc.net} from {pc.ref} pad {pc.name} to {nxt.ref} pad "
                            f"{nxt.name} even on a {mesh:g} mm grid. The board does join them: please report "
                            f"this board as a bug")
    if margin != margin0:
        notes.append(f"margin raised from {margin0:g} to {margin:g} mm: the copper that closes the loop reaches "
                     f"outside the first box")
    if mesh != mesh0:
        notes.append(f"mesh refined from {mesh0:g} to {mesh:g} mm: the copper that closes the loop is finer than "
                     f"the first grid")
    notes += n.notes
    if n.rescues:
        notes.append(f"{n.rescues} pad or via connection(s) to a pour are narrower than the grid and are modelled "
                     f"as a single bar each")

    # ---- the loop's parts: shorted pad to pad, except the port
    b = board
    x0, y0 = box[0], box[1]
    parent = {}

    def find(i):
        i = root(i)
        while parent.get(i, i) != i:
            i = parent[i]
        return i
    length = 0.0
    for k, (pa, pc) in enumerate(pads):
        length += math.hypot(pa.x - pc.x, pa.y - pc.y)
        if k == 0:
            continue
        i, j = pn(n, pa), pn(n, pc)
        n.seg(i, j, max(0.2, min(pa.w, pa.h, pc.w, pc.h)), b.t[pa.layers[0]], 3)
        parent[find(i)] = find(j)
    port_nodes = pn(n, pads[0][0]), pn(n, pads[0][1])
    keep = find(port_nodes[0])
    live = [i for i in range(len(n.keys)) if find(i) == keep]
    name = {i: f"N{i}" for i in live}

    out = [f"* kicad-physics loop: {board.path.name}, port {port}, path {' '.join(path)}",
           ".units mm", f".default sigma={SIGMA_CU:g} nhinc=1 nwinc=1"]
    for i in live:
        k = n.keys[i]
        out.append(f"{name[i]} x={k[2] - x0:.9f} y={k[3] - y0:.9f} z={b.z[k[1]]:.4f}")   # nm: see _straighten
    cnt = 0
    for s, (i, j, w, h, nw) in enumerate(n.segs):
        if i in name and j in name:
            out.append(f"E{s} {name[i]} {name[j]} w={w:.4f} h={h:.4f}" + (f" nwinc={nw}" if nw > 1 else ""))
            cnt += nw
    eq = list(range(len(n.keys)))                   # each short once, as FastHenry warns on repeats

    def eroot(i):
        while eq[i] != i:
            eq[i] = eq[eq[i]]
            i = eq[i]
        return i
    for i, j in n.equiv:
        if i in name and j in name and eroot(i) != eroot(j):
            eq[eroot(i)] = eroot(j)
            out.append(f".equiv {name[i]} {name[j]}")
    out += [f".external {name[port_nodes[0]]} {name[port_nodes[1]]}",
            f".freq fmin={freq:g} fmax={freq:g} ndec=1", ".end", ""]
    return Model("\n".join(out), cnt, nets, box, length, margin, mesh, pads, notes)


def slug(name):
    return "".join(c if c.isalnum() else "_" for c in name).strip("_") or "loop"


def prepare(b, lp, cfg, copper=None):
    """Read one [[loop]] table `lp` of the sidecar file `cfg` and build its model.
    Returns (result so far, Model or None)."""
    freq = float(lp.get("freq", cfg.get("freq", 1e7)))
    res = {"name": lp.get("name", lp.get("port", "?")), "port": lp.get("port"), "path": lp.get("path", []),
           "freq_Hz": freq, "max_nH": lp.get("max_nH")}
    try:
        m = build(b, lp["port"], lp["path"], freq=freq, margin=float(lp.get("margin", cfg.get("margin", 4.0))),
                  mesh=float(lp.get("mesh", cfg.get("mesh", 0.5))), copper=copper)
    except KeyError as e:
        res.update(status="error", detail=f"the loop needs a {e.args[0]!r} entry")
        return res, None
    except LoopError as e:
        res.update(status="open", detail=str(e))
        return res, None
    res.update(filaments=m.filaments, nets=m.nets, margin_mm=m.margin, mesh_mm=m.mesh, notes=m.notes)
    return res, m


def solve(res, m, binary=None, keep=None):
    """Solve a prepared loop and finish its result."""
    from ..solvers import fasthenry
    if m is None:
        return res
    kp = Path(keep) / (slug(res["name"]) + ".inp") if keep else None
    r, l = fasthenry.solve(m.text, res["freq_Hz"], binary, keep=kp)
    res.update(L_nH=round(l * 1e9, 2), R_mOhm=round(r * 1e3, 1))
    lim = res["max_nH"]
    res["status"] = "ok" if lim is None or res["L_nH"] <= float(lim) else "over"
    return res


def run(b, lp, cfg, binary=None, keep=None, copper=None):
    """Build and solve one [[loop]] table. Returns its result as a dict."""
    return solve(*prepare(b, lp, cfg, copper), binary=binary, keep=keep)


def table(results):
    rows = ["| Loop | L (nH) | Limit (nH) | R (mΩ) | Result |", "|---|---|---|---|---|"]
    for r in results:
        lim = "–" if r.get("max_nH") is None else f"{float(r['max_nH']):g}"
        if "L_nH" in r:
            word = {"ok": "ok" if r.get("max_nH") is not None else "measured", "over": "OVER LIMIT"}[r["status"]]
            rows.append(f"| {r['name']} | {r['L_nH']:.1f} | {lim} | {r['R_mOhm']:.0f} | {word} |")
        else:
            rows.append(f"| {r['name']} | – | {lim} | – | {r['status'].upper()}: {r['detail']} |")
    return "\n".join(rows)


def headline(results):
    """One sentence for the top of the record."""
    n = len(results)
    bad = [r for r in results if r["status"] != "ok"]
    limited = [r for r in results if r.get("max_nH") is not None]
    if bad:
        return f"{len(bad)} of {n} loops are open or over the limit" if n != 1 else "The loop is open or over its limit"
    if n == 1:
        return "The loop is closed and within its limit" if limited else "The loop is closed; no limit is set for it"
    if len(limited) == n:
        return f"All {n} loops are closed and within their limits"
    if not limited:
        return f"All {n} loops are closed; no limits are set, so the values are measurements only"
    return f"All {n} loops are closed, and the {len(limited)} with a limit are within it"


def write_record(folder, board, copper, sidecar, prepared, prov, solver_note):
    """Write the study record of a run: `prepared` is [(result, Model or None)], solved.
    Returns the path of report.html."""
    from .. import plot, report
    rec = report.Record(folder)
    rec.save("inputs/" + Path(sidecar).name, Path(sidecar).read_text(encoding="utf-8"))
    results = [r for r, _ in prepared]
    bad = [r for r in results if r["status"] != "ok"]
    n = len(results)
    blocks = [("status", not bad, headline(results)),
              ("p", "Loop inductance at the copper: each part in a loop is replaced by a short between its pads, and "
                    "the tracks, vias and poured copper between the parts are solved as they are drawn in the board "
                    "file. Package and capacitor inductance come on top."),
              ("table", ["Loop", "L (nH)", "Limit (nH)", "R (mΩ)", "Result"], [
                  [r["name"], f"{r['L_nH']:.1f}" if "L_nH" in r else "–",
                   "–" if r.get("max_nH") is None else f"{float(r['max_nH']):g}",
                   f"{r['R_mOhm']:.0f}" if "R_mOhm" in r else "–",
                   {"ok": "ok" if r.get("max_nH") is not None else "measured", "over": "OVER LIMIT"}.get(
                       r["status"], r["status"].upper())] for r in results])]
    for k, (r, m) in enumerate(prepared, 1):
        blocks.append(("h", r["name"]))
        if m is None or "L_nH" not in r:
            blocks.append(("p", f"{r['status'].upper()}: {r.get('detail', 'not solved')}"))
            continue
        stem = f"loop{k}_{slug(r['name'])[:48]}"
        rec.save(f"inputs/{stem}.inp", m.text)
        plot.loop(board, copper, m, r, rec.dir / f"{stem}.png")
        r["plot"], r["model"] = f"{stem}.png", f"inputs/{stem}.inp"
        blocks.append(("img", f"{stem}.png", f"{r['name']}: the copper of the loop's nets on each layer"))
        x0, y0, x1, y1 = m.region
        blocks.append(("table", ["", ""], [
            ["Port (the part the loop is opened at)", f"`{r['port']}`"],
            ["Path (parts shorted pad to pad)", ", ".join(f"`{s}`" for s in r["path"])],
            ["Nets", ", ".join(f"`{x}`" for x in m.nets)],
            ["Solved at", f"{r['freq_Hz'] / 1e6:g} MHz"],
            ["Pours meshed", f"on a {m.mesh:g} mm grid, in a box {m.margin:g} mm around the loop's pads "
                             f"({x1 - x0:.1f} x {y1 - y0:.1f} mm)"],
            ["Model", f"{m.filaments} filaments, kept as `inputs/{stem}.inp`"]]))
        if m.notes:
            blocks.append(("list", m.notes))
    blocks += [("h", "Where this came from"),
               ("table", ["", ""], [list(row) for row in report.provenance_rows(dict(prov, solvers=[solver_note]))])]
    if board.notes:
        blocks += [("h", "Reader notes"), ("list", board.notes)]
    summary = dict(prov, check="loops", solver=solver_note, status="ok" if not bad else "fail", loops=results)
    return rec.write(f"Loop inductance: {board.path.stem}", blocks, summary)
