"""Copper as nodes and conductors: the network a solver works on.

For the nets asked for, every track becomes a chain of bars cut wherever other copper lands on it,
every via and through-hole pad a bar between layers, and the poured copper inside `box` a grid of bars.
What joins what is decided by the exact shapes (geometry.py), not by the grid, so the network is
connected wherever the copper is: a pad that only touches a pour through a thermal spoke narrower than
the grid is still joined, and a neck in a pour that falls between grid lines is bridged.
"""
import math

import numpy as np
import shapely
from shapely.geometry import LineString, Point

from .geometry import TOUCH, clean, touching

MIN_SEG = 0.02          # mm; shorter pieces of track become plain shorts
MIN_BRIDGE = 0.05       # mm; the narrowest bar used to bridge a neck in a pour
EDGE = 1e-6             # mm; see _mesh
PROBE = 1e-6            # mm; how far inside a cell its faces are looked at (see _Cells)


def _clamp(v):
    return 0.0 if v < 0 else 1.0 if v > 1 else v


def seg_seg(p1, q1, p2, q2):
    """Where two segments come closest: (s, t), the fraction along each."""
    d1 = (q1[0] - p1[0], q1[1] - p1[1])
    d2 = (q2[0] - p2[0], q2[1] - p2[1])
    r = (p1[0] - p2[0], p1[1] - p2[1])
    a = d1[0] * d1[0] + d1[1] * d1[1]
    e = d2[0] * d2[0] + d2[1] * d2[1]
    f = d2[0] * r[0] + d2[1] * r[1]
    if a <= 1e-18 and e <= 1e-18:
        return 0.0, 0.0
    if a <= 1e-18:
        return 0.0, _clamp(f / e)
    c = d1[0] * r[0] + d1[1] * r[1]
    if e <= 1e-18:
        return _clamp(-c / a), 0.0
    b = d1[0] * d2[0] + d1[1] * d2[1]
    den = a * e - b * b
    s = _clamp((b * f - c * e) / den) if den > 1e-12 * a * e else 0.0
    t = (b * s + f) / e
    if t < 0:
        t, s = 0.0, _clamp(-c / a)
    elif t > 1:
        t, s = 1.0, _clamp((b - c) / a)
    return s, t


def _polygons(g):
    if g.is_empty:
        return []
    if g.geom_type == "Polygon":
        return [g]
    return [q for q in getattr(g, "geoms", []) for q in _polygons(q)] if g.geom_type != "Polygon" else []


class _Groups:
    """Union-find over any hashable things."""

    def __init__(self):
        self.p = {}

    def root(self, a):
        p = self.p
        p.setdefault(a, a)
        while p[a] != a:
            p[a] = p[p[a]]
            a = p[a]
        return a

    def join(self, a, b):
        self.p[self.root(a)] = self.root(b)


class Network:
    """Nodes, bars and shorts for some nets of a board."""

    def __init__(self, board, box, mesh, sheet=False, terminals=()):
        self.b, self.box, self.mesh, self.sheet = board, box, mesh, sheet
        self.region = box if hasattr(box, "geom_type") else shapely.box(*box)   # where the pours are meshed
        self.terminals = {id(p) for p in terminals}
        self.nodes = {}             # key -> index
        self.keys = []              # index -> (net, layer, x, y)
        self.segs = []              # (i, j, w, h, nw): a bar from node i to node j, nw filaments across
        self._bar = {}              # (i, j) -> its index in segs
        self.equiv = []             # (i, j): nodes that are one node
        self.pad_node = {}          # (id(pad), layer) -> node
        self.via_node = {}          # (id(via), layer) -> node
        self.notes = []
        self.bridges = 0            # necks in pours bridged because the grid missed them
        self.rescues = 0            # pads, vias and tracks joined to a pour the grid did not reach
        self.exact = _Groups()      # what the exact shapes say is joined, pours cut at the box
        self.span = {}              # bar -> the mm of it that is not under a pad (sheet networks only)

    def node(self, net, layer, x, y, own=None):
        """The node at (x, y). Nodes within 0.1 um are one node, unless `own` keeps them apart: a track's
        nodes are its own, so that they stay exactly on its centre line (see _straighten)."""
        k = (net, layer, round(x, 4), round(y, 4), own)
        if k not in self.nodes:
            self.nodes[k] = len(self.keys)
            self.keys.append((net, layer, x, y))
        return self.nodes[k]

    def xy(self, i):
        return self.keys[i][2], self.keys[i][3]

    def seg(self, i, j, w, h, nw=1):
        """A bar from node i to node j. Returns its index in segs, or None where it became a short."""
        if i == j:
            return None
        (xa, ya), (xb, yb) = self.xy(i), self.xy(j)
        if self.keys[i][1] == self.keys[j][1] and math.hypot(xa - xb, ya - yb) < MIN_SEG:
            self.equiv.append((i, j))               # too short to matter, and FastHenry trips on slivers
            return None
        k = (i, j) if i < j else (j, i)
        if k in self._bar:                           # two bars in the same place upset the solver: keep the wider
            m = self._bar[k]
            if w > self.segs[m][2]:
                self.segs[m] = (i, j, w, h, nw)
            return m
        self._bar[k] = len(self.segs)
        self.segs.append((i, j, w, h, nw))
        return self._bar[k]

    def groups(self):
        """root(i): the connected piece of the network node i is in."""
        parent = list(range(len(self.keys)))

        def root(i):
            while parent[i] != i:
                parent[i] = parent[parent[i]]
                i = parent[i]
            return i
        for i, j, *_ in self.segs:
            parent[root(i)] = root(j)
        for i, j in self.equiv:
            parent[root(i)] = root(j)
        return root

    def joined_exactly(self, pa, pb):
        """Do the exact shapes join pads pa and pb, with the pours cut at the box?"""
        return self.exact.root(id(pa)) == self.exact.root(id(pb))


