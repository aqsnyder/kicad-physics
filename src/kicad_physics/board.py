"""Read the copper of a .kicad_pcb: pads, tracks, vias, filled pours, copper drawn as graphics, and the
layer stack.

Only the S-expression file is read, so no KiCad install is needed. Units are mm, in the file's own
frame (y down). Pours must be filled and saved (KiCad stores the fill in the file). The copper that the
reader leaves out, or reads in a simpler form, is counted in `Board.notes`.

Boards saved by KiCad 9, 10 and 11 are read, and what differs between their formats is dealt with here
and nowhere else: a net is a number up to KiCad 9 and a name from 10; a footprint's place is an (at ...)
up to 10 and a (transform ...), which can scale it, from 11; a rule area inside a footprint is in the
board's frame up to 10 and in the footprint's own from 11.
"""
import math
from dataclasses import dataclass, field
from pathlib import Path

from .sexpr import Q, find, findall, parse, val

FOOTPRINT_FRAME = 20260616      # the first format that keeps a footprint's rule areas in the footprint's own frame
# what KiCad draws text with: on a copper layer that is copper too, which is counted and not read
WRITING = {"gr_text", "gr_text_box", "fp_text", "fp_text_box", "property", "dimension", "table", "barcode",
           "drill_map", "drill_chart", "stackup_table"}
# a hole that is made wider for a part of its depth, which takes copper away
MACHINED = ("backdrill", "tertiary_drill", "front_post_machining", "back_post_machining")


def in_polygon(pts, x, y):
    """Even-odd test of one point against an outline [(x, y), ...]."""
    inside = False
    for (ax, ay), (bx, by) in zip(pts, pts[1:] + pts[:1]):
        if (ay > y) != (by > y) and x < (bx - ax) * (y - ay) / (by - ay) + ax:
            inside = not inside
    return inside


@dataclass
class Pad:
    ref: str
    name: str
    net: str
    x: float                # the middle of its copper
    y: float
    w: float
    h: float
    angle: float            # degrees, absolute
    layers: tuple           # copper layers the pad is on; none for a bare hole
    drill: float = 0.0      # > 0 for through-hole pads
    shape: str = "rect"     # rect, roundrect, circle, oval, trapezoid or custom
    rratio: float = 0.0     # roundrect: corner radius over the shorter side
    polys: tuple = ()       # custom pads: the extra copper outlines, in board coordinates
    pgrow: tuple = ()       # custom pads: half the stroke width of each outline, which is copper too
    lines: tuple = ()       # custom pads: what is drawn and not filled, [((x, y), ...), half its stroke width]
    anchor: str = "rect"    # custom pads: the shape of the w x h anchor the outlines hang on
    hole: tuple = ()        # through-hole pads: the width and the height of the hole
    bare: tuple = ()        # those of the layers where the pad has no land, only the wall of its hole
    uuid: str = ""

    def contains(self, px, py, grow=0.0):
        a = math.radians(self.angle)
        dx, dy = px - self.x, py - self.y
        u = dx * math.cos(a) - dy * math.sin(a)
        v = dx * math.sin(a) + dy * math.cos(a)
        if abs(u) <= self.w / 2 + grow and abs(v) <= self.h / 2 + grow:
            return True
        return any(in_polygon(list(p), px, py) for p in self.polys)


@dataclass
class Track:
    net: str
    layer: str
    x1: float
    y1: float
    x2: float
    y2: float
    w: float
    uuid: str = ""


@dataclass
class Via:
    net: str
    x: float
    y: float
    size: float
    drill: float
    layers: tuple           # first and last copper layer
    bare: tuple = ()        # the layers it crosses with no land, only the wall of its hole
    uuid: str = ""


@dataclass
class Fill:
    net: str
    layer: str
    pts: list               # [(x, y), ...] outline, holes fractured in (KiCad's own form)
    kind: str = "zone"      # zone: a filled pour. graphic: a polygon, rectangle or circle drawn in copper
    grow: float = 0.0       # graphics: half the outline's stroke width, which is copper too
    uuid: str = ""


@dataclass
class Area:
    """A rule area (keep-out) drawn in the board or inside a footprint."""
    name: str
    layers: tuple
    pts: list               # [(x, y), ...] outline
    ref: str = ""           # the part whose footprint holds it, if one does


