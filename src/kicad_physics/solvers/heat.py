"""Steady heat flow in a board: along the copper, through the laminate, up plated holes and out to the air.

The board is cut into the cells of a grid. On each copper layer every bit of copper in a cell is a node,
and the cells on the copper's edge are cut exactly (network._Cells, as for the DC solve), so two nets
that lie side by side stay apart however coarse the grid is. Each sheet between two copper layers
(laminate, or the insulation and the metal of a metal-core board) has one node per cell. Heat is carried

  along the copper            between the bits of neighbouring cells, as wide as the copper they share
  along a sheet               between neighbouring cells
  through a sheet             from copper to the sheet above and below it, and from sheet to sheet where
                              a layer has no copper
  up and down plated holes    by the copper of the barrel, between the layers the hole joins
  to the air                  from both faces of the board, copper and bare laminate alike

and every one of these is a thermal conductance between two nodes, or from a node to the air. The rise
of each node over the air follows from one sparse solve. Lengths are in mm, so conductivity is in
W/(mm K) and a face's heat transfer in W/(mm2 K).
"""
import math
from collections import Counter
from dataclasses import dataclass

import numpy as np
import shapely
from shapely.geometry import LineString, Point, Polygon

from ..geometry import clean, pad_skel
from ..network import _Cells
from .dc import barrel_area

K_COPPER = 0.390            # W/(mm K)
K_LAMINATE = 0.3e-3         # W/(mm K): FR-4, through its thickness
CHAIN = 0.01                # mm: KiCad closes a board outline over gaps narrower than this


class HeatError(Exception):
    pass


@dataclass
class Slab:
    """One sheet between two copper layers."""
    name: str
    d: float                # mm thick
    kz: float               # W/(mm K) through it
    kxy: float              # W/(mm K) along it


def sheets(board, copper, kz=K_LAMINATE, kxy=None, materials=None, core=None):
    """The sheets between each copper layer and the next, top to bottom, from the board's stack-up: a list
    of lists of Slab, one list per gap.

    Every dielectric of the stack-up, and every sheet of one pressed from several, is one sheet with the
    laminate's conductivity (`kz` through it, `kxy` along it), unless `materials` names its material, the
    sheet or its layer with a conductivity of its own (W/(mm K), the same in every direction). `core`, for a
    metal-core board, names a layer (all its sheets together) or one sheet as the metal: {"layer", "k",
    "insulation_mm", "insulation_k"}; it becomes a sheet of metal with a sheet of insulation between it and
    each copper layer that has copper. Where the file has no stack-up, the gap between two layers is one sheet
    of laminate."""
    kxy = kz if kxy is None else kxy
    materials = {str(k).lower(): v for k, v in (materials or {}).items()}
    layers = board.copper
    gaps = [[] for _ in layers[:-1]]
    i = None
    whole = [e for e in board.stack if core and core["layer"] in (e["name"], e["layer"]) and e["thickness"] > 0]
    for e in board.stack:
        if e["name"] in layers:
            i = layers.index(e["name"])
        elif i is not None and i < len(gaps) and e["thickness"] > 0 and e not in whole[1:]:
            k = next((materials[n] for n in (str(e.get("material") or "").lower(), e["name"].lower(), e["layer"].lower())
                      if n in materials), None)
            if e in whole:
                ins = Slab("insulation", core["insulation_mm"], core["insulation_k"], core["insulation_k"])
                sides = [copper.has(layers[i]), copper.has(layers[i + 1])]
                metal = sum(q["thickness"] for q in whole) - sum(sides) * ins.d
                if metal <= 0:
                    raise HeatError(f"the insulation of the metal core is thicker than {core['layer']} itself")
                gaps[i] += ([ins] if sides[0] else []) + [Slab(core["layer"], metal, core["k"], core["k"])] + (
                    [ins] if sides[1] else [])
            else:
                gaps[i].append(Slab(e["name"], e["thickness"], kz if k is None else k, kxy if k is None else k))
    for i, gap in enumerate(gaps):
        if not gap:
            a, b = layers[i], layers[i + 1]
            d = abs(board.z[a] - board.z[b]) - (board.t[a] + board.t[b]) / 2
            gap.append(Slab("laminate", max(d, 0.01), kz, kxy))
    return gaps


