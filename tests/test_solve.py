"""Physics checks against textbook values. Skipped where fasthenry isn't installed."""
import json
import math

import pytest

from kicad_physics import board, cli
from kicad_physics.checks import loop as model
from kicad_physics.solvers import fasthenry

from boards import (rectangle_loop, slanted_loop, trace_over_pinched_plane, trace_over_plane,
                    track_out_and_back)

try:
    fasthenry.find_binary()
except fasthenry.SolverError:
    pytestmark = pytest.mark.skip(reason="fasthenry not installed (run `kicad-physics fasthenry`)")

MU0 = 4e-7 * math.pi


def solve(tmp_path, text, port, path, freq, **kw):
    p = tmp_path / "t.kicad_pcb"
    p.write_text(text)
    m = model.build(board.load(p), port, path, freq=freq, **kw)
    return fasthenry.solve(m.text, freq)


def test_rectangle_of_track_matches_grover(tmp_path):
    a, b, w, t = 0.020, 0.010, 0.3e-3, 0.035e-3
    r = 0.2235 * (w + t)                              # geometric mean distance of a thin strip
    d = math.hypot(a, b)
    grover = MU0 / math.pi * (a * math.log(2 * a / r) + b * math.log(2 * b / r) + 2 * d
                              - a * math.asinh(a / b) - b * math.asinh(b / a) - 2 * (a + b))
    _, l = solve(tmp_path, rectangle_loop(), "P1:1-2", ["J1:2-1"], 1e4)
    assert l == pytest.approx(grover, rel=0.05)       # about 60 nH


def test_trace_over_a_pour_is_a_microstrip(tmp_path):
    h, w, ln = 1.0e-3, 0.3e-3, 0.020
    micro = MU0 / (2 * math.pi) * math.log(8 * h / w + w / (4 * h)) * ln     # about 13 nH
    _, with_plane = solve(tmp_path, trace_over_plane(), "P1:1-2", ["J1:2-1"], 1e7, mesh=0.5)
    _, no_plane = solve(tmp_path, trace_over_plane(plane=False), "P1:1-2", ["J1:2-1"], 1e7)
    assert micro < with_plane < 1.5 * micro            # the vias and the 1 mm pad offsets add a little
    assert no_plane > 1.5 * with_plane


def test_a_pinched_plane_adds_inductance(tmp_path):
    _, whole = solve(tmp_path, trace_over_pinched_plane(pinched=False), "P1:1-2", ["J1:2-1"], 1e7, mesh=0.5)
    _, pinched = solve(tmp_path, trace_over_pinched_plane(), "P1:1-2", ["J1:2-1"], 1e7, mesh=0.5)
    assert 1.1 * whole < pinched < 3 * whole          # the return current has to squeeze through the neck


def area(tmp_path, text, **lp):
    p = tmp_path / "t.kicad_pcb"
    p.write_text(text)
    r = model.run(board.load(p), dict(port="P1:1-2", path=["J1:2-1"], **lp), {})
    assert not any("area" in n for n in r["notes"])
    return r["area_mm2"], r["area_flat_mm2"], r["area_standing_mm2"]


def test_the_area_a_loop_of_track_encloses_is_the_area_inside_its_centre_line(tmp_path):
    assert area(tmp_path, rectangle_loop()) == pytest.approx((200.0, 200.0, 0.0), abs=0.05)
    assert area(tmp_path, rectangle_loop(a=30.0, b=5.0)) == pytest.approx((150.0, 150.0, 0.0), abs=0.05)
    assert area(tmp_path, trace_over_plane(plane=False)) == pytest.approx((100.0, 100.0, 0.0), abs=0.05)   # 20 x 5


