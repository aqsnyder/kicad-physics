"""The heat check against textbook cases of conduction, and its command."""
import json
import math

import numpy as np
import pytest
from scipy.special import k0, k1

from kicad_physics import board, cli
from kicad_physics.checks import rail, thermal
from kicad_physics.geometry import Copper
from kicad_physics.solvers import dc, heat

from boards import (X0, Y0, edge_circle, edge_rect, islands_side_by_side, pad, pad_over_a_plane, pcb, pcb4,
                    plane_with_a_hole, pour, pour_over_pour, round_pad_in_a_wide_plane, strip_heated_at_one_end,
                    track_with_two_loads, unused_lands_off)

H = 10e-6               # W/(mm2 K): still air
K = heat.K_COPPER
NONE = 1e-9             # W/(m K): a laminate that carries no heat, to leave the copper on its own


def load(tmp_path, text):
    p = tmp_path / "t.kicad_pcb"
    p.write_text(text)
    return board.load(p)


def solve(tmp_path, text, watts, mesh=0.5, settings=None, **case):
    """One case with `watts`. Returns (board, result, Solved)."""
    b = load(tmp_path, text)
    res, sv = thermal.run(b, {"name": "case", "watts": watts, "mesh": mesh, "mesh_check": False} | case,
                          {"thermal": settings or {}})
    return b, res, sv


def at(sv, layer, x, y):
    """The rise in K of the copper of `layer` at (x, y)."""
    return float(sv.rise[sv.model.at(sv.model.b.copper.index(layer), x, y)])


# ---- the solver against cases with an answer

@pytest.mark.parametrize("mesh", [1.0, 0.5])
def test_heat_through_the_board_between_two_pours(tmp_path, mesh):
    b, res, sv = solve(tmp_path, pour_over_pour(side=20.0), {"P1": 0.1}, mesh)
    area, d = 400.0, sv.model.gaps[0][0].d
    assert d == pytest.approx(1.6 - 0.035)                       # no stack-up in the file: one sheet of laminate
    through, air = heat.K_LAMINATE * area / d, H * area
    bottom = 0.1 / (air + air * (air + through) / through)       # the bottom pour loses what crosses the board
    top = bottom * (air + through) / through
    assert at(sv, "F.Cu", 110, 110) == pytest.approx(top, rel=1e-6)
    assert at(sv, "B.Cu", 110, 110) == pytest.approx(bottom, rel=1e-6)
    assert res["rise_K"] == pytest.approx(top, abs=0.01) and res["hottest_C"] == pytest.approx(25 + top, abs=0.01)
    assert res["out_top_W"] + res["out_bottom_W"] == pytest.approx(0.1, rel=1e-6)
    assert res["out_bottom_W"] == pytest.approx(air * bottom, rel=1e-4)


@pytest.mark.parametrize("mesh", [1.0, 0.5, 0.25])
def test_a_strip_heated_at_one_end_cools_along_its_length_as_a_fin_does(tmp_path, mesh):
    length, w, watts = 60.0, 3.0, 0.010
    b, res, sv = solve(tmp_path, strip_heated_at_one_end(length, w), {"P1": watts}, mesh,
                       settings={"laminate_W_mK": NONE})
    t = b.t["F.Cu"]
    m = math.sqrt(H / (K * t))                                   # air on the top face only
    start = watts / (w * math.sqrt(H * K * t) * math.tanh(m * length))
    for s in (0.25, 30.0, 59.9):
        want = start * math.cosh(m * (length - s)) / math.cosh(m * length)
        assert at(sv, "F.Cu", X0 + s, Y0) == pytest.approx(want, rel=0.005)
    assert res["out_top_W"] == pytest.approx(watts, rel=1e-6) and res["out_bottom_W"] < 1e-6 * watts


