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

import shapely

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
    net: dict = None        # the bars as written, for reading the solver's currents back (see enclosed_area)
    ports: tuple = (0,)     # which of `pads` are ports: more than one in a model of two loops
    boxes: list = None      # the boxes the pours are meshed in, when there are several
    inputs: dict = None     # what build() was given, to build the loop again in a wider box
    margins: tuple = None   # mm, each loop's margin as used, in a model of two loops


def parse_step(s):
    m = _STEP.match(s)
    if not m:
        raise LoopError(f"can't read {s!r}: write a step as REF:PAD-PAD, for example C14:2-1")
    return m.groups()


def resolve(board, copper, port, path):
    """The pads of a loop's steps, [(pad in, pad out)] with the port first, checked: each step ends on the
    net the next one starts on, and copper joins them. Raises LoopError."""
    steps = [parse_step(port)] + [parse_step(s) for s in path]
    if len(steps) < 2:
        raise LoopError("a loop needs the port and at least one more part")
    # pads that share a name resolve to the one nearest the previous step
    pads, near = [], None
    for ref, a, c in steps:
        try:
            pa = board.pad(ref, a, near)
            pc = board.pad(ref, c, (pa.x, pa.y))
        except KeyError as e:
            raise LoopError(str(e.args[0])) from None
        pads.append((pa, pc))
        near = (pc.x, pc.y)
    for pc, nxt in hops_of(pads):
        if pc.net != nxt.net:
            raise LoopError(f"{pc.ref} pad {pc.name} is on {pc.net or 'no net'} but the next step starts at "
                            f"{nxt.ref} pad {nxt.name} on {nxt.net or 'no net'}: the steps don't form a loop")
    if "" in {p.net for pr in pads for p in pr}:
        raise LoopError("a pad in the loop has no net")
    for pc, nxt in hops_of(pads):                     # is there copper between each part and the next?
        if not copper.joined(pc, nxt):
            raise LoopError(f"no copper on {pc.net} from {pc.ref} pad {pc.name} to {nxt.ref} pad {nxt.name}: the "
                            f"board's copper does not join them. Is the net routed, and are the pours filled and "
                            f"saved?")
    return pads


def hops_of(pads):
    """Where the current goes from one part to the next: (pad it leaves, pad it enters)."""
    return [(pc, pads[(k + 1) % len(pads)][0]) for k, (_, pc) in enumerate(pads)]


def _pn(n, p):
    return n.pad_node[(id(p), p.layers[0])]


def _box(pads, margin):
    allp = [p for pr in pads for p in pr]
    return (min(p.x for p in allp) - margin, min(p.y for p in allp) - margin,
            max(p.x for p in allp) + margin, max(p.y for p in allp) + margin)


def _lost(n, loops):
    root = n.groups()
    return [(pc, nxt) for pads in loops for pc, nxt in hops_of(pads) if root(_pn(n, pc)) != root(_pn(n, nxt))]


def _network(board, copper, nets, pads, margin, mesh):
    """The network of one loop: widen the box or refine the grid until it joins what the copper joins.
    Returns (network, box, margin, mesh, notes)."""
    notes, margin0, mesh0 = [], margin, mesh
    while True:
        box = _box(pads, margin)
        n = network.build(board, copper, nets, box, mesh)
        lost = _lost(n, [pads])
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
    return n, box, margin, mesh, notes


def _write(board, n, loops, origin, freq, title, closed=False):
    """The FastHenry input for the network `n` with the parts of each loop in `loops` shorted pad to pad
    but its port, which is opened as one external port each, in order. Returns (text, filaments, length,
    net) where net is what enclosed_area needs for the first loop.

    With `closed`, the port's part is a bar between its pads like the others, and the port is opened at
    the end of that bar, where it meets its second pad: the loop is then the whole loop, the part's
    straight line included. That is what coupling between two loops needs, because the switch carries
    the current and the victim's input sees the field across it."""
    b = board
    x0, y0 = origin
    ports = []
    for pads in loops:
        pa, pc = pads[0]
        i, j = _pn(n, pa), _pn(n, pc)
        if closed:
            end = n.node(pc.net, pc.layers[0], pc.x, pc.y, own=("port", id(pc)))
            n.seg(i, end, max(0.2, min(pa.w, pa.h, pc.w, pc.h)), b.t[pa.layers[0]], 3)
            i = end
        ports.append((i, j))
    root = n.groups()
    parent = {}

    def find(i):
        i = root(i)
        while parent.get(i, i) != i:
            i = parent[i]
        return i
    length = 0.0
    for pads in loops:
        for k, (pa, pc) in enumerate(pads):
            length += math.hypot(pa.x - pc.x, pa.y - pc.y)
            if k == 0:
                continue
            i, j = _pn(n, pa), _pn(n, pc)
            n.seg(i, j, max(0.2, min(pa.w, pa.h, pc.w, pc.h)), b.t[pa.layers[0]], 3)
            parent[find(i)] = find(j)
    keep = {find(j) for _, j in ports}
    live = [i for i in range(len(n.keys)) if find(i) in keep]
    name = {i: f"N{i}" for i in live}

    out = [f"* kicad-physics loop: {title}", ".units mm", f".default sigma={SIGMA_CU:g} nhinc=1 nwinc=1"]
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
    out += [f".external {name[i]} {name[j]}" for i, j in ports]
    out += [f".freq fmin={freq:g} fmax={freq:g} ndec=1", ".end", ""]
    net = {"xyz": {i: (n.keys[i][2] - x0, n.keys[i][3] - y0, b.z[n.keys[i][1]]) for i in live},
           "bars": [seg for seg in n.segs if seg[0] in name and seg[1] in name],
           "equiv": [(i, j) for i, j in n.equiv if i in name and j in name], "port": ports[0]}
    return "\n".join(out), cnt, length, net


