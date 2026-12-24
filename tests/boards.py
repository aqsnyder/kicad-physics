"""Tiny hand-written boards for the tests, in the format of KiCad 10. `saved_by` turns one into the format of KiCad 9
or 11."""
import math

from kicad_physics.sexpr import Q, find, findall, parse, val

FORMATS = {9: "20241229", 10: "20260206", 11: "20261031"}       # the format each KiCad saves a board in


def pcb(*items, thickness=1.0):
    return ('(kicad_pcb (version 20260206) (generator "test")\n (general (thickness %g))\n'
            ' (layers (0 "F.Cu" signal) (2 "B.Cu" signal))\n' % thickness) + "\n".join(items) + "\n)\n"


def part(ref, x, y, pads, rot=0, layer="F.Cu"):
    """pads: [(name, dx, dy, net)], each 0.4 x 0.4 mm."""
    ps = "".join(f' (pad "{n}" smd rect (at {dx} {dy} {rot}) (size 0.4 0.4) (layers "{layer}") (net "{net}")'
                 f' (uuid "{ref}-{n}"))' for n, dx, dy, net in pads)
    return f' (footprint "t:{ref}" (layer "{layer}") (at {x} {y} {rot}) (property "Reference" "{ref}"){ps})'


def track(net, x1, y1, x2, y2, w=0.3, layer="F.Cu", mask=False):
    """mask=True writes the track as KiCad does when its solder mask is opened: (layers "F.Cu" "F.Mask")."""
    on = f'(layers "{layer}" "{layer[0]}.Mask")' if mask else f'(layer "{layer}")'
    return f' (segment (start {x1} {y1}) (end {x2} {y2}) (width {w}) {on} (net "{net}"))'


def via(net, x, y, size=0.6, drill=0.3):
    return f' (via (at {x} {y}) (size {size}) (drill {drill}) (layers "F.Cu" "B.Cu") (net "{net}"))'


def pad(ref, x, y, net, w, h, rot=0, shape="rect", layer="F.Cu", drill=None):
    """A part with one pad "1" of any size: surface-mount, or through-hole when a drill is given."""
    kind, layers = ("thru_hole", '"*.Cu"') if drill else ("smd", f'"{layer}"')
    hole = f" (drill {drill})" if drill else ""
    return (f' (footprint "t:{ref}" (layer "{layer}") (at {x} {y} {rot}) (property "Reference" "{ref}")'
            f' (pad "1" {kind} {shape} (at 0 0 {rot}) (size {w} {h}){hole} (layers {layers}) (net "{net}")'
            f' (uuid "{ref}-1")))')


def _pts(points):
    return "(pts " + " ".join(f"(xy {x} {y})" for x, y in points) + ")"


def pour(net, layer, x0, y0, x1, y1):
    return poured(net, layer, [(x0, y0), (x1, y0), (x1, y1), (x0, y1)])


def poured(net, layer, *outlines):
    """A filled zone with one or more filled outlines."""
    fills = " ".join(f'(filled_polygon (layer "{layer}") {_pts(o)})' for o in outlines)
    return f' (zone (net "{net}") (layer "{layer}") {fills})'


def drawn(net, layer, points, width=0.0, fill=True):
    """Copper drawn as a graphic polygon and given a net, as KiCad 9 and newer allow."""
    return (f' (gr_poly {_pts(points)} (stroke (width {width}) (type solid)) (fill {"yes" if fill else "no"})'
            f' (layer "{layer}") (net "{net}"))')


def custom_part(ref, x, y, net, points, rot=0, width=0.0):
    """A part with one pad "1": a 0.4 mm square anchor plus a polygon given in the pad's own frame."""
    return (f' (footprint "t:{ref}" (layer "F.Cu") (at {x} {y} {rot}) (property "Reference" "{ref}")'
            f' (pad "1" smd custom (at 0 0 {rot}) (size 0.4 0.4) (layers "F.Cu") (net "{net}")'
            f' (options (clearance outline) (anchor rect))'
            f' (primitives (gr_poly {_pts(points)} (width {width}) (fill yes)))))')