def build(board, copper, nets, box, mesh, sheet=False, terminals=()):
    """The network of `nets`. Tracks, vias and pads are taken board-wide; pours are meshed inside
    `box` (x0, y0, x1, y1, or any shapely area) on a grid of `mesh` mm, because the grid is what costs
    solve time.

    With `sheet`, the network is made for a resistance solve instead (see _sheet and _Cells): on each
    layer the tracks, the pours and the pads and via lands on them are one sheet of copper, cut into
    grid cells exactly, so that every square of copper counts once. The pads in `terminals` are where
    current enters and leaves: each is one node. A via or a plated hole takes its current from the sheet
    at the wall of its hole."""
    n = Network(board, box, mesh, sheet, terminals)
    pads = [p for p in board.all_pads() if p.net in nets]
    for p in pads:
        for layer in p.layers:
            n.pad_node[(id(p), layer)] = n.node(p.net, layer, p.x, p.y)
        if p.drill and len(p.layers) > 1:           # a through-hole pad is also a via
            side = 0.886 * p.drill
            for la, lb in zip(p.layers, p.layers[1:]):
                n.seg(n.pad_node[(id(p), la)], n.pad_node[(id(p), lb)], side, side)
    for v in board.vias:
        if v.net not in nets or v.layers[0] not in board.copper or v.layers[1] not in board.copper:
            continue
        ls = board.layers_between(*v.layers)
        for layer in ls:
            n.via_node[(id(v), layer)] = n.node(v.net, layer, v.x, v.y)
        side = 0.886 * v.drill                       # square bar with the hole's cross-section
        for la, lb in zip(ls, ls[1:]):
            n.seg(n.via_node[(id(v), la)], n.via_node[(id(v), lb)], side, side)
    for net in nets:
        for layer in board.copper:
            _layer(n, copper.layer(net, layer), net, layer)
    if n.bridges:
        n.notes.append(f"{n.bridges} neck(s) in the pours are narrower than the {mesh:g} mm grid and were bridged "
                       f"with a single bar; a finer mesh models them better")
    return n


