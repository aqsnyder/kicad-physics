"""The impedance of a track from its cross-section: a field solve in two dimensions.

A track and the plane next to it are a transmission line. Its characteristic impedance follows from two
capacitances per length: the one it has with the board's dielectrics in place, C, and the one it would have
with every dielectric replaced by air, Ca. Then Z = 1 / (c sqrt(C Ca)) and the wave travels as in a medium
of permittivity C / Ca. Each capacitance is the electrostatic energy of the cross-section with the track at
one volt, found by solving Laplace's equation on a grid that is fine at the track and grows away from it.

The energy on a grid is always a little too high, by an amount that falls steadily as the grid is refined
(the field is singular at the track's corners). So the section is solved on three grids, each twice as fine
as the last, and the three answers are carried to the limit. On striplines, where an exact answer exists,
that lands within 0.1 % for a single track and for a pair; on a microstrip it is within 0.3 % of Hammerstad
and Jensen's fit. An open side is closed by a grounded box far enough away not to matter (REACH).
"""
import functools
import math
from dataclasses import dataclass, replace

import numpy as np
from scipy import sparse
from scipy.sparse.linalg import spsolve

ETA0 = 376.730313668        # ohm: 1 / (eps0 c)
C0 = 299.792458             # mm/ns
GRIDS = (8, 16, 32)         # cells across the smallest dimension, on the three grids
GROW = 1.1                  # each cell this much larger than the last, going away from the track
REACH = (8.0, 40.0)         # the box's walls, in plane distances from the track: between planes, and open


class LineError(Exception):
    pass


@dataclass(frozen=True)
class Section:
    """A track's cross-section. The track is `w` wide and `t` thick and stands on the `base` side, in the
    first layer of the `cover` side. A pair is two such tracks with `gap` between them.
    `base` and `cover` are the dielectrics going away from the track, ((mm thick, permittivity), ...): a
    side that ends at a plane lists just those; a side that ends in open air ends with (None, 1.0).
    `side`: grounded copper on the track's own layer, a pour, starts this far from the track's edge (a
    pair's outer edges) on both sides. `coat`: (mm thick, permittivity) of the solder mask that follows the
    surface of an outer layer, over the laminate and over the copper."""
    w: float
    t: float
    base: tuple
    cover: tuple
    gap: float | None = None
    side: float | None = None
    coat: tuple | None = None

    def planes(self):
        return [side[-1][0] is not None for side in (self.base, self.cover)]

    def depths(self):
        return [sum(th for th, _ in side if th is not None) for side in (self.base, self.cover)]


def _axis(marks, fine, lo, hi, grow=GROW):
    """Grid lines: every mark on a line, `fine` apart between the first and the last mark, and growing by
    `grow` a step from there out to lo and hi."""
    marks = sorted(set(round(m, 9) for m in marks))
    xs = [marks[0]]
    for a, b in zip(marks, marks[1:]):
        n = max(1, math.ceil((b - a) / fine - 1e-9))
        xs += [a + (b - a) * k / n for k in range(1, n + 1)]

    def tail(start, end, sign):
        out, d, x = [], fine, start
        while (end - x) * sign > 1e-9:
            d *= grow
            x += sign * d
            if (end - x) * sign < 0.5 * d:
                x = end
            out.append(x)
        return out
    return np.array(tail(xs[0], lo, -1)[::-1] + xs + tail(xs[-1], hi, +1))