def test_over_a_plane_the_area_is_the_length_times_the_height(tmp_path):
    """20 mm of track 1 mm above its return. The return current gathers under the track at 10 MHz, and
    spreads over the pour at 1 kHz, where it comes back down the pour's middle, between the two vias."""
    whole, flat, standing = area(tmp_path, trace_over_plane())
    assert standing == pytest.approx(20.0, abs=0.1) and flat < 3.5 and whole < 20.5
    _, slow_flat, slow_standing = area(tmp_path, trace_over_plane(), freq=1e3)
    assert slow_standing == pytest.approx(20.0, abs=0.1) and slow_flat > 2 * flat


def test_a_pinched_plane_makes_the_current_go_round(tmp_path):
    whole, *_ = area(tmp_path, trace_over_pinched_plane(pinched=False))
    pinched, flat, standing = area(tmp_path, trace_over_pinched_plane())
    assert pinched > 1.8 * whole and flat > 30 and standing == pytest.approx(20.2, abs=0.3)


def test_a_side_drawn_in_pieces_solves_like_one_segment(tmp_path):
    # the pieces differ in direction by a few microradians: FastHenry takes filaments as parallel only
    # below 0.3 urad, and its formula for the rest blows up when they touch end to end
    _, one = solve(tmp_path, slanted_loop(pieces=1), "P1:1-2", ["J1:2-1"], 1e6)
    _, three = solve(tmp_path, slanted_loop(pieces=3), "P1:1-2", ["J1:2-1"], 1e6)
    assert three == pytest.approx(one, rel=0.01)


def test_cli_fails_over_the_limit(tmp_path, capsys):
    (tmp_path / "t.kicad_pcb").write_text(rectangle_loop())
    (tmp_path / "t.physics.toml").write_text(
        'freq = 1e6\n[[loop]]\nname = "big"\nport = "P1:1-2"\npath = ["J1:2-1"]\nmax_nH = 5\n')
    assert cli.main(["loops", str(tmp_path / "t.kicad_pcb")]) == 1
    assert "OVER LIMIT" in capsys.readouterr().out
    (tmp_path / "t.physics.toml").write_text(
        'freq = 1e6\n[[loop]]\nname = "big"\nport = "P1:1-2"\npath = ["J1:2-1"]\nmax_nH = 100\n')
    assert cli.main(["loops", str(tmp_path / "t.kicad_pcb")]) == 0


def test_the_old_command_and_sidecar_name_still_work(tmp_path, capsys):
    (tmp_path / "t.kicad_pcb").write_text(rectangle_loop())
    (tmp_path / "t.loops.toml").write_text(
        'freq = 1e6\n[[loop]]\nname = "big"\nport = "P1:1-2"\npath = ["J1:2-1"]\nmax_nH = 100\n')
    assert cli.legacy_loops_main([str(tmp_path / "t.kicad_pcb")]) == 0
    err = capsys.readouterr().err
    assert "kicad-physics loops" in err and "t.physics.toml" in err


SIDECAR = 'freq = 1e6\n[[loop]]\nname = "big loop"\nport = "P1:1-2"\npath = ["J1:2-1"]\nmax_nH = 100\n'


def test_all_runs_every_check_and_writes_the_study_records(tmp_path, capsys):
    (tmp_path / "t.kicad_pcb").write_text(rectangle_loop())
    (tmp_path / "t.physics.toml").write_text(SIDECAR)
    assert cli.main(["all", str(tmp_path / "t.kicad_pcb")]) == 0
    out = capsys.readouterr().out
    assert "2 read as one piece of copper" in out and "| big loop |" in out
    folder = tmp_path / "t.physics"
    assert (folder / "selftest" / "report.html").exists()
    summary = json.loads((folder / "loops" / "summary.json").read_text())
    (loop,) = summary["loops"]
    assert summary["status"] == "ok" and 40 < loop["L_nH"] < 80 and "FastHenry" in summary["solver"]
    assert summary["sidecar"]["file"] == "t.physics.toml" and len(summary["board"]["sha256"]) == 64
    assert (folder / "loops" / loop["plot"]).stat().st_size > 1000
    assert (folder / "loops" / loop["model"]).read_text().startswith("* kicad-physics loop")
    assert (folder / "loops" / "inputs" / "t.physics.toml").read_text() == SIDECAR
    html = (folder / "loops" / "report.html").read_text()
    assert "data:image/png;base64," in html and "big loop" in html and "<script" not in html
    assert "| big loop |" in (folder / "loops" / "report.md").read_text()