def rectangle_loop(a=20.0, b=10.0, w=0.3):
    """A track rectangle a x b. P1 (the port) sits in the bottom side, J1 (a short) in the top side."""
    x0, y0 = 100.0, 100.0
    return pcb(
        part("P1", x0 + a / 2, y0 + b, [("1", -0.5, 0, "A"), ("2", 0.5, 0, "B")]),
        part("J1", x0 + a / 2, y0, [("1", -0.5, 0, "A"), ("2", 0.5, 0, "B")]),
        track("A", x0 + a / 2 - 0.5, y0 + b, x0, y0 + b, w), track("A", x0, y0 + b, x0, y0, w),
        track("A", x0, y0, x0 + a / 2 - 0.5, y0, w),
        track("B", x0 + a / 2 + 0.5, y0 + b, x0 + a, y0 + b, w), track("B", x0 + a, y0 + b, x0 + a, y0, w),
        track("B", x0 + a, y0, x0 + a / 2 + 0.5, y0, w))


def trace_over_plane(length=20.0, w=0.3, plane=True):
    """A top-side trace from P1 to J1. The return is a GND pour on the bottom, reached through a via at
    each end (plane=True), or a second track 5 mm away on the top side (plane=False)."""
    x0, y0 = 100.0, 100.0
    items = [part("P1", x0, y0, [("1", 0, 0, "SIG"), ("2", 0, 1.0, "GND")]),
             part("J1", x0 + length, y0, [("1", 0, 0, "SIG"), ("2", 0, 1.0, "GND")]),
             track("SIG", x0, y0, x0 + length, y0, w)]
    if plane:
        items += [via("GND", x0, y0 + 1.0), via("GND", x0 + length, y0 + 1.0),
                  pour("GND", "B.Cu", x0 - 5, y0 - 5, x0 + length + 5, y0 + 5)]
    else:
        items += [track("GND", x0, y0 + 1.0, x0, y0 + 5, w), track("GND", x0, y0 + 5, x0 + length, y0 + 5, w),
                  track("GND", x0 + length, y0 + 5, x0 + length, y0 + 1.0, w)]
    return pcb(*items)


def trace_over_pinched_plane(pinched=True, neck=True):
    """A top-side trace from P1 to J1 over a bottom pour. pinched=True cuts the pour into two halves that
    overlap only in a 0.2 mm square at their corners, placed between the nodes of a 0.5 mm grid;
    neck=False takes that overlap away too, which leaves the loop open."""
    items = [part("P1", 100, 100, [("1", 0, 0, "SIG"), ("2", 0, 1.0, "GND")]),
             part("J1", 120, 100, [("1", 0, 0, "SIG"), ("2", 0, 4.0, "GND")]),
             track("SIG", 100, 100, 120, 100), via("GND", 100, 101), via("GND", 120, 104)]
    if not pinched:
        return pcb(*items, pour("GND", "B.Cu", 95, 95, 125, 107))
    edge = 110.35 if neck else 110.1
    return pcb(*items, poured("GND", "B.Cu", [(95, 95), (edge, 95), (edge, edge - 8), (95, edge - 8)],
                              [(110.15, 102.15), (125, 102.15), (125, 107), (110.15, 107)]))


def pad_on_a_finger():
    """P1 pad 2 sits on a finger of pour 0.4 mm wide, between the lines of a 1 mm grid; the body of the
    pour, and its nearest grid node, are 1.7 mm away."""
    return pcb(part("P1", 100.4, 99.3, [("1", 0, -1.0, "A"), ("2", 0, 0, "B")]),
               part("J1", 110, 102, [("1", 0, -3.7, "A"), ("2", 0, 0, "B")]),
               track("A", 100.4, 98.3, 110, 98.3),
               poured("B", "F.Cu", [(98, 101), (112, 101), (112, 103), (98, 103)],
                      [(100.2, 99.0), (100.6, 99.0), (100.6, 101.2), (100.2, 101.2)]))


def trace_with_a_far_return(length=20.0, reach=12.0):
    """A top-side trace from P1 to J1 whose return is a U of poured copper on the bottom that swings
    `reach` mm away from the pads: further than the default margin."""
    x0, y0 = 100.0, 100.0
    x1 = x0 + length
    return pcb(part("P1", x0, y0, [("1", 0, 0, "SIG"), ("2", 0, 1.0, "GND")]),
               part("J1", x1, y0, [("1", 0, 0, "SIG"), ("2", 0, 1.0, "GND")]),
               track("SIG", x0, y0, x1, y0),
               via("GND", x0, y0 + 1.0), via("GND", x1, y0 + 1.0),
               poured("GND", "B.Cu",
                      [(x0 - 1, y0), (x0 + 1, y0), (x0 + 1, y0 + reach), (x0 - 1, y0 + reach)],
                      [(x1 - 1, y0), (x1 + 1, y0), (x1 + 1, y0 + reach), (x1 - 1, y0 + reach)],
                      [(x0 - 1, y0 + reach - 2), (x1 + 1, y0 + reach - 2), (x1 + 1, y0 + reach), (x0 - 1, y0 + reach)]))


