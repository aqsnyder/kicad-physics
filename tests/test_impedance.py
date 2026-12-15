"""The impedance check, on boards where the cross-section is known."""
import json

import pytest

from kicad_physics import board, cli
from kicad_physics.checks import impedance
from kicad_physics.geometry import Copper
from kicad_physics.solvers import tline
from kicad_physics.solvers.tline import Section

from boards import board_for_lines, pair_line, plane_with_a_hole, pour, single_line, track, via

AIR = ((None, 1.0),)
PREPREG = ((0.2, 4.3),)


def lines(tmp_path, text, *entries, **table):
    p = tmp_path / "t.kicad_pcb"
    p.write_text(text)
    b = board.load(p)
    cfg = {"line": list(entries)}
    if table:
        cfg["impedance"] = table
    return [r for r, _ in impedance.run(b, Copper(b), cfg)]


def test_a_track_over_a_plane_is_the_microstrip_it_looks_like(tmp_path):
    (r,) = lines(tmp_path, board_for_lines(*single_line(0.36)), {"name": "feed", "nets": ["SIG"], "ohm": 50})
    (row,) = r["rows"]
    want = tline.impedance(Section(0.36, 0.035, PREPREG, AIR))
    assert row["ohm"] == round(want["Z0"], 2) and 49.0 < row["ohm"] < 51.0
    assert (row["layer"], row["width_mm"], row["length_mm"]) == ("F.Cu", 0.36, 30.0)
    assert row["planes"] == [{"layer": "In1.Cu", "net": "GND", "side": "below", "mm": 0.2}] and "pour_mm" not in row
    assert row["on_target"] and abs(row["off_pct"]) < 2 and row["ps_mm"] == round(want["ps_mm"], 3)
    assert (r["status"], r["kind"], r["nets"], r["ohm"]) == ("ok", "single", ["SIG"], row["ohm"])
    assert (r["length_mm"], r["off_mm"], r["allowed_mm"]) == (30.0, 0.0, 3.0) and "fit" not in r
    assert r["delay_ps"] == pytest.approx(30 * want["ps_mm"], abs=0.1)
    assert any("no solder mask" in n for n in r["notes"])


def test_solder_mask_takes_a_few_percent_off(tmp_path):
    line = {"name": "feed", "nets": ["SIG"]}
    (bare,) = lines(tmp_path, board_for_lines(*single_line()), line)
    (masked,) = lines(tmp_path, board_for_lines(*single_line(), mask=0.02), line)
    assert 0.93 * bare["ohm"] < masked["ohm"] < 0.99 * bare["ohm"]
    assert masked["ohm"] == round(tline.impedance(Section(0.36, 0.035, PREPREG, AIR, coat=(0.02, 3.3)))["Z0"], 2)
    assert any("mask's thickness and not its permittivity" in n for n in masked["notes"])
    (off,) = lines(tmp_path, board_for_lines(*single_line(), mask=0.02), line, mask_um=0)
    assert off["ohm"] == bare["ohm"]
    (set_,) = lines(tmp_path, board_for_lines(*single_line()), line, mask_um=20, mask_er=3.3)
    assert set_["ohm"] == masked["ohm"] and set_["notes"] == []


def test_over_a_hole_in_its_plane_the_track_leans_on_the_next_one(tmp_path):
    """4 mm of the track cross a slot in the ground pour: there the plane is In2's, 1.235 mm down."""
    text = board_for_lines(plane_with_a_hole("GND", "In1.Cu", (118, 104, 122, 116)), pour("PWR", "In2.Cu", 100, 100, 140, 120),
                           *single_line(), ground=False)
    (r,) = lines(tmp_path, text, {"name": "feed", "nets": ["SIG"], "ohm": 50})
    near, far = r["rows"]
    assert (near["length_mm"], far["length_mm"]) == (26.0, 4.0)
    assert far["planes"] == [{"layer": "In2.Cu", "net": "PWR", "side": "below", "mm": 1.235}]
    assert far["ohm"] > 2 * near["ohm"] and not far["on_target"] and near["on_target"]
    assert far["ohm"] == round(tline.impedance(Section(0.36, 0.035, ((0.235, 4.3), (1.0, 4.5)), AIR))["Z0"], 2)
    assert (r["status"], r["off_mm"], r["allowed_mm"]) == ("over", 4.0, 3.0)
    assert r["fit"]["row"] == 2 and r["fit"]["width_mm"] > 1.5          # only a far wider track would do there
    (r,) = lines(tmp_path, text, {"name": "feed", "nets": ["SIG"], "ohm": 50, "allow_mm": 5})
    assert r["status"] == "ok" and r["allowed_mm"] == 5.0 and "fit" not in r
    (r,) = lines(tmp_path, text, {"name": "feed", "nets": ["SIG"], "ohm": 50, "allow_pct": 20})
    assert r["status"] == "ok" and r["allowed_mm"] == 6.0