def _energy(xs, ys, er, fixed):
    """Twice the field energy over eps0, which is C V2 / eps0, for the potentials `fixed` (nan where free)
    on the grid xs by ys; er is the permittivity of each cell, [row, column]."""
    nx, ny = len(xs), len(ys)
    dx, dy = np.diff(xs), np.diff(ys)
    idx = np.arange(nx * ny).reshape(ny, nx)
    across = np.zeros((ny, nx - 1))                 # links along x: half a cell above and half a cell below
    across[:-1, :] += er * dy[:, None] / 2
    across[1:, :] += er * dy[:, None] / 2
    across /= dx[None, :]
    up = np.zeros((ny - 1, nx))                     # links along y: half a cell on each side
    up[:, :-1] += er * dx[None, :] / 2
    up[:, 1:] += er * dx[None, :] / 2
    up /= dy[:, None]
    i = np.concatenate([idx[:, :-1].ravel(), idx[:-1, :].ravel()])
    j = np.concatenate([idx[:, 1:].ravel(), idx[1:, :].ravel()])
    g = np.concatenate([across.ravel(), up.ravel()])
    k = sparse.coo_matrix((np.concatenate([g, g, -g, -g]), (np.concatenate([i, j, i, j]),
                                                           np.concatenate([i, j, j, i]))),
                          shape=(nx * ny, nx * ny)).tocsr()
    v = fixed.ravel().copy()
    free = np.isnan(v)
    v[free] = 0.0
    v[free] = spsolve(k[free][:, free].tocsc(), -(k[free][:, ~free] @ v[~free]))
    return float(v @ (k @ v))


def _solve(sec, fine, reach=None):
    """The section on one grid. Returns {mode: (C, Ca)} per track, over eps0: mode "one" for a single track,
    "odd" and "even" for a pair. The section is the same on both sides of its centre line, so only the
    right half is solved: the centre line is left free, or held at zero for a pair's odd mode."""
    span = (0.0, sec.w / 2) if sec.gap is None else (sec.gap / 2, sec.gap / 2 + sec.w)
    depth, closed = sec.depths(), sec.planes()
    far = (reach or REACH[not all(closed)]) * max(max(d for d, c in zip(depth, closed) if c), sec.w)
    lo = -depth[0] - (0 if closed[0] else far)
    hi = depth[1] + (0 if closed[1] else far)
    xm, ym, y = [0.0, *span], [0.0, sec.t], 0.0
    for th, _ in sec.base:
        if th is not None:
            y -= th
            ym.append(y)
    y = 0.0
    for th, _ in sec.cover:
        if th is not None:
            y += th
            ym.append(y)
    pour = None if sec.side is None else span[1] + sec.side
    if pour is not None:
        xm.append(pour)
    coat = sec.coat[0] if sec.coat else 0.0
    if coat:
        ym += [coat, sec.t + coat]
        xm += [x for x in (span[0] - coat, span[1] + coat, (pour or 0.0) - coat) if 0 < x < (pour or math.inf)]
    xs = _axis(xm, fine, 0.0, max(xm) + far)
    ys = _axis(ym, fine, lo, hi)
    xc, yc = (xs[:-1] + xs[1:]) / 2, (ys[:-1] + ys[1:]) / 2
    rows = np.ones(len(yc))
    y = 0.0
    for th, e in sec.base:
        bottom = lo if th is None else y - th
        rows[(yc < y) & (yc > bottom)] = e
        y = bottom
    y = 0.0
    for th, e in sec.cover:
        top = hi if th is None else y + th
        rows[(yc > y) & (yc < top)] = e
        y = top
    er = np.repeat(rows[:, None], len(xc), axis=1)
    if coat:                                        # the mask lies on the laminate and follows the copper up
        raised = (xc > span[0] - coat) & (xc < span[1] + coat)
        if pour is not None:
            raised |= xc > pour - coat
        er[(yc[:, None] > 0) & (yc[:, None] < np.where(raised, sec.t, 0.0)[None, :] + coat)] = sec.coat[1]
    level = (ys >= -1e-9) & (ys <= sec.t + 1e-9)
    track = np.ix_(level, (xs >= span[0] - 1e-9) & (xs <= span[1] + 1e-9))

    def run(er, odd=False):
        fixed = np.full((len(ys), len(xs)), np.nan)
        fixed[0, :] = fixed[-1, :] = fixed[:, -1] = 0.0
        if odd:
            fixed[:, 0] = 0.0
        if pour is not None:
            fixed[np.ix_(level, xs >= pour - 1e-9)] = 0.0
        fixed[track] = 1.0
        return _energy(xs, ys, er, fixed)
    air = np.ones_like(er)
    if sec.gap is None:
        return {"one": (2 * run(er), 2 * run(air))}
    return {"odd": (run(er, True), run(air, True)), "even": (run(er), run(air))}