def _rescue_note(n):
    if n.rescues:
        return [f"{n.rescues} pad or via connection(s) to a pour are narrower than the grid and are modelled as a "
                f"single bar each"]
    return []


def build(board, port, path, freq=1e7, margin=4.0, mesh=0.5, copper=None):
    """FastHenry model of the loop: `port` and each item of `path` are 'REF:PAD-PAD' steps, in the
    order the current goes round. Returns a Model."""
    copper = copper or Copper(board)
    pads = resolve(board, copper, port, path)
    nets = sorted({p.net for pr in pads for p in pr})
    n, box, margin, mesh, notes = _network(board, copper, nets, pads, margin, mesh)
    notes += n.notes + _rescue_note(n)
    text, cnt, length, net = _write(board, n, [pads], box[:2], freq,
                                    f"{board.path.name}, port {port}, path {' '.join(path)}")
    inputs = dict(board=board, port=port, path=path, freq=freq, mesh=mesh, copper=copper)
    return Model(text, cnt, nets, box, length, margin, mesh, pads, notes, net, inputs=inputs)


def build_pair(board, first, second, freq=1e7, margin=4.0, mesh=0.5, copper=None):
    """One FastHenry model of two loops, each opened at its own port, for their mutual inductance.
    `first` and `second` are (port, path, margin or None, mesh or None). Each loop is first built alone to
    find the box and the grid it needs; the pair is then the copper of both loops' nets, with the pours
    meshed in both boxes on the finer of the two grids. Returns a Model whose `pads` are the first loop's
    steps then the second's, with `ports` saying where each loop starts."""
    copper = copper or Copper(board)
    loops, boxes, meshes, margins, notes = [], [], [], [], []
    for port, path, m, g in (first, second):
        pads = resolve(board, copper, port, path)
        nets = sorted({p.net for pr in pads for p in pr})
        _, box, room, used, note = _network(board, copper, nets, pads, margin if m is None else m,
                                            mesh if g is None else g)
        loops.append(pads)
        boxes.append(box)
        meshes.append(used)
        margins.append(room)
        notes += [f"{port}: {x}" for x in note]
    nets = sorted({p.net for pads in loops for pr in pads for p in pr})
    region = shapely.union(shapely.box(*boxes[0]), shapely.box(*boxes[1]))
    n = network.build(board, copper, nets, region, min(meshes))
    if _lost(n, loops):
        pc, nxt = _lost(n, loops)[0]
        raise LoopError(f"the model of the two loops together lost the copper on {pc.net} from {pc.ref} pad "
                        f"{pc.name} to {nxt.ref} pad {nxt.name}, which each loop alone keeps: please report this "
                        f"board as a bug")
    notes += n.notes + _rescue_note(n)
    x0, y0, x1, y1 = region.bounds
    text, cnt, length, _ = _write(board, n, loops, (x0, y0), freq,
                                  f"{board.path.name}, ports {first[0]} and {second[0]}", closed=True)
    inputs = dict(board=board, first=first, second=second, freq=freq, margin=margin, mesh=mesh, copper=copper)
    return Model(text, cnt, nets, (x0, y0, x1, y1), length, None, min(meshes), loops[0] + loops[1], notes, None,
                 ports=(0, len(loops[0])), boxes=boxes, inputs=inputs, margins=tuple(margins))


class NoCurrents(Exception):
    """The solver's currents could not be matched to the model's bars."""


TOL = 2e-3              # mm: FastHenry writes a filament's place to six figures


def filament_widths(w, nw, ratio=2.0):
    """FastHenry's filaments across a bar `w` wide: each `ratio` times as wide as its neighbour nearer
    the edge (its `rw`, 2 unless the model says otherwise)."""
    parts = [ratio ** min(k, nw - 1 - k) for k in range(nw)]
    return [w * v / sum(parts) for v in parts]