def test_with_no_plane_on_any_layer_there_is_no_impedance(tmp_path):
    text = board_for_lines(plane_with_a_hole("GND", "In1.Cu", (118, 104, 122, 116)), *single_line(), ground=False)
    (r,) = lines(tmp_path, text, {"name": "feed", "nets": ["SIG"], "ohm": 50})
    near, bare = r["rows"]
    assert bare["ohm"] is None and bare["planes"] == [] and not bare["on_target"] and "no plane" in bare["why"]
    assert (r["no_plane_mm"], r["off_mm"], r["status"]) == (4.0, 4.0, "over")
    assert r["delay_ps"] == pytest.approx(26 * near["ps_mm"], abs=0.1)


def test_a_track_end_in_the_clearance_round_its_own_via_is_left_out(tmp_path):
    """The planes are cleared for 1 mm round the via at the track's end: that millimetre is not judged."""
    text = board_for_lines(plane_with_a_hole("GND", "In1.Cu", (134, 109, 136, 111)), via("SIG", 135, 110),
                           *single_line(), ground=False)
    (r,) = lines(tmp_path, text, {"name": "feed", "nets": ["SIG"], "ohm": 50})
    assert (r["at_holes_mm"], r["length_mm"], r["off_mm"], r["vias"], r["status"]) == (1.0, 30.0, 0.0, 1, "ok")
    assert [row["length_mm"] for row in r["rows"]] == [29.0]


def test_a_pour_beside_the_track_lowers_its_impedance(tmp_path):
    line = {"name": "feed", "nets": ["SIG"]}
    (alone,) = lines(tmp_path, board_for_lines(*single_line(0.2)), line)
    both = [pour("GND", "F.Cu", 100, 100, 140, 109.7), pour("GND", "F.Cu", 100, 110.3, 140, 120)]     # 0.2 mm clear
    (r,) = lines(tmp_path, board_for_lines(*both, *single_line(0.2)), line)
    assert r["rows"][0]["pour_mm"] == [0.2, 0.2] and r["rows"][0]["length_mm"] == 30.0
    assert r["ohm"] == round(tline.impedance(Section(0.2, 0.035, PREPREG, AIR, side=0.2))["Z0"], 2)
    assert 0.8 * alone["ohm"] < r["ohm"] < 0.95 * alone["ohm"]
    (one,) = lines(tmp_path, board_for_lines(both[0], *single_line(0.2)), line)
    assert one["rows"][0]["pour_mm"] == [0.2, None] and r["ohm"] < one["ohm"] < alone["ohm"]
    far = [pour("GND", "F.Cu", 100, 100, 140, 108.9)]                                                 # 1 mm clear
    (r,) = lines(tmp_path, board_for_lines(*far, *single_line(0.2)), line)
    assert "pour_mm" not in r["rows"][0] and r["ohm"] == alone["ohm"]   # over four plane distances away: no matter


def test_a_track_on_an_inner_layer_lies_in_the_prepreg(tmp_path):
    """In2 stands on the core, 1.0 mm under In1's plane, and is pressed into the prepreg over the bottom's pour."""
    text = board_for_lines(pour("GND", "B.Cu", 100, 100, 140, 120), track("SIG", 105, 110, 135, 110, w=0.2, layer="In2.Cu"))
    (r,) = lines(tmp_path, text, {"name": "inner", "nets": ["SIG"]})
    (row,) = r["rows"]
    assert row["planes"] == [{"layer": "In1.Cu", "net": "GND", "side": "above", "mm": 1.0},
                             {"layer": "B.Cu", "net": "GND", "side": "below", "mm": 0.2}]
    assert row["ohm"] == round(tline.impedance(Section(0.2, 0.035, ((1.0, 4.5),), ((0.235, 4.3),)))["Z0"], 2)
    assert row["er_eff"] == pytest.approx(4.33, abs=0.05)


