import math

import pytest

from kicad_physics import board
from kicad_physics.checks import loop as model
from kicad_physics.sexpr import parse

from boards import (pad_on_a_finger, part, pcb, rectangle_loop, trace_over_pinched_plane, trace_with_a_far_return,
                    track)

pytestmark = pytest.mark.usefixtures("each_kicad")


def write(tmp_path, text):
    p = tmp_path / "t.kicad_pcb"
    p.write_text(text)
    return board.load(p)


def test_sexpr_keeps_quoted_strings_apart():
    t = parse('(a "1" 1 (b "x y" "q\\"q"))')
    assert t[1] == "1" and type(t[1]).__name__ == "Q" and type(t[2]) is str
    assert t[3][1] == "x y" and t[3][2] == 'q"q'


def test_pad_position_follows_footprint_rotation(tmp_path):
    # KiCad turns counter-clockwise on screen with y down: a pad at +x lands at -y after 90 degrees
    b = write(tmp_path, pcb(part("R1", 10, 20, [("1", 1.0, 0, "A")], rot=90)))
    p = b.pad("R1", "1")
    assert (round(p.x, 6), round(p.y, 6)) == (10.0, 19.0)


def test_stack_and_counts(tmp_path):
    b = write(tmp_path, rectangle_loop())
    assert b.copper == ["F.Cu", "B.Cu"]
    assert b.z["F.Cu"] == 0 and b.z["B.Cu"] == -1.0
    assert len(b.tracks) == 6 and len(b.pads) == 4


def test_steps_that_do_not_chain_are_refused(tmp_path):
    b = write(tmp_path, rectangle_loop())
    with pytest.raises(model.LoopError, match="don't form a loop"):
        model.build(b, "P1:1-2", ["J1:1-2"])          # J1 entered at the wrong pad


def test_open_loop_names_the_hop(tmp_path):
    text = rectangle_loop().replace(track("B", 120.0, 110.0, 120.0, 100.0), "")
    b = write(tmp_path, text)
    with pytest.raises(model.LoopError, match="no copper on B from P1 pad 2 to J1 pad 2"):
        model.build(b, "P1:1-2", ["J1:2-1"])


def test_unknown_pad_lists_the_real_ones(tmp_path):
    b = write(tmp_path, rectangle_loop())
    with pytest.raises(model.LoopError, match="J1 has no pad '3'"):
        model.build(b, "P1:1-2", ["J1:3-1"])


# ---- the loop model: it must join what the copper joins

def test_the_box_grows_until_the_pour_closes_the_loop(tmp_path):
    b = write(tmp_path, trace_with_a_far_return(reach=12.0))
    m = model.build(b, "P1:1-2", ["J1:2-1"], margin=4.0, mesh=0.5)
    assert m.margin > 4.0 and m.region[3] >= 112.0
    assert any("margin raised from 4" in n for n in m.notes)


def test_a_neck_between_grid_nodes_is_bridged_not_lost(tmp_path):
    m = model.build(write(tmp_path, trace_over_pinched_plane()), "P1:1-2", ["J1:2-1"], mesh=0.5)
    assert m.mesh == 0.5 and any("1 neck(s)" in n for n in m.notes)
    whole = model.build(write(tmp_path, trace_over_pinched_plane(pinched=False)), "P1:1-2", ["J1:2-1"], mesh=0.5)
    assert not whole.notes


def test_a_pour_in_two_pieces_leaves_the_loop_open(tmp_path):
    b = write(tmp_path, trace_over_pinched_plane(neck=False))
    with pytest.raises(model.LoopError, match="no copper on GND from P1 pad 2 to J1 pad 2"):
        model.build(b, "P1:1-2", ["J1:2-1"])


def test_a_pad_far_from_any_grid_node_still_reaches_its_pour(tmp_path):
    m = model.build(write(tmp_path, pad_on_a_finger()), "P1:1-2", ["J1:2-1"], mesh=1.0)
    assert m.mesh == 1.0 and any("1 pad or via connection(s)" in n for n in m.notes)
