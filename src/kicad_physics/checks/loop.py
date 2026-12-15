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


EDGE = ("current_A", "edge_ns", "node_pF", "switch_kHz")


def edge_inputs(lp):
    """The loop's switching entries, checked: {} when it has none. Raises ValueError with what is wrong."""
    given = {k: lp[k] for k in EDGE if lp.get(k) is not None}
    lim = lp.get("max_overshoot_V")
    for k, v in list(given.items()) + ([("max_overshoot_V", lim)] if lim is not None else []):
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not v > 0:
            raise ValueError(f"{k} must be a number above zero, not {v!r}")
    if (given or lim is not None) and "current_A" not in given:
        raise ValueError("the loop needs current_A, the current the switch turns off, for "
                         + ", ".join([k for k in given] + (["max_overshoot_V"] if lim is not None else [])))
    if lim is not None and "edge_ns" not in given and "node_pF" not in given:
        raise ValueError("max_overshoot_V needs edge_ns (how fast the current falls) or node_pF (the "
                         "capacitance of the switch node), or both")
    return {k: float(v) for k, v in given.items()}


def at_the_edge(sw, l_nh):
    """What a loop of `l_nh` does when the switch in it turns off `current_A`. The units fall out whole:
    nH x A / ns = V, nH x A x A = nJ, nJ x kHz = uW.

    energy_nJ    what the loop holds, L I2 / 2. It is lost at every turn-off (loss_mW with switch_kHz).
    spike_V      L x I / edge_ns: the voltage across the loop while the current falls in a straight line.
    ring_MHz     the loop against the capacitance of the switch node, 1 / (2 pi sqrt(L C)).
    ring_ohm     sqrt(L / C): the resistance that damps that ringing, where a snubber's resistor starts.
    overshoot_V  how far the node rises above its rail. With edge_ns alone it is spike_V. With node_pF
                 the node rings, with nothing to damp it, and the first peak is
                 2 L I / T x sin(w T / 2) while the edge T is shorter than half a ring period and
                 2 L I / T after that; with no edge_ns the current stops at once and the peak is
                 I x sqrt(L / C).
    """
    i, t, c, f = sw["current_A"], sw.get("edge_ns"), sw.get("node_pF"), sw.get("switch_kHz")
    out = {"energy_nJ": round(0.5 * l_nh * i * i, 2)}
    if f is not None:
        out["loss_mW"] = round(out["energy_nJ"] * f * 1e-3, 3)
    if t is not None:
        out["spike_V"] = round(l_nh * i / t, 2)
    if c is not None:
        w = 1.0 / math.sqrt(l_nh * 1e-9 * c * 1e-12)            # rad/s
        z = math.sqrt(1e3 * l_nh / c)
        out.update(ring_MHz=round(w / (2 * math.pi) / 1e6, 1), ring_ohm=round(z, 2))
        if t is None:
            peak = i * z
        else:
            x = w * t * 1e-9
            peak = 2 * l_nh * i / t * (math.sin(x / 2) if x < math.pi else 1.0)
        out["overshoot_V"] = round(peak, 2)
    elif t is not None:
        out["overshoot_V"] = out["spike_V"]
    return out


def limited(r):
    return r.get("max_nH") is not None or r.get("max_overshoot_V") is not None


def prepare(b, lp, cfg, copper=None):
    """Read one [[loop]] table `lp` of the sidecar file `cfg` and build its model.
    Returns (result so far, Model or None)."""
    freq = float(lp.get("freq", cfg.get("freq", 1e7)))
    res = {"name": lp.get("name", lp.get("port", "?")), "port": lp.get("port"), "path": lp.get("path", []),
           "freq_Hz": freq, "max_nH": lp.get("max_nH")}
    try:
        sw = edge_inputs(lp)
    except ValueError as e:
        res.update(status="error", detail=str(e))
        return res, None
    if sw:
        res.update(switching=sw, max_overshoot_V=lp.get("max_overshoot_V"))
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
    over = []
    if res["max_nH"] is not None and res["L_nH"] > float(res["max_nH"]):
        over.append("max_nH")
    if "switching" in res:
        res["switching"].update(at_the_edge(res["switching"], res["L_nH"]))
        lim = res.get("max_overshoot_V")
        if lim is not None and res["switching"]["overshoot_V"] > float(lim):
            over.append("max_overshoot_V")
    res["over"] = over
    res["status"] = "over" if over else "ok"
    return res


