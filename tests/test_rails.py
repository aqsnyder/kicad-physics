"""The DC rail check against textbook resistances, and its command."""
import json
import math

import pytest

from kicad_physics import board, cli
from kicad_physics.checks import rail, sense
from kicad_physics.solvers import dc

from boards import (bent_track, pad, pcb, planes_joined_by_vias, pour_strip, round_pads_in_a_plane,
                    sense_resistor, track, track_with_two_loads, wide_track)

SIGMA = 5.8e4            # S/mm, copper at 20 °C


def load(tmp_path, text):
    p = tmp_path / "t.kicad_pcb"
    p.write_text(text)
    return board.load(p)


def solve(tmp_path, text, mesh=0.25, **rl):
    """One rail from P1 to J1 at 1 A and 20 °C unless told otherwise. Returns (board, result)."""
    b = load(tmp_path, text)
    table = {"name": "rail", "from": ["P1:1"], "to": ["J1:1"], "current_A": 1.0, "temp_C": 20.0, "mesh": mesh,
             "mesh_check": False} | rl
    if "loads" in table:
        del table["to"], table["current_A"]
    res, _ = rail.run(b, table, {})
    return b, res


def squares(b, n):
    """The resistance of n squares of top copper, in milliohms."""
    return 1e3 * n / (SIGMA * b.t["F.Cu"])


# ---- copper in one layer

@pytest.mark.parametrize("deg", [0, 15, 30, 45, 90])
@pytest.mark.parametrize("mesh", [0.5, 0.25])
def test_a_straight_track_is_its_length_over_its_width(tmp_path, deg, mesh):
    b, res = solve(tmp_path, wide_track(length=20.0, w=1.0, deg=deg), mesh)
    assert res["status"] == "ok" and res["net"] == "A"
    assert res["R_mOhm"] == pytest.approx(squares(b, 19.5 / 1.0), rel=0.01)       # 20 mm less half a pad at each end
    assert res["drop_mV"] == pytest.approx(res["R_mOhm"], rel=1e-3)                # at 1 A
    assert res["loss_mW"] == pytest.approx(res["R_mOhm"], rel=1e-3)


def test_a_track_narrower_than_the_grid_keeps_its_copper(tmp_path):
    b, res = solve(tmp_path, wide_track(length=20.0, w=0.2, deg=30), mesh=0.5)
    assert res["R_mOhm"] == pytest.approx(squares(b, 19.5 / 0.2), rel=0.01)


@pytest.mark.parametrize("w", [0.6, 3.37, 6.31])
def test_a_strip_of_pour_off_the_grid_is_its_length_over_its_width(tmp_path, w):
    b, res = solve(tmp_path, pour_strip(length=20.0, w=w))
    assert res["R_mOhm"] == pytest.approx(squares(b, 19.5 / w), rel=0.01)


def test_a_track_drawn_inside_a_pour_adds_no_copper(tmp_path):
    _, plain = solve(tmp_path, pour_strip(w=3.37))
    _, both = solve(tmp_path, pour_strip(w=3.37, along=1.0))
    assert both["R_mOhm"] == pytest.approx(plain["R_mOhm"], rel=0.002)


def test_two_round_pads_in_a_plane_match_the_formula(tmp_path):
    b, res = solve(tmp_path, round_pads_in_a_plane(apart=10.0, d=1.0))
    exact = 1e3 * math.acosh(10.0 / 1.0) / (math.pi * SIGMA * b.t["F.Cu"])       # two discs in an endless sheet
    assert exact < res["R_mOhm"] < 1.03 * exact                                   # the sheet here has edges


def test_a_right_angle_corner_counts_as_0_56_of_a_square(tmp_path):
    b, res = solve(tmp_path, bent_track(arm=15.0, w=3.0))
    straight = (2 * 15.0 - 2 * 3.0 / 2 - 2 * 0.25) / 3.0       # the two arms up to the corner square, less the pads
    assert res["R_mOhm"] == pytest.approx(squares(b, straight + 0.56), rel=0.01)


