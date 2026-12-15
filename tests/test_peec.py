"""The PyPEEC cross-check: the voxels of a loop, and PyPEEC against FastHenry on the textbook boards."""
import json

import numpy as np
import pytest

from kicad_physics import board, cli
from kicad_physics.checks import loop
from kicad_physics.geometry import Copper
from kicad_physics.solvers import fasthenry, peec

from boards import part, pcb, rectangle_loop, track, trace_over_pinched_plane, trace_over_plane

try:
    fasthenry.find_binary()
    HAVE_FASTHENRY = True
except fasthenry.SolverError:
    HAVE_FASTHENRY = False
both = pytest.mark.skipif(not (HAVE_FASTHENRY and peec.version()), reason="needs fasthenry and PyPEEC")


def voxels(tmp_path, text, dx, port="P1:1-2", path=("J1:2-1",)):
    p = tmp_path / "t.kicad_pcb"
    p.write_text(text)
    b = board.load(p)
    cu = Copper(b)
    m = loop.build(b, port, list(path), copper=cu)
    return b, m, peec.model(b, cu, m.nets, m.pads, m.region, dx)


@pytest.mark.parametrize("dx, across", [(0.1, 3), (0.05, 6)])
def test_a_track_keeps_its_width_in_voxels(tmp_path, dx, across):
    _, _, (g, names, _, _) = voxels(tmp_path, trace_over_plane(plane=False), dx)
    sig = names.index("F.Cu|SIG")
    ix = g.cell(110.0, 100.0)[0]
    assert (g.owner[ix, :, g.rows["F.Cu"][0]] == sig).sum() == across        # 0.3 mm across, on any grid offset


def test_the_parts_stand_off_the_board_and_touch_only_their_pads(tmp_path):
    _, m, (g, names, terminals, _) = voxels(tmp_path, rectangle_loop(), 0.1)
    row = g.rows["F.Cu"][0]
    part = names.index("part")
    assert (g.owner[:, :, row - 2] == part).sum() >= 10                       # J1's bar, 1 mm long
    posts = np.argwhere(g.owner[:, :, row - 1] >= 0)
    j1 = {g.cell(p.x, p.y) for p in m.pads[1]}
    p1 = {g.cell(p.x, p.y) for p in m.pads[0]}
    assert {tuple(x) for x in posts} == j1 | p1                               # a post on each pad, nothing else
    assert {int(g.owner[i, j, row - 1]) for i, j in p1} == set(terminals)     # the port's posts are the terminals


def test_a_via_is_a_column_through_the_board(tmp_path):
    b, _, (g, names, _, _) = voxels(tmp_path, trace_over_plane(), 0.1)
    via = names.index("via|GND")
    i, j = g.cell(100.0, 101.0)
    top, bottom = g.rows["F.Cu"][0], g.rows["B.Cu"][0]
    assert (g.owner[i, j, top:bottom + 1] == via).all()                       # from F.Cu down to B.Cu
    assert g.rows["B.Cu"][0] - g.rows["F.Cu"][0] == round(1.0 / b.t["F.Cu"])  # 1 mm of board in 35 um rows


def test_two_nets_closer_than_a_voxel_are_kept_apart(tmp_path):
    text = pcb(part("P1", 100, 100, [("1", 0, 0, "A"), ("2", 0, 1.0, "B")]),
               part("J1", 110, 100, [("1", 0, 0, "A"), ("2", 0, 1.0, "B")]),
               track("A", 100, 100, 110, 100, 0.3), track("B", 100, 101, 110, 101, 0.3),
               track("B", 104, 100.35, 106, 100.35, 0.3))                   # 0.05 mm from A
    _, _, (g, names, _, notes) = voxels(tmp_path, text, 0.1)
    plane = g.owner[:, :, g.rows["F.Cu"][0]]
    a, b = names.index("F.Cu|A"), names.index("F.Cu|B")
    for axis in (0, 1):
        x, y = plane.take(range(plane.shape[axis] - 1), axis=axis), plane.take(range(1, plane.shape[axis]), axis=axis)
        assert not (((x == a) & (y == b)) | ((x == b) & (y == a))).any()
    assert "left empty, to keep the nets apart" in notes[0]


def test_the_box_grows_along_the_tracks_that_close_the_loop(tmp_path):
    _, m, (g, _, _, notes) = voxels(tmp_path, rectangle_loop(), 0.1)
    assert m.region[0] > 100 and g.reach[0] <= 99.85 and g.reach[2] >= 120.15    # the rectangle's sides
    assert not notes                                                           # tracks are followed, pours are not widened


def test_a_neck_finer_than_the_voxels_is_said(tmp_path):
    with pytest.raises(peec.PeecError, match="narrower than a voxel"):
        voxels(tmp_path, trace_over_pinched_plane(), 0.5)


@both
@pytest.mark.parametrize("text, freq, rel", [
    (rectangle_loop(), 1e6, 0.01),                    # 51.6 nH
    (trace_over_plane(plane=False), 1e7, 0.01),       # 37.8 nH, the return beside it
    (trace_over_plane(), 1e7, 0.02),                  # 14.0 nH, over a pour through two vias
])
def test_pypeec_agrees_with_fasthenry(tmp_path, text, freq, rel):
    p = tmp_path / "t.kicad_pcb"
    p.write_text(text)
    b = board.load(p)
    r = loop.run(b, {"name": "x", "port": "P1:1-2", "path": ["J1:2-1"], "freq": freq}, {})
    m = loop.build(b, "P1:1-2", ["J1:2-1"], freq=freq)
    loop.cross_check(b, r, m, Copper(b), 0.1)
    cc = r["cross_check"]
    assert cc["L_nH"] == pytest.approx(r["L_nH"], rel=rel) and abs(cc["apart_pct"]) <= 100 * rel
    assert cc["R_mOhm"] == pytest.approx(r["R_mOhm"], rel=0.1) and cc["solver"].startswith("PyPEEC ")


@both
def test_the_loops_command_cross_checks(tmp_path, capsys):
    board_file = tmp_path / "t.kicad_pcb"
    board_file.write_text(rectangle_loop())
    (tmp_path / "t.physics.toml").write_text('freq = 1e6\n[[loop]]\nname = "big"\nport = "P1:1-2"\npath = ["J1:2-1"]\n')
    assert cli.main(["loops", str(board_file), "--cross-check"]) == 0
    out = capsys.readouterr().out
    assert "| Loop | L (nH) | PyPEEC (nH) | Limit (nH) |" in out and "| big | 51.6 | 51.5 (-0.1 %) |" in out
    folder = tmp_path / "t.physics" / "loops"
    summary = json.loads((folder / "summary.json").read_text())
    cc = summary["loops"][0]["cross_check"]
    assert cc["voxel_mm"] == 0.1 and cc["voxels"] > 1000 and "checked with PyPEEC" in summary["solver"]
    assert "| Checked with PyPEEC" in (folder / "report.md").read_text()


def test_cross_check_without_pypeec_says_how_to_get_it(tmp_path, capsys, monkeypatch):
    if not HAVE_FASTHENRY:
        pytest.skip("fasthenry not installed")
    monkeypatch.setattr(peec, "version", lambda: None)
    (tmp_path / "t.kicad_pcb").write_text(rectangle_loop())
    (tmp_path / "t.physics.toml").write_text('[[loop]]\nname = "big"\nport = "P1:1-2"\npath = ["J1:2-1"]\n')
    assert cli.main(["loops", str(tmp_path / "t.kicad_pcb"), "--cross-check"]) == 2
    assert "pip install pypeec" in capsys.readouterr().err
