"""PyPEEC: a second solver for a loop, to check FastHenry's answer by another method.

PyPEEC (https://github.com/otvam/pypeec, Thomas Guillod, Dartmouth College; MPL-2.0) solves the same
quasi-magnetostatic problem as FastHenry, on a grid of voxels instead of filaments. It is not shipped
with kicad-physics: install it beside it (`pip install pypeec`; the solver itself needs only
`pip install --no-deps pypeec scilogger scisave joblib`).

The two solvers share nothing but the board: FastHenry gets the copper as bars and a grid of filaments
over the pours, PyPEEC gets every voxel whose centre lies in the copper. Where they agree, neither the
model nor the solver is likely to be wrong.

The voxels:
- each copper layer is as many voxels thick as its copper (at least one), and its resistivity is scaled
  so that its sheet resistance is the copper's;
- a via or a plated hole is a column of voxels inside its hole, through the layers between;
- a part is a bar of voxels from pad centre to pad centre, two voxels above the pads (below them on
  the bottom side), joined to each pad by a post: it touches nothing on its way. The port's two posts
  are the solver's terminals, so the loop is opened between the pad centres, as in FastHenry;
- voxels of two different nets that would share a face are taken apart: those of the second net are
  left empty there, and the result counts them in a note;
- only the copper joined to the port is kept.
"""
import math

import numpy as np
import shapely

RHO_CU = 1 / 5.8e7      # ohm m, as FastHenry's sigma
VOXEL = 0.1             # mm across, by default


class PeecError(Exception):
    pass


def version():
    """PyPEEC's version, or None when it is not installed."""
    try:
        import pypeec
    except ImportError:
        return None
    return pypeec.__version__


def _items_near(lc, area):
    """The tracks, pads and vias of a LayerCopper that reach into `area`, as shapes."""
    keep = shapely.dwithin(lc.skel, area, lc.r + 1e-6) if len(lc.skel) else np.zeros(0, bool)
    return [s.buffer(r, quad_segs=8) if r > 0 else s for s, r, k in zip(lc.skel, lc.r, keep) if k]


