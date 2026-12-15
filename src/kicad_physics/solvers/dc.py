"""A DC solve of a conductor network: every bar is a resistor, and Kirchhoff does the rest.

The network (network.py) already holds a net's copper as nodes and bars. Here each bar gets the
resistance of its copper, the pads where current enters are tied to one bus (the supply) and the pads
of each load to a bus of its own that draws the load's current, and the node voltages are solved.
Everything else follows from the voltages: the drop at each load, the current and current density in
every bar, the current in every via, and how a terminal's current divides between its pads.
"""
import math
from dataclasses import dataclass, field

import numpy as np

SIGMA_20 = 5.8e4        # S/mm: annealed copper at 20 C (1.724e-8 ohm m)
ALPHA = 0.00393         # per K: how fast copper's resistivity rises with temperature
TIE = 1e7               # S: the bus that ties a terminal's pads together (0.1 micro-ohm each)


class Open(Exception):
    """No copper path from the supply to a load. `load` is the index of the first load cut off."""

    def __init__(self, load):
        super().__init__(f"no copper path from the supply to load {load}")
        self.load = load


def sigma(temp_c):
    """Copper's conductivity in S/mm at a temperature in C."""
    return SIGMA_20 / (1 + ALPHA * (temp_c - 20.0))


def barrel_area(hole, plating):
    """Copper cross-section of a plated hole in mm2: a wall `plating` thick around a finished hole `hole`
    across."""
    return math.pi * (hole + plating) * plating


@dataclass
class Solution:
    current: float                  # A, all loads together
    drops: list                     # V from the supply bus to each load's bus
    drop: np.ndarray                # V below the supply at each network node (nan off the solved copper)
    bar: np.ndarray                 # index into the network's segs of each solved bar
    i: np.ndarray                   # A through each solved bar, from its first node to its second
    area: np.ndarray                # mm2 of each solved bar
    length: np.ndarray              # mm of each solved bar
    loss: np.ndarray                # W in each solved bar
    is_via: np.ndarray              # the bar runs between layers
    supply: list = field(default_factory=list)      # [(node, A entering the copper there)]
    loads: list = field(default_factory=list)       # per load, [(node, A leaving the copper there)]

    @property
    def density(self):
        """A/mm2 in each solved bar."""
        return np.abs(self.i) / self.area


def solve(net, sources, draws, z, temp_c=25.0, plating=0.020):
    """Solve network `net` with the supply at the nodes `sources` and, for each (nodes, amps) of `draws`,
    `amps` leaving at those nodes. `z` maps a layer name to its height in mm. Raises Open if a load has
    no copper path to the supply."""
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components
    from scipy.sparse.linalg import spsolve

    n = len(net.keys)
    parent = np.arange(n)

    def root(a):
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a
    for a, b in net.equiv:
        parent[root(a)] = root(b)
    rep = np.array([root(a) for a in range(n)], dtype=int)

    segs = net.segs
    a = np.array([s[0] for s in segs], dtype=int)
    b = np.array([s[1] for s in segs], dtype=int)
    w = np.array([s[2] for s in segs], dtype=float)
    h = np.array([s[3] for s in segs], dtype=float)
    xy = np.array([(k[2], k[3]) for k in net.keys], dtype=float).reshape(-1, 2)
    zz = np.array([z[k[1]] for k in net.keys], dtype=float)
    layer = np.array([k[1] for k in net.keys], dtype=object)
    is_via = layer[a] != layer[b] if len(segs) else np.zeros(0, dtype=bool)
    length = np.where(is_via, np.abs(zz[a] - zz[b]), np.hypot(*(xy[a] - xy[b]).T)) if len(segs) else np.zeros(0)
    area = w * h
    if is_via.any():                                 # the network carries a hole as a square bar of side 0.886 d
        area[is_via] = [barrel_area(side / 0.886, plating) for side in w[is_via]]
    for s, mm in getattr(net, "span", {}).items():   # the part of a bar that is not under a pad
        length[s] = mm
    keep = (rep[a] != rep[b]) & (length > 0)
    idx = np.nonzero(keep)[0]
    ra, rb = rep[a[idx]], rep[b[idx]]
    sig = sigma(temp_c)
    g = sig * area[idx] / length[idx]

    # ---- the buses: node n is the supply, node n + 1 + k is load k
    sources = list(dict.fromkeys(sources))
    draws = [(list(dict.fromkeys(nodes)), float(amps)) for nodes, amps in draws]
    ties = [(n, rep[s]) for s in sources] + [(n + 1 + k, rep[s]) for k, (nodes, _) in enumerate(draws) for s in nodes]
    size = n + 1 + len(draws)
    ea = np.concatenate([ra, [t[0] for t in ties]]).astype(int)
    eb = np.concatenate([rb, [t[1] for t in ties]]).astype(int)
    eg = np.concatenate([g, np.full(len(ties), TIE)])
    _, comp = connected_components(coo_matrix((np.ones(len(ea)), (ea, eb)), shape=(size, size)), directed=False)
    for k in range(len(draws)):
        if comp[n + 1 + k] != comp[n]:
            raise Open(k)
    live = np.nonzero(comp == comp[n])[0]
    live = live[live != n]                           # the supply bus is the reference, at 0 V
    col = -np.ones(size, dtype=int)
    col[live] = np.arange(len(live))
    on = comp[ea] == comp[n]
    ia, ib, ig = col[ea[on]], col[eb[on]], eg[on]
    rows = np.concatenate([ia, ib, ia, ib])
    cols = np.concatenate([ia, ib, ib, ia])
    vals = np.concatenate([ig, ig, -ig, -ig])
    ok = (rows >= 0) & (cols >= 0)                   # rows and columns of the reference drop out
    lap = coo_matrix((vals[ok], (rows[ok], cols[ok])), shape=(len(live), len(live))).tocsc()
    rhs = np.zeros(len(live))
    for k, (_, amps) in enumerate(draws):
        rhs[col[n + 1 + k]] = amps
    d = np.full(size, np.nan)                        # volts below the supply bus
    d[live] = spsolve(lap, rhs)
    d[n] = 0.0

    solved = np.isfinite(d[ra]) & np.isfinite(d[rb])
    bar = idx[solved]
    cur = g[solved] * (d[rb[solved]] - d[ra[solved]])
    return Solution(current=sum(amps for _, amps in draws), drops=[float(d[n + 1 + k]) for k in range(len(draws))],
                    drop=d[rep], bar=bar, i=cur, area=area[bar], length=length[bar], loss=cur ** 2 / g[solved],
                    is_via=is_via[bar],
                    supply=[(s, float(TIE * (d[rep[s]] - d[n]))) for s in sources],
                    loads=[[(s, float(TIE * (d[n + 1 + k] - d[rep[s]]))) for s in nodes]
                           for k, (nodes, _) in enumerate(draws)])
