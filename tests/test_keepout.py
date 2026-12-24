"""The keep-out check, on boards where the copper inside each area is known."""
import json
import math

import pytest

from kicad_physics import board, cli
from kicad_physics.checks import keepout
from kicad_physics.geometry import Copper

from boards import FOUR_LAYERS, antenna_corner, pcb4, pour, rule_area, stackup, track, via_between

pytestmark = pytest.mark.usefixtures("each_kicad")

BOX = [130, 100, 140, 106]


def load(tmp_path, items):
    p = tmp_path / "t.kicad_pcb"
    p.write_text(pcb4(stackup(*FOUR_LAYERS), *items))
    return board.load(p)


def check(tmp_path, items, *tables):
    b = load(tmp_path, items)
    return [r for r, _ in keepout.run(b, Copper(b), {"keepout": list(tables)})]


def on(r, layer):
    return next(row for row in r["layers"] if row["layer"] == layer)


# ---- the area

def test_an_area_round_a_part_is_the_box_of_its_pads_and_a_margin(tmp_path):
    b = load(tmp_path, antenna_corner())
    area, what, ref = keepout.area_of(b, {"around": "ANT1", "margin_mm": 3})
    assert area.bounds == pytest.approx((130.6, 99.4, 141.4, 106.6)) and ref == "ANT1"
    assert what == "3 mm round the pads of ANT1"
    assert keepout.area_of(b, {"around": "ANT1"})[0].bounds == pytest.approx((133.6, 102.4, 138.4, 103.6))


def test_an_area_can_be_a_box_or_a_rule_area_of_the_board(tmp_path):
    inside = (' (footprint "t:X1" (layer "F.Cu") (at 120 110) (property "Reference" "X1")'
              + rule_area("", ["F.Cu"], 119, 109, 121, 111) + ")")
    b = load(tmp_path, antenna_corner() + [rule_area("ANT_CLEAR", ["F.Cu", "In1.Cu"], 131, 100, 140, 106),
                                           rule_area("", ["B.Cu"], 100, 100, 105, 105), inside])
    assert [(a.name, a.layers, a.ref) for a in b.areas] == [("ANT_CLEAR", ("F.Cu", "In1.Cu"), ""), ("", ("B.Cu",), ""),
                                                            ("", ("F.Cu",), "X1")]
    area, what, ref = keepout.area_of(b, {"area": "ANT_CLEAR"})
    assert area.bounds == (131.0, 100.0, 140.0, 106.0) and what == "the rule area ANT_CLEAR" and ref is None
    assert keepout.area_of(b, {"area": "ANT_CLEAR", "margin_mm": 1})[0].bounds == (130.0, 99.0, 141.0, 107.0)
    area, what, _ = keepout.area_of(b, {"box": [140, 106, 130, 100], "margin_mm": 0.5})
    assert area.bounds == (129.5, 99.5, 140.5, 106.5) and what == "a box widened by 0.5 mm"


@pytest.mark.parametrize("table, says", [
    ({"box": BOX, "around": "ANT1"}, "give the area one way"), ({}, "give the area one way"),
    ({"around": "ANT9"}, "no part 'ANT9' on the board"), ({"box": [1, 2, 3]}, "box must be four numbers"),
    ({"box": [1, 2, 1, 5]}, "box has no area"), ({"area": "NOPE"}, r"no rule area named 'NOPE' in the board \(none of"),
    ({"box": BOX, "margin": 2}, "has no entry 'margin'"), ({"box": BOX, "margin_mm": -1}, "margin_mm must be a number")])
def test_a_wrong_table_is_refused_in_words(tmp_path, table, says):
    with pytest.raises(keepout.KeepoutError, match=says):
        keepout.area_of(load(tmp_path, antenna_corner()), table)


# ---- the copper inside