def run(b, lp, cfg, binary=None, keep=None, copper=None):
    """Build and solve one [[loop]] table. Returns its result as a dict."""
    return solve(*prepare(b, lp, cfg, copper), binary=binary, keep=keep)


def _num(v, fmt="{:.1f}"):
    return "–" if v is None else fmt.format(float(v))


def head(results):
    """The columns of the loops table: the switching ones only when a loop gives its current."""
    edge = any("switching" in r for r in results)
    return ["Loop", "L (nH)", "Limit (nH)", "R (mΩ)"] + (
        ["Overshoot (V)", "Limit (V)", "Ring (MHz)"] if edge else []) + ["Result"]


def rows(results):
    edge = any("switching" in r for r in results)
    out = []
    for r in results:
        sw = r.get("switching", {})
        cells = [r["name"], _num(r.get("L_nH")), _num(r.get("max_nH"), "{:g}"), _num(r.get("R_mOhm"), "{:.0f}")]
        if edge:
            cells += [_num(sw.get("overshoot_V")), _num(r.get("max_overshoot_V"), "{:g}"),
                      _num(sw.get("ring_MHz"), "{:.0f}")]
        if "L_nH" in r:
            cells.append({"ok": "ok" if limited(r) else "measured", "over": "OVER LIMIT"}[r["status"]])
        else:
            cells.append(f"{r['status'].upper()}: {r['detail']}")
        out.append(cells)
    return out


def table(results):
    h = head(results)
    return "\n".join(["| " + " | ".join(h) + " |", "|" + "---|" * len(h)]
                     + ["| " + " | ".join(c) + " |" for c in rows(results)])


def edge_rows(r):
    """The switching edge of a solved loop as rows for its table of facts."""
    sw = r.get("switching")
    if not sw or "energy_nJ" not in sw:
        return []
    out = [["Current the switch turns off", f"{sw['current_A']:g} A"]]
    if "edge_ns" in sw:
        out += [["Time the current takes to fall", f"{sw['edge_ns']:g} ns"],
                ["L × dI/dt across the loop", f"{sw['spike_V']:.1f} V"]]
    if "node_pF" in sw:
        out += [["Capacitance of the switch node", f"{sw['node_pF']:g} pF"],
                ["It rings at", f"{sw['ring_MHz']:.0f} MHz"],
                ["Resistance that damps it (a snubber's starting value)", f"{sw['ring_ohm']:.1f} Ω"]]
    if "overshoot_V" in sw:
        lim = r.get("max_overshoot_V")
        how = ("the first peak of the ringing, with nothing to damp it" if "node_pF" in sw
               else "L × dI/dt; give `node_pF` for the ringing")
        out.append(["Overshoot of the switch node at turn-off",
                    f"{sw['overshoot_V']:.1f} V" + (f" (limit {float(lim):g} V)" if lim is not None else "")
                    + f": {how}"])
    out.append(["Energy the loop holds", f"{sw['energy_nJ']:.1f} nJ, lost at every turn-off"])
    if "loss_mW" in sw:
        out.append(["Lost at", f"{sw['switch_kHz']:g} kHz: {sw['loss_mW']:.2f} mW"])
    return out


WORDS = {"ok": "ok", "over": "over the limit", "open": "open", "error": "in error"}


def since(prev, results, board_sha):
    """What moved since the record `prev` (the summary.json of an earlier run, or None): for each loop, its
    earlier inductance and result, and whether it moved by 0.05 nH or changed its result."""
    if not prev or "loops" not in prev:
        return None
    old = {l.get("name"): l for l in prev["loops"]}
    rows = []
    for r in results:
        o = old.pop(r["name"], None)
        if o is None:
            rows.append({"name": r["name"], "change": "new"})
            continue
        moved = r["status"] != o.get("status") or ("L_nH" in r) != ("L_nH" in o) or (
            "L_nH" in r and abs(r["L_nH"] - o["L_nH"]) >= 0.05)
        rows.append({"name": r["name"], "change": "moved" if moved else "same", "was_L_nH": o.get("L_nH"),
                     "was_status": o.get("status")})
    return {"record": prev.get("generated"), "board_changed": (prev.get("board") or {}).get("sha256") != board_sha,
            "loops": rows, "removed": sorted(n for n in old if n)}