def slanted_loop(pieces=1, digits=4):
    """A track loop with one slanted side. With pieces > 1 the slanted side is drawn as that many
    end-to-end segments whose joints are rounded to `digits` decimals, as a layout tool saves them: the
    pieces then differ in direction by a few microradians."""
    a, b = (100.0, 110.0), (97.0, 100.0)
    pts = [(round(a[0] + (b[0] - a[0]) * k / pieces, digits), round(a[1] + (b[1] - a[1]) * k / pieces, digits))
           for k in range(pieces + 1)]
    side = [track("A", p[0], p[1], q[0], q[1]) for p, q in zip(pts, pts[1:])]
    return pcb(part("P1", 110, 110, [("1", -0.5, 0, "A"), ("2", 0.5, 0, "B")]),
               part("J1", 110, 100, [("1", -0.5, 0, "A"), ("2", 0.5, 0, "B")]),
               track("A", 109.5, 110, 100, 110), *side, track("A", 97, 100, 109.5, 100),
               track("B", 110.5, 110, 120, 110), track("B", 120, 110, 120, 100), track("B", 120, 100, 110.5, 100))


# ---- boards for the DC rail check. Each has the supply at P1 and the load at J1, both pad "1", on net A,
#      and is placed off the grid on purpose.

X0, Y0 = 100.13, 100.07


def wide_track(length=20.0, w=1.0, deg=0.0, x0=X0, y0=Y0):
    """A straight track between two pads that cross its whole width, 0.5 mm long each."""
    th = math.radians(deg)
    x1, y1 = round(x0 + length * math.cos(th), 4), round(y0 - length * math.sin(th), 4)
    return pcb(pad("P1", x0, y0, "A", 0.5, w + 1, deg), pad("J1", x1, y1, "A", 0.5, w + 1, deg),
               track("A", x0, y0, x1, y1, w))


def pour_strip(length=20.0, w=3.37, along=None, slot=None):
    """A strip of pour between two pads across its whole width. `along` draws a track of that width down
    its middle as well; `slot` (mm) cuts the strip from one edge, half way along, with a slot 0.1 mm
    wide that leaves that much copper at the other edge."""
    x1, ya, yb = X0 + length, Y0 - w / 2, Y0 + w / 2
    if slot is None:
        shapes = [[(X0, ya), (x1, ya), (x1, yb), (X0, yb)]]
    else:
        xm = X0 + length / 2
        shapes = [[(X0, ya), (xm, ya), (xm, yb - slot), (xm + 0.1, yb - slot), (xm + 0.1, ya), (x1, ya), (x1, yb),
                   (X0, yb)]]
    items = [pad("P1", X0, Y0, "A", 0.5, w + 1), pad("J1", x1, Y0, "A", 0.5, w + 1), poured("A", "F.Cu", *shapes)]
    if along:
        items.append(track("A", X0, Y0, x1, Y0, along))
    return pcb(*items)


def round_pads_in_a_plane(apart=10.0, d=1.0, half=30.0):
    """Two round pads in a square of pour much larger than their spacing."""
    xc = X0 + apart / 2
    return pcb(pad("P1", X0, Y0, "A", d, d, shape="circle"), pad("J1", X0 + apart, Y0, "A", d, d, shape="circle"),
               pour("A", "F.Cu", xc - half, Y0 - half, xc + half, Y0 + half))


def bent_track(arm=15.0, w=3.0):
    """A track with one right-angle corner, each arm `arm` mm along its centre line."""
    return pcb(pad("P1", X0, Y0, "A", 0.5, w + 1), pad("J1", X0 + arm, Y0 + arm, "A", w + 1, 0.5),
               track("A", X0, Y0, X0 + arm, Y0, w), track("A", X0 + arm, Y0, X0 + arm, Y0 + arm, w))


