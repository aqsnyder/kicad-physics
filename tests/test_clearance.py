"""The clearance check, on boards where every gap is known."""
import json

import pytest

from kicad_physics import board, cli
from kicad_physics.checks import clearance
from kicad_physics.checks.clearance import need, rules, spacing
from kicad_physics.geometry import Copper

from boards import (FOUR_LAYERS, drawn, pad_beside_a_track, part_pads, pcb4, pour, side_by_side, stackup, track,
                    unused_lands_off, via_between)

pytestmark = pytest.mark.usefixtures("each_kicad")

MASKED = {"coated": True, "conformal": False, "altitude_m": 0.0}
BARE = dict(MASKED, coated=False)


def measure(tmp_path, items, volts=None, **table):
    p = tmp_path / "t.kicad_pcb"
    p.write_text(pcb4(stackup(*FOUR_LAYERS), *items))
    b = board.load(p)
    return clearance.run(b, Copper(b), {"clearance": dict(table, volts=volts or {"HV": 400})})


def found(res):
    return [(f["a"], f["b"], f["layer"], f["rule"], f["mm"], f["need_mm"]) for f in res["findings"]]


# ---- the table

@pytest.mark.parametrize("volts, column, mm", [
    (5, "B1", 0.05), (15, "B4", 0.05), (16, "A6", 0.25), (30, "B2", 0.1), (31, "B2", 0.6), (50, "A6", 0.4),
    (51, "B3", 1.5), (100, "B4", 0.13), (101, "B4", 0.4), (150, "B2", 0.6), (151, "B2", 1.25), (250, "B3", 6.4),
    (300, "A7", 0.8), (301, "B1", 0.25), (500, "B2", 2.5), (500, "A6", 1.5)])
def test_the_spacing_is_the_row_of_the_table_the_voltage_falls_in(volts, column, mm):
    assert spacing(volts, column) == mm


def test_each_volt_over_500_adds_to_the_500_volt_spacing():
    assert spacing(600, "B2") == pytest.approx(2.5 + 100 * 0.005)
    assert spacing(1000, "B1") == pytest.approx(0.25 + 500 * 0.0025)
    assert spacing(1500, "B4") == pytest.approx(0.8 + 1000 * 0.00305)


def test_where_the_copper_is_picks_the_column():
    assert need(MASKED, 60, False, False) == (0.1, "B1") and need(MASKED, 60, False, True) == (0.1, "B1")
    assert need(MASKED, 60, True, False) == (0.13, "B4")             # a track under solder mask
    assert need(MASKED, 60, True, True) == (0.5, "A6")               # a pad is open copper whatever covers the tracks
    assert need(BARE, 60, True, False) == (0.6, "B2")
    assert need(BARE, 60, True, True) == (0.6, "B2")                 # a bare pad: the larger of the pad's and the track's
    assert need(BARE, 20, True, True) == (0.25, "A6")
    assert need(dict(MASKED, conformal=True), 60, True, True) == (0.13, "A7")
    assert need(dict(MASKED, conformal=True), 60, True, False) == (0.13, "B4")
    assert need(dict(BARE, conformal=True), 200, True, False) == (0.4, "A5")
    assert need(dict(BARE, altitude_m=4000), 60, True, False) == (1.5, "B3")
    assert need(dict(MASKED, altitude_m=4000), 60, True, True) == (1.5, "B3")      # the pad's column stops at 3050 m
    assert need(dict(MASKED, altitude_m=4000), 60, True, False) == (0.13, "B4")
    assert need(dict(MASKED, altitude_m=4000), 60, False, True) == (0.1, "B1")


# ---- the sidecar file

@pytest.mark.parametrize("table, says", [
    (None, "needs a [clearance] table"), ({}, "volts must name at least one net"), ({"volts": {"A": "high"}}, "must be a number"),
    ({"volts": {"A": 5}, "coated": "yes"}, "coated must be true or false"), ({"volts": {"A": 5}, "altitude": 100}, "has no entry 'altitude'"),
    ({"volts": {"A": 5}, "accept": "D1"}, "accept must be a list"), ({"volts": {"A": 5}, "rules_above_mm": -1}, "rules_above_mm must be")])
def test_a_wrong_table_is_refused_in_words(table, says):
    with pytest.raises(clearance.ClearanceError, match=says.replace("[", r"\[").replace("]", r"\]")):
        clearance.settings({} if table is None else {"clearance": table})