def since_lines(s, results):
    """The `since` entry as lines of text."""
    from .. import report
    if s is None:
        return []
    now = {r["name"]: r for r in results}
    out = []
    for row in s["loops"]:
        r = now[row["name"]]
        if row["change"] == "new":
            out.append(f"{row['name']}: new, not in that record")
        elif row["change"] == "moved":
            parts = []
            if "L_nH" in r and row["was_L_nH"] is not None and abs(r["L_nH"] - row["was_L_nH"]) >= 0.05:
                pct = 100 * (r["L_nH"] - row["was_L_nH"]) / row["was_L_nH"] if row["was_L_nH"] else 0
                parts.append(f"{r['L_nH']:.1f} nH, was {row['was_L_nH']:.1f} ({pct:+.0f} %)")
            if r["status"] != row["was_status"]:
                parts.append(f"now {WORDS.get(r['status'], r['status'])}, was "
                             f"{WORDS.get(row['was_status'], row['was_status'])}")
            out.append(f"{row['name']}: " + "; ".join(parts))
    out += [f"{name}: in that record, not in the sidecar file now" for name in s["removed"]]
    if not out:
        return [f"No loop has moved since {report.since_head(s)}."]
    return [f"Since {report.since_head(s)}:"] + [f"- {line}" for line in out]


def headline(results):
    """One sentence for the top of the record."""
    n = len(results)
    bad = [r for r in results if r["status"] != "ok"]
    lim = [r for r in results if limited(r)]
    if bad:
        return f"{len(bad)} of {n} loops are open or over the limit" if n != 1 else "The loop is open or over its limit"
    if n == 1:
        return "The loop is closed and within its limit" if lim else "The loop is closed; no limit is set for it"
    if len(lim) == n:
        return f"All {n} loops are closed and within their limits"
    if not lim:
        return f"All {n} loops are closed; no limits are set, so the values are measurements only"
    return f"All {n} loops are closed, and the {len(lim)} with a limit are within it"


def write_record(folder, board, copper, sidecar, prepared, prov, solver_note, moved=None):
    """Write the study record of a run: `prepared` is [(result, Model or None)], solved; `moved` is what
    since() returned. Returns the path of report.html."""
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
              ("table", head(results), [c[:-1] + [c[-1].split(":")[0]] for c in rows(results)])]
    if any("switching" in r for r in results):
        blocks.append(("p", "Overshoot is how far the switch node rises above its rail when the switch turns the "
                            "loop's current off, and the ring is the loop against the capacitance of that node. "
                            "Both are estimates from the copper's inductance alone: the current is taken to fall in "
                            "a straight line and nothing damps the ringing, so the real first peak is a little "
                            "lower, and the parts' own inductance raises it."))
    lines = since_lines(moved, results)
    if lines:
        blocks.append(("p", lines[0]))
        if len(lines) > 1:
            blocks.append(("list", [line[2:] for line in lines[1:]]))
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
            ["Model", f"{m.filaments} filaments, kept as `inputs/{stem}.inp`"]] + edge_rows(r)))
        if m.notes:
            blocks.append(("list", m.notes))
    blocks += [("h", "Where this came from"),
               ("table", ["", ""], [list(row) for row in report.provenance_rows(dict(prov, solvers=[solver_note]))])]
    if board.notes:
        blocks += [("h", "Reader notes"), ("list", board.notes)]
    summary = dict(prov, check="loops", solver=solver_note, status="ok" if not bad else "fail", loops=results)
    if moved is not None:
        summary["loops_since"] = moved
    return rec.write(f"Loop inductance: {board.path.stem}", blocks, summary)