@pytest.mark.parametrize("mesh", [0.5, 0.25, 0.125])
def test_a_slot_thinner_than_the_grid_still_blocks_the_current(tmp_path, mesh):
    """A slot 0.1 mm wide cuts the strip from one edge and leaves 0.4 mm of copper at the other. The
    current has to squeeze through that: for a thin slit, 2 * (2 / pi) * ln(1 / sin(pi * a / 2w)) squares
    more than the plain strip. A slot that ends inside a cell is taken to end at the cell's edge, so on a
    grid coarser than the copper it leaves the answer can read a few percent low."""
    w, a = 3.37, 0.4
    b, res = solve(tmp_path, pour_strip(w=w, slot=a), mesh)
    squeeze = 2 * (2 / math.pi) * math.log(1 / math.sin(math.pi * a / (2 * w)))
    exact = squares(b, (19.5 - 0.1) / w + 0.1 / a + squeeze)
    assert res["R_mOhm"] == pytest.approx(exact, rel=0.01 if mesh < a / 2 else 0.08)
    assert res["R_mOhm"] > 1.25 * squares(b, 19.5 / w)


def test_copper_is_worse_when_warm(tmp_path):
    _, cold = solve(tmp_path, wide_track())
    _, warm = solve(tmp_path, wide_track(), temp_C=100.0)
    assert warm["R_mOhm"] / cold["R_mOhm"] == pytest.approx(1 + 0.00393 * 80, rel=1e-3)


def test_the_current_density_in_a_track_is_the_current_over_its_section(tmp_path):
    b, res = solve(tmp_path, wide_track(w=1.0), current_A=2.0)
    assert res["peak_A_mm2"] == pytest.approx(2.0 / (1.0 * b.t["F.Cu"]), rel=0.1)
    assert res["peak_at"]["layer"] == "F.Cu"


# ---- vias

def one_via(b, drill, half=12.0, plating=0.020):
    """A via between two squares of pour fed at their edges: the barrel, and in each pour the spreading
    resistance of a disc fed at its rim (a square of half-side s acts as a disc of radius 1.08 s)."""
    barrel = abs(b.z["F.Cu"] - b.z["B.Cu"]) / (SIGMA * math.pi * (drill + plating) * plating)
    plane = math.log(1.08 * (half - 0.3) / (drill / 2)) / (2 * math.pi * SIGMA * b.t["F.Cu"])
    return 1e3 * (barrel + 2 * plane)


ENDS = {"from": [f"P{i}:1" for i in (1, 2, 3, 4)], "to": [f"J{i}:1" for i in (1, 2, 3, 4)]}


@pytest.mark.parametrize("drill, size", [(0.2, 0.45), (0.3, 0.6), (0.5, 0.9)])
def test_a_via_between_two_planes_is_its_barrel_and_the_spreading_into_it(tmp_path, drill, size):
    got = []
    for mesh in (0.5, 0.25):                         # the hole is smaller than a cell of either grid
        b, res = solve(tmp_path, planes_joined_by_vias(drill=drill, size=size), mesh, **ENDS)
        got.append(res["R_mOhm"])
        assert res["R_mOhm"] == pytest.approx(one_via(b, drill), rel=0.02)
        assert res["via_max_A"] == pytest.approx(1.0, rel=1e-3) and res["vias_carrying"] == 1
    assert got[0] == pytest.approx(got[1], rel=0.01)


@pytest.mark.parametrize("dx, dy", [(0.0, 0.0), (0.1, 0.05), (0.125, 0.125), (0.2, 0.0)])
def test_where_a_via_falls_in_its_cell_hardly_matters(tmp_path, dx, dy):
    b, res = solve(tmp_path, planes_joined_by_vias(dx=dx, dy=dy), **ENDS)
    assert res["R_mOhm"] == pytest.approx(one_via(b, 0.3), rel=0.015)


def test_a_thicker_barrel_wall_takes_off_what_the_barrel_loses(tmp_path):
    b, thin = solve(tmp_path, planes_joined_by_vias(), **ENDS, plating_um=20)
    _, thick = solve(tmp_path, planes_joined_by_vias(), **ENDS, plating_um=40)
    length = abs(b.z["F.Cu"] - b.z["B.Cu"])
    gain = 1e3 * length * (1 / dc.barrel_area(0.3, 0.020) - 1 / dc.barrel_area(0.3, 0.040)) / SIGMA
    assert thin["R_mOhm"] - thick["R_mOhm"] == pytest.approx(gain, rel=0.03)