class _Sheet:
    """What network._Cells asks of a network: it hands out nodes and takes the bars between them."""

    def __init__(self, mesh):
        self.mesh = mesh
        self.keys = []      # node -> (layer index, x, y)
        self.bars = []      # (node, node, mm of copper they share)
        self.layer = 0

    def node(self, net, layer, x, y, own=None):
        self.keys.append((self.layer, x, y))
        return len(self.keys) - 1

    def seg(self, i, j, w, h, nw=1):
        if i != j:
            self.bars.append((i, j, w))


def layer_copper(copper, layer):
    """All the copper of one layer, whatever its net, as one shape."""
    shapes = []
    for net in copper.nets() + [""]:
        lc = copper.layer(net, layer)
        if not lc.union().is_empty:
            shapes.append(lc.union())
        shapes += [s.buffer(r, quad_segs=8) if r > 0 else s for s, r in zip(lc.skel, lc.r)]
    shapes = [s for s in shapes if s.geom_type in ("Polygon", "MultiPolygon") and not s.is_empty]
    return clean(shapely.unary_union(shapes)) if shapes else Polygon()


def outline(board):
    """The board as a shape, from the lines on Edge.Cuts: what lies inside an odd number of their rings
    (so a cut-out is out, and an island left inside a cut-out is in). None if the lines close no ring. Loose
    ends that nearly meet are taken to meet, as KiCad takes them."""
    from scipy.spatial import cKDTree
    lines = [[(round(x, 4), round(y, 4)) for x, y in pts] for pts in board.edge if len(pts) >= 2]
    count = Counter(pts[k] for pts in lines for k in (0, -1))
    loose, meet = [p for p, n in count.items() if n == 1], {}
    near = cKDTree(loose).query_pairs(CHAIN) if loose else ()
    for p, q in sorted(((loose[i], loose[j]) for i, j in near), key=lambda e: math.dist(*e)):
        if p not in meet and q not in meet:
            meet[p] = meet[q] = p
    lines = [LineString([meet.get(pts[0], pts[0]), *pts[1:-1], meet.get(pts[-1], pts[-1])]) for pts in lines]
    lines = [ln for ln in lines if ln.length > 0]
    if not lines:
        return None
    faces = [f for f in shapely.get_parts(shapely.polygonize([shapely.unary_union(lines)])) if f.area > 1e-6]
    if not faces:
        return None
    rings = [Polygon(f.exterior) for f in faces]
    keep = [f for f in faces if sum(r.contains(f.representative_point()) for r in rings) % 2 == 1]
    return clean(shapely.unary_union(keep)) if keep else None