def planes_joined_by_vias(holes=((0.0, 0.0),), drill=0.3, size=0.6, half=12.0, dx=0.0, dy=0.0):
    """A square of pour on each side, fed along its four edges (P1 to P4 on top, J1 to J4 underneath), the
    two joined only by vias at `holes`, given from the middle of the square."""
    def ring(ref, layer):
        return [pad(f"{ref}{i + 1}", x, y, "A", w, h, layer=layer) for i, (x, y, w, h) in enumerate(
            [(X0 - half, Y0, 0.6, 2 * half), (X0 + half, Y0, 0.6, 2 * half),
             (X0, Y0 - half, 2 * half, 0.6), (X0, Y0 + half, 2 * half, 0.6)])]
    return pcb(*ring("P", "F.Cu"), *ring("J", "B.Cu"),
               *[via("A", round(X0 + dx + x, 4), round(Y0 + dy + y, 4), size, drill) for x, y in holes],
               pour("A", "F.Cu", X0 - half, Y0 - half, X0 + half, Y0 + half),
               pour("A", "B.Cu", X0 - half, Y0 - half, X0 + half, Y0 + half), thickness=1.6)


def track_with_two_loads(w=1.0):
    """A track from P1 past U1 (10 mm along) to U2 (20 mm along)."""
    return pcb(pad("P1", X0, Y0, "A", 0.5, w + 1), pad("U1", X0 + 10, Y0, "A", 0.5, w + 1),
               pad("U2", X0 + 20, Y0, "A", 0.5, w + 1), track("A", X0, Y0, X0 + 20, Y0, w))


def sense_resistor(tap_in=None, tap_out=None, w=3.0):
    """A sense resistor R1 in a track `w` wide from P1 (net IN) to J1 (net OUT), with an amplifier U1
    whose pads 1 and 2 are the ends of the sense lines. Each sense line leaves from the resistor's own
    pad, or, given `tap_in` or `tap_out`, from the power track that many mm before or after the pad."""
    y, pad_w = 100.0, 1.0
    xa, xb = 107.4, 112.6                            # the resistor's two pads
    ja = xa if tap_in is None else xa - pad_w / 2 - tap_in
    jb = xb if tap_out is None else xb + pad_w / 2 + tap_out
    return pcb(pad("P1", 100, y, "IN", 0.5, w + 1), pad("J1", 120, y, "OUT", 0.5, w + 1),
               part_pads("R1", [("1", xa, y, "IN", pad_w, w), ("2", xb, y, "OUT", pad_w, w)]),
               part_pads("U1", [("1", 109, 104, "IN", 0.4, 0.4), ("2", 111, 104, "OUT", 0.4, 0.4)]),
               track("IN", 100, y, xa, y, w), track("OUT", xb, y, 120, y, w),
               track("IN", ja, y, ja, 104, 0.2), track("IN", ja, 104, 109, 104, 0.2),
               track("OUT", jb, y, jb, 104, 0.2), track("OUT", jb, 104, 111, 104, 0.2))


def part_pads(ref, pads):
    """A part with several pads of any size: pads = [(name, x, y, net, w, h)], in board coordinates."""
    ps = "".join(f' (pad "{n}" smd rect (at {x} {y}) (size {w} {h}) (layers "F.Cu") (net "{net}") (uuid "{ref}-{n}"))'
                 for n, x, y, net, w, h in pads)
    return f' (footprint "t:{ref}" (layer "F.Cu") (at 0 0) (property "Reference" "{ref}"){ps})'


# ---- boards for the heat check

def stackup(*entries):
    """The board's stack-up, top to bottom: (name, type, mm thick), then if wanted the material (or None)
    and the permittivity."""
    return " (setup (stackup " + " ".join(
        f'(layer "{e[0]}" (type "{e[1]}") (thickness {e[2]})' + (f' (material "{e[3]}")' if len(e) > 3 and e[3] else "")
        + (f" (epsilon_r {e[4]})" if len(e) > 4 else "") + ")" for e in entries) + "))"


def edge_rect(x0, y0, x1, y1):
    return (f' (gr_rect (start {x0} {y0}) (end {x1} {y1}) (stroke (width 0.1) (type solid)) (fill no)'
            f' (layer "Edge.Cuts"))')