def test_vias_side_by_side_share_the_current(tmp_path):
    _, one = solve(tmp_path, planes_joined_by_vias(), **ENDS)
    _, two = solve(tmp_path, planes_joined_by_vias(holes=((-3.0, 0.0), (3.0, 0.0))), **ENDS, current_A=3.0)
    assert two["via_max_A"] == pytest.approx(1.5, rel=0.01) and two["vias_carrying"] == 2
    assert [v["A"] for v in two["vias"]] == pytest.approx([1.5, 1.5], rel=0.01)
    assert 0.5 * one["R_mOhm"] < two["R_mOhm"] < 0.6 * one["R_mOhm"]


def test_a_plated_hole_of_a_part_carries_current_between_the_sides(tmp_path):
    text = pcb(pad("P1", 100, 100, "A", 0.5, 2), pad("J1", 120, 100, "A", 0.5, 2, layer="B.Cu"),
               pad("H1", 110, 100, "A", 1.8, 1.8, shape="circle", drill=1.0),
               track("A", 100, 100, 110, 100, 1.0), track("A", 110, 100, 120, 100, 1.0, layer="B.Cu"), thickness=1.6)
    b, res = solve(tmp_path, text)
    assert res["status"] == "ok" and res["via_max_A"] == pytest.approx(1.0, rel=1e-3)
    assert res["vias"][0]["hole_mm"] == 1.0
    barrel = 1e3 * abs(b.z["F.Cu"] - b.z["B.Cu"]) / (SIGMA * dc.barrel_area(1.0, 0.020))
    tracks = squares(b, 2 * (10 - 0.25 - 0.5) / 1.0)             # each track from its pad to the wall of the hole
    assert tracks + barrel < res["R_mOhm"] < tracks + barrel + squares(b, 1.0)


# ---- loads, and rails that cannot be solved

def test_each_load_has_its_own_drop(tmp_path):
    b, res = solve(tmp_path, track_with_two_loads(w=1.0), loads={"U1:1": 1.0, "U2:1": 2.0})
    one = squares(b, 9.5 / 1.0)                      # each half of the track, in milliohms
    near, far = res["loads"]
    assert (near["pads"], far["pads"]) == ("U1:1", "U2:1")
    assert near["drop_mV"] == pytest.approx(3.0 * one, rel=0.01)
    assert far["drop_mV"] == pytest.approx(3.0 * one + 2.0 * one, rel=0.01)
    assert res["drop_mV"] == far["drop_mV"] and res["current_A"] == 3.0 and "R_mOhm" not in res
    assert res["loss_mW"] == pytest.approx(9.0 * one + 4.0 * one, rel=0.01)


def test_pads_of_one_end_share_the_current(tmp_path):
    text = pcb(pad("P1", 100, 100, "A", 0.5, 2), pad("J1", 110, 99, "A", 0.5, 0.8), pad("J2", 110, 101, "A", 0.5, 0.8),
               track("A", 100, 100, 105, 100, 1.0), track("A", 105, 100, 105, 99, 0.5), track("A", 105, 99, 110, 99, 0.5),
               track("A", 105, 100, 105, 101, 0.5), track("A", 105, 101, 110, 101, 0.5))
    _, res = solve(tmp_path, text, to=["J1:1", "J2:1"], current_A=2.0)
    shares = {s["pad"]: s["A"] for s in res["shares"]["to"]}
    assert shares == pytest.approx({"J1:1": 1.0, "J2:1": 1.0}, rel=0.01)
    assert res["shares"]["from"] == [{"pad": "P1:1", "A": pytest.approx(2.0, rel=1e-3)}]


def test_a_rail_with_no_copper_between_its_ends_is_open(tmp_path):
    text = pcb(pad("P1", 100, 100, "A", 0.5, 2), pad("J1", 120, 100, "A", 0.5, 2), track("A", 100, 100, 110, 100, 1.0))
    _, res = solve(tmp_path, text)
    assert res["status"] == "open" and "from P1:1 to J1:1" in res["detail"]


def test_a_rail_across_two_nets_is_refused_with_the_reason(tmp_path):
    text = pcb(pad("P1", 100, 100, "A", 0.5, 2), pad("J1", 120, 100, "B", 0.5, 2), track("A", 100, 100, 110, 100, 1.0))
    _, res = solve(tmp_path, text)
    assert res["status"] == "error" and "one rail for each net" in res["detail"]
    assert "A: P1:1" in res["detail"] and "B: J1:1" in res["detail"]