def bar_currents(net, points, density):
    """The current in each bar of the model, complex, in A for the solver's one volt across the port.

    FastHenry (`-d grids`) writes one line per filament: where it starts and its current density. The
    lines come in the order of the model's bars. A long bar it has cut into equal pieces along its
    length, which follow each other, and each piece comes filament by filament. Every line taken is
    checked to lie where the bar's filaments do; NoCurrents when one does not."""
    import numpy as np
    xyz, k, n = net["xyz"], 0, len(points)
    amps = np.zeros(len(net["bars"]), complex)
    for b, (i, j, w, h, nw) in enumerate(net["bars"]):
        p1 = np.array(xyz[i])
        u = np.array(xyz[j]) - p1
        ln = float(np.linalg.norm(u))
        u = u / ln
        side = np.array([-u[1], u[0], 0.0])           # FastHenry's width direction
        side = side / np.linalg.norm(side) if np.linalg.norm(side) > 1e-9 else np.array([1.0, 0.0, 0.0])
        first = points[k:k + nw] - p1                 # the first piece starts at the bar's first node
        across = first @ side
        if len(first) != nw or np.abs(first - np.outer(across, side)).max() > TOL or np.abs(across).max() > w / 2 + TOL:
            raise NoCurrents(f"bar {b + 1} of {len(amps)} is not where the solver's file has it")
        order = np.argsort(across)
        amps[b] = h * sum(complex(density[k + q] @ u) * wf for q, wf in zip(order, filament_widths(w, nw)))
        k += nw
        step = float((points[k] - p1) @ u) if k < n else 0.0
        pieces = round(ln / step) if step > 2 * TOL else 0
        if pieces >= 2 and abs(pieces * step - ln) <= 2 * TOL:       # is the next line this bar's second piece?
            for q in range(1, pieces):
                piece = points[k:k + nw] - p1 - q * step * u
                if len(piece) != nw or np.abs(piece - first).max() > 2 * TOL:
                    if q == 1:
                        break                         # no: the bar is in one piece and that was the next bar
                    raise NoCurrents(f"bar {b + 1} of {len(amps)} is cut in pieces the solver's file does not have")
                k += nw
    if k != n:
        raise NoCurrents(f"{n - k} of the solver's {n} filaments belong to no bar of the model")
    return amps


def enclosed_area(net, amps):
    """The area a loop's current encloses, in mm2, as a complex vector: its magnetic moment for one
    ampere through the port, with the current shared out between the copper as the solver found it at
    the frequency the loop is solved at.

    The moment of a closed current is half the sum of I x (r1 x r2) over its bars. The loop is closed
    through the port, and where the model treats several nodes as one (a pad and the cells of pour under
    it) the current is taken straight between them. A loop on one layer comes out as the area inside
    its centre line; a track over a plane as its length times the height between them, because the
    return current gathers under the track. NoCurrents when the currents do not add up at the nodes."""
    import numpy as np
    ids = sorted(net["xyz"])
    idx = {i: k for k, i in enumerate(ids)}
    pos = np.array([net["xyz"][i] for i in ids])
    arrives = np.zeros(len(ids), complex)             # what the bars bring to each node, less what they take
    root = list(range(len(ids)))

    def find(k):
        while root[k] != k:
            root[k] = root[root[k]]
            k = root[k]
        return k
    for i, j in net["equiv"]:
        root[find(idx[i])] = find(idx[j])
    a, b = (idx[i] for i in net["port"])
    origin = (pos[a] + pos[b]) / 2
    moment = np.zeros(3, complex)
    for (i, j, *_), amp in zip(net["bars"], amps):
        arrives[idx[i]] -= amp
        arrives[idx[j]] += amp
        moment += 0.5 * amp * np.cross(pos[idx[i]] - origin, pos[idx[j]] - origin)
    groups = {}
    for k in range(len(ids)):
        groups.setdefault(find(k), []).append(k)
    through = (arrives[groups[find(a)]].sum() - arrives[groups[find(b)]].sum()) / 2    # in at a, out at b
    if find(a) == find(b) or not abs(through):
        raise NoCurrents("no current goes through the port")
    for g, members in groups.items():
        left = arrives[members].sum() - (through if g == find(a) else -through if g == find(b) else 0)
        if abs(left) > 0.02 * abs(through):
            raise NoCurrents(f"the currents at a node are {abs(left / through):.0%} of the port's current out")
        hub = pos[a] if g == find(a) else pos[b] if g == find(b) else pos[members].mean(axis=0)
        for k in members:                             # from each node of the group straight to its middle
            moment += 0.5 * arrives[k] * np.cross(pos[k] - origin, hub - origin)
    moment += 0.5 * through * np.cross(pos[a] - origin, pos[b] - origin)      # and through the port
    return tuple(complex(c) for c in moment / through), through


