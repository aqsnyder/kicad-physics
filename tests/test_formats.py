"""What the formats of KiCad 9, 10 and 11 do not share, and copper that a board of any of them can hold. The other
tests that read a board run once in each format (conftest.py)."""
import math

import pytest
from shapely.geometry import Point

from kicad_physics import board
from kicad_physics.geometry import Copper

from boards import (FORMATS, custom_part, pcb, pcb4, pour, rectangle_loop, rule_area, saved_by, stackup, track,
                    unused_lands_off, via, via_between)


def load(tmp_path, *items, kicad=11):
    """The board of these items, given as that KiCad writes them."""
    p = tmp_path / "t.kicad_pcb"
    p.write_text(pcb(*items).replace(FORMATS[10], FORMATS[kicad]))
    return board.load(p)


def footprint(*items, place="(at 100 50)"):
    return f'(footprint "t:U1" (layer "F.Cu") {place} (property "Reference" "U1") ' + " ".join(items) + ")"


def smd(name, x, y, w, h, angle=0, shape="rect", kind="smd", more=""):
    return f'(pad "{name}" {kind} {shape} (at {x} {y} {angle}) (size {w} {h}) (layers "F.Cu") (net "A") {more})'


def box(pts):
    xs, ys = zip(*pts)
    return min(xs), min(ys), max(xs), max(ys)


def around(x0, y0, x1, y1):
    return pytest.approx((x0, y0, x1, y1), abs=0.003)


SCALED = "(transform (translate 100 50) (rotate 90) (scale 2 0.5))"


# ---- the three formats

@pytest.mark.parametrize("kicad", FORMATS)
def test_a_board_reads_the_same_in_every_format(tmp_path, kicad):
    p, q = tmp_path / "a.kicad_pcb", tmp_path / "b.kicad_pcb"
    p.write_text(rectangle_loop())
    q.write_text(saved_by(rectangle_loop(), kicad))
    a, b = board.load(p), board.load(q)
    assert (a.pads, a.tracks, a.stack, a.z) == (b.pads, b.tracks, b.stack, b.z) and len(b.pads) == 4
    assert b.version.startswith(FORMATS[kicad])


def test_the_nets_of_kicad_9_are_numbers(tmp_path):
    b = load(tmp_path, '(net 0 "") (net 1 "GND") (net 2 "A")',
             '(segment (start 0 0) (end 1 0) (width 0.2) (layer "F.Cu") (net 2))',
             '(via (at 1 0) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") (net 1))',
             '(zone (net 1) (net_name "GND") (layer "B.Cu")'
             ' (filled_polygon (layer "B.Cu") (pts (xy 0 0) (xy 1 0) (xy 1 1))))', kicad=9)
    assert (b.tracks[0].net, b.vias[0].net, b.fills[0].net) == ("A", "GND", "GND")


def test_a_scaled_footprint_is_scaled_then_turned_then_moved(tmp_path):
    pads = [smd("1", 1, 2, 1, 0.4, 90), smd("2", 1, 2, 1, 0.4, 180), smd("3", 1, 2, 1, 0.4, 135),
            smd("4", 1, 2, 1, 1, 90, "circle", "thru_hole", "(drill 0.4)")]
    b = load(tmp_path, footprint(*pads, place=SCALED))
    along, across, between, ring = (b.pad("U1", n) for n in "1234")
    assert (along.x, along.y) == pytest.approx((101, 48))
    assert (along.w, along.h, along.angle) == pytest.approx((2, 0.2, 90))
    assert (across.w, across.h, across.angle) == pytest.approx((0.5, 0.8, 180))
    assert (between.w, between.h) == pytest.approx((1.25, 0.5))            # at 45 degrees: the mean of the two scales
    assert (ring.w, ring.h, ring.drill) == pytest.approx((1.25, 1.25, 0.5))


def test_the_outlines_of_a_custom_pad_scale_with_its_footprint(tmp_path):
    arm = custom_part("U1", 100, 50, "A", [(-0.2, -0.2), (3, -0.2), (3, 0.2), (-0.2, 0.2)], rot=90, width=0.1)
    pad = load(tmp_path, arm.replace("(at 100 50 90)", SCALED)).pad("U1", "1")
    assert box(pad.polys[0]) == around(99.9, 44, 100.1, 50.4)
    assert pad.pgrow == (0.05,)                                            # KiCad leaves the stroke as wide as it is


def test_a_rule_area_in_a_footprint_is_in_the_footprints_frame_from_kicad_11(tmp_path):
    area = rule_area("", ["F.Cu"], 1, 2, 3, 4)
    (a,) = load(tmp_path, footprint(area, place=SCALED)).areas
    assert a.ref == "U1" and box(a.pts) == around(101, 44, 102, 48)
    for kicad in (9, 10):
        (a,) = load(tmp_path, footprint(area, place="(at 100 50 90)"), kicad=kicad).areas
        assert box(a.pts) == around(1, 2, 3, 4)