def test_a_board_with_none_of_the_named_nets_is_an_error_and_a_missing_one_is_a_note(tmp_path):
    res = measure(tmp_path, side_by_side(1.0), {"VBUS": 60})
    assert res["status"] == "error" and "no net on the board" in res["detail"]
    res = measure(tmp_path, side_by_side(1.0), {"HV": 60, "VBUS": 60})
    assert res["status"] == "ok" and res["notes"] == ["no net on the board is named 'VBUS'"]


# ---- measuring

def test_tracks_under_mask_are_held_to_the_coated_column(tmp_path):
    res = measure(tmp_path, side_by_side(0.6))
    assert found(res) == [("HV", "LOW", "F.Cu", "B4", 0.6, 0.8)] and res["status"] == "under" and res["listed"] == 1
    (f,) = res["findings"]
    assert (f["volts"], f["between"], f["n"], f["accepted"]) == (400.0, ["a track", "a track"], 1, False)
    assert 109.9 < f["y"] < 111.1 and 105.0 <= f["x"] <= 125.0
    (row,) = res["nets"]
    assert (row["net"], row["volts"], row["status"], row["under"]) == ("HV", 400.0, "under", 1)
    assert row["closest"]["to"] == "LOW" and row["closest"]["mm"] == 0.6
    res = measure(tmp_path, side_by_side(0.9))
    assert res["status"] == "ok" and not res["findings"] and res["nets"][0]["closest"]["mm"] == 0.9


def test_bare_tracks_need_more(tmp_path):
    assert found(measure(tmp_path, side_by_side(0.9), coated=False)) == [("HV", "LOW", "F.Cu", "B2", 0.9, 2.5)]
    assert found(measure(tmp_path, side_by_side(0.9), {"HV": 60}, coated=False, altitude_m=4000)) == [
        ("HV", "LOW", "F.Cu", "B3", 0.9, 1.5)]


def test_inside_the_board_less_is_enough(tmp_path):
    res = measure(tmp_path, side_by_side(0.22, layer="In1.Cu") + side_by_side(0.3, layer="In2.Cu"))
    assert found(res) == [("HV", "LOW", "In1.Cu", "B1", 0.22, 0.25)]


def test_a_pad_is_open_copper(tmp_path):
    res = measure(tmp_path, pad_beside_a_track(1.0))
    assert found(res) == [("HV", "LOW", "F.Cu", "A6", 1.0, 1.5)] and res["findings"][0]["between"] == ["pad J1:1", "a track"]
    assert measure(tmp_path, pad_beside_a_track(1.6))["status"] == "ok"
    assert found(measure(tmp_path, pad_beside_a_track(0.6), conformal=True)) == [("HV", "LOW", "F.Cu", "A7", 0.6, 0.8)]


def test_a_via_with_no_land_on_a_layer_is_as_wide_as_its_hole_there(tmp_path):
    off = [via_between("HV", 135, 105, more=unused_lands_off()), track("L1", 135.35, 102, 135.35, 108, 0.2, layer="In1.Cu")]
    assert found(measure(tmp_path, off)) == [("HV", "L1", "In1.Cu", "B1", 0.1, 0.25)]


def test_a_via_is_copper_on_every_layer_it_passes(tmp_path):
    res = measure(tmp_path, [via_between("HV", 135, 105), track("L1", 135.75, 102, 135.75, 108, 0.3, layer="In1.Cu"),
                             track("L2", 135.52, 102, 135.52, 108, 0.3, layer="In2.Cu"),
                             track("L3", 135.9, 102, 135.9, 108, 0.3, layer="B.Cu")])
    assert found(res) == [("HV", "L3", "B.Cu", "B4", 0.45, 0.8), ("HV", "L2", "In2.Cu", "B1", 0.07, 0.25)]
    assert res["findings"][0]["between"] == ["a via", "a track"]


def test_pours_and_drawn_copper_count_with_their_stroke(tmp_path):
    res = measure(tmp_path, [pour("HV", "F.Cu", 130, 110, 136, 114), track("L1", 130, 114.65, 136, 114.65, 0.3)])
    assert found(res) == [("HV", "L1", "F.Cu", "B4", 0.5, 0.8)] and res["findings"][0]["between"] == ["a pour", "a track"]
    shape = drawn("HV", "F.Cu", [(130, 110), (136, 110), (136, 114), (130, 114)], width=0.2)
    res = measure(tmp_path, [shape, track("L1", 130, 115.0, 136, 115.0, 0.3)])          # 0.85 from the outline
    assert found(res) == [("HV", "L1", "F.Cu", "B4", 0.75, 0.8)]