class Grid:
    """The voxels of a loop: `owner[ix, iy, iz]` is the index of what fills the voxel, -1 for nothing."""

    def __init__(self, board, region, dx, layers, dz):
        x0, y0, x1, y1 = region.bounds
        self.dx, self.dz = dx, dz
        # voxel centres at a quarter of a voxel off the board's round numbers: a track edge or a pad edge
        # drawn on a grid of half a voxel then never falls on a centre, where rounding would take a whole
        # row of voxels off one side of it (a 0.3 mm track five voxels of 0.05 mm wide, not six)
        self.x0, self.y0 = (math.floor(x0 / dx) - 0.25) * dx, (math.floor(y0 / dx) - 0.25) * dx
        self.nx, self.ny = max(1, math.ceil((x1 - self.x0) / dx)), max(1, math.ceil((y1 - self.y0) / dx))
        self.xs = self.x0 + (np.arange(self.nx) + 0.5) * dx
        self.ys = self.y0 + (np.arange(self.ny) + 0.5) * dx
        top = max(board.z[la] + board.t[la] / 2 for la in layers)
        self.rows = {}                                # layer -> (first row, rows), counted down from the top
        for la in layers:
            k = max(1, round(board.t[la] / dz))
            self.rows[la] = (2 + round((top - (board.z[la] + board.t[la] / 2)) / dz), k)
        self.nz = max(a + k for a, k in self.rows.values()) + 2
        self.top = top
        self.owner = -np.ones((self.nx, self.ny, self.nz), dtype=np.int32)
        self.gx, self.gy = np.meshgrid(self.xs, self.ys, indexing="ij")

    def cell(self, x, y):
        return (min(self.nx - 1, max(0, int((x - self.x0) // self.dx))),
                min(self.ny - 1, max(0, int((y - self.y0) // self.dx))))

    def inside(self, shape):
        """[nx, ny] mask of the voxel centres inside `shape`."""
        if shape.is_empty:
            return np.zeros((self.nx, self.ny), bool)
        return shapely.contains_xy(shape, self.gx, self.gy)


def voxelize(board, copper, nets, pads, region, dx=VOXEL, reach=None):
    """The voxels of one loop: `pads` is [(pad in, pad out)] per step with the port first, `region` the
    area (a shapely polygon or a box) the pours are taken from, as FastHenry meshes them, and `reach` the
    area whose tracks, pads and vias are taken whole (`region` unless given). Returns (Grid, owner names,
    terminals, notes)."""
    region = region if hasattr(region, "geom_type") else shapely.box(*region)
    near = region if reach is None else shapely.union(region, shapely.box(*reach))
    used = {p.layers[0] for pr in pads for p in pr}
    for la in board.copper:
        if any(copper.layer(net, la).items or copper.layer(net, la).fills for net in nets):
            if any(not g.is_empty for g in [region.intersection(copper.layer(net, la).union()) for net in nets]) or \
                    any(_items_near(copper.layer(net, la), near) for net in nets):
                used.add(la)
    order = [la for la in board.copper if la in used]
    layers = board.copper[board.copper.index(order[0]):board.copper.index(order[-1]) + 1]
    dz = min(board.t[la] for la in layers)
    # pours are cut at the region's edge; a track, pad or via that reaches into it is taken whole, so a
    # track along the edge keeps its width, and the grid grows to hold it
    items = {(net, la): _items_near(copper.layer(net, la), near) for net in nets for la in layers}
    whole = [s for v in items.values() for s in v]
    reach = shapely.union_all([near] + whole).bounds
    g = Grid(board, shapely.box(*reach), dx, layers, dz)
    g.reach = reach
    names, notes, apart = [], [], 0

    def own(name):
        names.append(name)
        return len(names) - 1

    # ---- the copper of each layer, a net at a time
    gap = []
    for la in layers:
        a, k = g.rows[la]
        if gap and a - gap[-1] < 1:
            raise PeecError(f"{la} lies too close to the layer above it for voxels {dz * 1000:.0f} um high")
        gap.append(a + k)
        plane = -np.ones((g.nx, g.ny), dtype=np.int32)
        for net in nets:
            lc = copper.layer(net, la)
            shape = shapely.unary_union([lc.union().intersection(region)] + items[(net, la)])
            mask = g.inside(shape) & (plane < 0)
            if mask.any():
                plane[mask] = own(f"{la}|{net}")
        apart += _part_nets(plane, names)
        g.owner[:, :, a:a + k] = plane[:, :, None]

    # ---- vias and plated holes: a column of voxels inside the hole, through the layers between
    holes = [(v.x, v.y, v.drill, v.net, v.layers) for v in board.vias if v.net in nets]
    holes += [(p.x, p.y, p.drill, p.net, (p.layers[0], p.layers[-1])) for p in board.all_pads()
              if p.drill and p.net in nets]
    via = {}
    for x, y, drill, net, (la, lb) in holes:
        inside = g.x0 <= x <= g.x0 + g.nx * dx and g.y0 <= y <= g.y0 + g.ny * dx
        if not inside or la not in g.rows or lb not in g.rows:
            continue
        mask = g.inside(shapely.Point(x, y).buffer(drill / 2, quad_segs=8))
        if not mask.any():
            mask[g.cell(x, y)] = True
        first, last = sorted((g.rows[la][0], g.rows[lb][0] + g.rows[lb][1]))
        if net not in via:
            via[net] = own(f"via|{net}")
        col = g.owner[:, :, first:last]
        col[mask] = via[net]

    # ---- parts: bars two voxels out from their pads, with a post down to each pad
    terminals = None
    part = own("part")
    for step, (pa, pc) in enumerate(pads):
        out = board.copper.index(pa.layers[0]) >= len(board.copper) / 2         # bottom side: bars below
        ra, rk = g.rows[pa.layers[0]]
        post, bar = (ra + rk, ra + rk + 1) if out else (ra - 1, ra - 2)
        ca, cc = g.cell(pa.x, pa.y), g.cell(pc.x, pc.y)
        if step == 0:
            src, sink = own("src"), own("sink")
            g.owner[ca[0], ca[1], post], g.owner[cc[0], cc[1], post] = src, sink
            terminals = (src, sink)
            continue
        w = max(0.2, min(pa.w, pa.h, pc.w, pc.h))
        line = shapely.LineString([(pa.x, pa.y), (pc.x, pc.y)]) if (pa.x, pa.y) != (pc.x, pc.y) else shapely.Point(pa.x, pa.y)
        mask = g.inside(line.buffer(w / 2, cap_style="flat" if line.geom_type == "LineString" else "round"))
        mask[ca] = mask[cc] = True
        g.owner[:, :, bar][mask] = part
        g.owner[ca[0], ca[1], post] = g.owner[cc[0], cc[1], post] = part
    if apart:
        notes.append(f"{apart} voxel(s) of copper next to copper of another net were left empty, to keep the "
                     f"nets apart on a {dx:g} mm grid")
    return g, names, terminals, notes


def _part_nets(plane, names):
    """Empty the voxels of a net that share a face with a voxel of an earlier net. Returns how many."""
    n = 0
    for axis in (0, 1):
        a = plane.take(range(plane.shape[axis] - 1), axis=axis)
        b = plane.take(range(1, plane.shape[axis]), axis=axis)
        clash = (a >= 0) & (b >= 0) & (a != b)
        if not clash.any():
            continue
        later = np.where(a > b, a, b)
        for i in zip(*np.nonzero(clash)):
            j = list(i)
            j[axis] += 1
            for idx in (tuple(i), tuple(j)):
                if plane[idx] == later[i] and plane[idx] >= 0:
                    plane[idx] = -1
                    n += 1
    return n


def connected(g, terminals):
    """Keep only the voxels joined to the port's first terminal. Returns False, and keeps all, when the
    second terminal is not joined to it."""
    from scipy import ndimage
    lab, _ = ndimage.label(g.owner >= 0)
    src = np.argwhere(g.owner == terminals[0])[0]
    sink = np.argwhere(g.owner == terminals[1])[0]
    if lab[tuple(src)] != lab[tuple(sink)]:
        return False
    g.owner[lab != lab[tuple(src)]] = -1
    return True


def _covers(a, b):
    return a[0] <= b[0] + 1e-6 and a[1] <= b[1] + 1e-6 and a[2] >= b[2] - 1e-6 and a[3] >= b[3] - 1e-6


def model(board, copper, nets, pads, box, dx=VOXEL):
    """The voxels of a loop, joined round the loop. The pours are taken from `box` (x0, y0, x1, y1), the
    box FastHenry meshes them in, and the tracks, pads and vias that reach into it whole. Where the voxels
    do not join the port round the loop, the tracks are followed out of the box, as far as they go (FastHenry
    has every track of the loop's nets); then, if that is not enough, the pours' box is widened too.
    Returns (Grid, owner names, terminals, notes). Raises PeecError."""
    shapes = [copper.layer(net, la).union() for net in nets for la in board.copper]
    shapes += [s for net in nets for la in board.copper for s in copper.layer(net, la).skel]
    whole = shapely.unary_union([s for s in shapes if not s.is_empty]).bounds
    pours, reach = tuple(box), tuple(box)
    step = max(1.0, 0.25 * max(box[2] - box[0], box[3] - box[1]))
    grown = False
    while True:
        g, names, terminals, notes = voxelize(board, copper, nets, pads, pours, dx, reach)
        if connected(g, terminals):
            break
        if _covers(pours, whole):
            raise PeecError(f"the voxels do not join the loop's port round the loop on a {dx:g} mm grid: a neck of "
                            f"copper is narrower than a voxel, or two nets were taken apart where they come close. "
                            f"Try a smaller voxel_mm")
        if not _covers(reach, g.reach):
            reach = g.reach                           # first, the tracks that reach out, as far as they go
        else:
            x0, y0, x1, y1 = pours                    # then a wider box of pours
            pours = (x0 - step, y0 - step, x1 + step, y1 + step)
            reach = tuple(min(a, b) if k < 2 else max(a, b) for k, (a, b) in enumerate(zip(reach, pours)))
            step *= 1.5
            grown = True
    if grown:
        notes.append(f"the pours were taken from {pours[2] - pours[0]:.1f} x {pours[3] - pours[1]:.1f} mm, wider than "
                     f"FastHenry's box, because the voxels did not join the loop in it")
    return g, names, terminals, notes


TOLERANCE = {
    "parallel_sweep": {"n_jobs": 0, "n_threads": None},
    "integral_simplify": 20.0,
    "biot_savart": "face",
    "dense_options": {"method": "fft", "split": True,
                      "fft_options": {"library": "SciPy", "scipy_worker": -1, "fftw_thread": -1, "fftw_cache": True,
                                      "fftw_timeout": 100.0, "fftw_byte_align": 16}},
    "factorization_options": {"schur": True, "library": "SuperLU",
                              "pyamg_options": {"tol": 1e-6, "solver": "root", "krylov": None},
                              "pardiso_options": {"thread_pardiso": -1, "thread_mkl": -1}},
    "solver_options": {
        "coupling": "direct",
        "status_options": {"ignore_status": False, "ignore_res": True, "rel_tol": 1e-3, "abs_tol": 1e-9},
        "power_options": {"stop": True, "n_min": 4, "n_cmp": 3, "rel_tol": 1e-4, "abs_tol": 1e-10},
        "direct_options": {"solver": "gmres", "rel_tol": 1e-6, "abs_tol": 1e-12, "n_inner": 20, "n_outer": 20},
        "segregated_options": {
            "rel_tol": 1e-6, "abs_tol": 1e-12, "relax_electric": 1.0, "relax_magnetic": 1.0, "n_min": 2, "n_max": 20,
            "iter_electric_options": {"solver": "gmres", "rel_tol": 1e-6, "abs_tol": 1e-12, "n_inner": 20, "n_outer": 20},
            "iter_magnetic_options": {"solver": "gmres", "rel_tol": 1e-6, "abs_tol": 1e-12, "n_inner": 20,
                                      "n_outer": 20}}},
    "condition_options": {"check": True, "tolerance_electric": 1e15, "tolerance_magnetic": 1e15,
                          "norm_options": {"t_accuracy": 2, "n_iter_max": 25}},
}


def solve(board, g, names, terminals, freq):
    """Solve the voxels with PyPEEC at `freq`. Returns (R in ohm, L in H, voxels)."""
    import logging
    try:
        import pypeec
    except ImportError:
        raise PeecError("PyPEEC is not installed: `pip install pypeec`") from None
    logging.getLogger("pypeec").setLevel(logging.WARNING)
    flat = g.owner.ravel(order="F")                   # PyPEEC counts x fastest, then y, then z
    domains = {}
    for k, name in enumerate(names):
        idx = np.flatnonzero(flat == k)
        if len(idx):
            domains[f"d{k}"] = [int(i) for i in idx]
    mm = 1e-3
    geometry = {
        "mesh_type": "voxel",
        "data_voxelize": {"param": {"n": [g.nx, g.ny, g.nz], "d": [g.dx * mm, g.dx * mm, g.dz * mm],
                                    "c": [(g.x0 + g.nx * g.dx / 2) * mm, (g.y0 + g.ny * g.dx / 2) * mm, 0.0]},
                          "domain_index": domains},
        "data_point": {"check_cloud": False, "filter_cloud": False, "pts_cloud": []},
        "data_resampling": {"use_reduce": False, "use_resample": False, "resampling_factor": [1, 1, 1]},
        "data_conflict": {"resolve_rules": False, "resolve_random": False, "conflict_rules": []},
        "data_integrity": {"check_integrity": False, "domain_connected": {}, "domain_adjacent": {}},
    }
    material_def, material_val = {}, {}
    for k, name in enumerate(names):
        if f"d{k}" not in domains:
            continue
        rho = RHO_CU
        layer = name.split("|")[0]
        if layer in g.rows:                           # the layer's sheet resistance, whatever its voxels' height
            rho = RHO_CU * g.rows[layer][1] * g.dz / board.t[layer]
        material_def[f"m{k}"] = {"domain_list": [f"d{k}"], "material_type": "electric",
                                 "orientation_type": "isotropic", "var_type": "lumped"}
        material_val[f"m{k}"] = {"rho_re": rho, "rho_im": 0.0}
    src, sink = (f"d{k}" for k in terminals)
    problem = {
        "material_def": material_def,
        "source_def": {"src": {"domain_list": [src], "source_type": "current", "var_type": "lumped"},
                       "sink": {"domain_list": [sink], "source_type": "voltage", "var_type": "lumped"}},
        "sweep_solver": {"ac": {"init": None, "param": {
            "freq": float(freq), "material_val": material_val,
            "source_val": {"src": {"I_re": 1.0, "I_im": 0.0, "Y_re": 0.0, "Y_im": 0.0},
                           "sink": {"V_re": 0.0, "V_im": 0.0, "Z_re": 0.0, "Z_im": 0.0}}}}},
    }
    try:
        voxels = pypeec.run_mesher_data(geometry)
        out = pypeec.run_solver_data(voxels, problem, TOLERANCE)
    except Exception as e:                            # PyPEEC raises plain exceptions
        raise PeecError(f"PyPEEC failed: {e}") from None
    sweep = out["data_sweep"]["ac"]
    if not out["status"]:
        raise PeecError("PyPEEC did not converge")
    v = sweep["source_values"]["src"]
    z = complex(v["V"]) / complex(v["I"])
    return z.real, z.imag / (2 * math.pi * freq), int((g.owner >= 0).sum())