def _limit(a, b, c):
    """Three answers on grids each twice as fine as the last, carried to the limit (Aitken)."""
    d1, d2 = b - a, c - b
    return c - d2 * d2 / (d2 - d1) if abs(d2 - d1) > 1e-12 * abs(c) else c


@functools.lru_cache(maxsize=4096)
def impedance(sec, reach=None):
    """The line's impedance. A single track: {"Z0", "er_eff", "ps_mm"}. A pair: {"Zdiff", "Zodd", "Zeven",
    "Zcommon", "er_eff" (of the odd mode), "ps_mm"}. Ohms; ps_mm is the delay per millimetre."""
    if sec.w <= 0 or (sec.gap is not None and sec.gap <= 0) or sec.t < 0 or (sec.side is not None and sec.side <= 0):
        raise LineError("a track needs a width above zero, a pair a gap above zero, and a pour a clearance above zero")
    if not any(sec.planes()):
        raise LineError("no plane on either side of the track")
    depth, closed = sec.depths(), sec.planes()
    if closed[1] and depth[1] <= sec.t:
        raise LineError("the track is as thick as the dielectric it lies in")
    if sec.coat and closed[1]:
        raise LineError("solder mask belongs on an outer layer, with open air over it")
    near = min(d - (sec.t if side else 0) for side, (d, c) in enumerate(zip(depth, closed)) if c)
    base = min(x for x in (sec.w, sec.gap or sec.w, sec.side or sec.w, near, 4 * sec.t or sec.w) if x > 0)
    grids = [_solve(sec, base / n, reach) for n in GRIDS]
    z, e = {}, {}
    for mode in grids[0]:
        z[mode] = _limit(*[ETA0 / math.sqrt(g[mode][0] * g[mode][1]) for g in grids])
        e[mode] = _limit(*[g[mode][0] / g[mode][1] for g in grids])
    if sec.gap is None:
        return {"Z0": z["one"], "er_eff": e["one"], "ps_mm": 1e3 * math.sqrt(e["one"]) / C0}
    return {"Zdiff": 2 * z["odd"], "Zodd": z["odd"], "Zeven": z["even"], "Zcommon": z["even"] / 2,
            "er_eff": e["odd"], "ps_mm": 1e3 * math.sqrt(e["odd"]) / C0}


def width_for(sec, target, key, lo=0.03, hi=5.0):
    """The track width (both tracks of a pair) at which the section's `key` (Z0 or Zdiff) is `target`, or
    None when no width between lo and hi gives it. Impedance falls as the track widens, by nearly the same
    amount each time the width doubles, so a few secant steps on the width's logarithm find it."""
    def miss(w):
        return impedance(replace(sec, w=w))[key] - target

    def held(w):
        return min(max(w, lo), hi)
    a = held(sec.w)
    fa = miss(a)
    if abs(fa) < 2e-4 * target:
        return a
    b = held(a * (1 + fa / target) ** 1.5)
    for _ in range(12):
        fb = miss(b)
        if abs(fb) < 2e-4 * target:
            return b
        if (b <= lo and fb < 0) or (b >= hi and fb > 0) or fb == fa:
            return None
        step = (math.log(b) - math.log(a)) / (fb - fa) * fb
        a, fa = b, fb
        b = held(math.exp(math.log(b) - step))
    return None


def blend(a, b):
    """A single track with a pour at one clearance on its left and another on its right, from the two
    sections that have the same clearance on both sides: each side's share of the capacitance is its own,
    so the two are averaged."""
    c = [ETA0 * math.sqrt(r["er_eff"]) / r["Z0"] for r in (a, b)]
    ca = [ETA0 / (r["Z0"] * math.sqrt(r["er_eff"])) for r in (a, b)]
    c, ca = sum(c) / 2, sum(ca) / 2
    return {"Z0": ETA0 / math.sqrt(c * ca), "er_eff": c / ca, "ps_mm": 1e3 * math.sqrt(c / ca) / C0}
