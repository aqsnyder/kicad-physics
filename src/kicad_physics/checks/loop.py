"""Turn one current loop on a board into a FastHenry filament model.

A loop is one part where the loop is opened (the port) and the other parts around it, each shorted
from one pad to the other. Everything between the parts is the board's real copper on the nets the
loop touches: all its tracks and vias, and the filled pours (meshed as a grid of filaments) within
`margin` mm of the loop's pads. FastHenry then gives the impedance seen at the port.
"""
import math
import re
from dataclasses import dataclass

import numpy as np

SIGMA_CU = 5.8e4        # S/mm
MIN_SEG = 0.02          # mm; shorter pieces of track become plain shorts
_STEP = re.compile(r"^\s*([^:\s]+)\s*:\s*([^-\s]+)\s*-\s*([^-\s]+)\s*$")


class LoopError(Exception):
    pass


@dataclass
class Model:
    text: str           # FastHenry input
    filaments: int
    nets: list
    region: tuple       # x0, y0, x1, y1
    length: float       # mm of jumpers + rough path through the parts' pads


def parse_step(s):
    m = _STEP.match(s)
    if not m:
        raise LoopError(f"can't read {s!r}: write a step as REF:PAD-PAD, for example C14:2-1")
    return m.groups()


def _inside(pts, x, y):
    """Even-odd point-in-polygon for arrays x, y. Works on KiCad's fractured outlines."""
    px = np.array([p[0] for p in pts])
    py = np.array([p[1] for p in pts])
    qx, qy = np.roll(px, -1), np.roll(py, -1)
    inside = np.zeros(x.shape, dtype=bool)
    for i in range(len(px)):
        if py[i] == qy[i]:
            continue
        cross = ((py[i] > y) != (qy[i] > y)) & (x < (qx[i] - px[i]) * (y - py[i]) / (qy[i] - py[i]) + px[i])
        inside ^= cross
    return inside


class _Net:
    """Nodes, filaments and shorts being collected for one loop."""

    def __init__(self, board):
        self.b = board
        self.nodes = {}             # key -> (name, x, y, z)
        self.keys = []              # index -> key
        self.segs = []              # (i, j, w, h, nw)
        self.equiv = []             # (i, j)

    def node(self, net, layer, x, y):
        k = (net, layer, round(x, 4), round(y, 4))
        if k not in self.nodes:
            self.nodes[k] = len(self.keys)
            self.keys.append(k)
        return self.nodes[k]

    def seg(self, i, j, w, h, nw=1):
        if i == j:
            return
        (xa, ya), (xb, yb) = self.xy(i), self.xy(j)
        if self.keys[i][1] == self.keys[j][1] and math.hypot(xa - xb, ya - yb) < MIN_SEG:
            self.equiv.append((i, j))               # too short to matter, and FastHenry trips on slivers
        else:
            self.segs.append((i, j, w, h, nw))

    def xy(self, i):
        return self.keys[i][2], self.keys[i][3]