def test_a_pair_is_solved_as_a_pair(tmp_path):
    line = {"name": "usb", "pair": ["DP", "DN"], "ohm": 90}
    (r,) = lines(tmp_path, board_for_lines(*pair_line(0.2, 0.15)), line)
    (row,) = r["rows"]
    want = tline.impedance(Section(0.2, 0.035, PREPREG, AIR, gap=0.15))
    assert (row["gap_mm"], row["width_mm"], row["length_mm"]) == (0.15, 0.2, 30.0)
    assert row["ohm"] == round(want["Zdiff"], 2) and 85 < row["ohm"] < 105
    assert (r["kind"], r["nets"], r["skew_mm"], r["net_mm"]) == ("pair", ["DP", "DN"], 0.0, {"DP": 30.0, "DN": 30.0})
    (wide,) = lines(tmp_path, board_for_lines(*pair_line(0.2, 0.4)), line)
    assert wide["ohm"] > r["ohm"]


def test_where_a_pair_runs_apart_it_is_two_single_tracks(tmp_path):
    """The last 5 mm of DN run 3 mm further off. DP's first millimetre there is still near DN's corner, and
    is solved at the widening gap it sees; the rest of both is two tracks apart."""
    (r,) = lines(tmp_path, board_for_lines(*pair_line(0.2, 0.15, apart=3.0)), {"name": "usb", "pair": ["DP", "DN"], "ohm": 100})
    together, apart = r["rows"][:2]
    assert (together["gap_mm"], together["length_mm"], apart["gap_mm"]) == (0.15, 25.0, None)
    assert 4.0 < apart["length_mm"] < 5.0 and all(0.15 < row["gap_mm"] <= 1.0 for row in r["rows"][2:])
    alone = tline.impedance(Section(0.2, 0.035, PREPREG, AIR))["Z0"]
    assert apart["ohm"] == round(2 * alone, 2) and not apart["on_target"] and together["on_target"]
    assert r["status"] == "over" and r["off_mm"] == pytest.approx(5.0, abs=0.3) and r["length_mm"] == 30.0
    assert r["fit"]["row"] == 2 and 0.3 < r["fit"]["width_mm"] < 0.45   # 50 ohms each: near twice as wide


def test_a_pair_says_how_much_longer_one_track_is(tmp_path):
    (r,) = lines(tmp_path, board_for_lines(*pair_line(0.2, 0.15, longer=2.0)), {"name": "usb", "pair": ["DP", "DN"]})
    assert r["net_mm"] == {"DP": 30.0, "DN": 32.0} and r["skew_mm"] == 2.0 and r["length_mm"] == 31.0
    assert r["skew_ps"] == pytest.approx(2.0 * r["rows"][0]["ps_mm"], abs=0.06)


def test_what_cannot_be_solved_is_said(tmp_path):
    text = board_for_lines(*single_line(), *pair_line())

    def why(entry, **table):
        (r,) = lines(tmp_path, text, entry, **table)
        assert r["status"] == "error"
        return r["detail"]
    assert "no track on the board is on a net named 'NOPE'" in why({"name": "x", "nets": ["NOPE"]})
    assert "either nets" in why({"name": "x"}) and "either nets" in why({"name": "x", "nets": ["SIG"], "pair": ["DP", "DN"]})
    assert "two nets of one pair" in why({"name": "x", "pair": ["DP"]})
    assert "ohm must be a number above 0" in why({"name": "x", "nets": ["SIG"], "ohm": 0})
    assert "no entry 'ohms'" in why({"name": "x", "nets": ["SIG"], "ohms": 50})
    assert "no entry 'mask'" in why({"name": "x", "nets": ["SIG"]}, mask=1)
    assert "planes" in why({"name": "x", "nets": ["SIG"]}, planes=["VCC"])
    (r,) = lines(tmp_path, board_for_lines(*single_line(), stack=None), {"name": "x", "nets": ["SIG"]})
    assert r["status"] == "error" and "no stack-up saved in it" in r["detail"]
    (r,) = lines(tmp_path, board_for_lines(*single_line()), {"name": "x", "nets": ["S*"]})      # a pattern is fine
    assert r["status"] == "ok" and r["nets"] == ["SIG"]