@dataclass
class Board:
    path: Path
    copper: list            # copper layer names, top to bottom
    z: dict                 # layer -> z of its centre, mm (top copper highest)
    t: dict                 # layer -> copper thickness, mm
    pads: dict = field(default_factory=dict)      # (ref, name) -> [Pad, ...]
    tracks: list = field(default_factory=list)
    vias: list = field(default_factory=list)
    fills: list = field(default_factory=list)
    stack: list = field(default_factory=list)     # [{name, layer, type, thickness, material, epsilon_r}], top to
                                                  # bottom; layer: KiCad's name for it, the same for all its sheets
    mask: dict = field(default_factory=dict)      # outer copper layer -> (solder mask mm, its epsilon_r or None)
    edge: list = field(default_factory=list)      # board outline as polylines [[(x, y), ...], ...], for drawings
    areas: list = field(default_factory=list)     # the rule areas (keep-outs) drawn in KiCad
    notes: list = field(default_factory=list)     # what the reader left out or assumed
    version: str = ""                             # the file's format version and the KiCad that wrote it

    def pad(self, ref, name, near=None):
        """The pad REF:name. If several pads share the name, the one nearest to `near` (x, y)."""
        c = self.pads.get((ref, name))
        if not c:
            refs = {r for r, _ in self.pads}
            if ref not in refs:
                raise KeyError(f"no part {ref} on the board")
            names = sorted(n for r, n in self.pads if r == ref)
            raise KeyError(f"{ref} has no pad {name!r} (it has {', '.join(names)})")
        if len(c) == 1 or near is None:
            return c[0]
        return min(c, key=lambda p: math.hypot(p.x - near[0], p.y - near[1]))

    def all_pads(self):
        return [p for ps in self.pads.values() for p in ps]

    def layers_between(self, a, b):
        i, j = sorted((self.copper.index(a), self.copper.index(b)))
        return self.copper[i:j + 1]

    def net_of_uuid(self):
        """uuid -> net for every pad, track, via and pour (to match a KiCad DRC report to nets)."""
        out = {}
        for it in self.all_pads() + self.tracks + self.vias + self.fills:
            if it.uuid:
                out[it.uuid] = it.net
        return out


def _rot(x, y, deg):
    """KiCad rotation (positive = counter-clockwise on screen, y down)."""
    a = math.radians(deg)
    return x * math.cos(a) + y * math.sin(a), -x * math.sin(a) + y * math.cos(a)


@dataclass(frozen=True)
class _Place:
    """Where a footprint stands. Its own frame is scaled, then turned, then moved onto the board."""
    x: float
    y: float
    angle: float = 0.0
    sx: float = 1.0
    sy: float = 1.0

    def point(self, x, y):
        dx, dy = _rot(x * self.sx, y * self.sy, self.angle)
        return self.x + dx, self.y + dy

    def scale_at(self, angle):
        """The scale along and across a pad that stands at `angle` on the board. Where the two scales differ, KiCad
        keeps a turned pad a rectangle and gives each of its sides a mean of the two, by the angle."""
        if self.sx == self.sy:
            return self.sx, self.sy
        c = math.cos(math.radians(angle - self.angle)) ** 2
        return self.sx * c + self.sy * (1 - c), self.sx * (1 - c) + self.sy * c


def _place(fp):
    tr = find(fp, "transform")
    if tr is None:                                    # KiCad 10 and older
        return _Place(*(float(v) for v in find(fp, "at")[1:4]))
    return _Place(*_xy(tr, "translate"), _f(tr, "rotate"), _f(tr, "scale", 1, 1.0), _f(tr, "scale", 2, 1.0))


def _f(node, key, i=1, default=0.0):
    c = find(node, key)
    return float(c[i]) if c is not None and len(c) > i else default


def _xy(node, key):
    c = find(node, key)
    return float(c[1]), float(c[2])


def _arc_points(s, m, e, step=0.15):
    """Points along the arc through start, mid, end, chords of about `step` mm."""
    ax, ay, bx, by, cx, cy = *s, *m, *e
    d = 2 * (ax * (by - cy) + bx * (cy - ay) + cx * (ay - by))
    if abs(d) < 1e-12:
        return [s, e]
    ux = ((ax * ax + ay * ay) * (by - cy) + (bx * bx + by * by) * (cy - ay) + (cx * cx + cy * cy) * (ay - by)) / d
    uy = ((ax * ax + ay * ay) * (cx - bx) + (bx * bx + by * by) * (ax - cx) + (cx * cx + cy * cy) * (bx - ax)) / d
    r = math.hypot(ax - ux, ay - uy)
    a0, a1, a2 = (math.atan2(p[1] - uy, p[0] - ux) for p in (s, m, e))
    sweep = (a2 - a0) % (2 * math.pi)
    if (a1 - a0) % (2 * math.pi) > sweep:           # mid is on the other way round
        sweep -= 2 * math.pi
    n = max(2, int(abs(sweep) * r / step) + 1)
    return [(ux + r * math.cos(a0 + sweep * i / n), uy + r * math.sin(a0 + sweep * i / n)) for i in range(n + 1)]


