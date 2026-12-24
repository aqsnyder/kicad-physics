"""The reader and the exact copper check: what counts as copper, and what joins what."""
import json

import pytest

from kicad_physics import board, cli
from kicad_physics.checks import selftest
from kicad_physics.geometry import Copper

from boards import custom_part, drawn, part, pcb, rectangle_loop, track, via

pytestmark = pytest.mark.usefixtures("each_kicad")


def load(tmp_path, *items):
    p = tmp_path / "t.kicad_pcb"
    p.write_text(pcb(*items))
    return board.load(p)


def pieces(b, net="A"):
    return len(Copper(b).islands(net))


TWO_PADS = [part("R1", 100, 100, [("1", 0, 0, "A")]), part("R2", 105, 100, [("1", 0, 0, "A")])]


def test_a_filled_graphic_with_a_net_is_copper(tmp_path):
    shape = drawn("A", "F.Cu", [(99.9, 99.9), (105.1, 99.9), (105.1, 100.1), (99.9, 100.1)])
    assert pieces(load(tmp_path, *TWO_PADS)) == 2
    assert pieces(load(tmp_path, *TWO_PADS, shape)) == 1


def test_a_graphic_reaches_as_far_as_its_stroke(tmp_path):
    # the outline stops 0.1 mm short of R2's pad; a 0.3 mm stroke adds 0.15 mm all round and closes the gap
    outline = [(99.9, 99.9), (104.7, 99.9), (104.7, 100.1), (99.9, 100.1)]
    assert pieces(load(tmp_path, *TWO_PADS, drawn("A", "F.Cu", outline))) == 2
    assert pieces(load(tmp_path, *TWO_PADS, drawn("A", "F.Cu", outline, width=0.3))) == 1


def test_an_unfilled_graphic_is_only_its_outline(tmp_path):
    ring = [(98, 98), (107, 98), (107, 102), (98, 102)]          # goes round both pads without touching them
    b = load(tmp_path, *TWO_PADS, drawn("A", "F.Cu", ring, width=0.2, fill=False))
    assert len(b.tracks) == 4 and not b.fills
    assert pieces(b) == 3
    assert pieces(load(tmp_path, *TWO_PADS, drawn("A", "F.Cu", ring, width=0.2))) == 1


def test_a_graphic_with_no_net_is_copper_that_joins_nothing(tmp_path):
    shape = drawn("A", "F.Cu", [(99.9, 99.9), (105.1, 99.9), (105.1, 100.1), (99.9, 100.1)]).replace(' (net "A")', "")
    b = load(tmp_path, *TWO_PADS, shape)
    assert pieces(b) == 2 and any("copper graphics with no net" in n for n in b.notes)
    assert [f.net for f in b.fills] == [""]


def test_a_track_with_its_mask_opened_is_read(tmp_path):
    b = load(tmp_path, *TWO_PADS, track("A", 100, 100, 105, 100, mask=True))
    assert [(t.layer, t.net) for t in b.tracks] == [("F.Cu", "A")]
    assert pieces(b) == 1


def test_a_custom_pad_is_its_whole_shape(tmp_path):
    arm = [(-0.2, -0.2), (3.0, -0.2), (3.0, 0.2), (-0.2, 0.2)]   # reaches 3 mm from the anchor
    r2 = part("R2", 105, 100, [("1", 0, 0, "A")])
    joined = load(tmp_path, custom_part("Q1", 100, 100, "A", arm), r2, track("A", 102.9, 100, 105, 100))
    assert pieces(joined) == 1
    # turned a quarter turn the arm points up the board (y down, counter-clockwise) and misses the track
    turned = load(tmp_path, custom_part("Q1", 100, 100, "A", arm, rot=90), r2, track("A", 102.9, 100, 105, 100))
    assert pieces(turned) == 2
    assert turned.pad("Q1", "1").contains(100, 97.5) and not turned.pad("Q1", "1").contains(102.5, 100)


def test_tracks_join_by_their_width(tmp_path):
    def two(gap):                                     # two 0.3 mm tracks side by side, `gap` mm of clear space
        return load(tmp_path, *TWO_PADS, track("A", 100, 100, 102.5, 100),
                    track("A", 102.5, 100.3 + gap, 105, 100.3 + gap), track("A", 105, 100.3 + gap, 105, 100))
    assert pieces(two(-0.05)) == 1                    # overlapping by 50 um, centrelines 0.25 mm apart
    assert pieces(two(0.05)) == 2


def test_a_track_ending_on_the_middle_of_another_joins_it(tmp_path):
    b = load(tmp_path, *TWO_PADS, part("R3", 102.5, 103, [("1", 0, 0, "A")]),
             track("A", 100, 100, 105, 100), track("A", 102.5, 103, 102.5, 100.1))
    assert pieces(b) == 1


def test_a_via_joins_layers_and_a_missing_one_does_not(tmp_path):
    items = [part("R1", 100, 100, [("1", 0, 0, "A")]), part("R2", 105, 100, [("1", 0, 0, "A")], layer="B.Cu"),
             track("A", 100, 100, 102, 100), track("A", 102, 100, 105, 100, layer="B.Cu")]
    assert pieces(load(tmp_path, *items)) == 2
    assert pieces(load(tmp_path, *items, via("A", 102, 100))) == 1


# ---- the self-test

def cut(tmp_path):
    """The rectangle loop with one side of net B removed."""
    p = tmp_path / "t.kicad_pcb"
    p.write_text(rectangle_loop().replace(track("B", 120.0, 110.0, 120.0, 100.0), ""))
    return p