class Model:
    """A board cut up for the heat solve. `gaps[i]` lists the sheets between copper layer i and the next."""

    def __init__(self, board, copper, mesh, gaps, plating=0.020):
        self.b, self.mesh, self.gaps = board, mesh, gaps
        self.notes = []
        m = mesh
        layers = board.copper
        shapes = [layer_copper(copper, layer) for layer in layers]
        self.shapes = dict(zip(layers, shapes))
        self.outline = outline(board)
        bounds = [s.bounds for s in shapes if not s.is_empty]
        if self.outline is None:
            if not bounds:
                raise HeatError("the board has no copper and no outline")
            self.notes.append("the board has no closed outline on Edge.Cuts, so a rectangle around its copper is "
                              "taken as the board")
            self.outline = shapely.box(min(q[0] for q in bounds), min(q[1] for q in bounds),
                                       max(q[2] for q in bounds), max(q[3] for q in bounds))
        bounds.append(self.outline.bounds)
        x0, y0 = min(q[0] for q in bounds), min(q[1] for q in bounds)
        x1, y1 = max(q[2] for q in bounds), max(q[3] for q in bounds)
        self.c0, self.r0 = math.floor(x0 / m + 0.5), math.floor(y0 / m + 0.5)
        self.nc, self.nr = math.floor(x1 / m + 0.5) - self.c0 + 1, math.floor(y1 / m + 0.5) - self.r0 + 1
        X, Y = np.meshgrid((self.c0 + np.arange(self.nc)) * m, (self.r0 + np.arange(self.nr)) * m)
        boxes = shapely.box(X - m / 2, Y - m / 2, X + m / 2, Y + m / 2)
        shapely.prepare(self.outline)
        full = shapely.contains_properly(self.outline, boxes)
        edge = shapely.intersects(self.outline, boxes) & ~full
        self.board_mm2 = full * (m * m)                      # of each cell, the area that is board
        self.board_mm2[edge] = shapely.area(shapely.intersection(self.outline, boxes[edge]))

        # ---- the copper: a node for each bit of it in each cell
        sheet = _Sheet(m)
        self.cells = []
        for li, (layer, shape) in enumerate(zip(layers, shapes)):
            sheet.layer = li
            self.cells.append(None if shape.is_empty else _Cells(sheet, shape, 0, "", layer, board.t[layer]))
        self.n_cu = len(sheet.keys)
        self.on = np.array([k[0] for k in sheet.keys], dtype=int)
        self.xy = np.array([(k[1], k[2]) for k in sheet.keys], dtype=float).reshape(-1, 2)
        self.row = np.round(self.xy[:, 1] / m).astype(int) - self.r0
        self.col = np.round(self.xy[:, 0] / m).astype(int) - self.c0
        self.mm2 = np.full(self.n_cu, m * m)                  # the copper each node stands for
        for cells in self.cells:
            if cells is not None:
                for bits in cells.bits.values():
                    for node, g, _ in bits:
                        self.mm2[node] = g.area
        self.bars = np.array(sheet.bars, dtype=float).reshape(-1, 3)
        self.covered = np.zeros((len(layers), self.nr, self.nc))     # copper in each cell of each layer, mm2
        np.add.at(self.covered, (self.on, self.row, self.col), self.mm2)
        self.board_mm2 = np.maximum(self.board_mm2, self.covered.max(axis=0))     # copper past the outline counts

        # ---- the sheets: a node for each cell of the board
        self.slabs = [s for gap in gaps for s in gap]
        present = self.board_mm2 > 0
        self.cell_index = -np.ones((self.nr, self.nc), dtype=int)
        self.cell_index[present] = np.arange(int(present.sum()))
        self.n_cells = int(present.sum())
        self.size = self.n_cu + len(self.slabs) * self.n_cells

        # ---- plated holes: the barrel joins the copper it passes on each layer
        self.barrels = []                                     # (node, node, W/K)
        holes = [(v.x, v.y, v.drill, board.layers_between(*v.layers)) for v in board.vias
                 if v.layers[0] in layers and v.layers[1] in layers]
        holes += [(p.x, p.y, p.drill, [q for q in layers if q in p.layers]) for p in board.all_pads()
                  if p.drill > 0 and len(p.layers) > 1]
        for x, y, drill, span in holes:
            found = [(li, self.at(li, x, y)) for li in sorted(layers.index(q) for q in span)]
            found = [(li, node) for li, node in found if node is not None]
            area = barrel_area(drill, plating)
            for (la, na), (lb, nb) in zip(found, found[1:]):
                run = abs(board.z[layers[la]] - board.z[layers[lb]])
                if run > 0:
                    self.barrels.append((na, nb, K_COPPER * area / run))

    def slab_node(self, s):
        """The node of sheet `s` in each cell (-1 off the board), as an array over the grid."""
        return np.where(self.cell_index >= 0, self.n_cu + s * self.n_cells + self.cell_index, -1)

    def at(self, li, x, y, reach=1e-6):
        """The copper node of layer index `li` at (x, y), or None where that layer has no copper within
        `reach` mm of the point."""
        cells = self.cells[li]
        if cells is None:
            return None
        pt = Point(x, y)
        best, found = reach, None
        for node, g in cells._near(round(y / self.mesh) - cells.r0, round(x / self.mesh) - cells.c0):
            d = g.distance(pt)
            if d <= best:
                best, found = d, node
                if d == 0:
                    break
        return found

    def under(self, li, shape):
        """[(node, mm2)]: the copper nodes of layer index `li` that `shape` lies on, and how much of it
        lies on each."""
        cells = self.cells[li]
        if cells is None:
            return []
        m = self.mesh
        out = []
        for node in set(cells.over(shape)):
            if self.mm2[node] >= m * m * (1 - 1e-9):
                x, y = self.xy[node]
                part = shapely.box(x - m / 2, y - m / 2, x + m / 2, y + m / 2).intersection(shape).area
            else:
                r, c = int(self.row[node]) + self.r0 - cells.r0, int(self.col[node]) + self.c0 - cells.c0
                part = next((g.intersection(shape).area for k, g, _ in cells.bits.get((r, c), ()) if k == node), 0.0)
            if part > 0:
                out.append((node, part))
        return out

    def pad(self, pad):
        """[(node, mm2)] of the copper a pad's heat goes into: the pad's own, on each layer it is on."""
        out = []
        for layer in pad.layers:
            if layer in self.b.copper:
                sk, r = pad_skel(pad, layer)
                shape = sk.buffer(r, quad_segs=8) if r > 0 else sk
                li = self.b.copper.index(layer)
                got = self.under(li, shape)
                if not got and self.at(li, pad.x, pad.y) is not None:
                    got = [(self.at(li, pad.x, pad.y), shape.area)]
                out += got
        return out