def slug(name):
    return "".join(c if c.isalnum() else "_" for c in name).strip("_") or "loop"


EDGE = ("current_A", "edge_ns", "node_pF", "switch_kHz")
LIMITS = ("max_nH", "max_overshoot_V", "max_dBuV_m")
C0 = 299792458.0        # m/s
DISTANCE_M = 3.0        # where the field is given: the distance of the usual radiated-emission measurement


def edge_inputs(lp):
    """The loop's switching entries, checked: {} when it has none. Raises ValueError with what is wrong."""
    given = {k: lp[k] for k in EDGE if lp.get(k) is not None}
    lim, field = lp.get("max_overshoot_V"), lp.get("max_dBuV_m")
    for k, v in list(given.items()) + ([("max_overshoot_V", lim)] if lim is not None else []):
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not v > 0:
            raise ValueError(f"{k} must be a number above zero, not {v!r}")
    if field is not None and (isinstance(field, bool) or not isinstance(field, (int, float))):
        raise ValueError(f"max_dBuV_m must be a number, not {field!r}")
    limits = [k for k, v in (("max_overshoot_V", lim), ("max_dBuV_m", field)) if v is not None]
    if (given or limits) and "current_A" not in given:
        raise ValueError("the loop needs current_A, the current the switch turns off, for "
                         + ", ".join([k for k in given] + limits))
    if lim is not None and "edge_ns" not in given and "node_pF" not in given:
        raise ValueError("max_overshoot_V needs edge_ns (how fast the current falls) or node_pF (the "
                         "capacitance of the switch node), or both")
    if field is not None and ("edge_ns" not in given or "switch_kHz" not in given):
        raise ValueError("max_dBuV_m needs edge_ns (how fast the current falls) and switch_kHz (how often)")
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


def emission(sw, area_mm2, r=DISTANCE_M):
    """The field a switching loop radiates by itself, for ranking one loop against another: {} unless
    the loop gives edge_ns and switch_kHz.

    The loop's current is taken as a trapezoid of `current_A` with edges of `edge_ns`, `switch_kHz` times
    a second. A loop that is small against the wavelength radiates E = 120 pi2 I A / (lambda2 r) at its
    strongest, and up to twice that with the reflection off the floor of a test site. That rises as f2.
    The harmonics of a trapezoid fall as 1 / f2 beyond 1 / (pi x edge), where none is above
    2 I f0 / (pi2 edge f2). The two cancel, so from there up no harmonic radiates more than

        E = 480 A I f0 / (c2 edge r)     its peak, in V/m; a receiver reads the rms, 3 dB less

    whatever its frequency, and below it the field falls away at 20 dB a decade.

    field_uV_m, field_dBuV_m    that level at 3 m, rms, with the floor's reflection
    field_from_MHz              1 / (pi x edge), where it is reached
    """
    i, t, f = sw["current_A"], sw.get("edge_ns"), sw.get("switch_kHz")
    if t is None or f is None or not area_mm2:
        return {}
    e = 480 * (area_mm2 * 1e-6) * i * (f * 1e3) / (C0 * C0 * t * 1e-9 * r) / math.sqrt(2)
    return {"field_uV_m": float(f"{e * 1e6:.3g}"), "field_dBuV_m": round(20 * math.log10(e * 1e6), 1),
            "field_from_MHz": round(1e3 / (math.pi * t), 1)}


def limited(r):
    return any(r.get(k) is not None for k in LIMITS)


def prepare(b, lp, cfg, copper=None):
    """Read one [[loop]] table `lp` of the sidecar file `cfg` and build its model.
    Returns (result so far, Model or None)."""
    freq = float(lp.get("freq", cfg.get("freq", 1e7)))
    res = {"name": lp.get("name", lp.get("port", "?")), "port": lp.get("port"), "path": lp.get("path", []),
           "freq_Hz": freq, "max_nH": lp.get("max_nH"),
           "widen": bool(lp.get("margin_check", cfg.get("margin_check", True)))}
    try:
        sw = edge_inputs(lp)
    except ValueError as e:
        res.update(status="error", detail=str(e))
        return res, None
    if sw:
        res.update(switching=sw, max_overshoot_V=lp.get("max_overshoot_V"), max_dBuV_m=lp.get("max_dBuV_m"))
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


WIDEN_PCT = 5           # a loop whose inductance moves by more than this when its box is widened is solved wider
AREA_PCT = 10           # and one whose area moves by more than this (0.8 dB of field)
AREA_MIN_MM2 = 1.0      # but not for a move in area smaller than this
WIDENINGS = 3           # at most this many times


def wider(margin):
    """The margin a loop's box is checked at: half as far again, and at least 3 mm further."""
    return margin + max(margin / 2, 3.0)