def test_copper_with_no_net_is_copper_at_zero_volts(tmp_path):
    res = measure(tmp_path, [track("HV", 130, 114.65, 136, 114.65, 0.3), pour("", "F.Cu", 130, 110, 136, 114)])
    assert found(res) == [("", "HV", "F.Cu", "B4", 0.5, 0.8)]
    assert "`(no net)` and `HV`" in clearance.table(res)


def test_the_voltage_between_two_nets_is_what_counts(tmp_path):
    volts = {"HV": 400, "MID": 150, "ALSO": 400}
    items = (side_by_side(0.35, nets=("MID", "HV"), y=105) + side_by_side(0.5, nets=("MID", "HV"), y=110, layer="B.Cu")
             + side_by_side(0.1, nets=("HV", "ALSO"), y=115) + side_by_side(0.3, nets=("MID", "LOW"), y=120))
    res = measure(tmp_path, items, volts)
    assert found(res) == [("LOW", "MID", "F.Cu", "B4", 0.3, 0.4), ("HV", "MID", "F.Cu", "B4", 0.35, 0.4)]
    assert [f["volts"] for f in res["findings"]] == [150.0, 250.0]
    assert [(r["net"], r["status"]) for r in res["nets"]] == [("ALSO", "ok"), ("HV", "under"), ("MID", "under")]
    assert "closest" not in res["nets"][0] and "no copper at another voltage within" in clearance.table(res)


def test_a_pattern_gives_its_voltage_to_every_net_it_fits(tmp_path):
    items = side_by_side(0.6, nets=("/pwr/BUS_{A}", "LOW"), y=105) + side_by_side(0.6, nets=("/pwr/BUS_{B}", "LOW2"), y=110)
    res = measure(tmp_path, items, {"/pwr/BUS_*": 400})
    assert [r["net"] for r in res["nets"]] == ["/pwr/BUS_{A}", "/pwr/BUS_{B}"] and len(res["findings"]) == 2


def test_the_pads_of_one_part_can_be_accepted_and_nothing_else(tmp_path):
    part = part_pads("D1", [("1", 126, 107.1, "HV", 0.5, 0.6), ("2", 126.9, 107.1, "LOW", 0.5, 0.6)])
    res = measure(tmp_path, [part], {"HV": 60})
    assert found(res) == [("HV", "LOW", "F.Cu", "A6", 0.4, 0.5)] and res["findings"][0]["same_part"] == "D1"
    assert (res["status"], res["listed"], res["accepted"]) == ("under", 1, 0)
    res = measure(tmp_path, [part], {"HV": 60}, accept=["D*"])
    assert (res["status"], res["listed"], res["accepted"]) == ("ok", 0, 1) and res["findings"][0]["accepted"]
    assert res["nets"][0]["status"] == "ok" and "(accepted)" in clearance.table(res)
    assert "1 place closer" not in clearance.headline(res) and "1 accepted" in clearance.headline(res)
    res = measure(tmp_path, pad_beside_a_track(1.0), accept=["J1"])
    assert (res["status"], res["listed"], res["accepted"]) == ("under", 1, 0)


# ---- the rules for KiCad

def test_the_rules_say_what_the_check_measures(tmp_path):
    res = measure(tmp_path, side_by_side(0.6) + [track("MID", 105, 130, 125, 130)], {"HV": 400, "MID": 150})
    text = res["rules"]
    assert text.count("(rule ") == 7 and text.startswith("# Clearances by voltage")
    assert ('(rule "kicad-physics: 400 V to 0 V, inner layers (B1, 400 V apart)"\n  (layer inner)\n'
            "  (condition \"(A.NetName == 'HV') && (B.NetName != 'HV' && B.NetName != 'MID')\")\n"
            "  (constraint clearance (min 0.25mm)))") in text
    assert ("(A.NetName == 'HV') && (B.NetName == 'MID') && (A.Type == 'Pad' || B.Type == 'Pad')\")\n"
            "  (constraint clearance (min 0.8mm)))") in text
    assert "150 V to 0 V, inner layers" not in text                    # 0.2 mm: KiCad asks that much already
    assert "0.2 mm or less (KiCad's own default" in text
    order = [text.index(f"400 V to 0 V, {w}") for w in ("inner layers", "outer layers", "at pads on the outer layers")]
    assert order == sorted(order)                                      # the rule for pads comes last, so it wins at a pad


def test_a_net_given_zero_volts_is_like_every_net_not_named():
    st = dict(MASKED, rules_above_mm=0.2, rules_from="x")
    text = rules(st, {"HV": 400.0, "GND": 0.0})
    assert "(A.NetName == 'HV') && (B.NetName != 'HV')" in text and "GND" not in text