def matrix(model, h_top, h_bottom):
    """(the conductance matrix of `model`, W/K from each node to the air over the top face, and over the
    bottom face), with the two faces giving heat to the air at `h_top` and `h_bottom` W/(mm2 K)."""
    from scipy.sparse import coo_matrix, diags

    mo, m = model, model.mesh
    b = mo.b
    layers = b.copper
    nl = len(layers)
    ia, ib, g = [], [], []                  # conductances between nodes
    top = np.zeros(mo.size)                 # and from each node to the air, by face
    bottom = np.zeros(mo.size)

    def link(a, c, w):
        ok = (a >= 0) & (c >= 0) & (w > 0)
        ia.append(a[ok])
        ib.append(c[ok])
        g.append(w[ok])

    # along the copper
    if len(mo.bars):
        a, c = mo.bars[:, 0].astype(int), mo.bars[:, 1].astype(int)
        th = np.array([b.t[q] for q in layers])[mo.on[a]]
        link(a, c, K_COPPER * th * mo.bars[:, 2] / m)
    if mo.barrels:
        bar = np.array(mo.barrels)
        link(bar[:, 0].astype(int), bar[:, 1].astype(int), bar[:, 2])

    # the sheets, top to bottom: `first[i]` is the index of the first sheet under copper layer i
    first, k = [], 0
    for gap in mo.gaps:
        first.append(k)
        k += len(gap)
    cu = np.arange(mo.n_cu)
    for li in range(nl):
        above = first[li - 1] + len(mo.gaps[li - 1]) - 1 if li > 0 and mo.gaps[li - 1] else None
        below = first[li] if li < nl - 1 and mo.gaps[li] else None
        mine = cu[mo.on == li]
        bare = np.clip(mo.board_mm2 - mo.covered[li], 0.0, None)
        for s in (above, below):
            if s is not None:               # copper to the sheet against it, through half the sheet
                sl = mo.slabs[s]
                link(mine, mo.slab_node(s)[mo.row[mine], mo.col[mine]], sl.kz * mo.mm2[mine] / (sl.d / 2))
        if above is not None and below is not None:        # sheet to sheet where this layer is bare
            up, dn = mo.slabs[above], mo.slabs[below]
            link(mo.slab_node(above).ravel(), mo.slab_node(below).ravel(),
                 (bare / (up.d / (2 * up.kz) + dn.d / (2 * dn.kz))).ravel())
        for face, h, s in ((top, h_top, below if li == 0 else None), (bottom, h_bottom, above if li == nl - 1 else None)):
            if (face is top and li != 0) or (face is bottom and li != nl - 1):
                continue
            face[mine] += h * mo.mm2[mine]
            if s is not None and h > 0:     # the bare part of an outer face: through half the sheet, then to the air
                sl = mo.slabs[s]
                idx = mo.slab_node(s)
                ok = idx >= 0
                face[idx[ok]] += bare[ok] / (1 / h + sl.d / (2 * sl.kz))
    for i, gap in enumerate(mo.gaps):
        for j, sl in enumerate(gap):
            s = first[i] + j
            idx = mo.slab_node(s)
            if j + 1 < len(gap):            # two sheets of one gap, one on the other
                nx = gap[j + 1]
                link(idx.ravel(), mo.slab_node(s + 1).ravel(),
                     (mo.board_mm2 / (sl.d / (2 * sl.kz) + nx.d / (2 * nx.kz))).ravel())
            share = np.minimum(mo.board_mm2[:, :-1], mo.board_mm2[:, 1:]) / m      # along the sheet
            link(idx[:, :-1].ravel(), idx[:, 1:].ravel(), (sl.kxy * sl.d * share / m).ravel())
            share = np.minimum(mo.board_mm2[:-1, :], mo.board_mm2[1:, :]) / m
            link(idx[:-1, :].ravel(), idx[1:, :].ravel(), (sl.kxy * sl.d * share / m).ravel())

    ia, ib, g = (np.concatenate(q) if q else np.zeros(0) for q in (ia, ib, g))
    ia, ib = ia.astype(int), ib.astype(int)
    lap = coo_matrix((np.concatenate([g, g, -g, -g]), (np.concatenate([ia, ib, ia, ib]), np.concatenate([ia, ib, ib, ia]))),
                     shape=(mo.size, mo.size)).tocsr() + diags(top + bottom, format="csr")
    return lap, top, bottom