def test_copper_inside_is_found_on_every_layer_and_named(tmp_path):
    (r,) = check(tmp_path, antenna_corner(), {"name": "Antenna", "around": "ANT1", "margin_mm": 3,
                                             "allow_nets": ["ANT_FEED"], "allow_parts": ["C9"]})
    assert (r["status"], r["around"], r["area_mm2"], r["box"]) == ("over", "ANT1", 77.76, [130.6, 99.4, 141.4, 106.6])
    assert [(row["layer"], row["copper_mm2"]) for row in r["layers"]] == [
        ("F.Cu", 0.0), ("In1.Cu", 14.04), ("In2.Cu", 62.04), ("B.Cu", pytest.approx(8.4 * 0.25 + math.pi * 0.125 ** 2 / 2, abs=0.002))]
    assert on(r, "In1.Cu")["copper"] == [{"net": "GND", "mm2": 14.04, "what": "a pour"}]
    assert on(r, "B.Cu")["copper"][0]["what"] == "a track" and "nearest_mm" not in on(r, "B.Cu")
    assert on(r, "F.Cu")["copper"] == [] and "nearest_mm" not in on(r, "F.Cu")           # all that is there is allowed
    assert r["copper_mm2"] == pytest.approx(14.04 + 62.04 + 2.125, abs=0.002)
    assert r["allowed"] == {"nets": ["ANT_FEED"], "parts": ["C9"]} and any("pads of ANT1" in n for n in r["notes"])


def test_what_is_not_allowed_counts_and_the_parts_own_pads_never_do(tmp_path):
    (r,) = check(tmp_path, antenna_corner(), {"name": "Antenna", "around": "ANT1", "margin_mm": 3, "layers": ["F.Cu"]})
    assert [c["net"] for c in on(r, "F.Cu")["copper"]] == ["ANT_FEED", "GND"]
    feed, ground = on(r, "F.Cu")["copper"]
    assert feed["what"] == "a track and pad C9:1" and ground == {"net": "GND", "mm2": 0.25, "what": "pad C9:2"}
    (r,) = check(tmp_path, antenna_corner(), {"name": "Antenna", "around": "ANT1", "margin_mm": 3, "layers": ["F.Cu"],
                                             "allow_nets": ["ANT_*"]})
    assert on(r, "F.Cu")["copper"] == [{"net": "GND", "mm2": 0.25, "what": "pad C9:2"}]
    (r,) = check(tmp_path, antenna_corner(), {"name": "As a box", "box": [133.6, 102.4, 138.4, 103.6], "margin_mm": 3,
                                             "layers": ["F.Cu"], "allow_nets": ["ANT_FEED"], "allow_parts": ["C?"]})
    assert on(r, "F.Cu")["copper"] == [{"net": "", "mm2": 0.96, "what": "pad ANT1:2"}]    # a pad with no net is copper


def test_only_the_layers_asked_are_judged(tmp_path):
    table = {"name": "Outer only", "box": BOX, "layers": ["F.Cu", "B.Cu"]}
    (r,) = check(tmp_path, [pour("GND", "In1.Cu", 100, 100, 140, 122)], table)
    assert r["status"] == "ok" and [row["layer"] for row in r["layers"]] == ["F.Cu", "B.Cu"]
    (r,) = check(tmp_path, [pour("GND", "In1.Cu", 100, 100, 140, 122)], dict(table, layers=["In*"]))
    assert r["status"] == "over" and on(r, "In1.Cu")["copper_mm2"] == 60.0 and on(r, "In2.Cu")["copper_mm2"] == 0.0
    (r,) = check(tmp_path, [], dict(table, layers=["L9"]))
    assert r["status"] == "error" and "no copper layer of the board" in r["detail"]


def test_a_via_is_copper_on_every_layer_and_copper_with_no_net_counts(tmp_path):
    (r,) = check(tmp_path, [via_between("SIG", 135, 103, size=0.6), pour("", "B.Cu", 138, 104, 142, 108)],
                 {"name": "Box", "box": BOX})
    disc = math.pi * 0.3 ** 2
    assert [row["copper_mm2"] for row in r["layers"]] == pytest.approx([disc, disc, disc, disc + 4.0], abs=0.01)
    assert [c["net"] for c in on(r, "B.Cu")["copper"]] == ["", "SIG"] and on(r, "F.Cu")["copper"][0]["what"] == "a via"
    assert "`(no net)` (a pour)" in keepout.table([r])


def test_copper_at_the_edge_is_outside_and_its_distance_is_given(tmp_path):
    items = [pour("GND", "F.Cu", 100, 100, 130, 122), track("SIG", 120, 108, 145, 108, 0.5, layer="B.Cu")]
    (r,) = check(tmp_path, items, {"name": "Box", "box": BOX})
    assert r["status"] == "ok" and r["copper_mm2"] == 0.0
    assert on(r, "F.Cu")["nearest_mm"] == 0.0 and on(r, "B.Cu")["nearest_mm"] == 1.75 and "nearest_mm" not in on(r, "In1.Cu")
    assert "| 0.00 on F.Cu | ok |" in keepout.table([r])


