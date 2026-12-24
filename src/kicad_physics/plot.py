"""Drawings for the study records.

Colours: the first three nets take three hues that stay apart for colour-blind readers whichever two sit
side by side (checked as a set; a fourth hue would not pass, so further nets are drawn grey and named in
the legend). Text is never drawn in a net's colour, and pass or fail is said in words beside its mark.
"""
import functools
import math

import shapely
from shapely.geometry import LineString, Point

from .geometry import clean

NET_COLOURS = ["#257de0", "#f47230", "#00b894"]
OTHER_NETS = "#9c9c9c"
INK, INK2, AXIS, SURFACE = "#191919", "#666666", "#c2c2c2", "#ffffff"
GOOD, CRITICAL = "#0aac23", "#dc3c3d"
POUR_ALPHA = 0.32
IDLE = "#e4e4e4"        # copper of the net that the map has no value for
DENSITY = ["#eef4fd", "#c7dcf8", "#8fbaf0", "#4f95e6", "#257de0", "#1a5cab", "#103b70"]     # one hue, light to dark
DROP = ["#fff3ea", "#fdd9bf", "#f9b68a", "#f6935a", "#f47230", "#bb5216", "#77320b"]
BOARD = "#f1f1f1"       # bare board under the copper


def _styled(draw):
    """Draw with matplotlib's built-in style and the font it ships with, whatever the machine's own
    matplotlib settings are, so a study record looks the same wherever it is made."""
    @functools.wraps(draw)
    def wrapper(*args, **kw):
        import matplotlib
        with matplotlib.rc_context():
            matplotlib.rcdefaults()
            matplotlib.rcParams["font.family"] = ["DejaVu Sans"]
            return draw(*args, **kw)
    return wrapper


def _path(geom):
    """A matplotlib Path for a shapely polygon or multipolygon, holes included."""
    from matplotlib.path import Path
    verts, codes = [], []
    polys = [geom] if geom.geom_type == "Polygon" else [g for g in getattr(geom, "geoms", []) if g.geom_type == "Polygon"]
    for poly in polys:
        for ring in [poly.exterior, *poly.interiors]:
            xy = list(ring.coords)
            verts += xy
            codes += [Path.MOVETO] + [Path.LINETO] * (len(xy) - 2) + [Path.CLOSEPOLY]
    return Path(verts, codes) if verts else None


def _draw(ax, geom, **kw):
    from matplotlib.patches import PathPatch
    p = None if geom.is_empty else _path(geom)
    if p is not None:
        ax.add_patch(PathPatch(p, linewidth=0, **kw))


def _solid(lc):
    """The tracks, pads and vias of one net on one layer as one shape."""
    shapes = [s.buffer(r, quad_segs=8) if r > 0 else s for s, r in zip(lc.skel, lc.r)]
    return clean(shapely.unary_union(shapes)) if shapes else Point().buffer(0)


def _panels(n, aspect, head=1.0, foot=0.85, ncol=None):
    """A figure with n equal panels, each `aspect` (height over width) in shape: `ncol` across, or up to
    four across and in rows of even length beyond that. `head` and `foot` are inches, or functions of the
    figure's width in inches. Returns (figure, [axes], inches from the top edge
    -> figure fraction, the left margin as a figure fraction, the number of columns)."""
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.figure import Figure
    nrow = math.ceil(n / ncol) if ncol else math.ceil(n / 4)
    ncol = ncol or math.ceil(n / nrow)
    left, right, gap_w, gap_h, title = 0.75, 0.3, 0.7, 0.8, 0.3
    aw = min(3.9, (14.2 - left - right - (ncol - 1) * gap_w) / ncol)
    ah = min(7.5, max(1.8, aw * aspect))
    width = left + ncol * aw + (ncol - 1) * gap_w + right
    head, foot = (f(width) if callable(f) else f for f in (head, foot))     # what the figure's width leaves room for
    height = head + nrow * (title + ah) + (nrow - 1) * gap_h + foot
    fig = Figure(figsize=(width, height), dpi=150, facecolor=SURFACE)
    FigureCanvasAgg(fig)
    axes = []
    for k in range(n):
        r, c = divmod(k, ncol)
        x = left + c * (aw + gap_w)
        y = height - head - (r + 1) * (title + ah) - r * gap_h
        ax = fig.add_axes([x / width, y / height, aw / width, ah / height])
        ax.set_anchor("NW")
        axes.append(ax)
    return fig, axes, lambda inches: 1 - inches / height, left / width, ncol


def _frame(ax, title, ylabel=False):
    ax.set_title(title, fontsize=10, color=INK, loc="left", pad=5)
    ax.set_aspect("equal")
    ax.tick_params(colors=INK2, labelsize=8, length=3, width=0.6)
    for s in ax.spines.values():
        s.set_color(AXIS)
        s.set_linewidth(0.6)
    if ylabel:
        ax.set_ylabel("mm", fontsize=8, color=INK2)


def _em(size):
    """About the width of a character of DejaVu Sans at `size` points, in inches, erring wide."""
    return 0.55 * size / 72


def _lines(parts, room, size):
    """`parts` joined with wide gaps into as few lines as fit `room` inches at `size` points."""
    per, out, cur = room / _em(size), [], ""
    for part in parts:
        nxt = f"{cur}     {part}" if cur else part
        if cur and len(nxt) > per:
            out.append(cur)
            cur = part
        else:
            cur = nxt
    return out + [cur]