def test_all_fails_when_a_check_fails(tmp_path):
    (tmp_path / "t.kicad_pcb").write_text(rectangle_loop())
    (tmp_path / "t.physics.toml").write_text(SIDECAR.replace("100", "5"))
    assert cli.main(["all", str(tmp_path / "t.kicad_pcb"), "--no-record"]) == 1
    assert not (tmp_path / "t.physics").exists()


def test_a_run_says_how_far_each_loop_moved_since_the_record(tmp_path, capsys):
    board_file = tmp_path / "t.kicad_pcb"
    board_file.write_text(rectangle_loop())
    (tmp_path / "t.physics.toml").write_text(SIDECAR)
    assert cli.main(["loops", str(board_file)]) == 0
    assert "Since" not in capsys.readouterr().out
    assert cli.main(["loops", str(board_file), "--no-record"]) == 0
    assert "No loop has moved since the record of" in capsys.readouterr().out
    board_file.write_text(rectangle_loop(b=5.0))      # the loop is made half as tall
    (tmp_path / "t.physics.toml").write_text(SIDECAR.replace("100", "30") + '[[loop]]\nname = "again"\n'
                                             'port = "P1:1-2"\npath = ["J1:2-1"]\n')
    assert cli.main(["loops", str(board_file)]) == 1
    out = capsys.readouterr().out
    assert "the board file has changed since" in out and "- again: new, not in that record" in out
    (line,) = [l for l in out.splitlines() if l.startswith("- big loop:")]
    assert "nH, was 51.6 (-" in line and "now over the limit, was ok" in line
    summary = json.loads((tmp_path / "t.physics" / "loops" / "summary.json").read_text())
    assert [r["change"] for r in summary["loops_since"]["loops"]] == ["moved", "new"]
    assert summary["loops_since"]["loops"][0]["was_L_nH"] == pytest.approx(51.6, abs=0.1)
    assert "- big loop:" in (tmp_path / "t.physics" / "loops" / "report.md").read_text()
    assert cli.main(["status", str(board_file)]) == 1          # recorded, current, and failing
    assert "| loops |" in (out := capsys.readouterr().out) and "FAIL" in out and "STALE" not in out