def edge_circle(x, y, r):
    return (f' (gr_circle (center {x} {y}) (end {x + r} {y}) (stroke (width 0.1) (type solid)) (fill no)'
            f' (layer "Edge.Cuts"))')


def pour_over_pour(side=20.0, core=None):
    """A square pour on the top with a pad P1 over all of it, and the same square on the bottom. `core`
    names the material of a stack-up whose one dielectric is 1.6 mm of it; with a core the bottom is bare."""
    items = [pour("A", "F.Cu", 100, 100, 100 + side, 100 + side),
             pad("P1", 100 + side / 2, 100 + side / 2, "A", side, side)]
    if core:
        items.append(stackup(("F.Cu", "copper", 0.035), ("dielectric 1", "core", 1.6, core), ("B.Cu", "copper", 0.035)))
    else:
        items.append(pour("B", "B.Cu", 100, 100, 100 + side, 100 + side))
    return pcb(*items, thickness=1.6)


def strip_heated_at_one_end(length=60.0, w=3.0):
    """A strip of pour with a pad P1 across its first half millimetre."""
    return pcb(pour("A", "F.Cu", X0, Y0 - w / 2, X0 + length, Y0 + w / 2), pad("P1", X0 + 0.25, Y0, "A", 0.5, w))


def round_pad_in_a_wide_plane(d=2.0, half=40.0):
    return pcb(pour("A", "F.Cu", X0 - half, Y0 - half, X0 + half, Y0 + half),
               pad("P1", X0, Y0, "A", d, d, shape="circle"))


def pad_over_a_plane(with_via=True):
    """A 2 mm pad P1 on the top, a 30 mm pour of the same net on the bottom, and a via from one to the other."""
    items = [pad("P1", 110, 110, "A", 2, 2), pour("A", "B.Cu", 95, 95, 125, 125)]
    return pcb(*items, *([via("A", 110, 110)] if with_via else []))


def islands_side_by_side(gap=0.2):
    """Two 5 mm squares of pour of two nets, `gap` apart, with a pad on each."""
    return pcb(pour("A", "F.Cu", 100, 100, 105, 105), pad("P1", 102.5, 102.5, "A", 1, 1),
               pour("B", "F.Cu", 105 + gap, 100, 110 + gap, 105), pad("P2", 107.5 + gap, 102.5, "B", 1, 1))


# ---- boards for the return-path screen

def pcb4(*items):
    """A four-layer board: F.Cu, In1.Cu, In2.Cu, B.Cu."""
    return ('(kicad_pcb (version 20260206) (generator "test")\n (general (thickness 1.6))\n'
            ' (layers (0 "F.Cu" signal) (4 "In1.Cu" signal) (6 "In2.Cu" signal) (2 "B.Cu" signal))\n'
            + "\n".join(items) + "\n)\n")


def via_between(net, x, y, top="F.Cu", bottom="B.Cu", size=0.6, drill=0.3, more=""):
    """`more` can be one of the settings below."""
    return f' (via (at {x} {y}) (size {size}) (drill {drill}) (layers "{top}" "{bottom}") {more} (net "{net}"))'


def unused_lands_off(ends=True, poured=()):
    """The setting of a via or a plated hole that has no land where nothing joins it: `ends` keeps the first and the
    last, `poured` names the layers on which KiCad found that a pour joins it."""
    return (f'(remove_unused_layers yes) (keep_end_layers {"yes" if ends else "no"}) (zone_layer_connections'
            + "".join(f' "{layer}"' for layer in poured) + ")")


def plane_with_a_hole(net, layer, hole, x0=100, y0=100, x1=140, y1=120):
    """A pour x0..x1 by y0..y1 with a rectangular hole (hx0, hy0, hx1, hy1) in it, written as KiCad
    writes a hole: cut into the outline along a seam."""
    hx0, hy0, hx1, hy1 = hole
    return poured(net, layer, [(x0, y0), (hx0, y0), (hx0, hy0), (hx0, hy1), (hx1, hy1), (hx1, hy0), (hx0, hy0),
                               (hx0, y0), (x1, y0), (x1, y1), (x0, y1)])