def _area(m, r, l, freq, flow):
    """The area a solved model's current encloses, as a vector in mm2. NoCurrents when it can't be had."""
    if flow is None:
        raise NoCurrents("this fasthenry wrote no currents (Jreal.mat) with `-d grids`")
    area, through = enclosed_area(m.net, bar_currents(m.net, *flow))
    z = math.hypot(r, 2 * math.pi * freq * l)
    if abs(abs(through) * z - 1) > 0.05:              # the solver puts one volt across the port
        raise NoCurrents(f"the current through the port is {abs(through) * z:.2f} of what the impedance gives")
    return area


def _size(area):
    return math.sqrt(sum(abs(c) ** 2 for c in area))


def _first_line(e):
    return str(e).strip().splitlines()[0] if str(e).strip() else type(e).__name__


def _mm(ms):
    return " and ".join(f"{g:g}" for g in ms) + " mm"


def stopped(at, wide, e, what):
    """The note when a box check could not solve the wider box: the result stands, from the box it has.
    `at` and `wide` are the margins, one per loop."""
    boxes = "boxes" if len(at) > 1 else "box"
    return (f"the box check stopped at {_mm(at)}: the solve with the {boxes} at {_mm(wide)} failed "
            f"({_first_line(e)}), so {what} from the {boxes} at {_mm(at)}, and a box that cuts off the return "
            f"reads high")


def _moves(check):
    """What still moves in a margin check, in words, or ''."""
    out = []
    if abs(check["moved_pct"]) > WIDEN_PCT:
        out.append(f"the inductance {check['moved_pct']:+.0f} %")
    if "area_moved_pct" in check and abs(check["area_moved_pct"]) > AREA_PCT and \
            abs(check["area_moved_pct"]) * check["area_mm2"] / (100 + check["area_moved_pct"]) > AREA_MIN_MM2:
        out.append(f"the area {check['area_moved_pct']:+.0f} %")
    return " and ".join(out)


def solve(res, m, binary=None, keep=None, widen=None):
    """Solve a prepared loop and finish its result.

    With `widen`, the loop is solved again in a box further out (`margin_check`, see wider()). The return current
    of a loop over a plane spreads beyond the loop's own pads, and a box that cuts it off raises the
    inductance and, more so, the area the current encloses. Where the inductance moves by more than
    WIDEN_PCT or the area by more than AREA_PCT, the wider box is used and checked in turn, up to
    WIDENINGS times. The model `m` is then the wider one."""
    from ..solvers import fasthenry
    asked = res.pop("widen", True)       # the sidecar's margin_check
    widen = asked if widen is None else widen
    if m is None:
        return res
    kp = Path(keep) / (slug(res["name"]) + ".inp") if keep else None
    f = res["freq_Hz"]
    try:
        r, l, flow = fasthenry.solve(m.text, f, binary, keep=kp, currents=True)
    except fasthenry.SolverError as e:                # this loop fails, not the run
        res.update(status="error", detail=_first_line(e), notes=m.notes)
        return res
    try:
        area, why = _area(m, r, l, f, flow), None
    except NoCurrents as e:
        area, why = None, e
    if widen and m.inputs:
        first, moved = m.margin, ""
        for k in range(WIDENINGS + 1):
            try:
                m2 = build(**m.inputs, margin=wider(m.margin))
                r2, l2, flow2 = fasthenry.solve(m2.text, f, binary, currents=True)
            except (fasthenry.SolverError, LoopError) as e:
                res["margin_check"] = {"margin_mm": wider(m.margin), "error": _first_line(e)}
                m.notes.append(stopped([m.margin], [wider(m.margin)], e, "the inductance and the area are"))
                moved = ""
                break
            try:
                area2, why2 = _area(m2, r2, l2, f, flow2), None
            except NoCurrents as e:
                area2, why2 = None, e
            check = {"margin_mm": m2.margin, "L_nH": round(float(l2) * 1e9, 2),
                     "moved_pct": round(float(100 * (l2 - l) / l), 1)}
            if area is not None and area2 is not None and _size(area) > 0:
                check.update(area_mm2=round(_size(area2), 2),
                             area_moved_pct=round(100 * (_size(area2) - _size(area)) / _size(area), 1))
            res["margin_check"] = check
            moved = _moves(check)
            if not moved or k == WIDENINGS:
                break
            vars(m).update(vars(m2))                  # the wider box is the loop's model from here on
            r, l, flow, area, why = r2, l2, flow2, area2, why2
        if m.margin != first:
            m.notes.append(f"the result moved when the box the pours are meshed in was widened, so the box was taken "
                           f"out from {first:g} to {m.margin:g} mm round the loop's pads: set margin = {m.margin:g} on "
                           f"this loop to start there")
        if moved:
            m.notes.append(f"with the box at {res['margin_check']['margin_mm']:g} mm the result still moves ({moved}): "
                           f"set a larger margin for this loop")
        res.update(filaments=m.filaments, margin_mm=m.margin, mesh_mm=m.mesh, notes=m.notes)
        if kp:
            kp.write_text(m.text)
    res.update(L_nH=round(l * 1e9, 2), R_mOhm=round(r * 1e3, 1))
    if area is None:
        res["notes"].append(f"the area the loop's current encloses is not given: {why}")
    else:
        res.update(area_mm2=round(_size(area), 2), area_flat_mm2=round(abs(area[2]), 2),
                   area_standing_mm2=round(math.hypot(abs(area[0]), abs(area[1])), 2))
    over = []
    if res["max_nH"] is not None and res["L_nH"] > float(res["max_nH"]):
        over.append("max_nH")
    if "switching" in res:
        res["switching"].update(at_the_edge(res["switching"], res["L_nH"]))
        res["switching"].update(emission(res["switching"], res.get("area_mm2")))
        lim = res.get("max_overshoot_V")
        if lim is not None and res["switching"]["overshoot_V"] > float(lim):
            over.append("max_overshoot_V")
        lim = res.get("max_dBuV_m")
        if lim is not None and res["switching"].get("field_dBuV_m", -math.inf) > float(lim):
            over.append("max_dBuV_m")
    res["over"] = over
    res["status"] = "over" if over else "ok"
    return res