def test_a_board_an_early_kicad_9_wrote_with_a_parenthesis_left_out_is_read(tmp_path):
    teardrops = "(teardrops (best_length_ratio 0.5) (curved_edges no)filter_ratio 0.9) (enabled yes))"
    b = load(tmp_path, footprint(smd("1", 0, 0, 1, 1, more=teardrops), smd("2", 2, 0, 1, 1)), kicad=9)
    assert sorted(b.pads) == [("U1", "1"), ("U1", "2")]


def test_a_file_that_is_cut_short_or_has_a_parenthesis_too_many_is_refused(tmp_path):
    p = tmp_path / "t.kicad_pcb"
    for text in (rectangle_loop().rstrip()[:-1], rectangle_loop() + ")"):
        p.write_text(text)
        with pytest.raises(ValueError, match="unbalanced parentheses"):
            board.load(p)


# ---- shapes

ELLIPSE = "(center 10 20) (major_radius 6) (minor_radius 3)"


def shape(kind, where, layer, net="", fill="no"):
    """A shape drawn with a line 0.2 mm wide."""
    return (f'({kind} {where} (stroke (width 0.2) (type solid)) (fill {fill}) (layer "{layer}")'
            + (f' (net "{net}"))' if net else ")"))


def test_ellipses_and_rounded_rectangles_make_the_outline_of_the_board(tmp_path):
    whole, half, rounded = load(
        tmp_path, shape("gr_ellipse", f"{ELLIPSE} (rotation_angle 90)", "Edge.Cuts"),
        shape("gr_ellipse_arc", f"{ELLIPSE} (rotation_angle 0) (start_angle 270) (end_angle 90)", "Edge.Cuts"),
        shape("gr_rect", "(start 0 0) (end 10 4) (radius 1)", "Edge.Cuts")).edge
    assert box(whole) == around(7, 14, 13, 26) and whole[0] == whole[-1]
    assert box(half) == around(10, 17, 16, 23)
    assert (half[0], half[-1]) == (pytest.approx((10, 17)), pytest.approx((10, 23)))
    assert box(rounded) == around(0, 0, 10, 4) and rounded[0] == rounded[-1]
    corner = min(rounded, key=lambda p: math.hypot(*p))                    # nearest the corner the rounding takes off
    assert math.hypot(*corner) == pytest.approx(math.sqrt(2) - 1, abs=0.003)


def test_ellipses_and_rounded_rectangles_are_copper(tmp_path):
    b = load(tmp_path, shape("gr_ellipse", f"{ELLIPSE} (rotation_angle 30)", "F.Cu", "A", "yes"),
             shape("gr_rect", "(start 30 0) (end 40 4) (radius 1)", "F.Cu", "B", "yes"),
             shape("gr_ellipse_arc", f"{ELLIPSE} (rotation_angle 0) (start_angle 0) (end_angle 90)", "B.Cu", "C"))
    c = Copper(b)
    assert not b.notes[1:]                                                 # the first says that there is no stack-up
    assert c.layer("A", "F.Cu").union().area == pytest.approx(math.pi * 6.1 * 3.1, rel=0.002)
    assert c.layer("B", "F.Cu").union().area == pytest.approx(10.2 * 4.2 - (4 - math.pi) * 1.1 ** 2, rel=0.001)
    arc = [t for t in b.tracks if t.net == "C"]
    assert (arc[0].x1, arc[0].y1, arc[-1].x2, arc[-1].y2) == pytest.approx((16, 20, 10, 23))


def test_the_outline_can_be_drawn_in_a_footprint(tmp_path):
    slot = shape("fp_rect", "(start 1 2) (end 3 4)", "Edge.Cuts")
    assert box(load(tmp_path, footprint(slot, place=SCALED)).edge[0]) == around(101, 44, 102, 48)
    assert box(load(tmp_path, footprint(slot, place="(at 100 50 90)"), kicad=9).edge[0]) == around(102, 47, 104, 49)


# ---- pads, zones and vias

def test_a_non_component_pad_and_a_thieving_zone_are_copper(tmp_path):
    thieving = pour("", "F.Cu", 100, 60, 104, 62).replace('(zone (net "")', "(zone (fill yes (mode thieving))")
    b = load(tmp_path, footprint(smd("1", 0, 0, 1, 1, kind="non_component")), thieving)
    assert b.pad("U1", "1").layers == ("F.Cu",) and b.pad("U1", "1").net == "A"
    assert [(f.net, f.layer, f.kind) for f in b.fills] == [("", "F.Cu", "zone")] and not b.notes[1:]


