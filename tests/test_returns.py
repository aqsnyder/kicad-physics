"""The return-path screen, on boards where the answer is plain."""
import json

import pytest

from kicad_physics import board, cli
from kicad_physics.checks import returns
from kicad_physics.geometry import Copper

from boards import layer_change, part, track_over_a_hole, track_over_two_pours

pytestmark = pytest.mark.usefixtures("each_kicad")


def screen(tmp_path, text, **table):
    p = tmp_path / "t.kicad_pcb"
    p.write_text(text)
    b = board.load(p)
    res, _ = returns.run(b, Copper(b), {"returns": table} if table else {})
    return res


def test_a_track_over_a_slot_is_a_gap_with_the_way_round_it(tmp_path):
    """The slot is 1 mm wide and 12 mm long, and the track crosses its middle: 6 + 1 + 6 mm round either end."""
    res = screen(tmp_path, track_over_a_hole())
    (f,) = res["findings"]
    assert (f["kind"], f["net"], f["layer"], f["what"]) == ("gap", "SIG", "F.Cu", "over a gap in GND on B.Cu")
    assert f["run_mm"] == 1.0 and f["way_mm"] == 13.0 and (f["x"], f["y"]) == (120.0, 110.0)
    assert res["track_mm"] == 30.0 and res["off_mm"] == 1.0 and res["status"] == "ok" and res["listed"] == 1
    assert res["layers"] == [{"layer": "F.Cu", "planes": ["B.Cu"], "track_mm": 30.0, "off_mm": 1.0}]
    assert res["planes"] == [{"layer": "B.Cu", "net": "GND", "pieces": 1, "mm2": 788.0}]


def test_the_way_round_is_the_shorter_one(tmp_path):
    (f,) = screen(tmp_path, track_over_a_hole(y=105.0))["findings"]       # 1 mm from the slot's end
    assert f["way_mm"] == 3.0


def test_a_clearance_hole_is_counted_but_not_listed(tmp_path):
    res = screen(tmp_path, track_over_a_hole(hole=(119.6, 109.6, 120.4, 110.4)))     # 0.8 mm square: 1.6 mm round
    assert res["findings"] == [] and res["off_mm"] == 0.8
    (f,) = screen(tmp_path, track_over_a_hole(hole=(119.6, 109.6, 120.4, 110.4)), min_way_mm=1.5)["findings"]
    assert f["kind"] == "gap" and f["way_mm"] == 1.6


def test_a_branch_over_the_hole_is_still_one_gap(tmp_path):
    (f,) = screen(tmp_path, track_over_a_hole(branch=True))["findings"]
    assert f["kind"] == "gap" and f["way_mm"] == 13.0 and f["run_mm"] == pytest.approx(3.0)


def test_a_track_from_one_pour_to_another_crosses_a_split(tmp_path):
    (f,) = screen(tmp_path, track_over_two_pours("PWR"))["findings"]
    assert (f["kind"], f["what"], f["run_mm"], f["other_net"]) == ("split", "from GND on B.Cu to PWR on B.Cu", 0.4, True)
    (f,) = screen(tmp_path, track_over_two_pours("GND"))["findings"]
    assert (f["kind"], f["what"], f["other_net"]) == ("split", "between two pieces of GND on B.Cu", False)


def test_a_track_that_leaves_the_plane_runs_off_it(tmp_path):
    (f,) = screen(tmp_path, track_over_two_pours(None))["findings"]
    assert (f["kind"], f["what"], f["run_mm"]) == ("off", "off the edge of GND on B.Cu", 15.0)
    res = screen(tmp_path, track_over_two_pours(None, end=121.5))             # 1.5 mm: under min_run_mm
    assert res["findings"] == [] and res["off_mm"] == 1.5


def test_a_planes_own_tracks_and_ignored_nets_are_not_screened(tmp_path):
    text = track_over_two_pours("PWR")
    assert screen(tmp_path, text.replace('"SIG"', '"PWR"'))["track_mm"] == 0
    res = screen(tmp_path, text, ignore=["SI*"])
    assert res["track_mm"] == 0 and res["findings"] == [] and "no track was screened" in res["notes"][-1]
    assert screen(tmp_path, text, nets=["SIG"])["listed"] == 1


def test_planes_can_be_named(tmp_path):
    (f,) = screen(tmp_path, track_over_two_pours("PWR"), planes=["GND"])["findings"]
    assert (f["kind"], f["what"]) == ("off", "off the edge of GND on B.Cu")   # PWR is no plane now
    res = screen(tmp_path, track_over_two_pours("PWR"), planes=["VCC"])
    assert res["status"] == "error" and "no pour on the board is on a net named in `planes`" in res["detail"]
    res = screen(tmp_path, track_over_two_pours("PWR"), plane_mm2=1000)
    assert res["status"] == "error" and "plane_mm2 = 1000" in res["detail"]


def test_accepted_findings_do_not_count_against_the_limit(tmp_path):
    text = track_over_two_pours("PWR")
    assert screen(tmp_path, text, max_listed=0)["status"] == "over"
    assert screen(tmp_path, text, max_listed=1)["status"] == "ok"
    res = screen(tmp_path, text, max_listed=0, accept=["SIG"])
    assert res["status"] == "ok" and res["listed"] == 0 and res["accepted"] == 1 and res["findings"][0]["accepted"]