@pytest.mark.parametrize("mesh, near", [(0.5, 0.05), (0.25, 0.01)])
def test_a_round_source_in_a_wide_plane(tmp_path, mesh, near):
    a, watts, h = 1.0, 0.1, 100.0
    b, res, sv = solve(tmp_path, round_pad_in_a_wide_plane(d=2 * a, half=40.0), {"P1": watts}, mesh,
                       settings={"laminate_W_mK": NONE}, h_W_m2K=h)
    t = b.t["F.Cu"]
    m = math.sqrt(h * 1e-6 / (K * t))

    def want(r):                                                 # a disc that gives off heat in an endless fin
        return watts * k0(m * r) / (2 * math.pi * K * t * m * a * k1(m * a))
    for r, tol in ((a, near), (3.0, 0.02), (10.0, 0.02)):
        ring = [at(sv, "F.Cu", X0 + r * math.cos(q), Y0 + r * math.sin(q)) for q in np.linspace(0, 2 * math.pi, 16, False)]
        assert np.mean(ring) == pytest.approx(want(r), rel=tol)
    assert res["sources"][0]["C"] - 25 == pytest.approx(want(a) + watts / (8 * math.pi * K * t), rel=near)


def test_a_via_carries_what_its_barrel_can(tmp_path):
    b, res, sv = solve(tmp_path, pad_over_a_plane(), {"P1": 0.02}, settings={"laminate_W_mK": NONE})
    barrel = K * dc.barrel_area(0.3, 0.020) / abs(b.z["F.Cu"] - b.z["B.Cu"])
    assert (at(sv, "F.Cu", 110, 110) - at(sv, "B.Cu", 110, 110)) * barrel == pytest.approx(res["out_bottom_W"], rel=1e-3)
    assert res["out_bottom_W"] > 0.9 * 0.02                      # the plane, not the pad, loses the heat
    _, alone, _ = solve(tmp_path, pad_over_a_plane(with_via=False), {"P1": 0.02}, settings={"laminate_W_mK": NONE})
    assert alone["rise_K"] == pytest.approx(0.02 / (H * 4.0), rel=1e-3)       # only the pad's own 4 mm2 face


def test_two_nets_side_by_side_stay_apart_on_a_coarse_grid(tmp_path):
    b, res, sv = solve(tmp_path, islands_side_by_side(gap=0.2), {"P1": 0.01}, mesh=1.0,
                       settings={"laminate_W_mK": NONE})         # the gap is inside a row of cells
    assert at(sv, "F.Cu", 102.5, 102.5) == pytest.approx(0.01 / (H * 25.0), rel=0.01)
    assert at(sv, "F.Cu", 107.7, 102.5) < 1e-4 * at(sv, "F.Cu", 102.5, 102.5)
    _, _, joined = solve(tmp_path, islands_side_by_side(gap=0.2), {"P1": 0.01}, mesh=1.0)
    ratio = at(joined, "F.Cu", 107.7, 102.5) / at(joined, "F.Cu", 102.5, 102.5)
    assert 0.02 < ratio < 0.9                                    # the laminate carries some of it across


def assumed(res):
    """The notes of a result that say a value was assumed."""
    return [n for n in res["notes"] if "assumed" in n]


def test_a_metal_core_under_the_copper(tmp_path):
    core = {"layer": "dielectric 1", "W_mK": 150, "insulation_um": 100, "insulation_W_mK": 2.0}
    b, res, sv = solve(tmp_path, pour_over_pour(side=20.0, core="Aluminum"), {"P1": 0.5},
                       settings={"metal_core": core}, h_bottom_W_m2K=1000)
    assert [(s.name, round(s.d, 3)) for s in sv.model.gaps[0]] == [("insulation", 0.1), ("dielectric 1", 1.5)]
    area = 400.0
    down = (0.1 / 2e-3 + 1.5 / 0.150 + 1 / 1000e-6) / area       # insulation, metal, then the cold plate
    up = 1 / (H * area)
    assert res["rise_K"] == pytest.approx(0.5 / (1 / down + 1 / up), rel=1e-3)
    assert res["out_bottom_W"] == pytest.approx(0.5 * up / (up + down), rel=1e-3)
    assert not assumed(res)


def test_a_metal_core_nobody_described_is_assumed_and_said(tmp_path):
    _, res, sv = solve(tmp_path, pour_over_pour(side=20.0, core="Aluminum"), {"P1": 0.5})
    assert [s.name for s in sv.model.gaps[0]] == ["insulation", "dielectric 1"]
    assert "taken as a metal core" in assumed(res)[0] and "150 W/(m K)" in assumed(res)[0]
    _, fr4, sv = solve(tmp_path, pour_over_pour(side=20.0, core="FR4"), {"P1": 0.5})
    assert [s.name for s in sv.model.gaps[0]] == ["dielectric 1"] and not assumed(fr4)
    assert fr4["rise_K"] > 5 * res["rise_K"] or fr4["rise_K"] == pytest.approx(res["rise_K"], rel=0.2)
    _, named, sv = solve(tmp_path, pour_over_pour(side=20.0, core="Aluminum"), {"P1": 0.5},
                         settings={"materials": {"Aluminum": 150}})
    assert [s.kz for s in sv.model.gaps[0]] == [0.150] and not assumed(named)     # named as a material: taken as said