def test_a_loop_with_its_switching_edge(tmp_path, capsys):
    board_file = tmp_path / "t.kicad_pcb"
    board_file.write_text(rectangle_loop())
    edge = 'current_A = 2\nedge_ns = 5\nnode_pF = 100\nswitch_kHz = 400\n'
    (tmp_path / "t.physics.toml").write_text(SIDECAR + edge + "max_overshoot_V = 60\n")
    assert cli.main(["loops", str(board_file)]) == 0
    out = capsys.readouterr().out
    assert "| Loop | L (nH) | Limit (nH) | R (mΩ) | Area (mm²) | Overshoot (V) | Limit (V) | Ring (MHz) | Result |" in out
    assert "| big loop | 32.1 | – | 64 | 200.0 | 2 | 5 | 400 |" in out     # what it radiates, in the ranking
    (r,) = json.loads((tmp_path / "t.physics" / "loops" / "summary.json").read_text())["loops"]
    sw, l = r["switching"], r["L_nH"]
    assert sw["spike_V"] == pytest.approx(l * 2 / 5, abs=0.01) and sw["energy_nJ"] == pytest.approx(2 * l, abs=0.01)
    assert sw["ring_MHz"] == pytest.approx(1e-6 / (2 * math.pi * math.sqrt(l * 1e-9 * 100e-12)), abs=0.06)
    assert sw["loss_mW"] == pytest.approx(2 * l * 0.4, abs=0.01) and r["over"] == [] and r["status"] == "ok"
    assert r["area_mm2"] == pytest.approx(200.0, abs=0.05) and r["area_flat_mm2"] == pytest.approx(200.0, abs=0.05)
    assert sw["field_dBuV_m"] == 32.1 and sw["field_uV_m"] == pytest.approx(40.3, abs=0.1) and sw["field_from_MHz"] == 63.7
    md = (tmp_path / "t.physics" / "loops" / "report.md").read_text()
    assert "Overshoot of the switch node at turn-off" in md and "a snubber's starting value" in md
    assert "## What each loop radiates by itself" in md and "| Field at 3 m from this loop alone | 32.1 dBµV/m" in md
    assert "| Area the current encloses | 200.0 mm² (flat on the board" in md
    (tmp_path / "t.physics.toml").write_text(SIDECAR + edge + "max_overshoot_V = 20\n")
    assert cli.main(["loops", str(board_file), "--no-record"]) == 1         # within max_nH, over the volts
    assert "OVER LIMIT" in capsys.readouterr().out
    (tmp_path / "t.physics.toml").write_text(SIDECAR + edge + "max_dBuV_m = 30\n")
    assert cli.main(["loops", str(board_file)]) == 1                        # and over the field allowed
    assert "| big loop | 32.1 | 30 | 64 |" in capsys.readouterr().out
    (r,) = json.loads((tmp_path / "t.physics" / "loops" / "summary.json").read_text())["loops"]
    assert r["over"] == ["max_dBuV_m"] and r["status"] == "over"
    (tmp_path / "t.physics.toml").write_text(SIDECAR + edge + "max_dBuV_m = 35\n")
    assert cli.main(["loops", str(board_file), "--no-record"]) == 0


def test_a_solver_that_writes_no_currents_still_gives_the_inductance(tmp_path, capsys, monkeypatch):
    real = fasthenry.solve
    monkeypatch.setattr(fasthenry, "solve", lambda *a, **k: (*real(*a, **dict(k, currents=False)), None))
    (tmp_path / "t.kicad_pcb").write_text(rectangle_loop())
    (tmp_path / "t.physics.toml").write_text(SIDECAR + "current_A = 2\nedge_ns = 5\nswitch_kHz = 400\n")
    assert cli.main(["loops", str(tmp_path / "t.kicad_pcb")]) == 0
    assert "What each loop radiates" not in capsys.readouterr().out
    (r,) = json.loads((tmp_path / "t.physics" / "loops" / "summary.json").read_text())["loops"]
    assert 40 < r["L_nH"] < 80 and "area_mm2" not in r and "field_dBuV_m" not in r["switching"]
    assert any("wrote no currents" in n for n in r["notes"])


@pytest.mark.parametrize("lines, says", [
    ("edge_ns = 5\n", "needs current_A"),
    ("current_A = 2\nmax_overshoot_V = 20\n", "max_overshoot_V needs edge_ns"),
    ("current_A = 2\nedge_ns = 5\nmax_dBuV_m = 30\n", "max_dBuV_m needs edge_ns"),
    ("current_A = 2\nedge_ns = 0\n", "edge_ns must be a number above zero"),
    ('current_A = "2 A"\n', "current_A must be a number above zero"),
])
def test_a_switching_edge_that_cannot_be_read_is_an_error(tmp_path, capsys, lines, says):
    (tmp_path / "t.kicad_pcb").write_text(rectangle_loop())
    (tmp_path / "t.physics.toml").write_text(SIDECAR + lines)
    assert cli.main(["loops", str(tmp_path / "t.kicad_pcb"), "--no-record"]) == 1
    assert "ERROR" in (out := capsys.readouterr().out) and says in out