@pytest.mark.parametrize("table, says", [
    ({"min_gap": 2}, "[returns] has no entry 'min_gap'"),
    ({"planes": "GND"}, "planes must be a list"),
    ({"min_way_mm": -1}, "min_way_mm must be a number of zero or more"),
    ({"max_listed": 1.5}, "max_listed must be a whole number"),
])
def test_a_table_that_cannot_be_read_is_an_error(tmp_path, table, says):
    res = screen(tmp_path, track_over_two_pours("PWR"), **table)
    assert res["status"] == "error" and says in res["detail"]


def test_a_layer_change_needs_a_return_via_near_it(tmp_path):
    res = screen(tmp_path, layer_change())
    (f,) = res["findings"]
    assert (f["kind"], f["layer"], f["what"]) == ("via", "F.Cu to B.Cu", "no GND via joins the planes on the two sides")
    assert res["layer_changes"] == {"judged": 1}
    res = screen(tmp_path, layer_change(stitch=2.0))
    assert res["findings"] == [] and res["layer_changes"] == {"judged": 1, "median_mm": 2.0, "worst_mm": 2.0}
    (f,) = screen(tmp_path, layer_change(stitch=8.0))["findings"]
    assert f["far_mm"] == 8.0 and f["what"] == "the nearest GND via is 8.0 mm away" and (f["x"], f["y"]) == (120, 110)
    assert screen(tmp_path, layer_change(stitch=8.0), via_reach_mm=10)["findings"] == []


def test_a_layer_change_beside_one_plane_needs_none(tmp_path):
    """Top to In2 on a board whose In1 is the plane: the same copper is next to both layers."""
    text = layer_change(to="In2.Cu").replace(' (zone (net "GND") (layer "In2.Cu")', ' (zone (net "") (layer "In2.Cu")')
    res = screen(tmp_path, text)
    assert res["findings"] == [] and res["layer_changes"] == {"judged": 0}


def test_a_layer_change_between_planes_of_two_nets_needs_a_part_between_them(tmp_path):
    """A ground via does not help there: the return crosses through a capacitor from one net to the other."""
    text = layer_change(inner=("GND", "PWR"), stitch=1.0)
    (f,) = screen(tmp_path, text)["findings"]
    assert f["kind"] == "via" and f["what"] == ("its planes are GND on one side and PWR on the other, and no part "
                                                 "joins them")

    def with_cap(y):
        return text.replace("\n)\n", "\n" + part("C1", 120, y, [("1", -0.5, 0, "PWR"), ("2", 0.5, 0, "GND")]) + "\n)\n")
    res = screen(tmp_path, with_cap(113.0))
    assert res["findings"] == [] and res["layer_changes"] == {"judged": 1, "median_mm": 3.0, "worst_mm": 3.0}
    (f,) = screen(tmp_path, with_cap(119.0))["findings"]
    assert f["far_mm"] == 9.0 and f["what"].endswith("the nearest part between them, C1, is 9.0 mm away")


def test_the_command_writes_a_record_and_says_what_is_new(tmp_path, capsys):
    board_file = tmp_path / "t.kicad_pcb"
    board_file.write_text(track_over_a_hole(hole=(119.6, 109.6, 120.4, 110.4)))
    assert cli.main(["returns", str(board_file)]) == 0                       # no sidecar file is needed
    out = capsys.readouterr().out
    assert "30 mm of track screened on 1 layer, 0.8 mm (3 %) with no plane under it" in out
    assert "Every screened track has a plane under it" in out
    rec = tmp_path / "t.physics" / "returns"
    assert {p.name for p in rec.iterdir()} >= {"report.md", "report.html", "summary.json", "returns_F_Cu.png"}
    board_file.write_text(track_over_a_hole())
    (tmp_path / "t.physics.toml").write_text("[returns]\nmax_listed = 0\n")
    assert cli.main(["returns", str(board_file)]) == 1
    out = capsys.readouterr().out
    assert "| 1 | SIG | F.Cu | crosses a gap: over a gap in GND on B.Cu | 1.0 | 13 | 120.0, 110.0 |" in out
    assert "1 place to look at: 1 crossing of a gap. Over the limit of 0." in out
    assert "- new: SIG on F.Cu: crosses a gap" in out and "the board file has changed since" in out
    summary = json.loads((rec / "summary.json").read_text())
    assert summary["status"] == "fail" and summary["returns"]["findings"][0]["way_mm"] == 13.0
    assert summary["returns_since"]["new"] == [{"kind": "gap", "net": "SIG", "layer": "F.Cu", "count": 1}]
    md = (rec / "report.md").read_text()
    assert "What was taken as a plane" in md and "returns_F_Cu.png" in md and "inputs/t.physics.toml" not in md
    assert (rec / "inputs" / "t.physics.toml").is_file()
    assert cli.main(["returns", str(board_file), "--no-record"]) == 1
    assert "The same places are listed as in the record of" in capsys.readouterr().out


def test_all_and_status_take_the_screen_when_the_sidecar_file_asks(tmp_path, capsys):
    board_file = tmp_path / "t.kicad_pcb"
    board_file.write_text(track_over_a_hole())
    (tmp_path / "t.physics.toml").write_text("[returns]\n")
    assert cli.main(["all", str(board_file)]) == 0
    assert "Return paths: 30 mm of track screened" in capsys.readouterr().out
    assert cli.main(["status", str(board_file)]) == 0
    assert "| returns |" in capsys.readouterr().out
    (tmp_path / "t.physics.toml").write_text("")
    assert cli.main(["all", str(board_file), "--no-record"]) == 0
    assert "Return paths" not in capsys.readouterr().out