def _layer(n, lc, net, layer):
    b, mesh = n.b, n.mesh
    th = b.t[layer]
    nt, npd = len(lc.tracks), len(lc.pads)

    def item_node(k):
        o = lc.items[k]
        return n.pad_node[(id(o), layer)] if k < nt + npd else n.via_node[(id(o), layer)]

    ends = _straighten(lc)

    def at(k, u):
        (x1, y1), (x2, y2) = ends[k]
        return x1 + u * (x2 - x1), y1 + u * (y2 - y1)

    # ---- where other copper lands on each track: a cut, and what the cut is joined to
    cuts = [[] for _ in range(nt)]
    enters = [[] for _ in range(nt)]                 # where a track crosses a pour's edge: a cut if there is room
    joins = []                                       # ((track, u), (track, u) or node)
    for i, j in lc.pairs():
        i, j = int(i), int(j)
        n.exact.join(id(lc.items[i]), id(lc.items[j]))
        if j < nt:                                   # track on track (i < j, so i is a track too)
            ta, tb = lc.tracks[i], lc.tracks[j]
            s, t = seg_seg((ta.x1, ta.y1), (ta.x2, ta.y2), (tb.x1, tb.y1), (tb.x2, tb.y2))
            cuts[i].append(s)
            cuts[j].append(t)
            joins.append(((i, s), (j, t)))
        elif i < nt:                                 # track on a pad or a via
            t, o = lc.tracks[i], lc.items[j]
            dx, dy = t.x2 - t.x1, t.y2 - t.y1
            ln2 = dx * dx + dy * dy
            u = _clamp(((o.x - t.x1) * dx + (o.y - t.y1) * dy) / ln2) if ln2 > 1e-18 else 0.0
            if j < nt + npd and shapely.distance(lc.skel[j], Point(*at(i, u))) > lc.r[j] + t.w / 2 + TOUCH:
                q = shapely.shortest_line(lc.skel[i], lc.skel[j]).coords[0]     # the pad is off to one side
                u = _clamp(((q[0] - t.x1) * dx + (q[1] - t.y1) * dy) / ln2) if ln2 > 1e-18 else 0.0
            cuts[i].append(u)
            joins.append(((i, u), item_node(j)))
        else:                                        # pad on pad, via in pad, via on via
            n.equiv.append((item_node(i), item_node(j)))

    # ---- the poured copper inside the box, as the pieces it really is
    pieces = []
    union = lc.union()
    if not union.is_empty:
        pieces = [g for g in _polygons(union.intersection(n.region)) if g.area > 1e-6]
    parr = np.array(pieces + [None], dtype=object)[:-1]
    on_piece = touching(parr, np.zeros(len(pieces)), lc.skel, lc.r) if pieces and len(lc.items) else []
    for pi, k in on_piece:
        pi, k = int(pi), int(k)
        n.exact.join(("piece", net, layer, pi), id(lc.items[k]))
        if k < nt and lc.skel[k].geom_type == "LineString":         # cut the track where it enters and leaves
            t = lc.tracks[k]
            dx, dy = t.x2 - t.x1, t.y2 - t.y1
            ln2 = dx * dx + dy * dy
            inter = lc.skel[k].intersection(pieces[pi])
            parts = [g for g in getattr(inter, "geoms", [inter]) if g.geom_type == "LineString" and not g.is_empty]
            if parts:
                for g in parts:
                    for q in (g.coords[0], g.coords[-1]):
                        enters[k].append(_clamp(((q[0] - t.x1) * dx + (q[1] - t.y1) * dy) / ln2))
            else:                                    # only its edge overlaps the pour
                q = shapely.shortest_line(lc.skel[k], pieces[pi]).coords[0]
                enters[k].append(_clamp(((q[0] - t.x1) * dx + (q[1] - t.y1) * dy) / ln2))

    if n.sheet:                                      # a resistance solve takes all of it as one sheet instead
        _sheet(n, lc, pieces, on_piece, net, layer, th, item_node)
        return

    # ---- tracks: a bar between each pair of neighbouring cuts
    tnodes = []
    for k, t in enumerate(lc.tracks):
        ln = math.hypot(t.x2 - t.x1, t.y2 - t.y1)
        need = [0.0, 1.0] + cuts[k]
        for u in sorted(enters[k]):                  # two nodes close together on a pour make a sliver of a
            if all(abs(u - v) * ln >= mesh / 2 for v in need):      # loop in the model, so keep them apart
                need.append(u)
        us = [0.0]
        for u in sorted(need)[1:]:
            if (u - us[-1]) * ln > 1e-4:
                us.append(u)
        if len(us) > 1 and (1.0 - us[-1]) * ln <= 1e-4:
            us[-1] = 1.0
        nodes = [n.node(net, layer, *at(k, u), own=id(t)) for u in us]
        for i, j in zip(nodes, nodes[1:]):
            n.seg(i, j, t.w, th, 3)
        tnodes.append((us, nodes))

    def tnode(k, u):
        us, nodes = tnodes[k]
        return nodes[min(range(len(us)), key=lambda m: abs(us[m] - u))]
    for (k, u), other in joins:
        n.equiv.append((tnode(k, u), tnode(*other) if isinstance(other, tuple) else other))

    # ---- pours: a grid of bars over each piece, then everything that touches the piece joined to it
    meshes = [_mesh(n, g, net, layer, th) for g in pieces]
    taken = {}                                       # grid node -> the track nodes already joined to it
    for pi, k in on_piece:
        pi, k = int(pi), int(k)
        piece, (ids, xs, ys) = pieces[pi], meshes[pi]
        if k < nt:
            t = lc.tracks[k]
            us, nodes = tnodes[k]
            pts = shapely.points([at(k, u) for u in us])
            for m in np.nonzero(shapely.dwithin(piece, pts, t.w / 2 + TOUCH))[0]:
                _to_mesh(n, piece, ids, xs, ys, nodes[m], min(t.w, mesh), th, net, layer, taken=taken)
            continue
        o, me = lc.items[k], item_node(k)
        inside = []
        if len(ids):
            near = np.nonzero((np.abs(xs - o.x) <= _reach(o) + mesh) & (np.abs(ys - o.y) <= _reach(o) + mesh))[0]
            if len(near):
                ok = shapely.dwithin(lc.skel[k], shapely.points(xs[near], ys[near]), lc.r[k] + 1e-6)
                inside = ids[near[ok]]
        if len(inside):                              # grid nodes under a pad or a via land are that pad or via
            n.equiv += [(me, int(i)) for i in inside if int(i) != me]
        else:                                        # the grid has no node under it: reach for the nearest one
            w = min(o.w, o.h) if k < nt + npd else o.size
            _to_mesh(n, piece, ids, xs, ys, me, min(w, mesh), th, net, layer, rescue=True)