def track_over_a_hole(hole=(119.5, 104, 120.5, 116), y=110.0, branch=False):
    """A track SIG on the top, 105 to 135 mm at height y, over a ground pour on the bottom that has a
    hole in it. `branch` adds a second track that leaves the first over the hole."""
    items = [plane_with_a_hole("GND", "B.Cu", hole), part("U1", 105, y, [("1", 0, 0, "SIG")]),
             part("U2", 135, y, [("1", 0, 0, "SIG")]), track("SIG", 105, y, 135, y)]
    if branch:
        items += [track("SIG", 120, y, 120, y + 2), part("U3", 120, y + 2, [("1", 0, 0, "SIG")])]
    return pcb(*items)


def track_over_two_pours(second="PWR", gap=0.4, end=135.0):
    """A track SIG on the top from 105 mm to `end`, over a ground pour on the bottom that stops at 120 mm.
    `second` names the net of a pour that begins `gap` further on; None leaves the bottom bare there."""
    items = [pour("GND", "B.Cu", 100, 100, 120, 120), part("U1", 105, 110, [("1", 0, 0, "SIG")]),
             part("U2", end, 110, [("1", 0, 0, "SIG")]), track("SIG", 105, 110, end, 110)]
    if second:
        items.append(pour(second, "B.Cu", 120 + gap, 100, 140, 120))
    return pcb(*items)


def layer_change(inner=("GND", "GND"), stitch=None, to="B.Cu"):
    """Four layers with a pour on each inner layer (their nets in `inner`). SIG runs on the top to a via at
    120, 110 and on from there on the layer `to`. `stitch` is how far away a GND via stands, or None."""
    items = [pour(inner[0], "In1.Cu", 100, 100, 140, 120), pour(inner[1], "In2.Cu", 100, 100, 140, 120),
             part("U1", 105, 110, [("1", 0, 0, "SIG")]), track("SIG", 105, 110, 120, 110),
             via_between("SIG", 120, 110, bottom=to), track("SIG", 120, 110, 135, 110, layer=to)]
    if stitch is not None:
        items.append(via_between("GND", 120, 110 + stitch))
    return pcb4(*items)


FOUR_LAYERS = (("F.Cu", "copper", 0.035), ("dielectric 1", "prepreg", 0.2, "FR4", 4.3), ("In1.Cu", "copper", 0.035),
               ("dielectric 2", "core", 1.0, "FR4", 4.5), ("In2.Cu", "copper", 0.035),
               ("dielectric 3", "prepreg", 0.2, "FR4", 4.3), ("B.Cu", "copper", 0.035))


def board_for_lines(*items, mask=None, ground=True, stack=FOUR_LAYERS):
    """A four-layer board with its stack-up saved in it (0.2 mm of prepreg, a 1.0 mm core, 0.2 mm of
    prepreg) and, with `ground`, a ground pour on In1.Cu from (100, 100) to (140, 120). `mask` is the
    thickness of the solder mask the stack-up names."""
    layers = list(stack or ())
    if mask:
        layers = [("F.Mask", "Top Solder Mask", mask), *layers, ("B.Mask", "Bottom Solder Mask", mask)]
    return pcb4(*([stackup(*layers)] if stack else []), *([pour("GND", "In1.Cu", 100, 100, 140, 120)] if ground else []),
                *items)


def single_line(w=0.36, layer="F.Cu", y=110.0):
    """A track SIG from J1 at 105 mm to J2 at 135 mm."""
    return [part("J1", 105, y, [("1", 0, 0, "SIG")], layer=layer), part("J2", 135, y, [("1", 0, 0, "SIG")], layer=layer),
            track("SIG", 105, y, 135, y, w=w, layer=layer)]


def pair_line(w=0.2, gap=0.15, apart=0.0, longer=0.0):
    """A pair DP and DN side by side from 105 to 135 mm. With `apart`, the last 5 mm of DN run that much
    further from DP; with `longer`, DN goes on by that much past the end of DP."""
    y2 = 110.0 + w + gap
    items = [track("DP", 105, 110, 135, 110, w=w)]
    if apart:
        items += [track("DN", 105, y2, 130, y2, w=w), track("DN", 130, y2 + apart, 135, y2 + apart, w=w)]
    else:
        items.append(track("DN", 105, y2, 135 + longer, y2, w=w))
    return items


# ---- boards for the clearance check

def side_by_side(gap, layer="F.Cu", nets=("HV", "LOW"), w=0.3, y=110.0):
    """Two tracks from x = 105 to 125 mm, `gap` mm apart from edge to edge."""
    return [track(nets[0], 105, y, 125, y, w, layer=layer),
            track(nets[1], 105, y + w + gap, 125, y + w + gap, w, layer=layer)]