def solve(model, sources, h_top, h_bottom):
    """The rise over the air, in K, of every node of `model` with `sources` [(node, W)] heating it and the
    two faces giving heat to the air at `h_top` and `h_bottom` W/(mm2 K). Returns (rise, W leaving by the
    top face, W leaving by the bottom face)."""
    from scipy.sparse.linalg import LinearOperator, cg

    lap, top, bottom = matrix(model, h_top, h_bottom)
    if not (top.sum() + bottom.sum()) > 0:
        raise HeatError("no heat can leave the board: both faces have a heat transfer of zero")
    q = np.zeros(model.size)
    for node, watts in sources:
        q[node] += watts
    diag = lap.diagonal()
    live = diag > 0                                          # a cell of sheet nothing touches drops out
    rise = np.zeros(model.size)
    if not q.any():
        return rise, 0.0, 0.0
    # The matrix is symmetric and positive definite, and a board is many thin layers: conjugate gradients
    # on it, scaled by its diagonal, is quicker than factoring it from four layers up, and needs no memory.
    a, scale = lap[live][:, live], 1.0 / diag[live]
    x, info = cg(a, q[live], rtol=1e-10, maxiter=200_000, M=LinearOperator(a.shape, lambda v: scale * v))
    if info != 0:
        raise HeatError("the heat solve did not settle; use a coarser mesh")
    rise[live] = x
    return rise, float(top @ rise), float(bottom @ rise)