def _sheet(n, lc, pieces, on_piece, net, layer, th, item_node):
    """The copper of one net on one layer for a resistance solve: the pours and the tracks, and the pads
    and via lands lying on them, merged into one sheet and cut into grid cells. Merging is what counts
    every square of copper once: a track drawn inside a pour, or over another track, adds nothing."""
    nt, npd = len(lc.tracks), len(lc.pads)
    shape = {}

    def shape_of(k):
        if k not in shape:
            shape[k] = lc.skel[k].buffer(lc.r[k], quad_segs=8) if lc.r[k] > 0 else lc.skel[k]
        return shape[k]

    def group(shapes):
        out = [g for g in _polygons(clean(shapely.unary_union(shapes))) if g.area > 1e-6]
        arr = np.array(out + [None], dtype=object)[:-1]
        return out, (touching(arr, np.zeros(len(out)), lc.skel, lc.r) if out and len(lc.items) else [])
    if nt:
        pieces, on_piece = group(pieces + [shape_of(k) for k in range(nt) if lc.r[k] > 0])
    lands = [shape_of(k) for k in sorted({int(k) for _, k in on_piece if int(k) >= nt})]
    if lands:
        pieces, on_piece = group(pieces + lands)
    first = len(n.segs)
    grids = [_Cells(n, g, pi, net, layer, th) for pi, g in enumerate(pieces)]
    last = len(n.segs)

    # ---- where current gets into and out of the sheet
    # A terminal pad is one node: the part's lead and its solder short the copper under it, so the cells under
    # it are the pad. A via, or the plated hole of any other pad, takes its current where the sheet meets the
    # wall of the hole, so the cells there are the via. Any other pad is just copper, and part of the sheet.
    under, contact, well = {}, {}, {}                # cell node -> its pad or via; that one's shape; see below
    for pi, k in on_piece:
        pi, k = int(pi), int(k)
        if k < nt:
            continue                                 # a track is part of the sheet already
        o, grid = lc.items[k], grids[pi]
        terminal = k < nt + npd and id(o) in n.terminals
        hole = not terminal and 0 < o.drill < (o.size if k >= nt + npd else min(o.w, o.h))
        if not terminal and not hole:                # a pad with no current of its own: tied on for the record
            cell = grid.at(Point(o.x, o.y), shape_of(k))
            if cell is not None:
                n.equiv.append((item_node(k), cell))
            continue
        if hole and o.drill / 2 < 0.7072 * n.mesh:   # a hole too small to be sure of a cell centre: see below
            cell = grid.at(Point(o.x, o.y))
            if cell is not None:
                well[cell] = o
                under[cell] = k
                n.equiv.append((item_node(k), cell))
            continue
        if k not in contact:
            contact[k] = Point(o.x, o.y).buffer(o.drill / 2, quad_segs=8) if hole else shape_of(k)
        cells = grid.under(contact[k]) or grid.over(contact[k])
        if cells:
            under.update((i, k) for i in cells)
        else:                                        # it only touches this piece: join it where it does
            cell = grid.at(Point(o.x, o.y), shape_of(k))
            cells = [] if cell is None else [cell]
        n.equiv += [(item_node(k), i) for i in cells]

    # ---- a bar that leaves a pad or a hole is only as long as the copper outside it
    for s in range(first, last) if under else ():
        i, j = n.segs[s][:2]
        ki, kj = under.get(i), under.get(j)
        if ki == kj:
            continue                                 # both free, or both under one pad
        if i in well or j in well:
            # The cell a small hole is in is the via. Current closes in on a hole from all round, so each of the
            # cell's four bars stands for a quarter turn of copper between the wall of the hole and the next cell's
            # centre, ln(r / r_hole) / (pi / 2) squares of it: the well model of reservoir simulation (Peaceman
            # 1978), with the hole where it is in the cell and not at its middle.
            via, other, pad = (well[i], j, kj) if i in well else (well[j], i, ki)
            x, y = n.xy(other)
            reach = math.hypot(x - via.x, y - via.y)
            span = 2 * n.mesh / math.pi * math.log(max(reach, via.drill / 2) / (via.drill / 2))
            if pad in contact:                       # a terminal pad right beside the hole: the copper between the two
                span = min(span, contact[pad].distance(Point(via.x, via.y)) - via.drill / 2)
            n.span[s] = max(span, 1e-3)
            continue
        line = LineString([n.xy(i), n.xy(j)])
        for k in (ki, kj):
            if k is not None:
                line = line.difference(contact[k])
        n.span[s] = max(line.length, 1e-3)