def pad_beside_a_track(gap, nets=("HV", "LOW"), ref="J1", y=110.0):
    """A 1 mm square pad of the first net at (110, y) and a 0.2 mm track of the second net `gap` mm below it."""
    return [part_pads(ref, [("1", 110, y, nets[0], 1, 1)]),
            track(nets[1], 105, y + 0.5 + gap + 0.1, 125, y + 0.5 + gap + 0.1, 0.2)]


# ---- boards for the keep-out check

def rule_area(name, layers, x0, y0, x1, y1):
    """A rule area (keep-out) as KiCad saves it: an outline and what it forbids, with no fill."""
    on = f'(layer "{layers[0]}")' if len(layers) == 1 else "(layers " + " ".join(f'"{x}"' for x in layers) + ")"
    named = f' (name "{name}")' if name else ""
    return (f" (zone {on}{named} (hatch full 0.5) (keepout (tracks not_allowed) (vias not_allowed) (pads allowed)"
            f" (copperpour not_allowed) (footprints allowed)) (polygon {_pts([(x0, y0), (x1, y0), (x1, y1), (x0, y1)])}))")


def antenna_corner(notch=True, feed=True):
    """A chip antenna ANT1 in the corner of a four-layer board, with its feed and a matching capacitor C9,
    a ground plane on In1.Cu that is notched under it (or not), a supply plane on In2.Cu that is not, and
    a track that passes under it on B.Cu."""
    ground = [(100, 100), (132, 100), (132, 106), (140, 106), (140, 122), (100, 122)] if notch else [
        (100, 100), (140, 100), (140, 122), (100, 122)]
    items = [poured("GND", "In1.Cu", ground), pour("+3V3", "In2.Cu", 100, 100, 140, 122),
             part_pads("ANT1", [("1", 134, 103, "ANT_FEED", 0.8, 1.2), ("2", 138, 103, "", 0.8, 1.2)]),
             part_pads("C9", [("1", 134, 105.4, "ANT_FEED", 0.5, 0.5), ("2", 133, 105.4, "GND", 0.5, 0.5)]),
             track("LED_K", 124, 104, 139, 104, 0.25, layer="B.Cu")]
    if feed:
        items += [track("ANT_FEED", 134, 103, 134, 110, 0.3), track("ANT_FEED", 134, 110, 126, 110, 0.3)]
    return items


def two_loops(gap=5.0, a=20.0, b=10.0, w=0.3, second=("C", "D")):
    """Two track rectangles a x b side by side, `gap` mm apart from centre line to centre line in y. The
    first is rectangle_loop (P1 the port, J1 a short, nets A and B), the second the same shape below it
    with P2 and J2 on the nets in `second`."""
    x0, y0 = 100.0, 100.0
    items = []
    for k, (p, j, (na, nb)) in enumerate((("P1", "J1", ("A", "B")), ("P2", "J2", second))):
        y = y0 + k * (b + gap)
        items += [part(p, x0 + a / 2, y + b, [("1", -0.5, 0, na), ("2", 0.5, 0, nb)]),
                  part(j, x0 + a / 2, y, [("1", -0.5, 0, na), ("2", 0.5, 0, nb)]),
                  track(na, x0 + a / 2 - 0.5, y + b, x0, y + b, w), track(na, x0, y + b, x0, y, w),
                  track(na, x0, y, x0 + a / 2 - 0.5, y, w),
                  track(nb, x0 + a / 2 + 0.5, y + b, x0 + a, y + b, w), track(nb, x0 + a, y + b, x0 + a, y, w),
                  track(nb, x0 + a, y, x0 + a / 2 + 0.5, y, w)]
    return pcb(*items)


def shared_return(w=0.3):
    """Two loops that share 10 mm of their return. One GND track runs along y = 110 from x = 100 to 130.
    Loop 1: P1 (A to GND) at x = 100, J1 (A to GND) at x = 120, its A track along y = 100. Loop 2: J2 (C to
    GND) at x = 110, P2 (C to GND) at x = 130, its C track along y = 104. GND from x = 110 to 120 is in both."""
    return pcb(
        part("P1", 100, 105, [("1", 0, -5, "A"), ("2", 0, 5, "GND")]),
        part("J1", 120, 105, [("1", 0, -5, "A"), ("2", 0, 5, "GND")]),
        part("J2", 110, 107, [("1", 0, -3, "C"), ("2", 0, 3, "GND")]),
        part("P2", 130, 107, [("1", 0, -3, "C"), ("2", 0, 3, "GND")]),
        track("A", 100, 100, 120, 100, w), track("C", 110, 104, 130, 104, w), track("GND", 100, 110, 130, 110, w))


