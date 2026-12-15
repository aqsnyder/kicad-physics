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


def _panels(n, aspect, head=1.0, foot=0.85):
    """A figure with n equal panels, each `aspect` (height over width) in shape: up to four across, and in
    rows of even length beyond that. Returns (figure, [axes], inches from the top edge -> figure fraction,
    the left margin as a figure fraction, the number of columns)."""
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.figure import Figure
    nrow = math.ceil(n / 4)
    ncol = math.ceil(n / nrow)
    left, right, gap_w, gap_h, title = 0.75, 0.3, 0.7, 0.8, 0.3
    aw = min(3.9, (14.2 - left - right - (ncol - 1) * gap_w) / ncol)
    ah = min(7.5, max(1.8, aw * aspect))
    width = left + ncol * aw + (ncol - 1) * gap_w + right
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


@_styled
def loop(board, copper, model, result, path):
    """Draw one solved loop on the board, a panel per copper layer, and save it as a PNG."""
    from matplotlib import patheffects
    from matplotlib.lines import Line2D
    from matplotlib.patches import Patch, Rectangle

    x0, y0, x1, y1 = model.region
    pad = 0.06 * max(x1 - x0, y1 - y0)
    box = shapely.box(x0, y0, x1, y1)
    view = shapely.box(x0 - pad, y0 - pad, x1 + pad, y1 + pad)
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

    outline = [pts for pts in board.edge if len(pts) >= 2]
    fig, axes, down, left, ncol = _panels(len(layers) + (1 if outline else 0),
                                           (y1 - y0 + 2 * pad) / (x1 - x0 + 2 * pad))
    halo = [patheffects.withStroke(linewidth=2.5, foreground=SURFACE)]

    for k, (layer, drawn) in enumerate(layers):
        ax = axes[k]
        for net, pour, solid, vias in drawn:
            _draw(ax, pour, facecolor=colour[net], alpha=POUR_ALPHA)
        for net, pour, solid, vias in drawn:
            _draw(ax, solid, facecolor=colour[net])
            for v in vias:
                _draw(ax, Point(v.x, v.y).buffer(v.drill / 2, quad_segs=6), facecolor=SURFACE)
        ax.add_patch(Rectangle((x0, y0), x1 - x0, y1 - y0, fill=False, linestyle=(0, (6, 4)), linewidth=1.2,
                               edgecolor=INK2))
        for step, (pa, pc) in enumerate(model.pads):              # the parts: shorted pad to pad, but the port
            here = layer == pa.layers[0]
            ink = INK if here else AXIS
            ax.plot([pa.x, pc.x], [pa.y, pc.y], color=ink, linewidth=1.6 if here else 1.0,
                    linestyle=(0, (2, 2)) if step == 0 else "solid", solid_capstyle="round", zorder=5)
            ax.plot([pa.x, pc.x], [pa.y, pc.y], linestyle="none", marker="o", markersize=4.5 if here else 3,
                    markerfacecolor=ink, markeredgecolor=SURFACE, markeredgewidth=0.8, zorder=6)
            if here:
                dx, dy = pc.x - pa.x, pc.y - pa.y
                ln = math.hypot(dx, dy) or 1.0
                off = 0.035 * max(x1 - x0, y1 - y0)
                ax.text((pa.x + pc.x) / 2 - dy / ln * off, (pa.y + pc.y) / 2 + dx / ln * off,
                        f"{pa.ref} (port)" if step == 0 else pa.ref, fontsize=8.5, color=INK, ha="center",
                        va="center", path_effects=halo, zorder=7)
        ax.set_xlim(x0 - pad, x1 + pad)
        ax.set_ylim(y1 + pad, y0 - pad)                           # y runs down, as in KiCad
        t = board.t.get(layer)
        _frame(ax, f"{layer}" + (f"  ({t * 1000:.0f} µm copper)" if t else ""), ylabel=k % ncol == 0)

    if outline:                                                   # where the loop is on the board
        ax = axes[-1]
        for pts in outline:
            ax.plot([p[0] for p in pts], [p[1] for p in pts], color=INK2, linewidth=0.9)
        ax.add_patch(Rectangle((x0, y0), x1 - x0, y1 - y0, facecolor=INK, edgecolor=INK, linewidth=1.0, alpha=0.85))
        xs = [p[0] for pts in outline for p in pts] + [x0, x1]
        ys = [p[1] for pts in outline for p in pts] + [y0, y1]
        m = 0.04 * max(max(xs) - min(xs), max(ys) - min(ys))
        ax.set_xlim(min(xs) - m, max(xs) + m)
        ax.set_ylim(max(ys) + m, min(ys) - m)
        _frame(ax, "Where the loop is on the board")

    # ---- title, result and legend
    fig.text(left, down(0.32), result["name"], fontsize=13, color=INK, weight="bold", va="center")
    line = f"L = {result['L_nH']:.1f} nH at {result['freq_Hz'] / 1e6:g} MHz     R = {result['R_mOhm']:.0f} mΩ"
    if result.get("max_nH") is not None:
        ok = result["status"] == "ok"
        sub = fig.text(left, down(0.64), line + f"     limit {float(result['max_nH']):g} nH", fontsize=10.5, color=INK,
                       va="center")
        fig.canvas.draw()
        right = sub.get_window_extent().x1 / fig.bbox.width
        fig.text(right + 0.012, down(0.64), "✓ within limit" if ok else "✗ over limit", fontsize=10, weight="bold",
                 color=SURFACE, va="center", bbox=dict(boxstyle="round,pad=0.3", facecolor=GOOD if ok else CRITICAL,
                                                       edgecolor="none"))
    else:
        fig.text(left, down(0.64), line + "     no limit set", fontsize=10.5, color=INK, va="center")
    keys = [Patch(facecolor=colour[net], label=net) for net in model.nets[:len(NET_COLOURS)]]
    if len(model.nets) > len(NET_COLOURS):
        keys.append(Patch(facecolor=OTHER_NETS, label="also in the loop: " + ", ".join(model.nets[len(NET_COLOURS):])))
    keys += [Patch(facecolor=INK2, alpha=POUR_ALPHA, label="lighter: poured copper"),
             Line2D([], [], color=INK, linewidth=1.6, marker="o", markersize=4.5, markeredgecolor=SURFACE,
                    label="part, shorted pad to pad in the model"),
             Line2D([], [], color=INK, linewidth=1.6, linestyle=(0, (2, 2)), label="port: the loop is opened here"),
             Line2D([], [], color=INK2, linewidth=1.2, linestyle=(0, (6, 4)), label="pours are meshed inside this box")]
    fig.legend(handles=keys, loc="lower left", bbox_to_anchor=(left - 0.005, 0.0), ncol=min(4, len(keys)),
               frameon=False, fontsize=8.5, labelcolor=INK2, handlelength=1.8, columnspacing=1.6)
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