def _circle_points(c, r, step=0.15):
    n = max(16, int(2 * math.pi * r / step) + 1)
    return [(c[0] + r * math.cos(2 * math.pi * i / n), c[1] + r * math.sin(2 * math.pi * i / n)) for i in range(n)]


def _ellipse_points(c, a, b, deg, t0=0.0, t1=360.0, step=0.15):
    """Points along an ellipse with radii a and b, its first axis turned by `deg` from x towards y, from the
    angle t0 to t1 (both ends given)."""
    r, t0, t1 = math.radians(deg), math.radians(t0), math.radians(t1)
    n = max(16, int(abs(t1 - t0) * max(a, b) / step) + 1)
    out = []
    for i in range(n + 1):
        t = t0 + (t1 - t0) * i / n
        u, v = a * math.cos(t), b * math.sin(t)
        out.append((c[0] + u * math.cos(r) - v * math.sin(r), c[1] + u * math.sin(r) + v * math.cos(r)))
    return out


def _rect_points(p, q, r=0.0):
    """The outline of the rectangle with corners p and q, its corners rounded by r."""
    x0, x1 = sorted((p[0], q[0]))
    y0, y1 = sorted((p[1], q[1]))
    r = min(r, (x1 - x0) / 2, (y1 - y0) / 2)
    if r <= 0:
        return [(p[0], p[1]), (q[0], p[1]), (q[0], q[1]), (p[0], q[1])]
    out = []
    for cx, cy, t in ((x1 - r, y0 + r, -90), (x1 - r, y1 - r, 0), (x0 + r, y1 - r, 90), (x0 + r, y0 + r, 180)):
        out += _ellipse_points((cx, cy), r, r, 0, t, t + 90)
    return out


def _bezier_points(p, n=16):
    out = []
    for i in range(n + 1):
        t = i / n
        k = ((1 - t) ** 3, 3 * t * (1 - t) ** 2, 3 * t * t * (1 - t), t ** 3)
        out.append((sum(k[j] * p[j][0] for j in range(4)), sum(k[j] * p[j][1] for j in range(4))))
    return out


def _outline(pts_node):
    """The points of a (pts ...) node; arcs inside it are walked."""
    out = []
    for c in pts_node[1:]:
        if not isinstance(c, list):
            continue
        if c[0] == "xy":
            out.append((float(c[1]), float(c[2])))
        elif c[0] == "arc":
            out += _arc_points(_xy(c, "start"), _xy(c, "mid"), _xy(c, "end"))
    return out


def _stroke(node):
    s = find(node, "stroke")
    return _f(s, "width") if s is not None else _f(node, "width")


def _filled(node):
    f = find(node, "fill")
    if f is None:                                     # KiCad 5 filled every polygon, and what it drew with no line
        return node[0][3:] == "poly" or not _stroke(node)
    return len(f) > 1 and str(f[1]) not in ("no", "none")


def _yes(node, key):
    c = find(node, key)
    return c is not None and (len(c) == 1 or c[1] == "yes")


def _shape(node):
    """A drawn shape as (closed, points): a polygon, rectangle, circle or ellipse is closed; a line, arc or curve
    is not. None for anything else (text, dimensions, images)."""
    kind = node[0][3:]                                # gr_poly / fp_poly -> poly
    if kind == "poly":
        return True, _outline(find(node, "pts"))
    if kind == "rect":
        return True, _rect_points(_xy(node, "start"), _xy(node, "end"), _f(node, "radius"))
    if kind == "circle":
        c, e = _xy(node, "center"), _xy(node, "end")
        return True, _circle_points(c, math.hypot(e[0] - c[0], e[1] - c[1]))
    if kind in ("ellipse", "ellipse_arc"):            # KiCad 11
        c, a, b = _xy(node, "center"), _f(node, "major_radius"), _f(node, "minor_radius")
        if kind == "ellipse":
            return True, _ellipse_points(c, a, b, _f(node, "rotation_angle"))[:-1]
        t0, t1 = _f(node, "start_angle"), _f(node, "end_angle")
        return False, _ellipse_points(c, a, b, _f(node, "rotation_angle"), t0, t1 if t1 > t0 else t1 + 360)
    if kind == "line":
        return False, [_xy(node, "start"), _xy(node, "end")]
    if kind == "arc":
        return False, _arc_points(_xy(node, "start"), _xy(node, "mid"), _xy(node, "end"))
    if kind == "curve":
        return False, _bezier_points(_outline(find(node, "pts")))
    return None


