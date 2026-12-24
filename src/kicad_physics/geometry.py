"""The board's copper as exact shapes, and what touches what.

Every piece of copper is a skeleton plus a radius: a track is its centre line and half its width, a via
is a point and half its land (half its hole on a layer where it has none), a round or oval pad likewise,
a rectangular pad is its outline with radius 0 (a rounded one is the smaller rectangle inside it with the
corner radius). A pour is its polygon. Two pieces touch when their skeletons are closer than the sum of
their radii, which is exact: no circle is turned into a polygon first.
"""
import math

import numpy as np
import shapely
from shapely.geometry import LineString, Point, Polygon

from .board import Pad, Track

TOUCH = 1e-3            # mm: copper closer than a micron is touching


def _to_board(pad, pts):
    a = math.radians(pad.angle)
    c, s = math.cos(a), math.sin(a)
    return [(pad.x + u * c + v * s, pad.y - u * s + v * c) for u, v in pts]


def pad_skel(p, layer=None):
    """(skeleton, radius) of a pad's copper: its land, or the wall of its hole on a `layer` where it has none."""
    w, h, shape = (*p.hole, "oval") if layer in p.bare else (p.w, p.h, p.shape)
    if shape == "custom":
        parts = [clean(Polygon(q)).buffer(g, quad_segs=16) if g > 0 else Polygon(q) for q, g in zip(p.polys, p.pgrow)]
        parts += [LineString(q).buffer(g, quad_segs=16) for q, g in p.lines]
        if p.anchor == "circle":
            parts.append(Point(p.x, p.y).buffer(w / 2, quad_segs=16))
        else:
            parts.append(Polygon(_to_board(p, [(-w / 2, -h / 2), (w / 2, -h / 2), (w / 2, h / 2), (-w / 2, h / 2)])))
        return clean(shapely.unary_union([clean(q) for q in parts])), 0.0
    if shape == "circle" or (shape == "oval" and abs(w - h) < 1e-9):
        return Point(p.x, p.y), min(w, h) / 2
    if shape == "oval":
        r = min(w, h) / 2
        half = max(w, h) / 2 - r
        ends = [(-half, 0), (half, 0)] if w > h else [(0, -half), (0, half)]
        return LineString(_to_board(p, ends)), r
    r = min(p.rratio, 0.5) * min(w, h) if shape == "roundrect" else 0.0
    if min(w, h) / 2 - r < 1e-6:                    # rounded all the way: it is an oval
        r = min(w, h) / 2 - 1e-6
    a, c = w / 2 - r, h / 2 - r
    return Polygon(_to_board(p, [(-a, -c), (a, -c), (a, c), (-a, c)])), r


def track_skel(t):
    if math.hypot(t.x2 - t.x1, t.y2 - t.y1) < 1e-9:
        return Point(t.x1, t.y1), t.w / 2
    return LineString([(t.x1, t.y1), (t.x2, t.y2)]), t.w / 2


def via_skel(v, layer=None):
    return Point(v.x, v.y), (v.drill if layer in v.bare else v.size) / 2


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


def _skels(items, layer):
    """The skeletons and the radii of tracks, pads and vias on `layer`, as two arrays."""
    sk = [track_skel(o) if isinstance(o, Track) else pad_skel(o, layer) if isinstance(o, Pad) else via_skel(o, layer)
          for o in items]
    return np.array([s for s, _ in sk] + [None], dtype=object)[:-1], np.array([r for _, r in sk], dtype=float)


class LayerCopper:
    """One net's copper on one layer. `items` are the tracks, pads and vias; `fills` the pours."""

    def __init__(self, tracks, pads, vias, fills, layer=None):
        self.tracks, self.pads, self.vias, self.fills = tracks, pads, vias, fills
        self.items = tracks + pads + vias
        self.skel, self.r = _skels(self.items, layer)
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


def drop_unused_lands(board, loose):
    """Take off the lands that KiCad leaves out. `loose` is [(pad or via, layers, poured)]: the layers where its land is
    there only if something of its net joins it, and those of them where a pour does. What else joins it is a track
    that reaches its hole, or a pad or a via that touches it, and that one counts on every layer it crosses, as in
    KiCad 9 and 10 (KiCad 11 counts only the layers where they touch)."""
    for o, layers, _ in loose:
        o.bare = layers
    mine, nets = {id(o) for o, *_ in loose}, {o.net for o, *_ in loose}
    joined = {(id(o), layer) for o, _, poured in loose for layer in poured}
    crossed = [(t, (t.layer,)) for t in board.tracks] + [(p, p.layers) for p in board.all_pads()] + [
        (v, board.layers_between(*v.layers)) for v in board.vias if set(v.layers) <= set(board.copper)]
    crossed = [(o, layers) for o, layers in crossed if o.net in nets]
    for layer in board.copper:
        here = [(o, layers) for o, layers in crossed if layer in layers]
        k = [i for i, (o, _) in enumerate(here) if id(o) in mine]
        skel, r = _skels([o for o, _ in here], layer)
        for i, j in touching(skel[k], r[k], skel, r):
            a, (b, layers) = here[k[i]][0], here[j]
            if a is not b and a.net == b.net:
                joined.update((id(a), q) for q in layers)
    for o, layers, _ in loose:
        o.bare = tuple(q for q in layers if (id(o), q) not in joined)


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
            self._layers[k] = LayerCopper(*self._by.get(k, ([], [], [], [])), layer)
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