def test_selftest_passes_a_routed_board(tmp_path):
    p = tmp_path / "t.kicad_pcb"
    p.write_text(rectangle_loop())
    res = selftest.run(board.load(p))
    assert res["status"] == "ok" and res["nets_checked"] == 2 and not res["split"]


def test_selftest_names_the_split_net_and_its_pieces(tmp_path):
    res = selftest.run(board.load(cut(tmp_path)))
    assert res["status"] == "fail"
    (s,) = res["split"]
    assert s["net"] == "B" and s["pieces"] == [["J1.2"], ["P1.2"]] and s["unrouted"] is None
    assert "SPLIT" in selftest.table(res)


def test_selftest_accepts_a_net_listed_as_unrouted(tmp_path):
    res = selftest.run(board.load(cut(tmp_path)), unrouted=["B"])
    assert res["status"] == "ok" and res["split"][0]["unrouted"] == "listed"


def test_selftest_takes_kicads_word_for_what_is_unrouted(tmp_path):
    drc = tmp_path / "drc.json"
    drc.write_text(json.dumps({"unconnected_items": [{"items": [{"uuid": "P1-2"}, {"uuid": "J1-2"}]}]}))
    res = selftest.run(board.load(cut(tmp_path)), drc=drc)
    assert res["status"] == "ok" and res["split"][0]["unrouted"] == "kicad"
    # a report that names another net does not excuse this one, and that net is reported back
    drc.write_text(json.dumps({"unconnected_items": [{"items": [{"uuid": "P1-1"}, {"uuid": "J1-1"}]}]}))
    res = selftest.run(board.load(cut(tmp_path)), drc=drc)
    assert res["status"] == "fail" and res["joined_but_open_in_kicad"] == ["A"]


def test_selftest_command_writes_a_study_record(tmp_path, capsys):
    p = cut(tmp_path)
    assert cli.main(["selftest", str(p)]) == 1
    folder = tmp_path / "t.physics" / "selftest"
    summary = json.loads((folder / "summary.json").read_text())
    assert summary["status"] == "fail" and summary["selftest"]["split"][0]["net"] == "B"
    assert len(summary["board"]["sha256"]) == 64 and summary["tool"]["name"] == "kicad-physics"
    assert (folder / "report.html").stat().st_size > 1000 and (folder / "copper.png").stat().st_size > 1000
    assert "SPLIT" in (folder / "report.md").read_text()
    assert "study record at" in capsys.readouterr().err

    (tmp_path / "t.physics.toml").write_text('[selftest]\nunrouted = ["B"]\n')
    out = tmp_path / "elsewhere"
    assert cli.main(["selftest", str(p), "--out", str(out)]) == 0
    assert (out / "selftest" / "report.html").exists()
    assert (out / "selftest" / "inputs" / "t.physics.toml").exists()


def test_no_record_writes_nothing(tmp_path):
    p = tmp_path / "t.kicad_pcb"
    p.write_text(rectangle_loop())
    assert cli.main(["selftest", str(p), "--no-record"]) == 0
    assert not (tmp_path / "t.physics").exists()


# ---- records over time: is the record still about this board, and what changed since it

def test_status_knows_a_missing_a_current_and_a_stale_record(tmp_path, capsys):
    p = tmp_path / "t.kicad_pcb"
    p.write_text(rectangle_loop())
    assert cli.main(["status", str(p)]) == 1
    assert "NO RECORD" in capsys.readouterr().out
    assert cli.main(["selftest", str(p)]) == 0
    assert cli.main(["status", str(p)]) == 0
    assert "| selftest |" in (out := capsys.readouterr().out) and "current" in out
    p.write_text(rectangle_loop(a=21.0))              # the board is edited after the record was made
    assert cli.main(["status", str(p), "--json", str(tmp_path / "s.json")]) == 1
    assert "STALE: the board file has changed" in capsys.readouterr().out
    assert json.loads((tmp_path / "s.json").read_text())["records"]["selftest"]["stale"] == ["the board file has changed"]


def test_status_fails_on_a_record_that_failed(tmp_path, capsys):
    p = cut(tmp_path)
    assert cli.main(["selftest", str(p)]) == 1
    assert cli.main(["status", str(p)]) == 1
    assert "FAIL" in capsys.readouterr().out


def test_a_run_says_what_changed_since_the_record(tmp_path, capsys):
    p = tmp_path / "t.kicad_pcb"
    p.write_text(rectangle_loop())
    assert cli.main(["selftest", str(p)]) == 0
    assert "Since" not in capsys.readouterr().out     # nothing to compare with on the first run
    cut(tmp_path)
    assert cli.main(["selftest", str(p), "--no-record"]) == 1
    out = capsys.readouterr().out
    assert "the board file has changed since" in out and "- newly split: B" in out
    summary = json.loads((tmp_path / "t.physics" / "selftest" / "summary.json").read_text())
    assert summary["status"] == "ok" and summary["schema"] == 1      # --no-record left the record alone
    assert cli.main(["selftest", str(p)]) == 1
    p.write_text(rectangle_loop())
    assert cli.main(["selftest", str(p)]) == 0
    assert "- no longer split: B" in capsys.readouterr().out
    since = json.loads((tmp_path / "t.physics" / "selftest" / "summary.json").read_text())["selftest"]["since"]
    assert since["no_longer_split"] == ["B"] and since["board_changed"] is True


def test_the_guide_is_shipped_and_printed(capsys):
    assert cli.main(["guide"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("# Running a study with kicad-physics") and "summary.json" in out