def test_a_pad_heats_its_hole_alone_on_a_layer_where_it_has_no_land(tmp_path):
    plated = pad("P1", 110, 110, "A", 2, 2, drill=1).replace("(drill 1)", f"(drill 1) {unused_lands_off()}")
    b = load(tmp_path, pcb4(plated, plane_with_a_hole("GND", "In1.Cu", (109.3, 109.3, 110.7, 110.7))))
    model = heat.Model(b, Copper(b), 0.25, heat.sheets(b, Copper(b)))
    heated = [0.0] * 4
    for node, mm2 in model.pad(b.pad("P1", "1")):
        heated[model.on[node]] += mm2
    assert heated == pytest.approx([4, math.pi / 4, math.pi / 4, 4], rel=0.01)


def test_the_outline_leaves_out_a_cut_out_and_a_board_without_one_says_so(tmp_path):
    text = pcb(edge_rect(100, 100, 140, 130), edge_circle(120, 115, 5), pad("P1", 105, 105, "A", 2, 2))
    b, res, sv = solve(tmp_path, text, {"P1": 0.01})
    assert sv.model.outline.area == pytest.approx(40 * 30 - math.pi * 25, rel=0.005)
    assert sv.model.board_mm2.sum() == pytest.approx(sv.model.outline.area, rel=1e-6) and not res["notes"]
    _, bare, _ = solve(tmp_path, pcb(pad("P1", 105, 105, "A", 2, 2)), {"P1": 0.01})
    assert "no closed outline" in bare["notes"][0]


def test_the_outline_closes_over_the_gaps_that_kicad_closes(tmp_path):
    def area(*ends):
        lines = [f'(gr_line (start {a}) (end {b}) (stroke (width 0.1) (type solid)) (layer "Edge.Cuts"))' for a, b in ends]
        shape = heat.outline(load(tmp_path, pcb(*lines)))
        return shape and round(shape.area, 1)
    corner = [("100 100", "120 100"), ("120 100", "120 110"), ("120 110", "100 110")]
    assert area(*corner, ("99.991 110", "99.991 100")) == 200.0
    assert area(*corner, ("99.988 110", "99.988 100")) is None
    tiny = [(f"{100 + 0.004 * k:g} 100", f"{100.004 + 0.004 * k:g} 100") for k in range(20)]      # ends that do meet
    assert area(*tiny, ("100.08 100", "120 100"), *corner[1:], ("100 110", "100 100")) == 200.0


def test_the_stack_up_gives_the_sheets_and_a_material_can_be_named(tmp_path):
    from boards import stackup
    text = pcb(pad("P1", 105, 105, "A", 2, 2),
               stackup(("F.Cu", "copper", 0.07), ("dielectric 1", "prepreg", 0.2, "FR4"), ("dielectric 2", "core", 1.0, "Rogers"),
                       ("B.Cu", "copper", 0.035)))
    b = load(tmp_path, text)
    gaps = heat.sheets(b, Copper(b), materials={"rogers": 0.6e-3})
    assert [(s.name, s.d, s.kz) for s in gaps[0]] == [("dielectric 1", 0.2, heat.K_LAMINATE), ("dielectric 2", 1.0, 0.6e-3)]
    gaps = heat.sheets(b, Copper(b), kz=0.3e-3, kxy=0.8e-3)
    assert gaps[0][0].kxy == 0.8e-3 and gaps[0][0].kz == 0.3e-3


def two_sheets(second="FR4"):
    """A 20 mm board whose one dielectric is pressed from a sheet of 0.1 mm and one of 1.5 mm."""
    text = pour_over_pour(side=20.0, core="FR4")
    return text.replace('(thickness 1.6) (material "FR4")',
                        f'(thickness 0.1) (material "FR4") addsublayer (thickness 1.5) (material "{second}")')