@pytest.mark.parametrize("change, said", [
    ({"from": ["P9:1"]}, "P9"),
    ({"from": ["P1"]}, "REF:PAD"),
    ({"current_A": 0}, "more than zero"),
    ({"loads": {"J1:1": 1.0}, "max_mOhm": 5}, "max_drop_mV"),
])
def test_a_rail_that_is_written_wrong_says_how(tmp_path, change, said):
    b = load(tmp_path, track_with_two_loads())
    table = {"name": "rail", "from": ["P1:1"], "to": ["U2:1"], "current_A": 1.0} | change
    if "loads" in change:
        table = {"name": "rail", "from": ["P1:1"], "loads": {"U1:1": 1.0, "U2:1": 1.0}, "max_mOhm": 5}
    res, solved = rail.run(b, table, {})
    assert res["status"] == "error" and said in res["detail"] and solved is None


def test_a_grid_too_coarse_for_the_copper_is_noted(tmp_path):
    b = load(tmp_path, pour_strip(w=3.37, slot=0.15))
    res, _ = rail.run(b, {"name": "rail", "from": ["P1:1"], "to": ["J1:1"], "current_A": 1.0, "mesh": 1.0}, {})
    assert res["mesh_check"]["mesh_mm"] == 2.0 and abs(res["mesh_check"]["moved_pct"]) > 5
    assert "Set mesh = 0.5" in res["notes"][0]


# ---- a fault: does the copper outlast the fuse

def heated(a_mm2, ms, start=20.0):
    """Onderdonk: where copper ends up after `ms` at `a_mm2`, with A in circular mils and t in seconds in
    I = A * sqrt(log10((Tm - Ta) / (234 + Ta) + 1) / (33 t))."""
    cmil_per_mm2 = 1973.525
    return (start + 234) * 10 ** (33 * (a_mm2 / cmil_per_mm2) ** 2 * ms / 1000) - 234


def test_a_short_fault_warms_the_track_as_onderdonk_says(tmp_path):
    b, res = solve(tmp_path, wide_track(w=1.0), fault_A=50, fault_ms=10)
    f = res["fault"]
    density = 50 / (1.0 * b.t["F.Cu"])
    assert f["copper"]["A_mm2"] == pytest.approx(density, rel=0.05) and f["at"] == "J1:1"
    assert f["end_C"] == pytest.approx(heated(f["copper"]["A_mm2"], 10), abs=1.5)
    assert heated(density, 10) < f["end_C"] < 1.1 * heated(density, 10)
    assert res["status"] == "ok" and not f["melts"] and res["notes"] == []


def test_a_fault_that_outlasts_the_copper_fails_and_says_when_it_melts(tmp_path):
    b, res = solve(tmp_path, wide_track(w=1.0), fault_A=50, fault_ms=200)
    f = res["fault"]
    melt_s = math.log10((1083 + 234) / (20 + 234)) / (33 * (f["copper"]["A_mm2"] / 1973.525) ** 2)
    assert res["status"] == "over" and f["melts"] and f["end_C"] == 1083
    assert f["melts_after_ms"] == pytest.approx(1000 * melt_s, rel=0.01)
    assert "melts the hardest-worked copper after" in res["over"][0] and "lasts 200 ms" in res["over"][0]
    assert "melts after" in rail.table([res])


def test_copper_that_holds_but_cooks_the_board_is_noted_or_failed(tmp_path):
    _, res = solve(tmp_path, wide_track(w=1.0), fault_A=50, fault_ms=25)
    assert res["status"] == "ok" and 260 < res["fault"]["end_C"] < 1083 and "laminate" in res["notes"][0]
    _, res = solve(tmp_path, wide_track(w=1.0), fault_A=50, fault_ms=25, fault_max_C=260)
    assert res["status"] == "over" and "limit 260" in res["over"][0]


def test_a_via_can_be_what_gives_way(tmp_path):
    _, res = solve(tmp_path, planes_joined_by_vias(), **ENDS, fault_A=40, fault_ms=20)
    f = res["fault"]
    assert f["via"]["A_mm2"] == pytest.approx(40 / dc.barrel_area(0.3, 0.020), rel=0.01)
    assert f["via"]["hole_mm"] == 0.3 and f["via"]["A"] == pytest.approx(40, rel=1e-3)
    assert f["via"]["end_C"] > f["copper"]["end_C"] and f["end_C"] == f["via"]["end_C"]