class _Cells:
    """One piece of sheet copper cut into the cells of the grid.

    Cell (r, c) is the square of side `mesh` centred on (c * mesh, r * mesh). Each bit of the piece that
    lies in a cell is a node, and two bits in neighbouring cells are joined by a bar as wide as the copper
    that crosses the face between them. A cell the piece fills is the common case and costs nothing. The
    cells on the piece's edge are cut exactly, so a slanted edge carries what a straight one does, a neck or
    a web between holes that is narrower than the grid carries what its copper can, and a slot of any
    width stays open: the two sides of it are two bits, even inside one cell."""

    def __init__(self, n, piece, pi, net, layer, th):
        m = self.m = n.mesh
        x0, y0, x1, y1 = piece.bounds
        self.c0, self.r0 = math.floor(x0 / m + 0.5), math.floor(y0 / m + 0.5)
        nc, nr = math.floor(x1 / m + 0.5) - self.c0 + 1, math.floor(y1 / m + 0.5) - self.r0 + 1
        X, Y = np.meshgrid((self.c0 + np.arange(nc)) * m, (self.r0 + np.arange(nr)) * m)
        shapely.prepare(piece)
        boxes = shapely.box(X - m / 2, Y - m / 2, X + m / 2, Y + m / 2)
        full = shapely.contains_properly(piece, boxes)
        self.node = -np.ones((nr, nc), dtype=int)   # the node of each cell the piece fills
        for r, c in zip(*np.nonzero(full)):
            self.node[r, c] = n.node(net, layer, float(X[r, c]), float(Y[r, c]), own="cell")
        self.bits = {}                               # (r, c) of a cut cell -> [(node, its copper, its faces)]

        pr, pc = np.nonzero(shapely.intersects(piece, boxes) & ~full)
        if len(pr):
            tiles = np.array(_tiles(piece, m) + [None], dtype=object)[:-1]
            e = 1e-7
            inner = shapely.box(X[pr, pc] - m / 2 + e, Y[pr, pc] - m / 2 + e, X[pr, pc] + m / 2 - e, Y[pr, pc] + m / 2 - e)
            i, j = shapely.STRtree(tiles).query(inner, predicate="intersects")
            parts, idx = shapely.get_parts(shapely.intersection(tiles[j], boxes[pr[i], pc[i]]), return_index=True)
            keep = (shapely.get_type_id(parts) == 3) & (shapely.area(parts) > 1e-10)
            parts, cell = parts[keep], i[idx[keep]]
            cx, cy = X[pr[cell], pc[cell]], Y[pr[cell], pc[cell]]
            faces = [[[], [], [], []] for _ in parts]       # per bit: the copper along its left, right, lower, upper face
            h = m / 2 - PROBE
            for side, (ax, ay, bx, by) in enumerate(((-h, -m, -h, m), (h, -m, h, m), (-m, -h, m, -h), (-m, h, m, h))):
                lines = shapely.linestrings(np.stack([np.stack([cx + ax, cy + ay], 1), np.stack([cx + bx, cy + by], 1)], 1))
                got, own = shapely.get_parts(shapely.intersection(parts, lines), return_index=True)
                ok = (shapely.get_type_id(got) == 1) & ~shapely.is_empty(got)    # a bit that misses the face
                                                                              # gives an empty line: no copper
                b = shapely.bounds(got[ok])
                lo, hi = (b[:, 1], b[:, 3]) if side < 2 else (b[:, 0], b[:, 2])
                for o, a_, b_ in zip(own[ok], lo, hi):
                    faces[o][side].append((float(a_), float(b_)))
            for k, (g, ci) in enumerate(zip(parts, cell)):
                r, c = int(pr[ci]), int(pc[ci])
                node = n.node(net, layer, float(X[r, c]), float(Y[r, c]), own=("cell", pi, k))
                self.bits.setdefault((r, c), []).append((node, g, faces[k]))

        # ---- bars: a whole grid step wide between two full cells, and as wide as the shared copper elsewhere
        for a, (dr, dc) in ((full[:, :-1] & full[:, 1:], (0, 1)), (full[:-1, :] & full[1:, :], (1, 0))):
            ra, ca = np.nonzero(a)
            for i, j in zip(self.node[ra, ca], self.node[ra + dr, ca + dc]):
                n.seg(int(i), int(j), m, th)
        for (r, c), bits in self.bits.items():
            for side, (dr, dc) in enumerate(((0, -1), (0, 1), (-1, 0), (1, 0))):
                r2, c2 = r + dr, c + dc
                if not (0 <= r2 < nr and 0 <= c2 < nc):
                    continue
                if full[r2, c2]:
                    for node, _, f in bits:
                        w = sum(hi - lo for lo, hi in f[side])
                        if w > PROBE:
                            n.seg(node, int(self.node[r2, c2]), w, th)
                elif side in (1, 3):                 # two cut cells: each pair of them once
                    for node, _, f in bits:
                        for node2, _, f2 in self.bits.get((r2, c2), ()):
                            w = sum(max(0.0, min(h1, h2) - max(l1, l2)) for l1, h1 in f[side] for l2, h2 in f2[side ^ 1])
                            if w > PROBE:
                                n.seg(node, node2, w, th)

    def _near(self, r, c):
        nr, nc = self.node.shape
        for dr, dc in ((0, 0), (0, -1), (0, 1), (-1, 0), (1, 0), (-1, -1), (-1, 1), (1, -1), (1, 1)):
            r2, c2 = r + dr, c + dc
            if 0 <= r2 < nr and 0 <= c2 < nc:
                if self.node[r2, c2] >= 0:
                    m = self.m
                    x, y = (c2 + self.c0) * m, (r2 + self.r0) * m
                    yield int(self.node[r2, c2]), shapely.box(x - m / 2, y - m / 2, x + m / 2, y + m / 2)
                for node, g, _ in self.bits.get((r2, c2), ()):
                    yield node, g

    def at(self, pt, shape=None):
        """The node of the copper at point `pt`: the bit of this piece that is nearest to it (or, given
        `shape`, to that), looking no further than the cells around the point's own."""
        r, c = round(pt.y / self.m) - self.r0, round(pt.x / self.m) - self.c0
        best, found = self.m, None
        for node, g in self._near(r, c):
            d = g.distance(shape if shape is not None else pt)
            if d < best:
                best, found = d, node
                if d == 0:
                    break
        return found

    def over(self, shape):
        """The nodes of the bits of copper that `shape` overlaps."""
        m = self.m
        nr, nc = self.node.shape
        x0, y0, x1, y1 = shape.bounds
        out = []
        for r in range(max(0, math.floor(y0 / m + 0.5) - self.r0), min(nr - 1, math.floor(y1 / m + 0.5) - self.r0) + 1):
            for c in range(max(0, math.floor(x0 / m + 0.5) - self.c0), min(nc - 1, math.floor(x1 / m + 0.5) - self.c0) + 1):
                if self.node[r, c] >= 0:
                    x, y = (c + self.c0) * m, (r + self.r0) * m
                    if shapely.box(x - m / 2, y - m / 2, x + m / 2, y + m / 2).intersection(shape).area > 0:
                        out.append(int(self.node[r, c]))
                else:
                    out += [node for node, g, _ in self.bits.get((r, c), ()) if g.intersection(shape).area > 0]
        return out

    def under(self, shape):
        """The nodes of the cells whose centres lie under `shape`."""
        m = self.m
        nr, nc = self.node.shape
        x0, y0, x1, y1 = shape.bounds
        ca, cb = max(0, math.ceil(x0 / m) - self.c0), min(nc - 1, math.floor(x1 / m) - self.c0)
        ra, rb = max(0, math.ceil(y0 / m) - self.r0), min(nr - 1, math.floor(y1 / m) - self.r0)
        if ca > cb or ra > rb:
            return []
        cs, rs = np.meshgrid(np.arange(ca, cb + 1), np.arange(ra, rb + 1))
        ok = shapely.contains_xy(shape, (cs + self.c0) * m, (rs + self.r0) * m)
        out = []
        for r, c in zip(rs[ok].tolist(), cs[ok].tolist()):
            if self.node[r, c] >= 0:
                out.append(int(self.node[r, c]))
            else:
                out += [node for node, g, _ in self.bits.get((r, c), ()) if g.intersects(shape)]
        return out