@pytest.mark.parametrize("named, k", [({"dielectric 1": 5.0}, [5.0, 5.0]), ({"Dielectric 1, sheet 2": 5.0}, [0.3, 5.0]),
                                      ({"dielectric 1": 5.0, "PP": 2.0}, [5.0, 2.0])])
def test_the_name_of_a_layer_stands_for_all_of_its_sheets(tmp_path, named, k):
    _, _, sv = solve(tmp_path, two_sheets("PP"), {"P1": 0.5}, settings={"materials": named})
    assert [(s.name, s.d) for s in sv.model.gaps[0]] == [("dielectric 1, sheet 1", 0.1), ("dielectric 1, sheet 2", 1.5)]
    assert [s.kz * 1e3 for s in sv.model.gaps[0]] == pytest.approx(k)


@pytest.mark.parametrize("second, settings", [("FR4", {"metal_core": {}}), ("Aluminum", {}),
                                              ("FR4", {"metal_core": {"layer": "dielectric 1"}})])
def test_a_metal_core_is_all_the_sheets_of_its_layer(tmp_path, second, settings):
    _, _, sv = solve(tmp_path, two_sheets(second), {"P1": 0.5}, settings=settings)
    assert [(s.name, round(s.d, 3)) for s in sv.model.gaps[0]] == [("insulation", 0.1), ("dielectric 1", 1.5)]


# ---- the case: where the watts go, and the limits

def test_watts_go_to_a_part_or_to_one_pad_of_it(tmp_path):
    text = pcb(pour("A", "F.Cu", 100, 100, 120, 120), pour("B", "F.Cu", 130, 100, 150, 120),
               ' (footprint "t:U1" (layer "F.Cu") (at 0 0) (property "Reference" "U1")'
               ' (pad "1" smd rect (at 110 110) (size 4 4) (layers "F.Cu") (net "A"))'
               ' (pad "2" smd rect (at 140 110) (size 2 2) (layers "F.Cu") (net "B")))')
    b, res, sv = solve(tmp_path, text, {"U1": 0.1}, settings={"laminate_W_mK": NONE})
    big, small = at(sv, "F.Cu", 105, 105), at(sv, "F.Cu", 135, 105)
    assert big / small == pytest.approx(4.0, rel=0.02)           # by the pads' area: 16 mm2 to 4 mm2
    row, = res["sources"]
    assert (row["name"], row["W"], row["pads"]) == ("U1", 0.1, 2) and row["hottest_C"] == res["hottest_C"]
    one_pad, other = at(sv, "F.Cu", 110, 110), at(sv, "F.Cu", 140, 110)
    assert row["C"] == pytest.approx(25 + (one_pad * 16 + other * 4) / 20, abs=0.3) and type(row["C"]) is float
    _, one, sv = solve(tmp_path, text, {"U1:2": 0.1}, settings={"laminate_W_mK": NONE})
    assert at(sv, "F.Cu", 105, 105) < 1e-4 and one["hottest"]["pad"] == "U1:2"
    assert one["parts"][0]["ref"] == "U1"


@pytest.mark.parametrize("change, said", [
    ({"watts": {"U9": 0.1}}, "no part U9"),
    ({"watts": {"P1:7": 0.1}}, "P1 has no pad '7'"),
    ({"watts": {}}, "no heat in it"),
    ({"watts": {"P1": -1}}, "less than nothing"),
    ({"watts": "P1"}, "is a table"),
    ({"rails": ["nine volts"]}, "no [[rail]] for"),
    ({"mesh": 0}, "above zero"),
    ({"h_W_m2K": 0}, "no heat can leave"),
])
def test_a_case_that_is_written_wrong_says_how(tmp_path, change, said):
    b = load(tmp_path, pour_over_pour())
    res, sv = thermal.run(b, {"name": "case", "watts": {"P1": 0.1}} | change, {})
    assert sv is None and res["status"] == "error" and said in res["detail"]


