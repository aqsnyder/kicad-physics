"""Read the copper of a .kicad_pcb: pads, tracks, vias, filled pours and the layer stack.

Only the S-expression file is read, so no KiCad install is needed. Units are mm, in the file's own
frame (y down). Pours must be filled and saved (KiCad stores the fill in the file).
"""
import math
from dataclasses import dataclass, field
from pathlib import Path

from .sexpr import Q, find, findall, parse, val


@dataclass
class Pad:
    ref: str
    name: str
    net: str
    x: float
    y: float
    w: float
    h: float
    angle: float            # degrees, absolute
    layers: tuple           # copper layers the pad is on
    drill: float = 0.0      # > 0 for through-hole pads

    def contains(self, px, py, grow=0.0):
        a = math.radians(self.angle)
        dx, dy = px - self.x, py - self.y
        u = dx * math.cos(a) - dy * math.sin(a)
        v = dx * math.sin(a) + dy * math.cos(a)
        return abs(u) <= self.w / 2 + grow and abs(v) <= self.h / 2 + grow


@dataclass
class Track:
    net: str
    layer: str
    x1: float
    y1: float
    x2: float
    y2: float
    w: float


@dataclass
class Via:
    net: str
    x: float
    y: float
    size: float
    drill: float
    layers: tuple           # first and last copper layer


@dataclass
class Fill:
    net: str
    layer: str
    pts: list               # [(x, y), ...] outline, holes fractured in (KiCad's own form)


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

    def layers_between(self, a, b):
        i, j = sorted((self.copper.index(a), self.copper.index(b)))
        return self.copper[i:j + 1]


def _rot(x, y, deg):
    """KiCad rotation (positive = counter-clockwise on screen, y down)."""
    a = math.radians(deg)
    return x * math.cos(a) + y * math.sin(a), -x * math.sin(a) + y * math.cos(a)


def _f(node, key, i=1, default=0.0):
    c = find(node, key)
    return float(c[i]) if c is not None and len(c) > i else default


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


def load(path):
    path = Path(path)
    root = parse(path.read_text(encoding="utf-8"))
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
    z, t = {}, {}
    stack = find(find(root, "setup") or [], "stackup")
    if stack is not None:
        zc, seen = 0.0, False
        for l in findall(stack, "layer"):
            th = _f(l, "thickness")
            name = str(l[1])
            if name in copper:
                z[name], t[name] = -(zc + th / 2), th or 0.035
                seen = True
            if seen:                                  # count from the top copper down
                zc += th
    if set(z) != set(copper):                         # no stackup in the file: spread the layers evenly
        for i, name in enumerate(copper):
            z[name] = -total * i / max(1, len(copper) - 1)
            t[name] = 0.035
    b = Board(path, copper, z, t)

    def cu_layers(node):
        ls = [str(x) for x in (find(node, "layers") or [])[1:]]
        if any(x == "*.Cu" for x in ls):
            return tuple(copper)
        return tuple(x for x in ls if x in copper)

    # ---- pads
    for fp in findall(root, "footprint"):
        at = find(fp, "at")
        fx, fy, fa = float(at[1]), float(at[2]), float(at[3]) if len(at) > 3 else 0.0
        ref = ""
        for p in findall(fp, "property"):
            if p[1] == "Reference":
                ref = str(p[2])
        for p in findall(fp, "fp_text"):              # KiCad 6/7
            if p[1] == "reference":
                ref = str(p[2])
        for p in findall(fp, "pad"):
            pat, size = find(p, "at"), find(p, "size")
            ls = cu_layers(p)
            if not ls or size is None:
                continue
            dx, dy = _rot(float(pat[1]), float(pat[2]), fa)
            drill = find(p, "drill")
            d = 0.0
            if drill is not None and p[2] == "thru_hole":
                d = next((float(x) for x in drill[1:] if not isinstance(x, list) and x != "oval"), 0.0)
            pad = Pad(ref, str(p[1]), net_of(p), fx + dx, fy + dy, float(size[1]), float(size[2]),
                      float(pat[3]) if len(pat) > 3 else 0.0, ls, d)
            b.pads.setdefault((ref, pad.name), []).append(pad)

    # ---- tracks, arcs, vias
    for s in findall(root, "segment"):
        a, e = find(s, "start"), find(s, "end")
        b.tracks.append(Track(net_of(s), str(val(s, "layer")), float(a[1]), float(a[2]), float(e[1]), float(e[2]),
                              _f(s, "width")))
    for s in findall(root, "arc"):
        pts = _arc_points(*[(float(find(s, k)[1]), float(find(s, k)[2])) for k in ("start", "mid", "end")])
        for p, q in zip(pts, pts[1:]):
            b.tracks.append(Track(net_of(s), str(val(s, "layer")), p[0], p[1], q[0], q[1], _f(s, "width")))
    for v in findall(root, "via"):
        at, ls = find(v, "at"), [str(x) for x in find(v, "layers")[1:]]
        b.vias.append(Via(net_of(v), float(at[1]), float(at[2]), _f(v, "size"), _f(v, "drill"), (ls[0], ls[-1])))

    # ---- filled pours
    for zn in findall(root, "zone"):
        name = val(zn, "net_name")
        net = str(name) if name is not None else net_of(zn)
        if not net:
            continue
        for fpoly in findall(zn, "filled_polygon"):
            pts = [(float(p[1]), float(p[2])) for p in findall(find(fpoly, "pts"), "xy")]
            if len(pts) >= 3:
                b.fills.append(Fill(net, str(val(fpoly, "layer")), pts))
    return b