def _tiles(g, step, most=160):
    """`g` cut along cell boundaries into pieces of at most `most` corners, so that cutting one cell out
    of it is quick however large the pour is."""
    out, todo = [], [g]
    while todo:
        q = todo.pop()
        if q.is_empty:
            continue
        x0, y0, x1, y1 = q.bounds
        halves = None
        if shapely.get_num_coordinates(q) > most:
            for across_x in (x1 - x0 >= y1 - y0, x1 - x0 < y1 - y0):
                lo, hi = (x0, x1) if across_x else (y0, y1)
                cut = (math.floor((lo + hi) / 2 / step) + 0.5) * step
                if lo + 1e-9 < cut < hi - 1e-9:
                    halves = (((x0 - 1, y0 - 1, cut, y1 + 1), (cut, y0 - 1, x1 + 1, y1 + 1)) if across_x else
                              ((x0 - 1, y0 - 1, x1 + 1, cut), (x0 - 1, cut, x1 + 1, y1 + 1)))
                    break
        if halves is None:
            out += _polygons(q)
        else:
            todo += [q.intersection(shapely.box(*h)) for h in halves]
    return out


def _straighten(lc):
    """End points for each track, with every straight run of tracks put exactly on one line.

    KiCad stores a straight track that has a junction on it as several segments, with the junction
    rounded to a nanometre. FastHenry has one formula for parallel filaments and another for filaments at
    an angle, and the second one breaks down for two filaments a few microradians apart: it returns
    infinity or, worse, a wrong number. So segments that continue each other within a milliradian are
    moved, by nanometres, onto the line through the run's two far ends."""
    tr = lc.tracks
    ends = [((t.x1, t.y1), (t.x2, t.y2)) for t in tr]
    parent = list(range(len(tr)))

    def root(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i
    for i, j in lc.pairs():
        if j >= len(tr):
            continue
        (a1, a2), (b1, b2) = ends[i], ends[j]
        da, db = (a2[0] - a1[0], a2[1] - a1[1]), (b2[0] - b1[0], b2[1] - b1[1])
        la, lb = math.hypot(*da), math.hypot(*db)
        if la < 1e-6 or lb < 1e-6 or abs(da[0] * db[1] - da[1] * db[0]) > 1e-3 * la * lb:
            continue                                 # not parallel
        if max(abs((q[0] - a1[0]) * da[1] - (q[1] - a1[1]) * da[0]) for q in (b1, b2)) > 1e-4 * la:
            continue                                 # parallel, but side by side
        parent[root(int(i))] = root(int(j))
    runs = {}
    for k in range(len(tr)):
        runs.setdefault(root(k), []).append(k)
    for ks in runs.values():
        if len(ks) < 2:
            continue
        pts = [q for k in ks for q in ends[k]]
        p0 = min(pts)
        p1 = max(pts, key=lambda q: math.hypot(q[0] - p0[0], q[1] - p0[1]))
        dx, dy = p1[0] - p0[0], p1[1] - p0[1]
        d2 = dx * dx + dy * dy

        def on_line(q):
            u = ((q[0] - p0[0]) * dx + (q[1] - p0[1]) * dy) / d2
            return p0[0] + u * dx, p0[1] + u * dy
        for k in ks:
            ends[k] = (on_line(ends[k][0]), on_line(ends[k][1]))
    return ends


def _reach(o):
    """Half the largest extent of a pad or via, for a first cut by bounding box."""
    if hasattr(o, "polys"):
        r = math.hypot(o.w, o.h) / 2
        for p in [*o.polys, *(q for q, _ in o.lines)]:
            r = max(r, max(math.hypot(x - o.x, y - o.y) for x, y in p))
        return r
    return o.size / 2


def _mesh(n, piece, net, layer, th):
    """Grid nodes and bars over one piece of pour. Returns (node ids, xs, ys)."""
    mesh = n.mesh
    x0, y0, x1, y1 = piece.bounds
    gx = np.arange(math.ceil(x0 / mesh), math.floor(x1 / mesh) + 1) * mesh
    gy = np.arange(math.ceil(y0 / mesh), math.floor(y1 / mesh) + 1) * mesh
    empty = (np.zeros(0, dtype=int), np.zeros(0), np.zeros(0))
    if not len(gx) or not len(gy):
        return empty
    shapely.prepare(piece)
    X, Y = np.meshgrid(gx, gy)
    # a node stands for the grid cell to its lower right, so a pour edge that lies on a grid line gets its
    # row of nodes on one side and not on the other, and the copper keeps its width
    ins = shapely.contains_xy(piece, X + EDGE, Y + EDGE)
    if not ins.any():
        return empty
    idx = -np.ones(ins.shape, dtype=int)
    rr, cc = np.nonzero(ins)
    for r, c in zip(rr, cc):
        idx[r, c] = n.node(net, layer, float(X[r, c]), float(Y[r, c]))
    ids, xs, ys = idx[rr, cc], X[rr, cc], Y[rr, cc]
    local = {int(i): m for m, i in enumerate(ids)}
    parent = list(range(len(ids)))

    def root(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i
    # a bar is copper only if the whole of its centre line is (keeps slots and clearances open)
    for a, c in ((ins[:, :-1] & ins[:, 1:], (0, 1)), (ins[:-1, :] & ins[1:, :], (1, 0))):
        r0, c0 = np.nonzero(a)
        if not len(r0):
            continue
        r1, c1 = r0 + c[0], c0 + c[1]
        lines = shapely.linestrings(np.stack([np.stack([X[r0, c0], Y[r0, c0]], 1), np.stack([X[r1, c1], Y[r1, c1]], 1)], 1))
        ok = shapely.covers(piece, lines)
        for i, j in zip(idx[r0[ok], c0[ok]], idx[r1[ok], c1[ok]]):
            n.seg(int(i), int(j), mesh, th)
            parent[root(local[int(i)])] = root(local[int(j)])

    # ---- the piece is one piece of copper; where the grid split it, bridge the neck it missed
    lab = np.array([root(i) for i in range(len(ids))])
    comps = sorted(set(lab.tolist()), key=lambda c: -int((lab == c).sum()))
    if len(comps) > 1:
        done = lab == comps[0]
        todo = comps[1:]
        moved = True
        while moved and todo:
            moved = False
            for c in list(todo):
                mine = np.nonzero(lab == c)[0]
                ax0, ax1, ay0, ay1 = xs[mine].min(), xs[mine].max(), ys[mine].min(), ys[mine].max()
                cand = np.nonzero(done & (xs >= ax0 - 3 * mesh) & (xs <= ax1 + 3 * mesh)
                                  & (ys >= ay0 - 3 * mesh) & (ys <= ay1 + 3 * mesh))[0]
                if not len(cand):
                    continue
                d = np.hypot(xs[mine][:, None] - xs[cand][None, :], ys[mine][:, None] - ys[cand][None, :])
                for flat in np.argsort(d, axis=None)[:12]:
                    i, j = divmod(int(flat), len(cand))
                    if d[i, j] > 3 * mesh:
                        break
                    a, e = mine[i], cand[j]
                    line = LineString([(xs[a], ys[a]), (xs[e], ys[e])])
                    if not piece.covers(line):
                        continue                     # a straight bar there would cross a gap in the copper
                    mid = line.interpolate(0.5, normalized=True)
                    w = min(mesh, max(MIN_BRIDGE, 2 * piece.boundary.distance(mid)))
                    n.seg(int(ids[a]), int(ids[e]), w, th)
                    n.bridges += 1
                    done |= lab == c
                    todo.remove(c)
                    moved = True
                    break
    return ids, xs, ys


def _to_mesh(n, piece, ids, xs, ys, node, w, th, net, layer, rescue=False, taken=None):
    """Join `node`, which sits on this piece of pour, to the piece's grid."""
    x, y = n.xy(node)
    if not len(ids):                                 # a piece smaller than the grid: it is one node
        rp = piece.representative_point()
        target, far = n.node(net, layer, rp.x, rp.y), True
    else:
        d = np.hypot(xs - x, ys - y)
        m = int(np.argmin(d))
        target, far = int(ids[m]), d[m] > 0.75 * n.mesh
    if target == node:
        return
    if taken is not None:                            # two bars from neighbouring nodes to one grid node would lie
        for other in taken.setdefault(target, []):   # on top of each other: join the neighbours instead
            if other != node and math.hypot(x - n.xy(other)[0], y - n.xy(other)[1]) <= n.mesh:
                n.equiv.append((node, other))
                return
        taken[target].append(node)
    if far:                                          # further than a grid step: a bar across the gap
        n.seg(node, target, max(MIN_BRIDGE, w), th)
        n.rescues += rescue
    else:
        n.equiv.append((node, target))