def test_limits_on_the_board_and_on_parts(tmp_path):
    text = pour_over_pour(side=20.0)
    _, ok, _ = solve(tmp_path, text, {"P1": 0.1}, max_C=40, max_rise_K=13, part_max_C={"P*": 40})
    assert ok["status"] == "ok" and ok["part_limits"] == [{"ref": "P1", "C": pytest.approx(37.82, abs=0.01),
                                                             "limit_C": 40.0, "of": "pads"}]
    _, over, _ = solve(tmp_path, text, {"P1": 0.1}, max_C=37, max_rise_K=12, ambient_C=30)
    assert over["status"] == "over" and len(over["over"]) == 2
    assert "42.8 °C, over 37 °C" in over["over"][0] and "12.8 K over the air" in over["over"][1]
    _, hot, _ = solve(tmp_path, text, {"P1": 0.1}, junction_K_W={"P1": 100, "Q7": 5}, part_max_C={"P1": 45, "Z*": 1})
    assert hot["sources"][0]["junction_C"] == pytest.approx(37.82 + 10.0, abs=0.01)
    assert hot["status"] == "over" and "P1 is at 47.8 °C (junction), over 45 °C" in hot["over"][0]
    assert any("Q7" in n for n in hot["notes"]) and any("Z*" in n for n in hot["notes"])
    assert thermal.table([ok, over]).count("\n") == 3 and "OVER: " in thermal.table([over])
    _, free, _ = solve(tmp_path, text, {"P1": 0.1})
    assert "| no limit set |" in thermal.table([free])


def test_the_grid_check_solves_again_on_a_grid_twice_as_coarse(tmp_path):
    _, res, _ = solve(tmp_path, pour_over_pour(side=20.0), {"P1": 0.1}, mesh_check=True)
    assert res["mesh_check"]["mesh_mm"] == 1.0 and abs(res["mesh_check"]["moved_pct"]) < 0.1
    text = pcb(pour("A", "F.Cu", 100, 100, 140, 140), pad("P1", 120.13, 120.07, "A", 0.3, 0.3, shape="circle"))
    _, fine, _ = solve(tmp_path, text, {"P1": 0.1}, mesh=2.0, mesh_check=True, settings={"laminate_W_mK": NONE})
    assert abs(fine["mesh_check"]["moved_pct"]) > 5 and "Set mesh = 1" in fine["notes"][-1]


def test_the_copper_loss_of_the_rails_goes_into_the_case(tmp_path):
    b = load(tmp_path, track_with_two_loads(w=1.0))
    cfg = {"rail": [{"name": "feed", "from": ["P1:1"], "to": ["U2:1"], "current_A": 3.0},
                    {"name": "other", "from": ["P1:1"], "to": ["U1:1"], "current_A": 1.0}],
           "thermal": {"laminate_W_mK": NONE}}
    loss, _ = rail.run(b, cfg["rail"][0] | {"mesh_check": False}, cfg)
    res, sv = thermal.run(b, {"name": "case", "watts": {"U2": 0.01}, "rails": ["feed"], "mesh_check": False}, cfg)
    assert res["status"] == "ok" and res["copper_W"] == pytest.approx(loss["loss_mW"] / 1e3, rel=1e-3)
    assert res["heat_W"] == pytest.approx(0.01 + res["copper_W"], rel=1e-4)
    assert res["rails"] == [{"name": "feed", "W": res["copper_W"], "current_A": 3.0, "copper_at_C": 25.0}]
    assert res["out_top_W"] == pytest.approx(res["heat_W"], rel=1e-4)
    area = 20 * 1.0 + 3 * 0.5 * 1.0 + math.pi * 0.25             # the track with its round ends, and the pads beside it
    assert res["rise_K"] > res["heat_W"] / (H * area)            # hotter than if the copper were all at one temperature
    both, _ = thermal.run(b, {"name": "case", "rails": True, "mesh_check": False}, cfg)
    assert both["parts_W"] == 0 and len(both["rails"]) == 2 and both["heat_W"] > res["copper_W"]
    assert any("more resistance" in n for n in both["notes"]) == (both["rise_K"] > 20)


# ---- the command and its record

HEAT = ('[[rail]]\nname = "feed"\nfrom = ["P1:1"]\nto = ["U2:1"]\ncurrent_A = 1.0\n'
        '[[heat]]\nname = "both parts on"\nwatts = { U1 = 0.02, "U2:1" = 0.01 }\nrails = true\nmax_C = 90\n'
        'junction_K_W = { U1 = 50 }\npart_max_C = { U1 = 100 }\n'
        '[[heat]]\nname = "first part only"\nwatts = { U1 = 0.02 }\nambient_C = 40\n')


