"""The board's copper as exact shapes, and what touches what.

Every piece of copper is a skeleton plus a radius: a track is its centre line and half its width, a via
is a point and half its land, a round or oval pad likewise, a rectangular pad is its outline with radius
0 (a rounded one is the smaller rectangle inside it with the corner radius). A pour is its polygon. Two
pieces touch when their skeletons are closer than the sum of their radii, which is exact: no circle is
turned into a polygon first.
"""
import math

import numpy as np
import shapely
from shapely.geometry import LineString, Point, Polygon

TOUCH = 1e-3            # mm: copper closer than a micron is touching


def _to_board(pad, pts):
    a = math.radians(pad.angle)
    c, s = math.cos(a), math.sin(a)
    return [(pad.x + u * c + v * s, pad.y - u * s + v * c) for u, v in pts]


def pad_skel(p):
    """(skeleton, radius) of a pad's copper."""
    w, h = p.w, p.h
    if p.shape == "custom":
        parts = [clean(Polygon(q)).buffer(g, quad_segs=16) if g > 0 else Polygon(q) for q, g in zip(p.polys, p.pgrow)]
        if p.anchor == "circle":
            parts.append(Point(p.x, p.y).buffer(w / 2, quad_segs=16))
        else:
            parts.append(Polygon(_to_board(p, [(-w / 2, -h / 2), (w / 2, -h / 2), (w / 2, h / 2), (-w / 2, h / 2)])))
        return clean(shapely.unary_union([clean(q) for q in parts])), 0.0
    if p.shape == "circle" or (p.shape == "oval" and abs(w - h) < 1e-9):
        return Point(p.x, p.y), min(w, h) / 2
    if p.shape == "oval":
        r = min(w, h) / 2
        half = max(w, h) / 2 - r
        ends = [(-half, 0), (half, 0)] if w > h else [(0, -half), (0, half)]
        return LineString(_to_board(p, ends)), r
    r = min(p.rratio, 0.5) * min(w, h) if p.shape == "roundrect" else 0.0
    if min(w, h) / 2 - r < 1e-6:                    # rounded all the way: it is an oval
        r = min(w, h) / 2 - 1e-6
    a, c = w / 2 - r, h / 2 - r
    return Polygon(_to_board(p, [(-a, -c), (a, -c), (a, c), (-a, c)])), r


def track_skel(t):
    if math.hypot(t.x2 - t.x1, t.y2 - t.y1) < 1e-9:
        return Point(t.x1, t.y1), t.w / 2
    return LineString([(t.x1, t.y1), (t.x2, t.y2)]), t.w / 2


def via_skel(v):
    return Point(v.x, v.y), v.size / 2


def clean(g):
    """A valid polygon (or several) from a KiCad outline. KiCad stores a pour's holes fractured into its
    outline, which make_valid turns back into holes; the zero-width bridges it leaves behind are dropped."""
    if not g.is_valid:
        g = shapely.make_valid(g)
    if g.geom_type in ("Polygon", "MultiPolygon"):
        return g
    polys = [q for q in getattr(g, "geoms", []) if q.geom_type in ("Polygon", "MultiPolygon")]
    return shapely.unary_union(polys) if polys else Polygon()


def fill_poly(f):
    g = clean(Polygon(f.pts))
    return g.buffer(f.grow, quad_segs=16) if f.grow > 0 else g


class LayerCopper:
    """One net's copper on one layer. `items` are the tracks, pads and vias; `fills` the pours."""

    def __init__(self, tracks, pads, vias, fills):
        self.tracks, self.pads, self.vias, self.fills = tracks, pads, vias, fills
        self.items = tracks + pads + vias
        sk = [track_skel(t) for t in tracks] + [pad_skel(p) for p in pads] + [via_skel(v) for v in vias]
        self.skel = np.array([s for s, _ in sk] + [None], dtype=object)[:-1]
        self.r = np.array([r for _, r in sk], dtype=float)
        self.polys = [fill_poly(f) for f in fills]
        self._pairs = self._union = None

    def pairs(self):
        """(i, j) index pairs, i < j, of items that touch each other."""
        if self._pairs is None:
            self._pairs = touching(self.skel, self.r, self.skel, self.r, same=True)
        return self._pairs

    def union(self):
        """All the pours merged: the pieces of poured copper as they really are."""
        if self._union is None:
            self._union = clean(shapely.unary_union(self.polys)) if self.polys else Polygon()
        return self._union