APART_PCT = 10          # the two solvers are apart, worth a note, beyond this


def cross_check(b, res, m, copper, voxel=None):
    """Solve a solved loop again with PyPEEC, on voxels of the copper, and say how far its inductance
    lands from FastHenry's: `cross_check` in the result, and a note when they are more than APART_PCT
    apart or PyPEEC could not solve it."""
    from ..solvers import peec
    if m is None or "L_nH" not in res:
        return res
    dx = float(voxel if voxel is not None else peec.VOXEL)
    try:
        g, names, terminals, notes = peec.model(b, copper, m.nets, m.pads, m.region, dx)
        r, l, n = peec.solve(b, g, names, terminals, res["freq_Hz"])
    except peec.PeecError as e:
        res["cross_check"] = {"solver": f"PyPEEC {peec.version()}", "voxel_mm": dx, "error": str(e)}
        res["notes"].append(f"PyPEEC could not check the inductance: {e}")
        return res
    l_nh = round(l * 1e9, 2)
    apart = round(100 * (l_nh - res["L_nH"]) / res["L_nH"], 1) if res["L_nH"] else None
    res["cross_check"] = {"solver": f"PyPEEC {peec.version()}", "L_nH": l_nh, "R_mOhm": round(r * 1e3, 1),
                          "apart_pct": apart, "voxel_mm": dx, "voxels": n, "grid": [g.nx, g.ny, g.nz], "notes": notes}
    if apart is not None and abs(apart) > APART_PCT:
        res["notes"].append(f"PyPEEC on {dx:g} mm voxels gives {l_nh:.1f} nH, {apart:+.0f} % from FastHenry: run it "
                            f"again with a smaller voxel_mm and a smaller mesh, and trust the one that moves less")
    return res


def run(b, lp, cfg, binary=None, keep=None, copper=None):
    """Build and solve one [[loop]] table. Returns its result as a dict."""
    res, m = prepare(b, lp, cfg, copper)
    return solve(res, m, binary=binary, keep=keep)


def _num(v, fmt="{:.1f}"):
    return "–" if v is None else fmt.format(float(v))


def head(results):
    """The columns of the loops table: the switching ones only when a loop gives its current, PyPEEC's
    only when it checked them."""
    edge = any("switching" in r for r in results)
    check = any("cross_check" in r for r in results)
    return ["Loop", "L (nH)"] + (["PyPEEC (nH)"] if check else []) + ["Limit (nH)", "R (mΩ)", "Area (mm²)"] + (
        ["Overshoot (V)", "Limit (V)", "Ring (MHz)"] if edge else []) + ["Result"]


def rows(results):
    edge = any("switching" in r for r in results)
    check = any("cross_check" in r for r in results)
    out = []
    for r in results:
        sw = r.get("switching", {})
        cells = [r["name"], _num(r.get("L_nH"))]
        if check:
            cc = r.get("cross_check", {})
            cells.append(_num(cc.get("L_nH")) + (f" ({cc['apart_pct']:+.1f} %)" if cc.get("apart_pct") is not None
                                                 else " (failed)" if "error" in cc else ""))
        cells += [_num(r.get("max_nH"), "{:g}"), _num(r.get("R_mOhm"), "{:.0f}"), _num(r.get("area_mm2"))]
        if edge:
            cells += [_num(sw.get("overshoot_V")), _num(r.get("max_overshoot_V"), "{:g}"),
                      _num(sw.get("ring_MHz"), "{:.0f}")]
        if "L_nH" in r:
            cells.append({"ok": "ok" if limited(r) else "measured", "over": "OVER LIMIT"}[r["status"]])
        else:
            cells.append(f"{r['status'].upper()}: {r['detail']}")
        out.append(cells)
    return out