def test_a_net_whose_name_no_rule_can_quote_is_left_out_and_named():
    st = dict(MASKED, rules_above_mm=0.2, rules_from="x")
    text = rules(st, {"HV": 400.0, "5'_END": 400.0})
    assert "(A.NetName == 'HV') && (B.NetName != 'HV')" in text and text.count("5'_END") == 1
    assert "# The net 5'_END has a quote mark in its name" in text


def test_a_rule_is_written_only_above_what_the_project_asks(tmp_path):
    res = measure(tmp_path, side_by_side(0.6), {"HV": 60})
    assert res["rules"].count("(rule ") == 1 and "(min 0.5mm)" in res["rules"] and res["settings"]["rules_above_mm"] == 0.2
    (tmp_path / "t.kicad_pro").write_text(json.dumps({"net_settings": {"classes": [
        {"name": "Default", "clearance": 0.2}, {"name": "Power", "clearance": 0.5}, {"name": "Bus"}]}}))
    res = measure(tmp_path, side_by_side(0.6), {"HV": 60})
    assert res["rules"].count("(rule ") == 0 and "there is no rule to add" in res["rules"]
    assert res["settings"]["rules_above_mm"] == 0.5 and "net class in t.kicad_pro" in res["settings"]["rules_from"]
    res = measure(tmp_path, side_by_side(0.6), {"HV": 60}, rules_above_mm=0.05)
    assert res["rules"].count("(rule ") == 3 and "sidecar file" in res["settings"]["rules_from"]
    (tmp_path / "t.kicad_pro").write_text("not a project")
    assert measure(tmp_path, side_by_side(0.6), {"HV": 60})["settings"]["rules_above_mm"] == 0.2


# ---- the command

TOML = '[clearance]\nvolts = { "HV" = 400 }\n'


def write(tmp_path, items, toml=TOML):
    p = tmp_path / "t.kicad_pcb"
    p.write_text(pcb4(stackup(*FOUR_LAYERS), *items))
    (tmp_path / "t.physics.toml").write_text(toml)
    return p


def test_the_command_writes_a_study_record_and_the_rules(tmp_path, capsys):
    p = write(tmp_path, side_by_side(0.9) + pad_beside_a_track(1.6, y=120))
    assert cli.main(["clearance", str(p)]) == 0
    out = capsys.readouterr()
    assert "| `HV` | 400 | to `LOW`: a track and a track | 400 | 0.900 | 0.8 | B4 | F.Cu |" in out.out
    assert "as far apart as IPC-2221B table 6-1 asks" in out.out and "clearance.kicad_dru" in out.err
    folder = tmp_path / "t.physics" / "clearance"
    summary = json.loads((folder / "summary.json").read_text())
    assert (summary["check"], summary["status"], summary["schema"]) == ("clearance", "ok", 1)
    assert summary["clearance"]["plot"] == "clearance.png" and (folder / "clearance.png").stat().st_size > 10000
    assert (folder / "clearance.kicad_dru").read_text() == summary["clearance"]["rules"]
    report = (folder / "report.md").read_text()
    assert "The same as KiCad rules" in report and "| 500 | 0.25 | 2.5 | 12.5 | 0.8 | 0.8 | 1.5 | 0.8 |" in report
    assert (folder / "inputs" / "t.physics.toml").is_file() and (folder / "report.html").is_file()
    assert cli.main(["clearance", str(p)]) == 0
    assert "The same places are too close as in" in capsys.readouterr().out


def test_copper_too_close_fails_and_a_change_is_reported(tmp_path, capsys):
    p = write(tmp_path, side_by_side(0.9))
    assert cli.main(["clearance", str(p)]) == 0
    capsys.readouterr()
    p.write_text(pcb4(stackup(*FOUR_LAYERS), *side_by_side(0.6)))
    assert cli.main(["clearance", str(p), "--no-record"]) == 1
    out = capsys.readouterr().out
    assert "TOO CLOSE in 1 place" in out and "1 place closer than" in out
    assert "- new: HV and LOW on F.Cu (B4)" in out and "(the board file has changed since)" in out


def test_all_and_status_take_the_clearances_in(tmp_path, capsys):
    p = write(tmp_path, side_by_side(0.9))
    assert cli.main(["all", str(p)]) == 0
    assert (tmp_path / "t.physics" / "clearance" / "summary.json").is_file()
    capsys.readouterr()
    assert cli.main(["status", str(p)]) == 0
    assert "| clearance |" in capsys.readouterr().out
    (tmp_path / "t.physics.toml").write_text("[clearance]\n")
    assert cli.main(["clearance", str(p), "--no-record"]) == 1
    assert "ERROR: volts must name at least one net" in capsys.readouterr().out