def test_a_little_copper_can_be_let_through(tmp_path):
    items = [track("SIG", 129, 103, 131, 103, 0.2)]                  # 1 mm of it inside, and its round end
    table = {"name": "Box", "box": BOX}
    (r,) = check(tmp_path, items, table)
    inside = 1.0 * 0.2 + math.pi * 0.1 ** 2 / 2
    assert r["status"] == "over" and r["copper_mm2"] == pytest.approx(inside, abs=0.001)
    (r,) = check(tmp_path, items, dict(table, max_mm2=0.5))
    assert r["status"] == "ok" and "ok: within 0.5 mm²" in keepout.table([r])


def test_a_wrong_table_does_not_stop_the_others(tmp_path):
    a, b, c = check(tmp_path, antenna_corner(), {"name": "No such part", "around": "ANT7"}, {"box": BOX},
                    {"name": "Box", "box": BOX, "layers": ["F.Cu"], "allow_nets": ["ANT_FEED"], "allow_parts": ["ANT1", "C9"]})
    assert (a["status"], a["detail"]) == ("error", "no part 'ANT7' on the board")
    assert (b["name"], b["status"], b["detail"]) == ("keepout 2", "error", "a [[keepout]] needs a name")
    assert c["status"] == "ok"
    assert "1 of" not in keepout.headline([c]) and "2 of 3 keep-outs have copper inside or could not" in keepout.headline([a, b, c])


# ---- the command

TOML = ('[[keepout]]\nname = "Chip antenna"\naround = "ANT1"\nmargin_mm = 3\nallow_nets = ["ANT_FEED"]\n'
        'allow_parts = ["C9"]\nlayers = ["F.Cu", "In1.Cu"]\n')


def write(tmp_path, items, toml=TOML):
    p = tmp_path / "t.kicad_pcb"
    p.write_text(pcb4(stackup(*FOUR_LAYERS), *items))
    (tmp_path / "t.physics.toml").write_text(toml)
    return p


def test_the_command_writes_a_study_record(tmp_path, capsys):
    p = write(tmp_path, antenna_corner())
    assert cli.main(["keepout", str(p)]) == 1
    out = capsys.readouterr().out
    assert "| Chip antenna | 3 mm round the pads of ANT1 | 10.8 × 7.2 | 2 | 14.04 | In1.Cu: `GND` (a pour) | – | COPPER INSIDE |" in out
    folder = tmp_path / "t.physics" / "keepout"
    summary = json.loads((folder / "summary.json").read_text())
    assert (summary["check"], summary["status"], summary["schema"]) == ("keepout", "fail", 1)
    (r,) = summary["keepouts"]
    assert r["plot"] == "keepout1_Chip_antenna.png" and (folder / r["plot"]).stat().st_size > 10000
    report = (folder / "report.md").read_text()
    assert "1 of 1 keep-out has copper inside" in report and "| In1.Cu | 14.04 | `GND`: a pour, 14.04 mm² | – |" in report
    assert (folder / "inputs" / "t.physics.toml").is_file() and (folder / "report.html").is_file()


def test_a_cleared_area_passes_and_the_change_is_reported(tmp_path, capsys):
    p = write(tmp_path, antenna_corner())
    assert cli.main(["keepout", str(p)]) == 1
    capsys.readouterr()
    wide = [i.replace("(xy 132 100) (xy 132 106) (xy 140 106)", "(xy 130 100) (xy 130 107) (xy 140 107)") for i in antenna_corner()]
    p.write_text(pcb4(stackup(*FOUR_LAYERS), *wide))
    assert cli.main(["keepout", str(p), "--no-record"]) == 0
    out = capsys.readouterr().out
    assert "| 0.00 | – | 0.40 on In1.Cu | ok |" in out
    assert "Chip antenna: 0.00 mm² of copper inside, was 14.04; now ok, was copper inside" in out
    assert "(the board file has changed since)" in out


def test_all_and_status_take_the_keep_outs_in(tmp_path, capsys):
    p = write(tmp_path, antenna_corner(), TOML.replace(', "In1.Cu"', ""))
    assert cli.main(["all", str(p)]) == 0
    assert (tmp_path / "t.physics" / "keepout" / "summary.json").is_file()
    capsys.readouterr()
    assert cli.main(["status", str(p)]) == 0
    assert "| keepout |" in capsys.readouterr().out
    (tmp_path / "t.physics.toml").write_text("[selftest]\n")
    assert cli.main(["keepout", str(p), "--no-record"]) == 2