def build(board, port, path, freq=1e7, margin=4.0, mesh=0.25):
    """FastHenry model of the loop: `port` and each item of `path` are 'REF:PAD-PAD' steps, in the
    order the current goes round. Returns a Model."""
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
    for k, (pa, pc) in enumerate(pads):
        nxt = pads[(k + 1) % len(pads)][0]
        if pc.net != nxt.net:
            raise LoopError(f"{pc.ref} pad {pc.name} is on {pc.net or 'no net'} but the next step starts at "
                            f"{nxt.ref} pad {nxt.name} on {nxt.net or 'no net'}: the steps don't form a loop")
    nets = sorted({p.net for pr in pads for p in pr})
    if "" in nets:
        raise LoopError("a pad in the loop has no net")
    allp = [p for pr in pads for p in pr]
    x0 = min(p.x for p in allp) - margin
    x1 = max(p.x for p in allp) + margin
    y0 = min(p.y for p in allp) - margin
    y1 = max(p.y for p in allp) + margin

    n = _Net(board)
    b = board

    # ---- every pad on the loop's nets (they join tracks to pours and to each other). Tracks, vias and pads
    # are taken board-wide; only the pour mesh is limited to the region, because it is what costs solve time
    region_pads = [p for ps in b.pads.values() for p in ps if p.net in nets]
    pad_node = {}
    for p in region_pads:
        for layer in p.layers:
            pad_node[(id(p), layer)] = n.node(p.net, layer, p.x, p.y)
        if p.drill and len(p.layers) > 1:           # a through-hole pad is also a via
            side = 0.886 * p.drill
            for la, lb in zip(p.layers, p.layers[1:]):
                n.seg(pad_node[(id(p), la)], pad_node[(id(p), lb)], side, side)

    # ---- vias
    vias = [v for v in b.vias if v.net in nets]
    via_node = {}
    for v in vias:
        ls = b.layers_between(*v.layers)
        for layer in ls:
            via_node[(id(v), layer)] = n.node(v.net, layer, v.x, v.y)
        side = 0.886 * v.drill                       # square bar with the hole's cross-section
        for la, lb in zip(ls, ls[1:]):
            n.seg(via_node[(id(v), la)], via_node[(id(v), lb)], side, side)

    # ---- tracks, cut wherever another track, a via or a pad lands on them
    tracks = [t for t in b.tracks if t.net in nets and t.layer in b.copper]
    by = {}
    for t in tracks:
        by.setdefault((t.net, t.layer), []).append(t)
    for (net, layer), ts in by.items():
        pts = [(t.x1, t.y1, t.w / 2) for t in ts] + [(t.x2, t.y2, t.w / 2) for t in ts]
        pts += [(v.x, v.y, v.size / 2) for v in vias if v.net == net and (id(v), layer) in via_node]
        ppads = [p for p in region_pads if p.net == net and layer in p.layers]
        for t in ts:
            dx, dy = t.x2 - t.x1, t.y2 - t.y1
            ln = math.hypot(dx, dy)
            if ln < 1e-6:
                continue
            cuts = {0.0, 1.0}
            for (px, py, tol) in pts:
                u = ((px - t.x1) * dx + (py - t.y1) * dy) / (ln * ln)
                if 1e-4 < u * ln and (1 - u) * ln > 1e-4:
                    if math.hypot(t.x1 + u * dx - px, t.y1 + u * dy - py) <= max(tol, t.w / 2):
                        cuts.add(u)
            for p in ppads:                          # a track passing through a pad joins it
                u = min(1.0, max(0.0, ((p.x - t.x1) * dx + (p.y - t.y1) * dy) / (ln * ln)))
                if p.contains(t.x1 + u * dx, t.y1 + u * dy):
                    cuts.add(u)
            cs = sorted(cuts)
            for ua, ub in zip(cs, cs[1:]):
                i = n.node(net, layer, t.x1 + ua * dx, t.y1 + ua * dy)
                j = n.node(net, layer, t.x1 + ub * dx, t.y1 + ub * dy)
                n.seg(i, j, t.w, b.t[layer], 3)
    track_nodes = len(n.keys)

    # ---- pours: a grid of filaments over the filled copper
    mesh_nodes = {}                                  # (net, layer) -> list of node indices
    for f in b.fills:
        if f.net not in nets or f.layer not in b.copper:
            continue
        fx0 = max(x0, min(p[0] for p in f.pts))
        fx1 = min(x1, max(p[0] for p in f.pts))
        fy0 = max(y0, min(p[1] for p in f.pts))
        fy1 = min(y1, max(p[1] for p in f.pts))
        if fx0 >= fx1 or fy0 >= fy1:
            continue
        gx = np.arange(math.ceil(fx0 / mesh), math.floor(fx1 / mesh) + 1) * mesh
        gy = np.arange(math.ceil(fy0 / mesh), math.floor(fy1 / mesh) + 1) * mesh
        if not len(gx) or not len(gy):
            continue
        X, Y = np.meshgrid(gx, gy)
        ins = _inside(f.pts, X, Y)
        # a link is copper only if its middle is copper too (keeps slots and clearances open)
        hx = ins[:, :-1] & ins[:, 1:] & _inside(f.pts, (X[:, :-1] + X[:, 1:]) / 2, Y[:, :-1])
        hy = ins[:-1, :] & ins[1:, :] & _inside(f.pts, X[:-1, :], (Y[:-1, :] + Y[1:, :]) / 2)
        idx = -np.ones(ins.shape, dtype=int)
        lst = mesh_nodes.setdefault((f.net, f.layer), [])
        for r, c in zip(*np.nonzero(ins)):
            idx[r, c] = n.node(f.net, f.layer, float(X[r, c]), float(Y[r, c]))
            lst.append(idx[r, c])
        th = b.t[f.layer]
        for r, c in zip(*np.nonzero(hx)):
            n.seg(idx[r, c], idx[r, c + 1], mesh, th)
        for r, c in zip(*np.nonzero(hy)):
            n.seg(idx[r, c], idx[r + 1, c], mesh, th)

    # ---- shorts: everything inside a pad or a via land is that pad or via; track ends in a pour join it
    for (net, layer) in {(k[0], k[1]) for k in n.keys}:
        ids = [i for i, k in enumerate(n.keys) if k[0] == net and k[1] == layer]
        xs = np.array([n.keys[i][2] for i in ids])
        ys = np.array([n.keys[i][3] for i in ids])
        ids = np.array(ids)
        for p in region_pads:
            if p.net != net or layer not in p.layers:
                continue
            me = pad_node[(id(p), layer)]
            a = math.radians(p.angle)
            dx, dy = xs - p.x, ys - p.y
            u = dx * math.cos(a) - dy * math.sin(a)
            v = dx * math.sin(a) + dy * math.cos(a)
            for i in ids[(np.abs(u) <= p.w / 2 + 1e-6) & (np.abs(v) <= p.h / 2 + 1e-6)]:
                if i != me:
                    n.equiv.append((me, int(i)))
        for vv in vias:
            if vv.net != net or (id(vv), layer) not in via_node:
                continue
            me = via_node[(id(vv), layer)]
            for i in ids[np.hypot(xs - vv.x, ys - vv.y) <= vv.size / 2 + 1e-6]:
                if i != me:
                    n.equiv.append((me, int(i)))
        ms = mesh_nodes.get((net, layer))
        if ms:
            mset = set(ms)
            mx = np.array([n.keys[i][2] for i in ms])
            my = np.array([n.keys[i][3] for i in ms])
            for i in ids:
                if int(i) in mset:
                    continue
                d = np.hypot(mx - n.keys[i][2], my - n.keys[i][3])
                j = int(np.argmin(d))
                if d[j] <= 0.75 * mesh:
                    n.equiv.append((int(i), ms[j]))

    # ---- is there copper between each part and the next? say which hop is open if not
    def pn(p):
        layer = p.layers[0]
        return pad_node[(id(p), layer)], layer
    parent = list(range(len(n.keys)))

    def root(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i
    for i, j, *_ in n.segs:
        parent[root(i)] = root(j)
    for i, j in n.equiv:
        parent[root(i)] = root(j)
    for k, (_, pc) in enumerate(pads):
        nxt = pads[(k + 1) % len(pads)][0]
        if root(pn(pc)[0]) != root(pn(nxt)[0]):
            raise LoopError(f"no copper on {pc.net} from {pc.ref} pad {pc.name} to {nxt.ref} pad {nxt.name} (pours are "
                            f"meshed within {margin:g} mm of the loop). Is the net routed, and are the pours filled and "
                            f"saved?")

    # ---- the loop's parts: shorted pad to pad, except the port
    length = 0.0
    for k, (pa, pc) in enumerate(pads):
        length += math.hypot(pa.x - pc.x, pa.y - pc.y)
        if k == 0:
            continue
        (i, la), (j, _) = pn(pa), pn(pc)
        n.seg(i, j, max(0.2, min(pa.w, pa.h, pc.w, pc.h)), b.t[la], 3)
        parent[root(i)] = root(j)
    port_nodes = pn(pads[0][0])[0], pn(pads[0][1])[0]
    keep = root(port_nodes[0])
    live = [i for i in range(len(n.keys)) if root(i) == keep]
    name = {i: f"N{i}" for i in live}

    out = [f"* kicad-physics loop: {board.path.name}, port {port}, path {' '.join(path)}",
           ".units mm", f".default sigma={SIGMA_CU:g} nhinc=1 nwinc=1"]
    for i in live:
        k = n.keys[i]
        out.append(f"{name[i]} x={k[2] - x0:.4f} y={k[3] - y0:.4f} z={b.z[k[1]]:.4f}")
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
    return Model("\n".join(out), cnt, nets, (x0, y0, x1, y1), length)


def run(b, lp, cfg, binary=None, keep=None):
    """Build and solve one [[loop]] table `lp` of the sidecar file `cfg`. Returns its result as a dict."""
    from pathlib import Path

    from ..solvers import fasthenry
    freq = float(lp.get("freq", cfg.get("freq", 1e7)))
    res = {"name": lp.get("name", lp.get("port", "?")), "port": lp.get("port"), "path": lp.get("path", []),
           "freq_Hz": freq, "max_nH": lp.get("max_nH")}
    try:
        m = build(b, lp["port"], lp["path"], freq=freq, margin=float(lp.get("margin", cfg.get("margin", 4.0))),
                  mesh=float(lp.get("mesh", cfg.get("mesh", 0.5))))
        res.update(filaments=m.filaments, nets=m.nets)
        kp = Path(keep) / ("".join(c if c.isalnum() else "_" for c in res["name"]) + ".inp") if keep else None
        r, l = fasthenry.solve(m.text, freq, binary, keep=kp)
        res.update(L_nH=round(l * 1e9, 2), R_mOhm=round(r * 1e3, 1))
        lim = res["max_nH"]
        res["status"] = "ok" if lim is None or res["L_nH"] <= float(lim) else "over"
    except KeyError as e:
        res.update(status="error", detail=f"the loop needs a {e.args[0]!r} entry")
    except LoopError as e:
        res.update(status="open", detail=str(e))
    return res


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