def _legend_cols(keys, room, size=8.5, most=4):
    """How many columns of `keys` fit across `room` inches."""
    longest = max(len(k.get_label()) for k in keys) * _em(size) + 0.55     # the handle and the gap after it
    return max(1, min(most, len(keys), int(room // longest)))


@_styled
def loop(board, copper, model, result, path):
    """Draw one solved loop on the board, a panel per copper layer, and save it as a PNG. A model of two
    loops (a coupling) is drawn with each loop's own nets in a hue of their own and the nets they share
    in a third."""
    from matplotlib import patheffects
    from matplotlib.lines import Line2D
    from matplotlib.patches import Patch, Rectangle

    x0, y0, x1, y1 = model.region
    pad = 0.06 * max(x1 - x0, y1 - y0)
    boxes = model.boxes or [model.region]
    box = shapely.union_all([shapely.box(*b) for b in boxes])
    view = shapely.box(x0 - pad, y0 - pad, x1 + pad, y1 + pad)
    pair = len(model.ports) > 1
    if pair:                                      # two loops: a hue for each loop's own nets, a third for both
        cut = model.ports[1]
        sets = [{p.net for pr in model.pads[:cut] for p in pr}, {p.net for pr in model.pads[cut:] for p in pr}]
        colour = {net: NET_COLOURS[2] if net in sets[0] and net in sets[1] else NET_COLOURS[0 if net in sets[0] else 1]
                  for net in model.nets}
    else:
        colour = {net: NET_COLOURS[i] if i < len(NET_COLOURS) else OTHER_NETS for i, net in enumerate(model.nets)}

    # ---- what there is to draw on each layer: the pours as meshed (inside the box), and the rest
    layers = []
    for layer in board.copper:
        drawn, carries = [], any(layer in p.layers and not p.drill for pr in model.pads for p in pr)
        for net in model.nets:
            lc = copper.layer(net, layer)
            pour = lc.union().intersection(box)
            solid = _solid(lc).intersection(view)
            carries = carries or not pour.is_empty or any(
                view.intersects(LineString([(t.x1, t.y1), (t.x2, t.y2)])) for t in lc.tracks)
            if not pour.is_empty or not solid.is_empty:
                drawn.append((net, pour, solid, [v for v in lc.vias if view.contains(Point(v.x, v.y))]))
        if drawn and carries:                         # a layer with only via barrels through it is left out
            layers.append((layer, drawn))

    # ---- the result over the panels and the legend under them, first, so the figure can make room
    if pair:
        parts = [f"M = {result['M_nH']:g} nH at {result['freq_Hz'] / 1e6:g} MHz"]
        if result.get("k") is not None:
            parts.append(f"k = {result['k']:g}")
        parts.append(f"shared R = {result['shared_mOhm']:g} mΩ")
        at = result.get("switching", {}).get("victim_mV")
        if at is not None:
            parts.append(f"{at:g} mV at the victim")
        units = (("max_nH", "nH"), ("max_mV", "mV"))
    else:
        parts = [f"L = {result['L_nH']:.1f} nH at {result['freq_Hz'] / 1e6:g} MHz", f"R = {result['R_mOhm']:.0f} mΩ"]
        shoot = result.get("switching", {}).get("overshoot_V")
        if shoot is not None:
            parts.append(f"overshoot {shoot:.1f} V")
        units = (("max_nH", "nH"), ("max_overshoot_V", "V"))
    limits = [f"{float(result[k]):g} {unit}" for k, unit in units if result.get(k) is not None]
    parts.append("limit " + ", ".join(limits) if limits else "no limit set")
    badge = "✓ within limit" if result["status"] == "ok" else "✗ over limit"

    if pair:
        keys = []
        for hue, label, nets in ((NET_COLOURS[0], f"from {result['from']}", sets[0] - sets[1]),
                                 (NET_COLOURS[1], f"to {result['to']}", sets[1] - sets[0]),
                                 (NET_COLOURS[2], "in both", sets[0] & sets[1])):
            if nets:
                keys.append(Patch(facecolor=hue, label=f"{label}: " + ", ".join(sorted(nets))))
    else:
        keys = [Patch(facecolor=colour[net], label=net) for net in model.nets[:len(NET_COLOURS)]]
        if len(model.nets) > len(NET_COLOURS):
            keys.append(Patch(facecolor=OTHER_NETS, label="also in the loop: " + ", ".join(model.nets[len(NET_COLOURS):])))
    keys += [Patch(facecolor=INK2, alpha=POUR_ALPHA, label="lighter: poured copper"),
             Line2D([], [], color=INK, linewidth=1.6, marker="o", markersize=4.5, markeredgecolor=SURFACE,
                    label="part, shorted pad to pad in the model"),
             Line2D([], [], color=INK, linewidth=1.6, linestyle=(0, (2, 2)),
                    label="port: closed by its part, opened at its second pad" if pair else "port: the loop is opened here"),
             Line2D([], [], color=INK2, linewidth=1.2, linestyle=(0, (6, 4)), label="pours are meshed inside this box")]

    def lines(width):
        return _lines(parts + ([badge] if limits else []), width - 1.1, 10.5)

    def rows(width):
        return math.ceil(len(keys) / _legend_cols(keys, width - 0.9))

    outline = [pts for pts in board.edge if len(pts) >= 2]
    fig, axes, down, left, ncol = _panels(len(layers) + (1 if outline else 0),
                                           (y1 - y0 + 2 * pad) / (x1 - x0 + 2 * pad),
                                           head=lambda w: 0.72 + 0.28 * len(lines(w)),
                                           foot=lambda w: max(0.85, 0.3 + 0.2 * rows(w)))
    halo = [patheffects.withStroke(linewidth=2.5, foreground=SURFACE)]

    for k, (layer, drawn) in enumerate(layers):
        ax = axes[k]
        for net, pour, solid, vias in drawn:
            _draw(ax, pour, facecolor=colour[net], alpha=POUR_ALPHA)
        for net, pour, solid, vias in drawn:
            _draw(ax, solid, facecolor=colour[net])
            for v in vias:
                _draw(ax, Point(v.x, v.y).buffer(v.drill / 2, quad_segs=6), facecolor=SURFACE)
        for bx0, by0, bx1, by1 in boxes:
            ax.add_patch(Rectangle((bx0, by0), bx1 - bx0, by1 - by0, fill=False, linestyle=(0, (6, 4)), linewidth=1.2,
                                   edgecolor=INK2))
        for step, (pa, pc) in enumerate(model.pads):              # the parts: shorted pad to pad, but the port
            here = layer == pa.layers[0]
            ink = INK if here else AXIS
            ax.plot([pa.x, pc.x], [pa.y, pc.y], color=ink, linewidth=1.6 if here else 1.0,
                    linestyle=(0, (2, 2)) if step in model.ports else "solid", solid_capstyle="round", zorder=5)
            ax.plot([pa.x, pc.x], [pa.y, pc.y], linestyle="none", marker="o", markersize=4.5 if here else 3,
                    markerfacecolor=ink, markeredgecolor=SURFACE, markeredgewidth=0.8, zorder=6)
            if here:
                dx, dy = pc.x - pa.x, pc.y - pa.y
                ln = math.hypot(dx, dy) or 1.0
                off = 0.035 * max(x1 - x0, y1 - y0)
                ax.text((pa.x + pc.x) / 2 - dy / ln * off, (pa.y + pc.y) / 2 + dx / ln * off,
                        f"{pa.ref} (port)" if step in model.ports else pa.ref, fontsize=8.5, color=INK, ha="center",
                        va="center", path_effects=halo, zorder=7)
        ax.set_xlim(x0 - pad, x1 + pad)
        ax.set_ylim(y1 + pad, y0 - pad)                           # y runs down, as in KiCad
        t = board.t.get(layer)
        _frame(ax, f"{layer}" + (f"  ({t * 1000:.0f} µm copper)" if t else ""), ylabel=k % ncol == 0)

    if outline:                                                   # where the loop is on the board
        ax = axes[-1]
        for pts in outline:
            ax.plot([p[0] for p in pts], [p[1] for p in pts], color=INK2, linewidth=0.9)
        for bx0, by0, bx1, by1 in boxes:
            ax.add_patch(Rectangle((bx0, by0), bx1 - bx0, by1 - by0, facecolor=INK, edgecolor=INK, linewidth=1.0,
                                   alpha=0.85))
        xs = [p[0] for pts in outline for p in pts] + [x0, x1]
        ys = [p[1] for pts in outline for p in pts] + [y0, y1]
        m = 0.04 * max(max(xs) - min(xs), max(ys) - min(ys))
        ax.set_xlim(min(xs) - m, max(xs) + m)
        ax.set_ylim(max(ys) + m, min(ys) - m)
        _frame(ax, "Where the loops are on the board" if pair else "Where the loop is on the board")

    # ---- title, result and legend
    width = fig.get_figwidth()
    fig.text(left, down(0.32), result["name"], fontsize=13, color=INK, weight="bold", va="center")
    text = lines(width)
    if limits and text[-1].endswith(badge):
        text[-1] = text[-1][:-len(badge)].rstrip()
    for k, line in enumerate(text):
        sub = fig.text(left, down(0.64 + 0.28 * k), line, fontsize=10.5, color=INK, va="center")
    if limits:
        ok = result["status"] == "ok"
        fig.canvas.draw()
        right = sub.get_window_extent().x1 / fig.bbox.width if text[-1] else left - 0.012
        fig.text(right + 0.012, down(0.64 + 0.28 * (len(text) - 1)), badge, fontsize=10, weight="bold",
                 color=SURFACE, va="center", bbox=dict(boxstyle="round,pad=0.3", facecolor=GOOD if ok else CRITICAL,
                                                       edgecolor="none"))
    fig.legend(handles=keys, loc="lower left", bbox_to_anchor=(left - 0.005, 0.0),
               ncol=_legend_cols(keys, width - 0.9), frameon=False, fontsize=8.5, labelcolor=INK2, handlelength=1.8,
               columnspacing=1.6)
    fig.savefig(path, facecolor=SURFACE)
    return path


@_styled
def board_copper(board, copper, path, split=()):
    """Draw all the copper the reader found, a panel per layer, and save it as a PNG. The nets named in
    `split` are drawn in the fail colour."""
    from matplotlib.patches import Patch

    split = set(split)
    layers = []
    for layer in board.copper:
        pour, solid, bad = [], [], []
        for net in copper.nets() + [""]:
            lc = copper.layer(net, layer)
            if net in split:
                bad += [lc.union(), _solid(lc)]
            else:
                pour.append(lc.union())
                solid.append(_solid(lc))
        layers.append((layer, clean(shapely.unary_union(pour)), clean(shapely.unary_union(solid)),
                       clean(shapely.unary_union(bad)) if bad else None))
    xs = [p[0] for pts in board.edge for p in pts] or [b for _, a, c, _ in layers for g in (a, c) if not g.is_empty
                                                       for b in g.bounds[0::2]]
    ys = [p[1] for pts in board.edge for p in pts] or [b for _, a, c, _ in layers for g in (a, c) if not g.is_empty
                                                       for b in g.bounds[1::2]]
    if not xs:
        return None
    x0, x1, y0, y1 = min(xs), max(xs), min(ys), max(ys)
    pad = 0.03 * max(x1 - x0, y1 - y0)
    fig, axes, down, left, ncol = _panels(len(layers), (y1 - y0 + 2 * pad) / (x1 - x0 + 2 * pad), head=0.7, foot=0.7)
    for k, (layer, pour, solid, bad) in enumerate(layers):
        ax = axes[k]
        _draw(ax, pour, facecolor=NET_COLOURS[0], alpha=POUR_ALPHA)
        _draw(ax, solid, facecolor=NET_COLOURS[0])
        if bad is not None:
            _draw(ax, bad, facecolor=CRITICAL)
        for pts in board.edge:
            ax.plot([p[0] for p in pts], [p[1] for p in pts], color=INK2, linewidth=0.7)
        ax.set_xlim(x0 - pad, x1 + pad)
        ax.set_ylim(y1 + pad, y0 - pad)
        _frame(ax, layer, ylabel=k % ncol == 0)
    fig.text(left, down(0.32), f"The copper as read from {board.path.name}", fontsize=13, color=INK, weight="bold",
             va="center")
    keys = [Patch(facecolor=NET_COLOURS[0], label="tracks, pads and vias"),
            Patch(facecolor=NET_COLOURS[0], alpha=POUR_ALPHA, label="poured copper")]
    if split:
        keys.append(Patch(facecolor=CRITICAL, label="✗ a net the reader sees in more than one piece"))
    fig.legend(handles=keys, loc="lower left", bbox_to_anchor=(left - 0.005, 0.0), ncol=len(keys), frameon=False,
               fontsize=8.5, labelcolor=INK2)
    fig.savefig(path, facecolor=SURFACE)
    return path


def _nice(v):
    """The next round number at or above v, for the top of a colour scale."""
    if v <= 0:
        return 1.0
    e = 10 ** math.floor(math.log10(v))
    return next(m * e for m in (1, 1.2, 1.5, 2, 2.5, 3, 4, 5, 6, 8, 10) if m * e >= v * 0.999)


@_styled
def rail(board, copper, sv, result, path):
    """Draw one solved rail: the current density in its copper (top row) and the voltage drop from the
    supply (bottom row), a column per layer that carries the current, and save it as a PNG."""
    import numpy as np
    from matplotlib import patheffects
    from matplotlib.cm import ScalarMappable
    from matplotlib.colors import LinearSegmentedColormap, Normalize
    from matplotlib.lines import Line2D
    from matplotlib.patches import Circle, Patch, PathPatch, Rectangle

    from .checks.rail import flat
    from .geometry import pad_skel

    n, s, net, mesh = sv.network, sv.solution, sv.net, sv.network.mesh
    count = len(n.keys)
    xy = np.array([(k[2], k[3]) for k in n.keys], dtype=float).reshape(-1, 2)
    on = np.array([k[1] for k in n.keys], dtype=object)
    a, b, along_x, amps, area, length = flat(n, s)

    # ---- the current density at each node: what its bars carry over the copper they stand for
    j = np.zeros((count, 2))
    for k, sel in enumerate((along_x, ~along_x)):
        flow = sum(np.bincount(e[sel], amps[sel] * length[sel], count) for e in (a, b))
        cu = sum(np.bincount(e[sel], area[sel] * length[sel], count) for e in (a, b))
        j[:, k] = np.divide(flow, cu, out=np.zeros(count), where=cu > 0)
    dens = np.hypot(j[:, 0], j[:, 1])
    drop = s.drop * 1e3
    live = np.isfinite(drop)
    top_j = _nice(result.get("peak_A_mm2") or float(dens[live].max() if live.any() else 1.0))
    top_v = _nice(float(np.nanmax(drop)) if live.any() else 1.0)

    # ---- which layers to show, and which part of the board
    loss = {layer: 0.0 for layer in board.copper}
    for i, w in zip(a, (amps ** 2) * length / np.where(area > 0, area, 1)):
        loss[on[i]] += w
    ends = sv.sources + [p for _, ps, _ in sv.loads for p in ps]
    held = {layer for p in ends for layer in p.layers if not p.drill}
    layers = [layer for layer in board.copper if layer in held or loss[layer] > 0.005 * sum(loss.values())]
    layers = sorted(sorted(layers, key=lambda q: -loss[q])[:4], key=board.copper.index) or board.copper[:1]
    busy = live & (dens > 0.1 * top_j) & np.isin(on, layers)      # the view: where the copper is worked hardest,
    main = [v for v in sv.vias if v[0] >= 0.1 * s.current]         # the terminals, and the vias that matter
    whole = [pad_skel(p)[0].buffer(max(pad_skel(p)[1], 1e-6)).bounds                     # each terminal pad and
             for p in ends + [p for _, p in sv.taps]]                                    # sense tap, whole
    xs = [q[k] for q in whole for k in (0, 2)] + xy[busy, 0].tolist() + [v[1] for v in main]
    ys = [q[k] for q in whole for k in (1, 3)] + xy[busy, 1].tolist() + [v[2] for v in main]
    x0, x1, y0, y1 = min(xs), max(xs), min(ys), max(ys)
    pad = max(1.5, 0.1 * max(x1 - x0, y1 - y0))
    x0, x1, y0, y1 = max(x0 - pad, sv.box[0]), min(x1 + pad, sv.box[2]), max(y0 - pad, sv.box[1]), min(y1 + pad, sv.box[3])
    view = shapely.box(x0, y0, x1, y1)

    ncol = len(layers) + 1
    fig, axes, down, left, _ = _panels(2 * ncol, (y1 - y0) / (x1 - x0), head=1.0, foot=0.8, ncol=ncol)
    halo = [patheffects.withStroke(linewidth=2.5, foreground=SURFACE)]
    maps = (("Current density", dens, LinearSegmentedColormap.from_list("density", DENSITY), top_j, "A/mm²"),
            ("Drop from the supply", drop, LinearSegmentedColormap.from_list("drop", DROP), top_v, "mV"))
    c0, r0 = math.floor(x0 / mesh), math.floor(y0 / mesh)
    nc, nr = math.ceil(x1 / mesh) - c0 + 1, math.ceil(y1 / mesh) - r0 + 1
    shown = [v for v in sv.vias if v[0] >= 0.02 * s.current and view.contains(Point(v[1], v[2]))]

    for row, (title, value, cmap, top, unit) in enumerate(maps):
        for col, layer in enumerate(layers):
            ax = axes[row * ncol + col]
            lc = copper.layer(net, layer)
            sheet = clean(shapely.unary_union([lc.union(), _solid(lc)])).intersection(view)
            _draw(ax, sheet, facecolor=IDLE)
            sel = np.nonzero(live & (on == layer) & (xy[:, 0] >= x0) & (xy[:, 0] <= x1) & (xy[:, 1] >= y0)
                             & (xy[:, 1] <= y1))[0]
            grid = np.full((nr, nc), np.nan)
            if len(sel) and not sheet.is_empty:
                rr = np.clip(np.round(xy[sel, 1] / mesh).astype(int) - r0, 0, nr - 1)
                cc = np.clip(np.round(xy[sel, 0] / mesh).astype(int) - c0, 0, nc - 1)
                np.fmax.at(grid, (rr, cc), value[sel])
                im = ax.imshow(grid, cmap=cmap, norm=Normalize(0, top), interpolation="nearest", origin="upper",
                               zorder=2,             # over the idle copper, which is a patch
                               extent=((c0 - 0.5) * mesh, (c0 + nc - 0.5) * mesh, (r0 + nr - 0.5) * mesh, (r0 - 0.5) * mesh))
                clip = _path(sheet)
                if clip is not None:
                    im.set_clip_path(PathPatch(clip, transform=ax.transData))
            ends_here = [(kind, [p for p in pads if layer in p.layers])
                         for kind, pads in [("in", sv.sources)] + [("out", ps) for _, ps, _ in sv.loads]]
            taps_here = {}
            for label, p in sv.taps:
                if layer in p.layers:
                    taps_here.setdefault(f"tap {label}", []).append(p)
            ends_here += list(taps_here.items())
            for kind, here in ends_here:
                for p in here:
                    sk, r = pad_skel(p, layer)
                    g = sk.buffer(r, quad_segs=8) if r > 0 else sk
                    ax.add_patch(PathPatch(_path(g), facecolor="none", edgecolor=INK, linewidth=0.9, zorder=5,
                                           linestyle=(0, (2.5, 1.5)) if kind.startswith("tap ") else "solid"))
            if row == 0:
                # Labels go where they cover neither a mark nor each other: each is tried above, below, right
                # and left of what it names, and a via's figure is left out when none of the four is free.
                per_pt = (x1 - x0) / (ax.get_position().width * fig.get_figwidth() * 72)     # mm per point
                gap = 3 * per_pt
                marks = [(vx, vy, max(hole, 0.24), max(hole, 0.24)) for _, vx, vy, hole in shown]
                if sv.peak and sv.peak[1] == layer:
                    marks.append((sv.peak[2], sv.peak[3], 10 * per_pt, 10 * per_pt))
                boxes = {kind_i: [pad_skel(p)[0].buffer(max(pad_skel(p)[1], 1e-6)).bounds for p in here]
                         for kind_i, (_, here) in enumerate(ends_here)}
                marks += [((q[0] + q[2]) / 2, (q[1] + q[3]) / 2, q[2] - q[0], q[3] - q[1])
                          for qs in boxes.values() for q in qs]
                taken = []

                def place(text, size, bx0, by0, bx1, by1, own=None, must=False):
                    w, h = 0.6 * size * len(text) * per_pt, 1.25 * size * per_pt
                    cx, cy = (bx0 + bx1) / 2, (by0 + by1) / 2
                    mid = min(max(cx, x0 + w / 2), max(x0 + w / 2, x1 - w / 2))      # slid in from the frame
                    spots = [(mid, by0 - gap - h / 2), (mid, by1 + gap + h / 2), (bx1 + gap + w / 2, cy),
                             (bx0 - gap - w / 2, cy)]
                    inside = [(x, y) for x, y in spots
                              if x - w / 2 >= x0 and x + w / 2 <= x1 and y - h / 2 >= y0 and y + h / 2 <= y1]
                    free = [(x, y) for x, y in inside
                            if all(abs(x - qx) >= (w + qw) / 2 or abs(y - qy) >= (h + qh) / 2
                                   for qx, qy, qw, qh in taken + [m for m in marks if m is not own])]
                    if not free and not must:
                        return
                    x, y = (free or inside or spots)[0]
                    ax.text(x, y, text, fontsize=size, color=INK, ha="center", va="center", path_effects=halo,
                            zorder=7, clip_on=True)
                    taken.append((x, y, w, h))

                for kind_i, (kind, here) in enumerate(ends_here):
                    if here:
                        refs = sorted({p.ref for p in here})
                        name = f"{here[0].ref}:{here[0].name}" if len(here) == 1 else f"{', '.join(refs)} ({len(here)} pads)"
                        qs = boxes[kind_i]
                        place(kind if kind.startswith("tap ") else f"{kind} {name}", 8,
                              min(q[0] for q in qs), min(q[1] for q in qs),
                              max(q[2] for q in qs), max(q[3] for q in qs), must=True)
                for rank, mark in enumerate(marks[:len(shown)]):
                    vx, vy, d, _ = mark
                    ax.add_patch(Circle((vx, vy), d / 2, facecolor=SURFACE, edgecolor=INK, linewidth=0.7, zorder=6))
                    if rank < 3:
                        place(f"{shown[rank][0]:.2f} A", 7.5, vx - d / 2, vy - d / 2, vx + d / 2, vy + d / 2, own=mark)
                if sv.peak and sv.peak[1] == layer:
                    ax.plot([sv.peak[2]], [sv.peak[3]], marker="+", markersize=9, markeredgewidth=1.4, color=INK,
                            zorder=8)
            ax.set_xlim(x0, x1)
            ax.set_ylim(y1, y0)                       # y runs down, as in KiCad
            t = board.t.get(layer)
            _frame(ax, f"{title}, {layer}" + (f"  ({t * 1000:.0f} µm copper)" if t and row == 0 else ""),
                   ylabel=col == 0)

    # ---- the last column: where the rail is on the board, and the two scales
    ax = axes[ncol - 1]
    outline = [pts for pts in board.edge if len(pts) >= 2]
    if outline:
        for pts in outline:
            ax.plot([p[0] for p in pts], [p[1] for p in pts], color=INK2, linewidth=0.9)
        ax.add_patch(Rectangle((x0, y0), x1 - x0, y1 - y0, facecolor=INK, edgecolor=INK, linewidth=1.0, alpha=0.85))
        ex = [p[0] for pts in outline for p in pts] + [x0, x1]
        ey = [p[1] for pts in outline for p in pts] + [y0, y1]
        m = 0.04 * max(max(ex) - min(ex), max(ey) - min(ey))
        ax.set_xlim(min(ex) - m, max(ex) + m)
        ax.set_ylim(max(ey) + m, min(ey) - m)
        _frame(ax, "Where this is on the board")
    else:
        ax.axis("off")
    ax = axes[2 * ncol - 1]
    ax.axis("off")
    box = ax.get_position()
    for k, (title, _, cmap, top, unit) in enumerate(maps):
        cax = fig.add_axes([box.x0, box.y1 - (0.22 + 0.36 * k) * box.height, box.width * 0.9, 0.05 * box.height])
        bar = fig.colorbar(ScalarMappable(Normalize(0, top), cmap), cax=cax, orientation="horizontal")
        bar.outline.set_edgecolor(AXIS)
        bar.outline.set_linewidth(0.6)
        cax.tick_params(colors=INK2, labelsize=8, length=3, width=0.6)
        cax.set_title(f"{title}, {unit}", fontsize=9, color=INK, loc="left", pad=4)

    # ---- title, result and legend
    fig.text(left, down(0.32), result["name"], fontsize=13, color=INK, weight="bold", va="center")
    parts = [f"{result['current_A']:g} A"]
    if "R_mOhm" in result:
        parts.append(f"R = {result['R_mOhm']:.2f} mΩ")
    parts += [f"drop {result['drop_mV']:.1f} mV", f"heat {result['loss_mW']:.0f} mW"]
    if "peak_A_mm2" in result:
        parts.append(f"peak {result['peak_A_mm2']:.0f} A/mm²")
    if result.get("via_max_A", 0) >= 0.01 * result["current_A"]:
        parts.append(f"largest via {result['via_max_A']:.2f} A")
    if "fault" in result:
        f = result["fault"]
        parts.append(f"fault of {f['A']:g} A for {f['ms']:g} ms: " + (
            f"melts after {f['melts_after_ms']:.3g} ms" if f["melts"] else f"ends at {f['end_C']:.0f} °C"))
    limited = any(k in result for k in ("max_drop_mV", "max_mOhm", "max_A_mm2", "max_via_A", "fault"))
    sub = fig.text(left, down(0.64), "     ".join(parts) + ("" if limited else "     no limit set"), fontsize=10.5,
                   color=INK, va="center")
    if limited:
        ok = result["status"] == "ok"
        fig.canvas.draw()
        right = sub.get_window_extent().x1 / fig.bbox.width
        fig.text(right + 0.012, down(0.64), "✓ within limits" if ok else "✗ over limit", fontsize=10, weight="bold",
                 color=SURFACE, va="center", bbox=dict(boxstyle="round,pad=0.3", facecolor=GOOD if ok else CRITICAL,
                                                       edgecolor="none"))
    keys = [Patch(facecolor="none", edgecolor=INK, linewidth=0.9, label="pad where the current goes in or out"),
            Line2D([], [], linestyle="none", marker="+", markersize=8, markeredgewidth=1.4, color=INK,
                   label="highest current density")]
    if sv.taps:
        keys.insert(1, Patch(facecolor="none", edgecolor=INK, linewidth=0.9, linestyle=(0, (2.5, 1.5)),
                             label="pad a sense tap ends on"))
    if shown:
        keys.append(Line2D([], [], linestyle="none", marker="o", markersize=6, markerfacecolor=SURFACE,
                           markeredgecolor=INK, markeredgewidth=0.7,
                           label="via or plated hole with 2 % of the current or more (the three largest say how much)"))
    fig.legend(handles=keys, loc="lower left", bbox_to_anchor=(left - 0.005, 0.0), ncol=2, frameon=False,
               fontsize=8.5, labelcolor=INK2, handlelength=1.6, columnspacing=1.6)
    fig.savefig(path, facecolor=SURFACE)
    return path


@_styled
def heat(board, sv, result, path):
    """Draw one solved heat case: the temperature of the copper, a panel per copper layer that has copper,
    with the parts that give off the heat outlined and the hottest point marked, and save it as a PNG."""
    import numpy as np
    from matplotlib import patheffects
    from matplotlib.cm import ScalarMappable
    from matplotlib.colors import LinearSegmentedColormap, Normalize
    from matplotlib.lines import Line2D
    from matplotlib.patches import Patch, PathPatch

    from .geometry import pad_skel

    mo, mesh, amb = sv.model, sv.model.mesh, sv.ambient
    temp = amb + sv.rise[:mo.n_cu]
    layers = [k for k, layer in enumerate(board.copper) if not mo.shapes[layer].is_empty]
    x0, y0, x1, y1 = mo.outline.bounds
    pad = 0.03 * max(x1 - x0, y1 - y0)
    x0, x1, y0, y1 = x0 - pad, x1 + pad, y0 - pad, y1 + pad
    lo, hi = amb, amb + max(result["rise_K"], 1e-3)      # the whole scale is used: air to the hottest point
    cmap = LinearSegmentedColormap.from_list("heat", DROP)
    fig, axes, down, left, ncol = _panels(len(layers), (y1 - y0) / (x1 - x0), head=1.0, foot=1.3)
    halo = [patheffects.withStroke(linewidth=2.5, foreground=SURFACE)]
    extent = ((mo.c0 - 0.5) * mesh, (mo.c0 + mo.nc - 0.5) * mesh, (mo.r0 + mo.nr - 0.5) * mesh, (mo.r0 - 0.5) * mesh)
    named = sorted(sv.sources, key=lambda q: -q[2])[:8]             # the largest sources are named
    hot_layer, hx, hy = sv.hottest
    for k, li in enumerate(layers):
        ax, layer = axes[k], board.copper[li]
        _draw(ax, mo.outline, facecolor=BOARD)
        sel = mo.on == li
        heat_, area = np.zeros((mo.nr, mo.nc)), np.zeros((mo.nr, mo.nc))
        np.add.at(heat_, (mo.row[sel], mo.col[sel]), temp[sel] * mo.mm2[sel])
        np.add.at(area, (mo.row[sel], mo.col[sel]), mo.mm2[sel])
        grid = np.divide(heat_, area, out=np.full((mo.nr, mo.nc), np.nan), where=area > 0)
        im = ax.imshow(grid, cmap=cmap, norm=Normalize(lo, hi), interpolation="nearest", origin="upper", zorder=2,
                       extent=extent)
        clip = _path(mo.shapes[layer])
        if clip is not None:
            im.set_clip_path(PathPatch(clip, transform=ax.transData))
        for pts in board.edge:
            ax.plot([q[0] for q in pts], [q[1] for q in pts], color=INK2, linewidth=0.7, zorder=3)
        per_pt = (x1 - x0) / (ax.get_position().width * fig.get_figwidth() * 72)     # mm per point
        taken = [(q.x, q.y, max(q.w, q.h), max(q.w, q.h))          # a label keeps off the heated pads
                 for _, pads, _ in sv.sources for q in pads if layer in q.layers]
        for label, pads, watts in sv.sources:
            here = [q for q in pads if layer in q.layers]
            for q in here:
                sk, r = pad_skel(q, layer)
                g = sk.buffer(r, quad_segs=8) if r > 0 else sk
                ax.add_patch(PathPatch(_path(g), facecolor="none", edgecolor=INK, linewidth=0.8, zorder=5))
            if here and (label, pads, watts) in named and not any(c.drill for c in here if li != layers[0]):
                bx0, bx1 = min(q.x - q.w / 2 for q in here), max(q.x + q.w / 2 for q in here)
                by0 = min(q.y - max(q.w, q.h) / 2 for q in here)
                text = f"{label}  {watts:g} W"
                w, h = 0.6 * 8 * len(text) * per_pt, 1.25 * 8 * per_pt
                cx = min(max((bx0 + bx1) / 2, x0 + w / 2), x1 - w / 2)
                cy = by0 - 3 * per_pt - h / 2
                while cy - h / 2 > y0 and any(abs(cx - tx) < (w + tw) / 2 and abs(cy - ty) < (h + th) / 2
                                              for tx, ty, tw, th in taken):
                    cy -= h / 2                   # a label that would sit on a pad or another label moves up
                taken.append((cx, cy, w, h))
                ax.text(cx, cy, text, fontsize=8, color=INK, ha="center", va="center", path_effects=halo, zorder=7,
                        clip_on=True)
        if layer == hot_layer:
            ax.plot([hx], [hy], marker="+", markersize=10, markeredgewidth=1.5, color=INK, zorder=8)
        ax.set_xlim(x0, x1)
        ax.set_ylim(y1, y0)                       # y runs down, as in KiCad
        t = board.t.get(layer)
        top = float(temp[sel].max()) if sel.any() else amb
        _frame(ax, f"{layer}" + (f"  ({t * 1000:.0f} µm)" if t else "") + f"   up to {top:.1f} °C", ylabel=k % ncol == 0)

    fig.text(left, down(0.32), result["name"], fontsize=13, color=INK, weight="bold", va="center")
    at = result["hottest"]
    parts = [f"{result['heat_W']:.3g} W into the board", f"air at {amb:g} °C",
             f"hottest copper {result['hottest_C']:.1f} °C ({result['rise_K']:.1f} K over the air)"
             + (f", by {at['near']} on {at['layer']}" if "near" in at else f", on {at['layer']}")]
    limited = any(k in result for k in ("max_C", "max_rise_K", "part_max_C"))
    sub = fig.text(left, down(0.64), "     ".join(parts) + ("" if limited else "     no limit set"), fontsize=10.5,
                   color=INK, va="center")
    if limited:
        ok = result["status"] == "ok"
        fig.canvas.draw()
        right = sub.get_window_extent().x1 / fig.bbox.width
        fig.text(right + 0.012, down(0.64), "✓ within limits" if ok else "✗ over limit", fontsize=10, weight="bold",
                 color=SURFACE, va="center", bbox=dict(boxstyle="round,pad=0.3", facecolor=GOOD if ok else CRITICAL,
                                                       edgecolor="none"))
    height = fig.get_figheight()
    cax = fig.add_axes([left, 0.55 / height, min(0.3, 3.2 / fig.get_figwidth()), 0.13 / height])
    bar = fig.colorbar(ScalarMappable(Normalize(lo, hi), cmap), cax=cax, orientation="horizontal")
    bar.outline.set_edgecolor(AXIS)
    bar.outline.set_linewidth(0.6)
    cax.tick_params(colors=INK2, labelsize=8, length=3, width=0.6)
    cax.set_title("Copper temperature, °C", fontsize=9, color=INK, loc="left", pad=4)
    keys = [Patch(facecolor="none", edgecolor=INK, linewidth=0.8, label="pad of a part that gives off heat"),
            Line2D([], [], linestyle="none", marker="+", markersize=8, markeredgewidth=1.4, color=INK,
                   label="hottest point"),
            Patch(facecolor=BOARD, label="board with no copper on this layer")]
    fig.legend(handles=keys, loc="lower left", bbox_to_anchor=(left + min(0.3, 3.2 / fig.get_figwidth()) + 0.03, 0.18 / height),
               ncol=1, frameon=False, fontsize=8.5, labelcolor=INK2, handlelength=1.6)
    fig.savefig(path, facecolor=SURFACE)
    return path


@_styled
def returns(board, row, drawn, found, path):
    """Draw one layer of the return-path screen: the planes next to it, its screened tracks, and every
    stretch with no plane under it, the listed ones numbered as in the table. Saved as a PNG."""
    from matplotlib import patheffects
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.figure import Figure
    from matplotlib.lines import Line2D
    from matplotlib.patches import Patch

    under = shapely.unary_union([r.union for r in drawn["refs"]])
    xs = [p[0] for pts in board.edge for p in pts]
    ys = [p[1] for pts in board.edge for p in pts]
    bx0, by0, bx1, by1 = shapely.union_all([under, *drawn["lines"]]).bounds
    x0, x1, y0, y1 = min([bx0, *xs]), max([bx1, *xs]), min([by0, *ys]), max([by1, *ys])
    pad = 0.03 * max(x1 - x0, y1 - y0)
    x0, x1, y0, y1 = x0 - pad, x1 + pad, y0 - pad, y1 + pad
    left, right, head, foot = 0.75, 0.3, 1.25, 1.2
    aw = 9.5
    ah = aw * (y1 - y0) / (x1 - x0)
    if ah > 9.0:
        aw, ah = aw * 9.0 / ah, 9.0
    width, height = max(left + aw + right, 8.5), head + ah + foot
    fig = Figure(figsize=(width, height), dpi=150, facecolor=SURFACE)
    FigureCanvasAgg(fig)
    ax = fig.add_axes([left / width, foot / height, aw / width, ah / height])
    _draw(ax, under, facecolor=IDLE, zorder=1)
    for pts in board.edge:
        ax.plot([q[0] for q in pts], [q[1] for q in pts], color=INK2, linewidth=0.7, zorder=2)
    per_pt = (x1 - x0) / (aw * 72)                  # mm per point

    def stroke(geom, **kw):
        for g in getattr(geom, "geoms", [geom]):
            if g.geom_type == "LineString":
                x, y = g.xy
                ax.plot(x, y, solid_capstyle="round", **kw)
    for line in drawn["lines"]:
        stroke(line, color=INK2, linewidth=0.55, zorder=3)
    for geom, listed in drawn["runs"]:
        stroke(geom, color=CRITICAL if listed else "#f47230", linewidth=2.6 if listed else 1.1, zorder=5 if listed else 4)
    halo = [patheffects.withStroke(linewidth=2.5, foreground=SURFACE)]
    taken = []
    for f in found:
        if f["kind"] == "via":
            ax.plot([f["x"]], [f["y"]], marker="o", markersize=9, markerfacecolor="none", markeredgecolor=CRITICAL,
                    markeredgewidth=1.6, zorder=6)
        text = str(f["n"])
        w, h = 0.62 * 8.5 * len(text) * per_pt, 1.2 * 8.5 * per_pt
        cx, cy = f["x"] + 5 * per_pt + w / 2, f["y"] - 5 * per_pt - h / 2
        for _ in range(12):                         # a number that would sit on another moves up and along
            if not any(abs(cx - tx) < (w + tw) / 2 and abs(cy - ty) < (h + th) / 2 for tx, ty, tw, th in taken):
                break
            cx, cy = cx + 0.35 * w, cy - 0.8 * h
        taken.append((cx, cy, w, h))
        ax.text(cx, cy, text, fontsize=8.5, color=INK, weight="bold", ha="center", va="center", path_effects=halo,
                zorder=7, clip_on=True)
    ax.set_xlim(x0, x1)
    ax.set_ylim(y1, y0)                             # y runs down, as in KiCad
    _frame(ax, "", ylabel=True)

    down = lambda inches: 1 - inches / height       # noqa: E731
    fig.text(left / width, down(0.32), f"Return paths: {row['layer']}", fontsize=13, color=INK, weight="bold",
             va="center")
    pct = 100 * row["off_mm"] / row["track_mm"] if row["track_mm"] else 0
    n = len(found)
    fig.text(left / width, down(0.64), f"planes on {' and '.join(row['planes'])}     {row['track_mm']:,.0f} mm of track"
             f"     {row['off_mm']:,.1f} mm ({pct:.0f} %) with no plane under it     "
             + (f"{n} place{'s' if n != 1 else ''} listed" if n else "nothing listed"), fontsize=10.5, color=INK,
             va="center")
    keys = [Patch(facecolor=IDLE, label="plane copper on the layer above or below"),
            Line2D([], [], color=INK2, linewidth=0.8, label="track with a plane under it"),
            Line2D([], [], color=CRITICAL, linewidth=2.6, label="no plane under it: listed, with its number"),
            Line2D([], [], color="#f47230", linewidth=1.1, label="no plane under it: too short to list"),
            Line2D([], [], linestyle="none", marker="o", markersize=8, markerfacecolor="none",
                   markeredgecolor=CRITICAL, markeredgewidth=1.6, label="layer change with no return path close by")]
    fig.legend(handles=keys, loc="lower left", bbox_to_anchor=(left / width, 0.08 / height), ncol=2, frameon=False,
               fontsize=8.5, labelcolor=INK2, handlelength=1.8, columnspacing=1.6)
    fig.savefig(path, facecolor=SURFACE)


@_styled
def impedance(board, result, drawn, path):
    """Draw one controlled-impedance line: where it runs, with the stretches that are off its target marked,
    and to scale the cross-section most of it has. Saved as a PNG."""
    import numpy as np
    from matplotlib import patheffects
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.collections import LineCollection
    from matplotlib.figure import Figure
    from matplotlib.lines import Line2D
    from matplotlib.patches import Patch, Rectangle

    target, tol, pair = result.get("target_ohm"), result.get("tolerance_pct", 0), result["kind"] == "pair"
    x, y, ux, uy, ds = np.array([s[:5] for s in drawn["steps"]]).T
    z = np.array([np.nan if s[5] is None or s[5] == "hole" else s[5] for s in drawn["steps"]])
    hole = np.array([s[5] == "hole" for s in drawn["steps"]])
    on_layer = np.array([s[6] for s in drawn["steps"]])
    seg = np.stack([np.column_stack([x - ux * ds / 2, y - uy * ds / 2]),
                    np.column_stack([x + ux * ds / 2, y + uy * ds / 2])], axis=1)
    bare = np.isnan(z) & ~hole
    off = ~np.isnan(z) & (abs(z / target - 1) > tol / 100 + 1e-9) if target else np.zeros(len(z), bool)
    px = [p[0] for p in drawn["pads"]]
    py = [p[1] for p in drawn["pads"]]
    x0, x1, y0, y1 = min([*seg[:, :, 0].ravel(), *px]), max([*seg[:, :, 0].ravel(), *px]), \
        min([*seg[:, :, 1].ravel(), *py]), max([*seg[:, :, 1].ravel(), *py])
    pad = max(1.5, 0.12 * max(x1 - x0, y1 - y0))
    x0, x1, y0, y1 = x0 - pad, x1 + pad, y0 - pad, y1 + pad
    left, gap_w, right, head, foot, bw = 0.75, 0.75, 0.3, 1.25, 1.55, 4.6
    scale = min(6.4 / (x1 - x0), 5.0 / (y1 - y0))   # the map as large as fits 6.4 by 5 inches
    aw, ah = max(2.6, (x1 - x0) * scale), max(2.2, (y1 - y0) * scale)
    width, height = max(left + aw + gap_w + bw + right, 11.0), head + ah + foot
    fig = Figure(figsize=(width, height), dpi=150, facecolor=SURFACE)
    FigureCanvasAgg(fig)
    down = lambda inches: 1 - inches / height       # noqa: E731

    ax = fig.add_axes([left / width, foot / height, aw / width, ah / height])
    ax.set_anchor("NW")
    for pts in board.edge:
        ax.plot([q[0] for q in pts], [q[1] for q in pts], color=INK2, linewidth=0.7, zorder=2)
    ax.scatter(px, py, s=16, marker="s", color=AXIS, zorder=3, linewidths=0)
    for sel, colour, lw, style, order in ((hole, INK2, 1.0, "solid", 4), (~off & ~bare & ~hole, NET_COLOURS[0], 2.2, "solid", 4),
                                          (off, CRITICAL, 3.0, "solid", 5), (bare, INK, 2.2, (0, (1.2, 1.2)), 6)):
        if sel.any():
            ax.add_collection(LineCollection(seg[sel], colors=colour, linewidths=lw, linestyles=style,
                                             capstyle="butt" if style != "solid" else "round", zorder=order))
    if drawn["vias"]:
        ax.scatter([v[0] for v in drawn["vias"]], [v[1] for v in drawn["vias"]], s=34, marker="o", facecolors=SURFACE,
                   edgecolors=INK, linewidths=1.0, zorder=7)
    halo = [patheffects.withStroke(linewidth=2.5, foreground=SURFACE)]
    refs = {}
    for qx, qy, ref in drawn["pads"]:
        refs.setdefault(ref, []).append((qx, qy))
    per_pt = (x1 - x0) / (aw * 72)                  # mm per point, where the map fills its panel's width
    per_pt = max(per_pt, (y1 - y0) / (ah * 72))
    for ref, at in refs.items():
        ax.text(sum(q[0] for q in at) / len(at), min(q[1] for q in at) - 5 * per_pt, ref, fontsize=8, color=INK2,
                ha="center", va="bottom", path_effects=halo, zorder=8, clip_on=True)
    layers = list(dict.fromkeys(row["layer"] for row in result["rows"]))
    if len(layers) > 1:                             # each layer's name by the middle of its longest run
        for layer in layers:
            here = np.flatnonzero((on_layer == layer) & ~hole)
            if len(here):
                run = max(np.split(here, np.flatnonzero(np.diff(here) > 1) + 1), key=len)
                i = run[len(run) // 2]
                nx, ny = (-uy[i], ux[i]) if ux[i] > 1e-9 or (abs(ux[i]) <= 1e-9 and uy[i] < 0) else (uy[i], -ux[i])
                ax.text(x[i] + 9 * per_pt * nx, y[i] + 9 * per_pt * ny, layer, fontsize=8, color=INK, ha="center",
                        va="center", path_effects=halo, zorder=8, clip_on=True)
    ax.set_xlim(x0, x1)
    ax.set_ylim(y1, y0)                             # y runs down, as in KiCad
    _frame(ax, "Where it runs", ylabel=True)

    # the cross-section, to scale and the way up it is in the board
    sec, row = drawn["section"], drawn["row"]
    up = -1.0 if drawn["top_is_base"] else 1.0      # the section's own y runs from its base to its cover
    half = sec.w / 2 if sec.gap is None else sec.gap / 2 + sec.w
    depth, closed = sec.depths(), sec.planes()
    near = min(d for d, c in zip(depth, closed) if c) if any(closed) else max(depth)
    reach = half + max(2.0 * near, 1.5 * sec.w, (sec.side or 0) + sec.w)
    foil = min(0.035, 0.25 * near)
    lo = -depth[0] - (foil if closed[0] else 0)
    hi = (depth[1] + foil) if closed[1] else max(depth[1], sec.t) + max(3 * sec.t, 0.6 * near)
    bx = fig.add_axes([(left + aw + gap_w) / width, foot / height, bw / width, ah / height])
    bx.set_anchor("NW")
    tones, copper = ["#e9efe4", "#dfe8d8"], "#b06a2c"

    def box(xa, ya, xb, yb, **kw):
        bx.add_patch(Rectangle((xa, min(up * ya, up * yb)), xb - xa, abs(yb - ya), linewidth=0, **kw))

    def band(ya, yb, er, k):
        box(-reach, ya, reach, yb, facecolor=tones[k % 2], zorder=1)
        if yb - ya > 0.07 * (hi - lo):
            bx.text(reach * 0.97, up * (ya + yb) / 2, f"εr {er:g}", fontsize=8, color=INK2, ha="right", va="center", zorder=6)
    yy = 0.0
    for k, (mm, er) in enumerate(sec.base):
        if mm is not None:
            band(yy - mm, yy, er, k)
            yy -= mm
    yy = 0.0
    for k, (mm, er) in enumerate(sec.cover):
        if mm is not None:
            band(yy, yy + mm, er, k + 1)
            yy += mm
    named = {("above" if (word == "base") == drawn["top_is_base"] else "below"): word for word in ("base", "cover")}
    for p in row["planes"]:
        ya = -depth[0] if named[p["side"]] == "base" else depth[1]
        yb = ya + (-foil if named[p["side"]] == "base" else foil)
        box(-reach, ya, reach, yb, facecolor=INK2, zorder=3)
        inward = 1 if named[p["side"]] == "base" else -1
        bx.text(-reach * 0.97, up * (ya + inward * 0.03 * (hi - lo)), f"{p['layer']}  {p['net']}", fontsize=8, color=INK, ha="left",
                va="bottom" if up * inward > 0 else "top", zorder=6)
    spans = [(-sec.w / 2, sec.w / 2)] if sec.gap is None else [(-half, -sec.gap / 2), (sec.gap / 2, half)]
    solid = list(spans)
    if sec.side is not None:
        solid += [(-reach, -half - sec.side), (half + sec.side, reach)]
    t_drawn = max(sec.t, 0.012 * (hi - lo))
    if sec.coat:
        m = sec.coat[0]
        box(-reach, 0, reach, m, facecolor=GOOD, alpha=0.45, zorder=2)
        for a, b in solid:
            box(max(a - m, -reach), 0, min(b + m, reach), t_drawn + m, facecolor=GOOD, alpha=0.45, zorder=2)
    for a, b in solid:
        box(a, 0, b, t_drawn, facecolor=copper if (a, b) in spans else INK2, zorder=4)
    bx.set_xlim(-reach, reach)
    bx.set_ylim(*sorted((up * lo, up * hi)))
    _frame(bx, f"The cross-section of {row['length_mm']:.1f} mm of it (row 1), to scale", ylabel=True)
    said = [f"track {sec.w:g} mm wide, {sec.t * 1e3:.0f} µm thick" + (f", {sec.gap:g} mm from its pair" if sec.gap else "")]
    said += [f"{p['layer']} ({p['net']}) {p['mm']:g} mm {p['side']}" for p in row["planes"]] or ["no plane"]
    if sec.side is not None:
        said.append(f"a pour {sec.side:g} mm beside it")
    if sec.coat:
        said.append(f"solder mask {sec.coat[0] * 1e3:.0f} µm (εr {sec.coat[1]:g})")
    lines, line = [], ""
    for part in said:                               # wrapped to the panel's width
        if line and len(line) + len(part) > 58:
            lines.append(line + ",")
            line = part
        else:
            line = f"{line}, {part}" if line else part
    lines.append(line)
    fig.canvas.draw()                               # the panel takes its true height, to scale, only now
    fig.text((left + aw + gap_w) / width, bx.get_position().y0 - 0.45 / height, "\n".join(lines), fontsize=8.5,
             color=INK2, va="top", linespacing=1.4)

    fig.text(left / width, down(0.32), f"Impedance: {result['name']}", fontsize=13, color=INK, weight="bold", va="center")
    unit = "Ω differential" if pair else "Ω"
    parts = [f"{result['length_mm']:.1f} mm", "most of it has no plane" if result["ohm"] is None else
             f"most of it {result['ohm']:.1f} {unit}"]
    if target:
        parts += [f"target {target:g} Ω within {tol:g} %",
                  f"{result['off_mm']:.1f} mm off target ({result['allowed_mm']:.1f} mm allowed)"]
    sub = fig.text(left / width, down(0.64), "     ".join(parts) + ("" if target else "     no target set"),
                   fontsize=10.5, color=INK, va="center")
    if target:
        ok = result["status"] == "ok"
        fig.canvas.draw()
        end = sub.get_window_extent().x1 / fig.bbox.width
        fig.text(end + 0.012, down(0.64), "✓ on target" if ok else "✗ off target", fontsize=10, weight="bold",
                 color=SURFACE, va="center", bbox=dict(boxstyle="round,pad=0.3", facecolor=GOOD if ok else CRITICAL,
                                                       edgecolor="none"))
    keys = [Line2D([], [], color=NET_COLOURS[0], linewidth=2.2, label="on target" if target else "track of the line")]
    if target:
        keys.append(Line2D([], [], color=CRITICAL, linewidth=3.0, label="off target"))
    if bare.any():
        keys.append(Line2D([], [], color=INK, linewidth=2.2, linestyle=(0, (1.2, 1.2)), label="no plane under or over it"))
    if hole.any():
        keys.append(Line2D([], [], color=INK2, linewidth=1.0, label="in a via's or pad's clearance: not solved"))
    if drawn["vias"]:
        keys.append(Line2D([], [], linestyle="none", marker="o", markersize=6, markerfacecolor=SURFACE,
                           markeredgecolor=INK, label="via"))
    keys += [Line2D([], [], linestyle="none", marker="s", markersize=5, color=AXIS, label="pad on the line's nets"),
             Patch(facecolor=copper, label="the track"), Patch(facecolor=INK2, label="plane or pour"),
             Patch(facecolor=tones[0], label="laminate")]
    if sec.coat:
        keys.append(Patch(facecolor=GOOD, alpha=0.45, label="solder mask"))
    fig.legend(handles=keys, loc="lower left", bbox_to_anchor=(left / width, 0.1 / height), ncol=5, frameon=False,
               fontsize=8.5, labelcolor=INK2, handlelength=1.8, columnspacing=1.6)
    fig.savefig(path, facecolor=SURFACE)
    return path


@_styled
def clearance(board, copper, result, path):
    """Draw the clearance check: a panel per copper layer that carries a net with a voltage, with those
    nets' copper picked out, the other copper behind it, and the places that are too close numbered as in
    the table. Saved as a PNG; returns None when there is nothing to draw."""
    from matplotlib import patheffects
    from matplotlib.lines import Line2D
    from matplotlib.patches import Patch

    given = {r["net"] for r in result["nets"]}
    layers = []
    for layer in board.copper:
        mine, rest = [], []
        for net in copper.nets() + [""]:
            lc = copper.layer(net, layer)
            (mine if net in given else rest).extend([lc.union(), _solid(lc)])
        mine = clean(shapely.unary_union(mine))
        if not mine.is_empty:
            layers.append((layer, mine, clean(shapely.unary_union(rest))))
    if not layers:
        return None
    xs = [p[0] for pts in board.edge for p in pts] or [v for _, a, b in layers for v in a.bounds[0::2]]
    ys = [p[1] for pts in board.edge for p in pts] or [v for _, a, b in layers for v in a.bounds[1::2]]
    x0, x1, y0, y1 = min(xs), max(xs), min(ys), max(ys)
    pad = 0.03 * max(x1 - x0, y1 - y0)
    x0, x1, y0, y1 = x0 - pad, x1 + pad, y0 - pad, y1 + pad
    fig, axes, down, left, ncol = _panels(len(layers), (y1 - y0) / (x1 - x0), head=1.0, foot=0.85,
                                          ncol=min(len(layers), 2))
    halo = [patheffects.withStroke(linewidth=2.5, foreground=SURFACE)]
    for k, (layer, mine, rest) in enumerate(layers):
        ax = axes[k]
        _draw(ax, rest, facecolor=IDLE, zorder=1)
        _draw(ax, mine, facecolor=NET_COLOURS[0], zorder=2)
        for pts in board.edge:
            ax.plot([p[0] for p in pts], [p[1] for p in pts], color=INK2, linewidth=0.7, zorder=3)
        per_pt = (x1 - x0) / (ax.get_position().width * fig.get_figwidth() * 72)
        taken = []
        for f in result["findings"]:
            if f["layer"] != layer:
                continue
            colour = "#f47230" if f["accepted"] else CRITICAL
            ax.plot([f["x"]], [f["y"]], marker="o", markersize=9, markerfacecolor="none", markeredgecolor=colour,
                    markeredgewidth=1.6, zorder=6)
            text = str(f["n"])
            w, h = 0.62 * 8.5 * len(text) * per_pt, 1.2 * 8.5 * per_pt
            cx, cy = f["x"] + 6 * per_pt + w / 2, f["y"] - 6 * per_pt - h / 2
            for _ in range(12):                     # a number that would sit on another moves up and along
                if not any(abs(cx - tx) < (w + tw) / 2 and abs(cy - ty) < (h + th) / 2 for tx, ty, tw, th in taken):
                    break
                cx, cy = cx + 0.35 * w, cy - 0.8 * h
            taken.append((cx, cy, w, h))
            ax.text(cx, cy, text, fontsize=8.5, color=INK, weight="bold", ha="center", va="center", path_effects=halo,
                    zorder=7, clip_on=True)
        ax.set_xlim(x0, x1)
        ax.set_ylim(y1, y0)                         # y runs down, as in KiCad
        _frame(ax, layer, ylabel=k % ncol == 0)
    fig.text(left, down(0.32), "Clearance by voltage", fontsize=13, color=INK, weight="bold", va="center")
    n = result["listed"]
    volts = sorted({r["volts"] for r in result["nets"]})
    sub = fig.text(left, down(0.64), f"{len(given)} net{'s' if len(given) != 1 else ''} with a voltage ("
                   + (f"{volts[0]:g} V" if len(volts) == 1 else f"{volts[0]:g} to {volts[-1]:g} V") + ")     "
                   + (f"{n} place{'s' if n != 1 else ''} closer than {result['standard']} asks" if n else
                      f"spaced as {result['standard']} asks"), fontsize=10.5, color=INK, va="center")
    fig.canvas.draw()
    right = sub.get_window_extent().x1 / fig.bbox.width
    fig.text(right + 0.012, down(0.64), "✗ too close" if n else "✓ far enough", fontsize=10, weight="bold", color=SURFACE,
             va="center", bbox=dict(boxstyle="round,pad=0.3", facecolor=CRITICAL if n else GOOD, edgecolor="none"))
    keys = [Patch(facecolor=NET_COLOURS[0], label="copper of the nets with a voltage"), Patch(facecolor=IDLE, label="other copper")]
    if any(not f["accepted"] for f in result["findings"]):
        keys.append(Line2D([], [], linestyle="none", marker="o", markersize=8, markerfacecolor="none",
                           markeredgecolor=CRITICAL, markeredgewidth=1.6, label="too close, with its number"))
    if any(f["accepted"] for f in result["findings"]):
        keys.append(Line2D([], [], linestyle="none", marker="o", markersize=8, markerfacecolor="none",
                           markeredgecolor="#f47230", markeredgewidth=1.6, label="too close, accepted"))
    fig.legend(handles=keys, loc="lower left", bbox_to_anchor=(left - 0.005, 0.0), ncol=len(keys), frameon=False,
               fontsize=8.5, labelcolor=INK2)
    fig.savefig(path, facecolor=SURFACE)
    return path


@_styled
def keepout(board, copper, result, drawn, path):
    """Draw one keep-out: a panel per layer asked, cut to the area and its surroundings, with the copper
    there, the copper the keep-out allows, and the copper that lies inside it. Returns the path."""
    from matplotlib.lines import Line2D
    from matplotlib.patches import Patch
    from shapely.geometry import box

    area, by_layer = drawn
    x0, y0, x1, y1 = area.bounds
    pad = max(2.0, 0.6 * max(x1 - x0, y1 - y0))
    vx0, vx1, vy0, vy1 = x0 - pad, x1 + pad, y0 - pad, y1 + pad
    view = box(vx0, vy0, vx1, vy1)
    layers = [row["layer"] for row in result["layers"]]
    fig, axes, down, left, ncol = _panels(len(layers), (vy1 - vy0) / (vx1 - vx0), head=1.0, foot=0.85)
    rings = [area.exterior] if area.geom_type == "Polygon" else [g.exterior for g in area.geoms]
    for k, layer in enumerate(layers):
        ax = axes[k]
        shapes = []
        for net in copper.nets() + [""]:
            lc = copper.layer(net, layer)
            if not lc.union().is_empty and lc.union().intersects(view):
                shapes.append(lc.union().intersection(view))
            if len(lc.skel):
                near = shapely.dwithin(lc.skel, view, lc.r)
                shapes += [s.buffer(r, quad_segs=8) if r > 0 else s for s, r in zip(lc.skel[near], lc.r[near])]
        shapes = [s for s in shapes if s.geom_type in ("Polygon", "MultiPolygon") and not s.is_empty]
        _draw(ax, view, facecolor=BOARD, zorder=0)
        if shapes:
            _draw(ax, clean(shapely.unary_union(shapes)).intersection(view), facecolor=OTHER_NETS, alpha=0.55, zorder=1)
        inside, allowed = by_layer[layer]
        if not allowed.is_empty:
            _draw(ax, clean(allowed), facecolor=NET_COLOURS[0], zorder=2)
        if not inside.is_empty:
            _draw(ax, clean(inside), facecolor=CRITICAL, zorder=3)
        for ring in rings:
            xs, ys = ring.xy
            ax.plot(xs, ys, color=INK, linewidth=1.1, linestyle=(0, (4, 2.5)), zorder=4)
        for pts in board.edge:
            ax.plot([q[0] for q in pts], [q[1] for q in pts], color=INK2, linewidth=0.7, zorder=4)
        ax.set_xlim(vx0, vx1)
        ax.set_ylim(vy1, vy0)                       # y runs down, as in KiCad
        row = result["layers"][k]
        _frame(ax, f"{layer}: " + (f"{row['copper_mm2']:.2f} mm² inside" if row["copper"] else "clear"),
               ylabel=k % ncol == 0)
    bad = result["status"] != "ok"
    fig.text(left, down(0.32), result["name"], fontsize=13, color=INK, weight="bold", va="center")
    sub = fig.text(left, down(0.64), f"{result['what']}     " + (f"{result['copper_mm2']:.2f} mm² of copper inside, over all layers" if
                   result["copper_mm2"] else "no copper inside on any layer asked"), fontsize=10.5, color=INK, va="center")
    fig.canvas.draw()
    right = sub.get_window_extent().x1 / fig.bbox.width
    fig.text(right + 0.012, down(0.64), "✗ copper inside" if bad else "✓ clear", fontsize=10, weight="bold", color=SURFACE,
             va="center", bbox=dict(boxstyle="round,pad=0.3", facecolor=CRITICAL if bad else GOOD, edgecolor="none"))
    keys = [Line2D([], [], color=INK, linewidth=1.1, linestyle=(0, (4, 2.5)), label="the keep-out"),
            Patch(facecolor=OTHER_NETS, alpha=0.55, label="copper")]
    if any(not a.is_empty for _, a in by_layer.values()):
        keys.append(Patch(facecolor=NET_COLOURS[0], label="allowed inside"))
    if result["copper_mm2"]:
        keys.append(Patch(facecolor=CRITICAL, label="copper inside the keep-out"))
    fig.legend(handles=keys, loc="lower left", bbox_to_anchor=(left - 0.005, 0.0), ncol=len(keys), frameon=False,
               fontsize=8.5, labelcolor=INK2)
    fig.savefig(path, facecolor=SURFACE)
    return path