def project(tmp_path, sidecar=HEAT, **kw):
    p = tmp_path / "t.kicad_pcb"
    p.write_text(track_with_two_loads(**kw))
    (tmp_path / "t.physics.toml").write_text(sidecar)
    return p


def test_the_thermal_command_writes_a_study_record(tmp_path, capsys):
    p = project(tmp_path)
    assert cli.main(["thermal", str(p)]) == 0
    out = capsys.readouterr()
    assert "| both parts on | 25 |" in out.out and "| first part only | 40 |" in out.out
    assert "| no limit set |" in out.out and "study record at" in out.err
    folder = tmp_path / "t.physics" / "thermal"
    summary = json.loads((folder / "summary.json").read_text())
    both, first = summary["heat"]
    assert summary["status"] == "ok" and summary["check"] == "thermal" and summary["schema"] == 1
    assert "SciPy" in summary["solver"] and len(summary["board"]["sha256"]) == 64
    assert both["status"] == "ok" and both["max_C"] == 90 and both["hottest_C"] < 90 and both["rise_K"] > 5
    assert both["sources"][0]["junction_C"] == pytest.approx(both["sources"][0]["C"] + 1.0, abs=0.01)
    assert both["part_limits"][0]["of"] == "junction" and both["copper_W"] > 0
    assert first["ambient_C"] == 40 and first["hottest"]["near"] == "U1" and first["mesh_check"]["mesh_mm"] == 1.0
    for r in (both, first):
        assert (folder / r["plot"]).stat().st_size > 5000
    assert (folder / "inputs" / "t.physics.toml").read_text() == HEAT
    html = (folder / "report.html").read_text()
    assert "data:image/png;base64," in html and "The board as it was modelled" in html and "<script" not in html
    md = (folder / "report.md").read_text()
    assert "| both parts on |" in md and "| `U1` |" in md and "| laminate | sheet |" in md


def test_the_thermal_command_fails_over_a_limit_and_says_what_moved(tmp_path, capsys):
    p = project(tmp_path)
    assert cli.main(["thermal", str(p)]) == 0
    capsys.readouterr()
    (tmp_path / "t.physics.toml").write_text(HEAT.replace("max_C = 90", "max_C = 30").replace("U1 = 0.02 }\nambient",
                                                                                           "U1 = 0.04 }\nambient"))
    assert cli.main(["thermal", str(p)]) == 1
    out = capsys.readouterr().out
    assert "OVER: the hottest copper" in out and "both parts on: now over a limit, was ok" in out
    assert "first part only: hottest" in out and ", was " in out
    (tmp_path / "t.physics.toml").write_text('[[rail]]\nname = "feed"\nfrom = ["P1:1"]\nto = ["U2:1"]\ncurrent_A = 1.0\n')
    assert cli.main(["thermal", str(p)]) == 2
    assert "lists no heat cases" in capsys.readouterr().err


def test_a_run_of_some_cases_leaves_the_record_of_all_of_them(tmp_path, capsys):
    p = project(tmp_path)
    assert cli.main(["thermal", str(p)]) == 0
    before = (tmp_path / "t.physics" / "thermal" / "summary.json").read_text()
    assert cli.main(["thermal", str(p), "--case", "first"]) == 0
    out = capsys.readouterr()
    assert "| both parts on |" in out.out.split("study record")[0] and out.out.count("| first part only |") == 2
    assert "only part of the list was run" in out.err
    assert (tmp_path / "t.physics" / "thermal" / "summary.json").read_text() == before
    assert cli.main(["thermal", str(p), "--case", "nothing like it"]) == 2


def test_all_and_status_take_the_heat_cases_in(tmp_path, capsys):
    p = project(tmp_path)
    assert cli.main(["status", str(p)]) == 1
    assert "| thermal |" in (out := capsys.readouterr().out) and "NO RECORD" in out
    assert cli.main(["all", str(p), "--json", str(tmp_path / "all.json")]) == 0
    assert "| both parts on |" in capsys.readouterr().out
    summary = json.loads((tmp_path / "all.json").read_text())
    assert summary["status"] == "ok" and len(summary["heat"]) == 2 and len(summary["rails"]) == 1
    assert cli.main(["status", str(p)]) == 0
    assert "| thermal |" in capsys.readouterr().out