def track_out_and_back(reach=15.0, w=0.3):
    """A loop whose track runs far from its parts: P1 and J1 sit 4 mm apart, and the track between them
    goes `reach` mm out and back, over a GND pour on the bottom that P1 and J1 reach through a via each."""
    return pcb(*_out_and_back(reach, w))


def _out_and_back(reach, w):
    x0, y0 = 100.0, 100.0
    return [part("P1", x0, y0, [("1", 0, 0, "SIG"), ("2", 0, 1.0, "GND")]),
            part("J1", x0 + 4, y0, [("1", 0, 0, "SIG"), ("2", 0, 1.0, "GND")]),
            track("SIG", x0, y0, x0, y0 - reach, w), track("SIG", x0, y0 - reach, x0 + 4, y0 - reach, w),
            track("SIG", x0 + 4, y0 - reach, x0 + 4, y0, w),
            via("GND", x0, y0 + 1.0), via("GND", x0 + 4, y0 + 1.0),
            pour("GND", "B.Cu", x0 - 10, y0 - reach - 6, x0 + 14, y0 + 6)]


def out_and_back_beside(reach=8.0, w=0.3):
    """track_out_and_back, with a second loop of its own nets beside the far end of its track: P2 and J2
    at x = 110 and 113, y = 92 to 93, joined by a C track that goes 3 mm further out (y = 89) and back."""
    x, y = 110.0, 100.0 - reach
    return pcb(*_out_and_back(reach, w),
               part("P2", x, y, [("1", 0, 0, "C"), ("2", 0, 1.0, "D")]),
               part("J2", x + 3, y, [("1", 0, 0, "C"), ("2", 0, 1.0, "D")]),
               track("C", x, y, x, y - 3, w), track("C", x, y - 3, x + 3, y - 3, w), track("C", x + 3, y - 3, x + 3, y, w),
               track("D", x, y + 1.0, x + 3, y + 1.0, w))


# ---- the same board as another KiCad saves it

def dump(node):
    """The text of a parsed S-expression."""
    if isinstance(node, list):
        return "(" + " ".join(map(dump, node)) + ")"
    return '"' + node.replace("\\", "\\\\").replace('"', '\\"') + '"' if isinstance(node, Q) else str(node)


def nodes(node):
    """The node and every node inside it."""
    yield node
    for c in node:
        if isinstance(c, list):
            yield from nodes(c)


def saved_by(text, kicad):
    """The text of a board made here as KiCad 9, 10 or 11 saves it: 9 numbers the nets, 11 gives a footprint a
    (transform ...) and keeps its rule areas in the footprint's own frame."""
    root = parse(text)
    if val(root, "version") != FORMATS[10]:
        return text
    find(root, "version")[1] = FORMATS[kicad]
    if kicad == 9:
        number = {"": "0"}
        for n in list(nodes(root)):
            net = find(n, "net")
            if net is not None:
                name, no = net[1], number.setdefault(net[1], str(len(number)))
                net[1:] = [no, name] if n[0] == "pad" else [no]
                if n[0] == "zone":
                    n.insert(n.index(net) + 1, ["net_name", name])
        at = root.index(find(root, "layers")) + 1
        root[at:at] = [["net", no, Q(name)] for name, no in number.items()]
    if kicad == 11:
        for fp in findall(root, "footprint"):
            at = find(fp, "at")
            x, y, angle = (*map(float, at[1:]), 0.0)[:3]
            at[:] = ["transform", ["translate", *at[1:3]], ["rotate", angle], ["scale", 1, 1]]
            c, s = math.cos(math.radians(angle)), math.sin(math.radians(angle))
            for xy in (n for zone in findall(fp, "zone") for n in nodes(zone) if n[0] == "xy"):
                dx, dy = float(xy[1]) - x, float(xy[2]) - y
                xy[1:] = dx * c - dy * s, dx * s + dy * c
    return dump(root)