def test_a_fault_at_one_load_runs_only_through_the_copper_that_feeds_it(tmp_path):
    b, res = solve(tmp_path, track_with_two_loads(w=1.0), loads={"U1:1": 1.0, "U2:1": 2.0}, fault_A=50, fault_ms=10,
                   fault_at="U1:1")
    f = res["fault"]
    assert f["at"] == "U1:1" and f["copper"]["x"] < 110.5        # in the first half of the track
    assert f["copper"]["A_mm2"] == pytest.approx(50 / (1.0 * b.t["F.Cu"]), rel=0.05)
    _, res = solve(tmp_path, track_with_two_loads(w=1.0), loads={"U1:1": 1.0, "U2:1": 2.0}, fault_A=50, fault_ms=10)
    assert res["status"] == "error" and "fault_at" in res["detail"]
    _, res = solve(tmp_path, wide_track(), fault_A=50)
    assert res["status"] == "error" and "fault_ms" in res["detail"]


# ---- sense taps: what the copper adds to a current-sense reading

SENSE = {"name": "charge current", "resistor": "R1", "mOhm": 5.0, "current_A": 10.0, "from": ["P1:1"],
         "to": ["J1:1"], "taps": ["U1:1", "U1:2"], "temp_C": 20.0}


def test_taps_taken_from_the_resistors_pads_add_nothing(tmp_path):
    res, sides = sense.run(load(tmp_path, sense_resistor()), SENSE, {})
    assert res["status"] == "ok" and res["error_mV"] == 0 and res["reads_as_mOhm"] == 5.0
    assert res["ideal_mV"] == 50.0 and [i for i, _ in sides] == [0, 1] and len(res["notes"]) == 2
    assert "leaves from the pad of R1 itself" in res["notes"][0]


def test_a_tap_taken_from_the_power_track_measures_the_track_between(tmp_path):
    b = load(tmp_path, sense_resistor(tap_in=3.9, tap_out=2.0, w=3.0))
    res, _ = sense.run(b, SENSE, {})
    before, after = 10.0 * squares(b, 3.9 / 3.0), 10.0 * squares(b, 2.0 / 3.0)      # mV in the copper inside each tap
    assert [x["net"] for x in res["sides"]] == ["IN", "OUT"] and [x["tap"] for x in res["sides"]] == ["U1:1", "U1:2"]
    assert res["sides"][0]["error_mV"] == pytest.approx(before, rel=0.01)
    assert res["sides"][1]["error_mV"] == pytest.approx(after, rel=0.01)
    assert res["error_mV"] == pytest.approx(before + after, rel=0.01)
    assert res["error_pct"] == pytest.approx(100 * (before + after) / 50.0, rel=0.01)
    assert res["reads_as_mOhm"] == pytest.approx(5.0 + (before + after) / 10.0, rel=0.002)
    assert res["sides"][0]["path_mOhm"] == pytest.approx(squares(b, (7.4 - 0.25 - 0.5) / 3.0), rel=0.01)


def test_a_resistor_with_sense_pads_of_its_own_keeps_the_power_copper_out(tmp_path):
    text = sense_resistor(tap_in=3.9).replace('(net "IN") (uuid "U1-1")', '(net "SP") (uuid "U1-1")')
    text = text[:text.rindex(")")] + pad("R1", 108.4, 100, "SP", 0.4, 0.4).replace('(pad "1"', '(pad "E1"') + "\n)\n"
    res, sides = sense.run(load(tmp_path, text), SENSE, {})
    assert res["status"] == "ok" and [i for i, _ in sides] == [1]          # only the far side is solved
    assert res["sides"][0]["error_mV"] == 0 and res["sides"][0]["own_pad_net"] == "SP"
    assert "sense pad of its own" in res["notes"][0]


def test_a_sense_error_over_its_limit_fails(tmp_path):
    b = load(tmp_path, sense_resistor(tap_in=3.9))
    res, _ = sense.run(b, SENSE | {"max_error_pct": 2.0}, {})
    assert res["status"] == "over" and "limit 2" in res["over"][0]
    res, _ = sense.run(b, SENSE | {"max_error_pct": 20.0}, {})
    assert res["status"] == "ok"