RANKING = ["Loop", f"Field at {DISTANCE_M:g} m (dBµV/m)", "Limit (dBµV/m)", "From (MHz)", "Area (mm²)", "Current (A)",
           "Edge (ns)", "Switched at (kHz)"]


def ranking(results):
    """The loops that give their edge and how often they switch, the one that radiates most first."""
    out = [r for r in results if "field_dBuV_m" in r.get("switching", {})]
    out.sort(key=lambda r: -r["switching"]["field_uV_m"])
    return [[r["name"], _num(r["switching"]["field_dBuV_m"]), _num(r.get("max_dBuV_m"), "{:g}"),
             _num(r["switching"]["field_from_MHz"], "{:.0f}"),
             _num(r["area_mm2"]), f"{r['switching']['current_A']:g}", f"{r['switching']['edge_ns']:g}",
             f"{r['switching']['switch_kHz']:g}"] for r in out]


def _text(h, body):
    return ["| " + " | ".join(h) + " |", "|" + "---|" * len(h)] + ["| " + " | ".join(c) + " |" for c in body]


def table(results):
    out = _text(head(results), rows(results))
    ranked = ranking(results)
    if ranked:
        out += ["", "What each loop radiates by itself, the loudest first:", ""] + _text(RANKING, ranked)
    return "\n".join(out)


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
    if "field_dBuV_m" in sw:
        lim = r.get("max_dBuV_m")
        out.append([f"Field at {DISTANCE_M:g} m from this loop alone",
                    f"{sw['field_dBuV_m']:.1f} dBµV/m ({sw['field_uV_m']:g} µV/m)"
                    + (f" (limit {float(lim):g} dBµV/m)" if lim is not None else "")
                    + f": the most any harmonic from {sw['field_from_MHz']:.0f} MHz up radiates"])
    return out


def check_row(r):
    """PyPEEC's answer for the loop, as a row for its table of facts."""
    cc = r.get("cross_check")
    if not cc:
        return []
    if "error" in cc:
        return [["Checked with " + cc["solver"], f"not solved: {cc['error']}"]]
    return [["Checked with " + cc["solver"],
             f"{cc['L_nH']:.1f} nH, {cc['R_mOhm']:.0f} mΩ on {cc['voxel_mm']:g} mm voxels ({cc['voxels']:,} of them): "
             + (f"{cc['apart_pct']:+.1f} % from FastHenry" if cc.get("apart_pct") is not None else "")]]


def area_row(r):
    """The area the loop's current encloses, as a row for its table of facts."""
    if "area_mm2" not in r:
        return []
    flat, up = r["area_flat_mm2"], r["area_standing_mm2"]
    if flat >= 5 * up:
        how = "flat on the board: the current goes round on its layers"
    elif up >= 5 * flat:
        how = "standing between the layers: out on one and back on another"
    else:
        how = f"{flat:.1f} flat on the board, {up:.1f} standing between the layers"
    return [["Area the current encloses", f"{r['area_mm2']:.1f} mm² ({how})"]]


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


def since_lines(s, results, couplings=()):
    """The `since` entry as lines of text, the couplings' included."""
    from .. import report
    from . import coupling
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
    out += coupling.since_lines(s, couplings)
    if not out:
        return [f"No loop{' or coupling' if couplings else ''} has moved since {report.since_head(s)}."]
    return [f"Since {report.since_head(s)}:"] + [f"- {line}" for line in out]


def headline(results, couplings=()):
    """One sentence for the top of the record."""
    text = _headline(results)
    if not couplings:
        return text
    n, bad = len(couplings), [c for c in couplings if c["status"] != "ok"]
    if bad:
        tail = f"{len(bad)} of {n} couplings are open, in error or over the limit" if n != 1 else \
            "the coupling is open, in error or over its limit"
    elif n == 1:
        tail = "the coupling is within its limit" if any(c.get(k) is not None for c in couplings
                                                         for k in ("max_nH", "max_mV")) else "the coupling is measured"
    else:
        tail = f"the {n} couplings are measured" + (", and within the limits set" if any(
            c.get(k) is not None for c in couplings for k in ("max_nH", "max_mV")) else "")
    return f"{text}; {tail}"


def _headline(results):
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