def test_a_permittivity_the_stack_up_leaves_out_is_taken_and_said(tmp_path):
    stack = (("F.Cu", "copper", 0.035), ("dielectric 1", "prepreg", 0.2), ("In1.Cu", "copper", 0.035),
             ("dielectric 2", "core", 1.0), ("In2.Cu", "copper", 0.035), ("dielectric 3", "prepreg", 0.2),
             ("B.Cu", "copper", 0.035))
    (r,) = lines(tmp_path, board_for_lines(*single_line(), stack=stack), {"name": "feed", "nets": ["SIG"]})
    (same,) = lines(tmp_path, board_for_lines(*single_line()), {"name": "feed", "nets": ["SIG"]})
    assert r["ohm"] == same["ohm"] and any("no permittivity for dielectric 1" in n and "4.3" in n for n in r["notes"])
    (r,) = lines(tmp_path, board_for_lines(*single_line(), stack=stack), {"name": "feed", "nets": ["SIG"]}, er=3.6)
    assert r["ohm"] > same["ohm"]


def write(tmp_path, text, toml):
    p = tmp_path / "t.kicad_pcb"
    p.write_text(text)
    (tmp_path / "t.physics.toml").write_text(toml)
    return p


TOML = '[[line]]\nname = "Feed"\nnets = ["SIG"]\nohm = 50\n\n[[line]]\nname = "Pair"\npair = ["DP", "DN"]\nohm = 100\n'


def test_the_command_writes_a_study_record(tmp_path, capsys):
    p = write(tmp_path, board_for_lines(*single_line(), *pair_line(), mask=0.02), TOML)
    assert cli.main(["impedance", str(p)]) == 0
    out = capsys.readouterr().out
    assert "| Feed | 50 |" in out and "| Pair (pair) | 100 |" in out and "| ok |" in out
    folder = tmp_path / "t.physics" / "impedance"
    summary = json.loads((folder / "summary.json").read_text())
    assert summary["check"] == "impedance" and summary["status"] == "ok" and summary["schema"] == 1
    assert [r["name"] for r in summary["impedance"]] == ["Feed", "Pair"]
    assert all((folder / r["plot"]).stat().st_size > 10000 for r in summary["impedance"])
    report = (folder / "report.md").read_text()
    assert "All 2 lines are on their targets" in report and "In1.Cu (`GND`) 0.2 mm below" in report
    assert (folder / "inputs" / "t.physics.toml").is_file() and (folder / "report.html").is_file()
    assert cli.main(["impedance", str(p)]) == 0
    assert "No line has moved since" in capsys.readouterr().out


def test_a_line_off_its_target_fails_and_a_change_is_reported(tmp_path, capsys):
    p = write(tmp_path, board_for_lines(*single_line(), *pair_line()), TOML)
    assert cli.main(["impedance", str(p)]) == 0
    capsys.readouterr()
    p.write_text(board_for_lines(*single_line(0.2), *pair_line()))
    assert cli.main(["impedance", str(p), "--no-record"]) == 1
    out = capsys.readouterr().out
    assert "OVER" in out and "Feed: " in out and "now over, was ok" in out and "(the board file has changed since)" in out
    assert cli.main(["impedance", str(p), "--line", "pair", "--no-record"]) == 0
    out = capsys.readouterr().out
    assert "Pair (pair)" in out and "Feed" not in out
    assert cli.main(["impedance", str(p), "--line", "nothing"]) == 2


def test_all_and_status_take_the_lines_in(tmp_path, capsys):
    p = write(tmp_path, board_for_lines(*single_line(), *pair_line()), TOML)
    assert cli.main(["all", str(p)]) == 0
    assert (tmp_path / "t.physics" / "impedance" / "summary.json").is_file()
    capsys.readouterr()
    assert cli.main(["status", str(p)]) == 0
    assert "| impedance |" in capsys.readouterr().out