@pytest.mark.parametrize("change, said", [
    ({"taps": ["U1:1", "P1:1"]}, "one pad on each side of R1"),
    ({"to": ["U1:1"]}, "two sides of R1"),
    ({"resistor": "R9"}, "no part R9"),
    ({"from": ["J1:1"], "to": ["P1:1"], "taps": ["U1:1"]}, "one pad on each side"),
    ({"mOhm": 0}, "more than zero"),
])
def test_a_sense_table_that_is_written_wrong_says_how(tmp_path, change, said):
    res, sides = sense.run(load(tmp_path, sense_resistor()), SENSE | change, {})
    assert res["status"] == "error" and said in res["detail"] and sides is None
    res, _ = sense.run(load(tmp_path, sense_resistor()), {"name": "x", "resistor": "R1"}, {})
    assert res["status"] == "error" and "needs `mOhm`" in res["detail"]


SENSES = ('[[sense]]\nname = "charge current"\nresistor = "R1"\nmOhm = 5.0\ncurrent_A = 10\nfrom = ["P1:1"]\n'
          'to = ["J1:1"]\ntaps = ["U1:1", "U1:2"]\nmax_error_pct = 2\n')


def test_sense_taps_run_with_the_rails_and_go_into_their_record(tmp_path, capsys):
    p = tmp_path / "t.kicad_pcb"
    p.write_text(sense_resistor(tap_in=3.9))
    (tmp_path / "t.physics.toml").write_text(
        SENSES + '[[rail]]\nname = "feed"\nfrom = ["P1:1"]\nto = ["R1:1"]\ncurrent_A = 10\nfault_A = 60\n'
                 'fault_ms = 5\n')
    assert cli.main(["status", str(p)]) == 1
    assert "| rails |" in capsys.readouterr().out
    assert cli.main(["rails", str(p)]) == 1
    out = capsys.readouterr().out
    assert "| charge current | R1, 5 mΩ | 10 | 50.00 |" in out and "OVER LIMIT: the copper adds 13.1 %" in out          # at 25 °C
    assert "| After the fault |" in out and "| feed |" in out
    folder = tmp_path / "t.physics" / "rails"
    summary = json.loads((folder / "summary.json").read_text())
    (tap,) = summary["senses"]
    assert summary["status"] == "fail" and summary["rails"][0]["status"] == "ok"
    assert summary["rails"][0]["fault"]["ms"] == 5 and tap["status"] == "over"
    assert tap["sides"][0]["rail"]["net"] == "IN" and tap["sides"][0]["rail"]["R_mOhm"] > 1
    for side in tap["sides"]:
        assert (folder / side["plot"]).stat().st_size > 5000
    md = (folder / "report.md").read_text()
    assert "Of 1 rail and 1 sense tap: 1 over its limit" in md and "Copper between the taps adds" in md
    assert "Onderdonk" in md
    (tmp_path / "t.physics.toml").write_text(SENSES.replace("max_error_pct = 2", "max_error_pct = 20"))
    assert cli.main(["all", str(p), "--no-record", "--rail", "charge"]) == 0
    assert "| charge current |" in capsys.readouterr().out


# ---- the command and its study record

RAILS = ('[rails]\ntemp_C = 20\n[[rail]]\nname = "feed to the first part"\nfrom = ["P1:1"]\nto = ["U1:1"]\n'
         'current_A = 2.0\nmax_drop_mV = 50\n[[rail]]\nname = "feed to both parts"\nfrom = ["P1:1"]\n'
         'loads = { "U1:1" = 1.0, "U2:1" = 2.0 }\n')


def project(tmp_path, sidecar=RAILS, **kw):
    p = tmp_path / "t.kicad_pcb"
    p.write_text(track_with_two_loads(**kw))
    (tmp_path / "t.physics.toml").write_text(sidecar)
    return p


def test_the_rails_command_writes_a_study_record(tmp_path, capsys):
    p = project(tmp_path)
    assert cli.main(["rails", str(p)]) == 0
    out = capsys.readouterr()
    assert "| feed to the first part | `A` | 2 |" in out.out and "study record at" in out.err
    folder = tmp_path / "t.physics" / "rails"
    summary = json.loads((folder / "summary.json").read_text())
    first, both = summary["rails"]
    assert summary["status"] == "ok" and summary["check"] == "rails" and summary["schema"] == 1
    assert "SciPy" in summary["solver"] and len(summary["board"]["sha256"]) == 64
    assert first["status"] == "ok" and first["max_drop_mV"] == 50 and first["mesh_check"]["mesh_mm"] == 0.5
    assert abs(first["mesh_check"]["moved_pct"]) < 1 and both["loads"][1]["pads"] == "U2:1"
    for r in (first, both):
        assert (folder / r["plot"]).stat().st_size > 5000
    assert (folder / "inputs" / "t.physics.toml").read_text() == RAILS
    html = (folder / "report.html").read_text()
    assert "data:image/png;base64," in html and "feed to both parts" in html and "<script" not in html
    md = (folder / "report.md").read_text()
    assert "| feed to the first part |" in md and "| `U2:1` |" in md