def test_the_vias_of_a_stack_are_vias_like_any_other(tmp_path):
    first, second = (f'(via micro (at {x} 100) (size 0.3) (drill 0.1) (layers {layers}) (net "A") (uuid "{name}"))'
                     for name, x, layers in (("v1", 100, '"F.Cu" "In1.Cu"'), ("v2", 100.3, '"In1.Cu" "In2.Cu"')))
    b = load(tmp_path, first, second, '(generated (type via_stack) (layer "F.Cu") (members "v1" "v2"))')
    assert [(v.x, v.layers) for v in b.vias] == [(100, ("F.Cu", "In1.Cu")), (100.3, ("In1.Cu", "In2.Cu"))]


def test_copper_that_stands_off_its_hole_is_where_the_copper_is(tmp_path):
    pad = smd("1", 1, 0, 2, 1, 90, kind="thru_hole", more="(drill oval 0.6 1 (offset 0.5 0.1))")
    b = load(tmp_path, footprint(pad, place="(at 100 50 90)"), kicad=10)
    p = b.pad("U1", "1")
    assert (p.x, p.y, p.w, p.h, p.drill) == pytest.approx((100.1, 48.5, 2, 1, 0.6))
    assert len(b.notes) == 2 and "1 through-hole pads with the hole off their middle" in b.notes[1]


def test_a_hole_with_no_copper_round_it_is_not_copper(tmp_path):
    pads = [("bare", 3, "circle", "3"), ("ring", 5, "circle", "3"), ("slot", 3, "oval", "oval 3 4"),
            ("corners", 3, "rect", "3")]
    b = load(tmp_path, footprint(*(smd(name, 9 * k, 0, d, d, shape=shape, kind="np_thru_hole", more=f"(drill {drill})")
                                   for k, (name, d, shape, drill) in enumerate(pads))))
    assert [p.name for p in b.all_pads() if not p.layers] == ["bare", "slot"]
    assert [p.name for p in Copper(b).layer("A", "F.Cu").pads] == ["ring", "corners"]


def custom(*primitives):
    """A pad of 0.4 x 0.4 mm with these shapes on it."""
    return footprint(smd("1", 0, 0, 0.4, 0.4, 90, shape="custom", more=f"(primitives {' '.join(primitives)})"),
                     place="(at 100 50 90)")


def test_what_a_custom_pad_draws_with_a_line_is_copper_as_wide_as_the_line(tmp_path):
    ring = "(gr_circle (center 4 0) (end 6 0) (width 0.5) (fill no))"
    b = load(tmp_path, custom(ring, "(gr_line (start 0 0) (end 1 0) (width 0.5))", "(gr_bbox (start 0 0) (end 9 9))"),
             kicad=10)
    (copper,) = Copper(b).layer("A", "F.Cu").skel
    assert copper.area == pytest.approx(2 * math.pi * 2 * 0.5 + 1 * 0.5 + math.pi * 0.25 ** 2, abs=0.01)
    assert copper.bounds == around(97.75, 43.75, 102.25, 50.25)
    assert not copper.covers(Point(100, 46)) and not b.notes[1:]


def test_a_polygon_that_says_nothing_of_its_fill_is_filled(tmp_path):
    outline = "(gr_poly (pts (xy 0 0) (xy 3 0) (xy 3 3)) (width 0.1))"
    b = load(tmp_path, custom(outline), outline[:-1] + ' (layer "B.Cu"))', kicad=10)
    assert len(b.pad("U1", "1").polys) == 1 and [f.kind for f in b.fills] == ["graphic"]


# ---- lands that are left out

def bare(tmp_path, *items):
    """The layers on which each pad or via of a four-layer board has no land, by where it stands."""
    p = tmp_path / "t.kicad_pcb"
    p.write_text(pcb4(*items))
    b = board.load(p)
    return {(o.x, o.y): "".join(layer[:3] for layer in o.bare) for o in b.vias + b.all_pads()}


def test_a_land_is_left_out_where_nothing_joins_it(tmp_path):
    off = unused_lands_off()
    found = bare(tmp_path, via_between("A", 1, 0), via_between("A", 2, 0, more=off),
                 via_between("A", 3, 0, more=unused_lands_off(ends=False)), track("A", 3, 0, 3, 5),
                 via_between("A", 4, 0, more=unused_lands_off(poured=["In2.Cu"])),
                 via_between("A", 5, 0, more="(start_end_only yes)"), track("A", 5, 0, 5, 5, layer="In1.Cu"),
                 via_between("A", 7, 0, bottom="In2.Cu", more=off), track("A", 7, 0, 7, 5, layer="In1.Cu"),
                 via_between("A", 8, 0, more=off), track("B", 8, 0, 8, 5, layer="In1.Cu"),
                 via_between("A", 9, 0, more=off), track("A", 9.4, 0, 9.4, 5, layer="In1.Cu"))
    assert found == {(1, 0): "", (2, 0): "In1In2", (3, 0): "In1In2B.C", (4, 0): "In1", (5, 0): "In1In2", (7, 0): "",
                     (8, 0): "In1In2", (9, 0): "In1In2"}         # the last track reaches the land and not the hole