def write_record(folder, board, copper, sidecar, prepared, prov, solver_note, moved=None, pairs=()):
    """Write the study record of a run: `prepared` is [(result, Model or None)], solved, and `pairs` the
    same for the couplings; `moved` is what since() returned. Returns the path of report.html."""
    from .. import plot, report
    from . import coupling
    rec = report.Record(folder)
    rec.save("inputs/" + Path(sidecar).name, Path(sidecar).read_text(encoding="utf-8"))
    results = [r for r, _ in prepared]
    couplings = [r for r, _ in pairs]
    bad = [r for r in results + couplings if r["status"] != "ok"]
    blocks = [("status", not bad, headline(results, couplings)),
              ("p", "Loop inductance at the copper: each part in a loop is replaced by a short between its pads, and "
                    "the tracks, vias and poured copper between the parts are solved as they are drawn in the board "
                    "file. Package and capacitor inductance come on top."),
              ("table", head(results), [c[:-1] + [c[-1].split(":")[0]] for c in rows(results)])]
    if any("cross_check" in r for r in results):
        blocks.append(("p", "Each loop was solved twice: by FastHenry, on bars of copper and a grid of filaments over "
                            "the pours, and by PyPEEC, on voxels of the copper as drawn. The two share nothing but the "
                            "board, so where they agree neither the model nor the solver is likely to be wrong. A few "
                            "percent between them is the voxels' rounding of the copper's edges."))
    if any("switching" in r for r in results):
        blocks.append(("p", "Overshoot is how far the switch node rises above its rail when the switch turns the "
                            "loop's current off, and the ring is the loop against the capacitance of that node. "
                            "Both are estimates from the copper's inductance alone: the current is taken to fall in "
                            "a straight line and nothing damps the ringing, so the real first peak is a little "
                            "lower, and the parts' own inductance raises it."))
    ranked = ranking(results)
    if ranked:
        blocks += [("h", "What each loop radiates by itself"),
                   ("p", f"The loudest first. The field is at {DISTANCE_M:g} m, as a receiver reads it, and it is "
                         "the most that any harmonic of the loop's current radiates from the frequency given up: "
                         "the area the current encloses times the current, how often it switches, and how fast "
                         "its edge is. It ranks the loops against each other and shows what a change to one is "
                         "worth (halve the area, 6 dB less). It is not the board's emission: the cables and the "
                         "copper that the loops disturb usually radiate more than the loops do, ringing puts a "
                         "peak above this level at the ring frequency, and a can or an enclosure takes some "
                         "away."),
                   ("table", RANKING, ranked)]
    if couplings:
        blocks += [("h", "Coupling between loops"),
                   ("p", "How much of one loop's switching edge shows up across another loop's port. Both loops are "
                         "solved in one model, each closed through its port's part and opened where that part meets "
                         "its second pad. M is the voltage at the victim's port for each ampere per second the "
                         "aggressor's current changes by, with nothing drawn at that port: it comes through the field "
                         "and through any copper the two loops share. The shared resistance is that copper's, at the "
                         "frequency solved. At the victim is M × dI/dt plus the current times the shared resistance, "
                         "the most the edge puts across the victim's port while it lasts. k is M against the two "
                         "loops' own inductances: 1 would be two loops that are one."),
                   ("table", coupling.HEAD, [c[:-1] + [c[-1].split(":")[0]] for c in coupling.rows(couplings)])]
    lines = since_lines(moved, results, couplings)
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
            ["Model", f"{m.filaments} filaments, kept as `inputs/{stem}.inp`"]] + check_row(r) + area_row(r)
            + edge_rows(r)))
        if r.get("notes"):
            blocks.append(("list", r["notes"]))
    for k, (r, m) in enumerate(pairs, 1):
        blocks.append(("h", f"Coupling: {r['name']}"))
        if m is None or "M_nH" not in r:
            blocks.append(("p", f"{r['status'].upper()}: {r.get('detail', 'not solved')}"))
            continue
        stem = f"coupling{k}_{slug(r['name'])[:48]}"
        rec.save(f"inputs/{stem}.inp", m.text)
        plot.loop(board, copper, m, r, rec.dir / f"{stem}.png")
        r["plot"], r["model"] = f"{stem}.png", f"inputs/{stem}.inp"
        blocks += [("img", f"{stem}.png", f"{r['name']}: the copper of the two loops on each layer"),
                   ("table", ["", ""], coupling.facts(r, m))]
        if m.notes:
            blocks.append(("list", m.notes))
    blocks += [("h", "Where this came from"),
               ("table", ["", ""], [list(row) for row in report.provenance_rows(dict(prov, solvers=[solver_note]))])]
    if board.notes:
        blocks += [("h", "Reader notes"), ("list", board.notes)]
    summary = dict(prov, check="loops", solver=solver_note, status="ok" if not bad else "fail", loops=results)
    if couplings:
        summary["couplings"] = couplings
    if moved is not None:
        summary["loops_since"] = moved
    return rec.write(f"Loop inductance: {board.path.stem}", blocks, summary)