def touching(ga, ra, gb, rb, same=False):
    """Index pairs (i, j) with ga[i] touching gb[j]. With same=True, ga is gb and each pair comes once."""
    if not len(ga) or not len(gb):
        return np.zeros((0, 2), dtype=int)
    tree = shapely.STRtree(gb)
    i, j = tree.query(ga, predicate="dwithin", distance=ra + float(np.max(rb)) + TOUCH)
    if same:
        keep = i < j
        i, j = i[keep], j[keep]
    if not len(i):
        return np.zeros((0, 2), dtype=int)
    ok = shapely.distance(ga[i], gb[j]) <= ra[i] + rb[j] + TOUCH
    return np.stack([i[ok], j[ok]], axis=1)


class Copper:
    """A board's copper, by net and layer, built on demand and kept."""

    def __init__(self, board):
        self.b = board
        self._by = {}
        self._layers = {}
        self._islands = {}
        self._island_of = {}
        for t in board.tracks:
            self._slot(t.net, t.layer)[0].append(t)
        for p in board.all_pads():
            for layer in p.layers:
                self._slot(p.net, layer)[1].append(p)
        for v in board.vias:
            if v.layers[0] in board.copper and v.layers[1] in board.copper:
                for layer in board.layers_between(*v.layers):
                    self._slot(v.net, layer)[2].append(v)
        for f in board.fills:
            self._slot(f.net, f.layer)[3].append(f)

    def _slot(self, net, layer):
        return self._by.setdefault((net, layer), ([], [], [], []))

    def nets(self):
        return sorted({net for net, _ in self._by if net})

    def has(self, layer):
        """Is there any copper on this layer?"""
        return any(k[1] == layer and any(v) for k, v in self._by.items())

    def layer(self, net, layer):
        k = (net, layer)
        if k not in self._layers:
            self._layers[k] = LayerCopper(*self._by.get(k, ([], [], [], [])))
        return self._layers[k]

    def joined(self, a, b):
        """Does copper join pads (or any two items) a and b?"""
        if a.net != b.net:
            return False
        if a.net not in self._island_of:
            self._island_of[a.net] = {id(o): k for k, isl in enumerate(self.islands(a.net)) for o in isl}
        m = self._island_of[a.net]
        return id(a) in m and m[id(a)] == m.get(id(b))

    def islands(self, net):
        """The net's copper as connected pieces: a list of lists of pads, tracks, vias and pours. A via or
        a through-hole pad joins the layers it is on."""
        if net not in self._islands:
            self._islands[net] = self._find_islands(net)
        return self._islands[net]

    def _find_islands(self, net):
        things, index = [], {}

        def idx(o):
            if id(o) not in index:
                index[id(o)] = len(things)
                things.append(o)
            return index[id(o)]
        links = []
        for layer in self.b.copper:
            if (net, layer) not in self._by:
                continue
            lc = self.layer(net, layer)
            for o in lc.items + lc.fills:
                idx(o)
            links += [(idx(lc.items[i]), idx(lc.items[j])) for i, j in lc.pairs()]
            if lc.fills:
                pg = np.array(lc.polys + [None], dtype=object)[:-1]
                zero = np.zeros(len(pg))
                links += [(idx(lc.fills[i]), idx(lc.items[j])) for i, j in touching(pg, zero, lc.skel, lc.r)]
                links += [(idx(lc.fills[i]), idx(lc.fills[j])) for i, j in touching(pg, zero, pg, zero, same=True)]
        parent = list(range(len(things)))

        def root(i):
            while parent[i] != i:
                parent[i] = parent[parent[i]]
                i = parent[i]
            return i
        for i, j in links:
            parent[root(i)] = root(j)
        out = {}
        for i, o in enumerate(things):
            out.setdefault(root(i), []).append(o)
        return sorted(out.values(), key=len, reverse=True)