def test_a_via_or_a_pad_that_touches_another_joins_it_on_each_layer(tmp_path):
    off = unused_lands_off()
    found = bare(tmp_path, via_between("A", 1, 0, more=off), via_between("A", 1.5, 0),
                 via_between("A", 4, 0, more=off), via_between("A", 4.5, 0, bottom="In1.Cu"),
                 via_between("A", 7, 0, more=off), via_between("A", 7.7, 0))
    assert [found[x, 0] for x in (1, 4, 7)] == ["", "In2", "In1In2"]


def test_with_no_land_the_wall_of_the_hole_is_the_copper(tmp_path):
    slot = smd("1", 0, 0, 3, 2, 90, shape="oval", kind="thru_hole", more=f"(drill oval 2 1) {unused_lands_off()}")
    p = tmp_path / "t.kicad_pcb"
    p.write_text(pcb4(via_between("A", 1, 0, more=unused_lands_off()),
                      footprint(slot.replace('"F.Cu"', '"*.Cu"'), place="(at 100 50 90)")))
    c = Copper(board.load(p))
    (outer, _), (inner, _) = (sorted((g.buffer(r).bounds for g, r in zip(c.layer("A", q).skel, c.layer("A", q).r)),
                                     reverse=True) for q in ("F.Cu", "In1.Cu"))
    assert outer == around(99, 48.5, 101, 51.5) and inner == around(99.5, 49, 100.5, 51)
    assert [c.layer("A", q).r[-1] for q in ("F.Cu", "In1.Cu", "B.Cu")] == [0.3, 0.15, 0.3]


# ---- the stack-up

def test_every_sheet_of_a_dielectric_counts(tmp_path):
    core = ("dielectric 1", "core", 0.2, "FR4", 4.4)
    two = stackup(("F.Cu", "copper", 0.035), core, ("B.Cu", "copper", 0.035)).replace(
        "(epsilon_r 4.4)", '(epsilon_r 4.4) addsublayer (thickness 0.1) (material "PP") (epsilon_r 4.1)')
    b = load(tmp_path, two)
    assert [(s["name"], s["type"], s["thickness"], s["material"], s["epsilon_r"]) for s in b.stack[1:3]] == [
        ("dielectric 1, sheet 1", "core", 0.2, "FR4", 4.4), ("dielectric 1, sheet 2", "core", 0.1, "PP", 4.1)]
    assert b.z["F.Cu"] - b.z["B.Cu"] == pytest.approx(0.335)


# ---- what is left out or simplified is said

ENDS = "(start 0 0) (end 5 0) (start_shape arrow (length 1.2) (width 1))"


@pytest.mark.parametrize("item, says", [
    (shape("gr_line", ENDS, "F.Cu", "A"), "1 line endings of copper graphics"),
    (shape("gr_rect", "(start 0 0) (end 5 5)", "F.Cu", "A", "cross_hatch"), "1 hatched copper graphics"),
    ('(gr_text "V1" (at 5 5) (layer "F.Cu"))', "1 texts, dimensions, tables and barcodes on copper"),
    (footprint('(fp_text user "V1" (at 0 0) (layer "B.Cu"))'), "1 texts, dimensions, tables and barcodes on copper"),
    (via("A", 0, 0).replace("(net", "(padstack (mode front_inner_back)) (net"), "1 vias with a per-layer padstack"),
    (via("A", 0, 0).replace("(net", "(backdrill (size 0.6)) (net"), "1 backdrilled, counterbored or countersunk pads"),
    (footprint(smd("1", 0, 0, 1, 1, kind="thru_hole", more="(drill 0.5) (front_post_machining counterbore (size 2))")),
     "1 backdrilled, counterbored or countersunk pads"),
    (footprint(shape("fp_line", "(start 0 0) (end 1 0)", "F.Cu")), "1 copper shapes drawn inside footprints")])
def test_what_is_not_read_is_in_the_notes(tmp_path, item, says):
    notes = load(tmp_path, item, track("A", 0, 0, 5, 0)).notes[1:]
    assert len(notes) == 1 and says in notes[0]


def test_text_that_is_not_copper_is_no_note(tmp_path):
    b = load(tmp_path, '(gr_text "V1" (at 5 5) (layer "F.SilkS"))',
             footprint('(property "Value" "X" (at 0 0) (layer "F.Cu") (hide yes))'))
    assert not b.notes[1:]