def test_the_rails_command_fails_over_a_limit(tmp_path, capsys):
    p = project(tmp_path, RAILS.replace("max_drop_mV = 50", "max_drop_mV = 1\nmax_A_mm2 = 20"))
    assert cli.main(["rails", str(p), "--no-record", "--json", str(tmp_path / "s.json")]) == 1
    assert "OVER LIMIT: drop" in capsys.readouterr().out
    first = json.loads((tmp_path / "s.json").read_text())["rails"][0]
    assert first["status"] == "over" and len(first["over"]) == 2 and "limit 20" in first["over"][1]
    assert not (tmp_path / "t.physics").exists()


def test_a_run_says_how_far_each_rail_moved_since_the_record(tmp_path, capsys):
    p = project(tmp_path)
    assert cli.main(["rails", str(p)]) == 0
    assert "Since" not in capsys.readouterr().out
    assert cli.main(["rails", str(p), "--no-record"]) == 0
    assert "No rail has moved since the record of" in capsys.readouterr().out
    p.write_text(track_with_two_loads(w=2.0))        # the track is made twice as wide
    assert cli.main(["rails", str(p)]) == 0
    out = capsys.readouterr().out
    assert "the board file has changed since" in out
    (line,) = [l for l in out.splitlines() if l.startswith("- feed to the first part:")]
    assert "was" in line and "(-50 %)" in line
    since = json.loads((tmp_path / "t.physics" / "rails" / "summary.json").read_text())["rails_since"]
    assert since["board_changed"] is True and since["rails"][0]["change"] == "moved"


def test_a_run_of_some_rails_leaves_the_record_of_all_of_them(tmp_path, capsys):
    p = project(tmp_path)
    assert cli.main(["rails", str(p)]) == 0
    folder = tmp_path / "t.physics" / "rails"
    before = (folder / "summary.json").read_text()
    capsys.readouterr()
    assert cli.main(["rails", str(p), "--rail", "both"]) == 0
    out = capsys.readouterr()
    assert "first part" not in out.out and "not in the sidecar file now" not in out.out
    assert "the study record is left as it is" in out.err and (folder / "summary.json").read_text() == before
    assert cli.main(["rails", str(p), "--rail", "both", "--out", str(tmp_path / "part")]) == 0
    assert len(json.loads((tmp_path / "part" / "rails" / "summary.json").read_text())["rails"]) == 1
    assert cli.main(["rails", str(p), "--rail", "no such rail"]) == 2
    assert "lists no rails or sense taps matching --rail" in capsys.readouterr().err


def test_a_new_record_drops_the_figures_of_rails_that_are_gone(tmp_path):
    p = project(tmp_path)
    assert cli.main(["rails", str(p)]) == 0
    folder = tmp_path / "t.physics" / "rails"
    assert len(list(folder.glob("*.png"))) == 2
    (tmp_path / "t.physics.toml").write_text(RAILS.replace("feed to both parts", "both"))
    assert cli.main(["rails", str(p)]) == 0
    names = sorted(f.name for f in folder.glob("*.png"))
    assert len(names) == 2 and names[1].endswith("both.png")


def test_all_and_status_take_the_rails_in(tmp_path, capsys):
    p = project(tmp_path)
    assert cli.main(["status", str(p)]) == 1
    assert "| rails |" in (out := capsys.readouterr().out) and "NO RECORD" in out
    assert cli.main(["all", str(p), "--json", str(tmp_path / "all.json")]) == 0
    assert "| feed to both parts |" in capsys.readouterr().out
    summary = json.loads((tmp_path / "all.json").read_text())
    assert summary["status"] == "ok" and len(summary["rails"]) == 2 and "loops" not in summary
    assert cli.main(["status", str(p)]) == 0
    p.write_text(track_with_two_loads(w=0.05))       # too thin for the first rail's limit
    assert cli.main(["all", str(p), "--no-record"]) == 1
    assert cli.main(["status", str(p)]) == 1
    assert "STALE" in capsys.readouterr().out