def test_a_box_that_cuts_off_the_return_is_widened_until_it_settles(tmp_path):
    p = tmp_path / "t.kicad_pcb"
    p.write_text(track_out_and_back(reach=8.0))
    b = board.load(p)
    lp = {"name": "out", "port": "P1:1-2", "path": ["J1:2-1"], "margin": 3.0, "mesh": 0.5}
    tight = model.run(b, dict(lp, margin_check=False), {"freq": 1e7})
    wide = model.run(b, lp, {"freq": 1e7})
    assert tight["status"] == wide["status"] == "ok"
    assert tight["margin_mm"] == 3.0 and "margin_check" not in tight
    assert wide["margin_mm"] > 3.0                    # the pour under the far end of the track is in the box now
    assert wide["L_nH"] < 0.9 * tight["L_nH"]
    assert abs(wide["margin_check"]["moved_pct"]) <= model.WIDEN_PCT
    assert abs(wide["margin_check"]["area_moved_pct"]) <= model.AREA_PCT
    assert wide["margin_mm"] == 13.5                  # at 9 the inductance has settled, but not the area
    assert wide["area_mm2"] < 0.25 * tight["area_mm2"]
    assert any("taken out from 3 to 13.5" in n for n in wide["notes"])


def test_a_loop_that_settles_at_once_keeps_its_box(tmp_path):
    p = tmp_path / "t.kicad_pcb"
    p.write_text(rectangle_loop())
    r = model.run(board.load(p), {"port": "P1:1-2", "path": ["J1:2-1"], "freq": 1e4}, {})
    assert r["margin_mm"] == 4.0 and abs(r["margin_check"]["moved_pct"]) <= model.WIDEN_PCT
    assert not any("taken out" in n for n in r["notes"])


def _fails_after(monkeypatch, name, n):
    """Make fasthenry.`name` fail from its call n + 1 on, as a solve that runs over its time does."""
    real, calls = getattr(fasthenry, name), []

    def flaky(*a, **k):
        calls.append(1)
        if len(calls) > n:
            raise fasthenry.SolverError("fasthenry ran over 1800 s; use a coarser mesh or a smaller margin")
        return real(*a, **k)
    monkeypatch.setattr(fasthenry, name, flaky)


def test_a_box_check_that_cannot_solve_the_wider_box_keeps_the_result(tmp_path, monkeypatch):
    _fails_after(monkeypatch, "solve", 1)
    p = tmp_path / "t.kicad_pcb"
    p.write_text(track_out_and_back(reach=8.0))
    r = model.run(board.load(p), {"name": "out", "port": "P1:1-2", "path": ["J1:2-1"], "margin": 3.0}, {"freq": 1e7})
    assert r["status"] == "ok" and r["margin_mm"] == 3.0 and r["L_nH"] > 0 and r["area_mm2"] > 0
    assert r["margin_check"] == {"margin_mm": 6.0, "error": "fasthenry ran over 1800 s; use a coarser mesh or a "
                                                           "smaller margin"}
    assert any(n.startswith("the box check stopped at 3 mm: the solve with the box at 6 mm failed")
               for n in r["notes"])


def test_a_loop_the_solver_fails_on_is_an_error_and_the_run_goes_on(tmp_path, capsys, monkeypatch):
    _fails_after(monkeypatch, "solve", 0)
    (tmp_path / "t.kicad_pcb").write_text(rectangle_loop())
    (tmp_path / "t.physics.toml").write_text(
        'freq = 1e6\n[[loop]]\nname = "big"\nport = "P1:1-2"\npath = ["J1:2-1"]\n')
    assert cli.main(["loops", str(tmp_path / "t.kicad_pcb")]) == 1
    assert "| big | – |" in capsys.readouterr().out
    s = json.loads((tmp_path / "t.physics" / "loops" / "summary.json").read_text())
    assert s["loops"][0]["status"] == "error" and "ran over 1800 s" in s["loops"][0]["detail"]