def _sheets(stack):
    """(name of the layer, name of the sheet, node) for each layer of the stack-up, top to bottom. A dielectric pressed
    from several sheets is one layer in the file, with the word addsublayer between its sheets: each comes by itself."""
    for layer in findall(stack, "layer"):
        sheets = [[]]
        for c in layer[2:]:
            if c == "addsublayer":
                sheets.append([find(layer, "type")])
            else:
                sheets[-1].append(c)
        for i, sheet in enumerate(sheets):
            yield str(layer[1]), str(layer[1]) + (f", sheet {i + 1}" if len(sheets) > 1 else ""), sheet


def load(path):
    path = Path(path)
    text = path.read_text(encoding="utf-8")           # KiCad 9.0.0-rc2 left out a parenthesis
    root = parse(text.replace(")filter_ratio ", ")(filter_ratio "))
    if root[0] != "kicad_pcb":
        raise ValueError(f"{path} is not a KiCad board file")

    nets = {}                                        # KiCad <= 9 numbers its nets
    for n in findall(root, "net"):
        if len(n) == 3:
            nets[n[1]] = str(n[2])

    def net_of(node):
        n = find(node, "net")
        if n is None:
            return ""
        if len(n) >= 3:
            return str(n[2])
        return str(n[1]) if isinstance(n[1], Q) else nets.get(n[1], "")

    # ---- layer stack
    copper = [l[1] for l in find(root, "layers")[1:] if isinstance(l, list) and len(l) > 2 and str(l[1]).endswith(".Cu")]
    total = _f(find(root, "general") or [], "thickness", default=1.6)
    z, t, layers, mask = {}, {}, [], {}
    stack = find(find(root, "setup") or [], "stackup")
    if stack is not None:
        zc, seen = 0.0, False
        for layer, name, l in _sheets(stack):
            th = _f(l, "thickness")
            if name in ("F.Mask", "B.Mask") and th > 0:
                mask[name[0] + ".Cu"] = (th, _f(l, "epsilon_r") or None)
            if name in copper:
                z[name], t[name] = -(zc + th / 2), th or 0.035
                seen = True
            if seen:                                  # count from the top copper down
                zc += th
            if name in copper or str(val(l, "type", "")) in ("core", "prepreg"):
                layers.append({"name": name, "layer": layer, "type": str(val(l, "type", "")), "thickness": th,
                               "material": str(val(l, "material", "")), "epsilon_r": _f(l, "epsilon_r") or None})
    if set(z) != set(copper):                         # no stackup in the file: spread the layers evenly
        layers = []
        for i, name in enumerate(copper):
            z[name] = -total * i / max(1, len(copper) - 1)
            t[name] = 0.035
    b = Board(path, copper, z, t, stack=layers, mask=mask if layers else {},
              version=f"{val(root, 'version', '?')} (KiCad {val(root, 'generator_version', '?')})")
    if not layers:
        b.notes.append(f"the board has no stackup saved in it: copper layers are spread evenly over "
                       f"{total:g} mm and taken as 35 um thick")

    def cu_layers(node):
        ls = [str(x) for x in (find(node, "layers") or [])[1:]]
        one = val(node, "layer")
        if one is not None:
            ls.append(str(one))
        if any(x in ("*.Cu", "F&B.Cu") for x in ls):
            return tuple(copper) if "*.Cu" in ls else tuple(c for c in copper if c in ("F.Cu", "B.Cu"))
        return tuple(x for x in ls if x in copper)

    def uuid(node):
        return str(val(node, "uuid", val(node, "tstamp", "")))

    skipped = {}                                      # reason -> count

    def skip(reason):
        skipped[reason] = skipped.get(reason, 0) + 1

    def skip_writing(node):
        for g in node[1:]:
            if isinstance(g, list) and g and g[0] in WRITING and cu_layers(g) and val(g, "hide") != "yes":
                skip("texts, dimensions, tables and barcodes on copper layers")

    def skip_machining(node):
        if any(find(node, k) is not None for k in MACHINED):
            skip("backdrilled, counterbored or countersunk pads and vias (read with all of their copper)")

    loose = []                                        # for drop_unused_lands

    def lands(node, item, span):
        """Which layers of its hole a pad or via has no land on: some now, the rest once all the copper is read."""
        if _yes(node, "start_end_only"):
            item.bare = tuple(span[1:-1])
        elif _yes(node, "remove_unused_layers"):      # the file says on which layers a pour joins it
            poured = [str(x) for x in (find(node, "zone_layer_connections") or [])[1:]]
            loose.append((item, tuple(span[1:-1] if _yes(node, "keep_end_layers") else span), poured))

    # ---- pads
    parts = []                                        # (footprint, its reference, where it stands)
    for fp in findall(root, "footprint"):
        place, ref = _place(fp), ""
        for p in findall(fp, "property"):
            if p[1] == "Reference":
                ref = str(p[2])
        for p in findall(fp, "fp_text"):              # KiCad 6/7
            if p[1] == "reference":
                ref = str(p[2])
        parts.append((fp, ref, place))
        for p in findall(fp, "pad"):
            pat, size = find(p, "at"), find(p, "size")
            ls = cu_layers(p)
            if not ls or size is None:
                continue
            x, y = place.point(float(pat[1]), float(pat[2]))
            ang = float(pat[3]) if len(pat) > 3 else 0.0
            su, sv = place.scale_at(ang)
            mean = (place.sx + place.sy) / 2          # what KiCad scales a circle by, and keeps it round
            drill = find(p, "drill") or []
            hole = [float(v) for v in drill[1:] if not isinstance(v, list) and v != "oval"]
            slot = "oval" in drill
            if (hole and p[2] == "np_thru_hole" and p[3] in ("circle", "oval") and float(size[1]) <= hole[0]
                    and float(size[2]) <= hole[-1]):
                ls = ()                               # a bare hole, with no copper round it
            plated = hole and p[2] == "thru_hole"
            hole = (hole[0] * (su if slot else mean), hole[-1] * (sv if slot else mean)) if plated else ()
            off = find(drill, "offset")               # the copper stands off the hole, or off the pad's own place
            if off is not None:
                dx, dy = _rot(float(off[1]) * su, float(off[2]) * sv, ang)
                x, y = x + dx, y + dy
                if plated:
                    skip("through-hole pads with the hole off their middle (read with the hole in the middle)")
            if p[3] == "circle":
                su = sv = mean
            pad = Pad(ref, str(p[1]), net_of(p), x, y, float(size[1]) * su, float(size[2]) * sv, ang, ls,
                      hole[0] if plated else 0.0, shape=str(p[3]), rratio=_f(p, "roundrect_rratio"), hole=hole,
                      uuid=uuid(p))
            if plated:
                lands(p, pad, ls)
            if pad.shape == "custom":                 # the primitives sit in the pad's own frame
                pad.anchor = str(val(find(p, "options") or [], "anchor", "rect"))
                polys, grow, lines = [], [], []
                for g in (find(p, "primitives") or [])[1:]:
                    sh = _shape(g) if isinstance(g, list) and str(g[0]).startswith("gr_") else None
                    if sh is None:                    # gr_bbox and gr_vector are not copper
                        continue
                    turned = [_rot(u * su, v * sv, ang) for u, v in sh[1]]
                    pts = tuple((x + qx, y + qy) for qx, qy in turned)
                    if not sh[0]:
                        lines.append((pts, _stroke(g) / 2))
                    elif not _filled(g):              # a ring
                        lines.append((pts + pts[:1], _stroke(g) / 2))
                    elif len(pts) >= 3:
                        polys.append(pts)
                        grow.append(_stroke(g) / 2)
                pad.polys, pad.pgrow, pad.lines = tuple(polys), tuple(grow), tuple(lines)
            if pad.shape == "trapezoid" or find(p, "chamfer") is not None:
                skip("trapezoid or chamfered pads (read as their whole rectangle)")
            if find(p, "padstack") is not None:
                skip("pads with a per-layer padstack (read with their top-layer shape)")
            skip_machining(p)
            b.pads.setdefault((ref, pad.name), []).append(pad)
        for g in fp:
            if not (isinstance(g, list) and g and str(g[0]).startswith("fp_")) or g[0] in WRITING:
                continue
            if str(val(g, "layer", "")) == "Edge.Cuts":
                sh = _shape(g)
                if sh is not None:
                    pts = [place.point(*q) for q in sh[1]]
                    b.edge.append(pts + pts[:1] if sh[0] else pts)
            elif cu_layers(g):                        # copper drawn inside a footprint: antennas, net ties
                skip("copper shapes drawn inside footprints")
        skip_writing(fp)
    skip_writing(root)

    # ---- tracks, arcs, vias
    def add_track(node, net, layer, p, q, w):
        b.tracks.append(Track(net, layer, p[0], p[1], q[0], q[1], w, uuid(node)))

    for s in findall(root, "segment"):                # (layers "F.Cu" "F.Mask") is a track with its mask opened
        for layer in cu_layers(s)[:1]:
            add_track(s, net_of(s), layer, _xy(s, "start"), _xy(s, "end"), _f(s, "width"))
    for s in findall(root, "arc"):
        pts = _arc_points(_xy(s, "start"), _xy(s, "mid"), _xy(s, "end"))
        for layer in cu_layers(s)[:1]:
            for p, q in zip(pts, pts[1:]):
                add_track(s, net_of(s), layer, p, q, _f(s, "width"))
    for v in findall(root, "via"):
        at, ls = find(v, "at"), [str(x) for x in find(v, "layers")[1:]]
        b.vias.append(Via(net_of(v), float(at[1]), float(at[2]), _f(v, "size"), _f(v, "drill"), (ls[0], ls[-1]),
                          uuid=uuid(v)))
        if ls[0] in copper and ls[-1] in copper:
            lands(v, b.vias[-1], b.layers_between(ls[0], ls[-1]))
        if find(v, "padstack") is not None:
            skip("vias with a per-layer padstack (read with their top-layer size)")
        skip_machining(v)

    if loose:
        from .geometry import drop_unused_lands
        drop_unused_lands(b, loose)

    # ---- filled pours
    for zn in findall(root, "zone"):
        name = val(zn, "net_name")
        net = str(name) if name is not None else net_of(zn)      # a pour with no net is copper all the same
        for fpoly in findall(zn, "filled_polygon"):
            pts = [(float(p[1]), float(p[2])) for p in findall(find(fpoly, "pts"), "xy")]
            if len(pts) >= 3:
                b.fills.append(Fill(net, str(val(fpoly, "layer")), pts, uuid=uuid(zn)))

    # ---- rule areas, the board's own and those inside footprints
    def add_areas(node, ref="", place=None):
        for zn in findall(node, "zone"):
            poly = find(zn, "polygon")
            if find(zn, "keepout") is None or poly is None:
                continue
            pts = _outline(find(poly, "pts") or [])
            if place:
                pts = [place.point(*q) for q in pts]
            if len(pts) >= 3:
                b.areas.append(Area(str(val(zn, "name", "")), cu_layers(zn), pts, ref))

    add_areas(root)
    own_frame = int(val(root, "version", 0)) >= FOOTPRINT_FRAME
    for fp, ref, place in parts:
        add_areas(fp, ref, place if own_frame else None)

    # ---- copper drawn as graphics: a filled shape is a pour, an outline or a line is a track
    loose = 0
    for g in root:
        if not (isinstance(g, list) and g and str(g[0]).startswith("gr_")):
            continue
        sh = _shape(g)
        if sh is None:
            continue
        closed, pts = sh
        if str(val(g, "layer", "")) == "Edge.Cuts":
            b.edge.append(pts + pts[:1] if closed else pts)
            continue
        ls = cu_layers(g)
        if not ls:
            continue
        net, w = net_of(g), _stroke(g)
        if not net:
            loose += 1
        if find(g, "start_shape") is not None or find(g, "end_shape") is not None:
            skip("line endings of copper graphics (the lines are read without them)")
        if str(val(g, "fill", "")).endswith("hatch"):
            skip("hatched copper graphics (read as solid copper)")
        for layer in ls:
            if closed and _filled(g) and len(pts) >= 3:
                b.fills.append(Fill(net, layer, pts, kind="graphic", grow=w / 2, uuid=uuid(g)))
            elif w > 0:
                ring = pts + pts[:1] if closed else pts
                for p, q in zip(ring, ring[1:]):
                    add_track(g, net, layer, p, q, w)

    for reason, n in sorted(skipped.items()):
        b.notes.append(f"not read: {n} {reason}")
    if loose:
        b.notes.append(f"{loose} copper graphics with no net: read as copper that belongs to no net, so "
                       f"{'it joins' if loose == 1 else 'they join'} nothing")
    return b
