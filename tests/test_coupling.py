"""Coupling between two loops: the arithmetic, the entries, and the solver against Neumann's formula."""
import json
import math

import numpy as np
import pytest

from kicad_physics import board, cli
from kicad_physics.checks import coupling
from kicad_physics.solvers import fasthenry

from boards import out_and_back_beside, rectangle_loop, shared_return, two_loops

try:
    fasthenry.find_binary()
    HAVE_FASTHENRY = True
except fasthenry.SolverError:
    HAVE_FASTHENRY = False
solver = pytest.mark.skipif(not HAVE_FASTHENRY, reason="fasthenry not installed (run `kicad-physics fasthenry`)")

LOOPS = [{"name": "one", "port": "P1:1-2", "path": ["J1:2-1"]}, {"name": "two", "port": "P2:1-2", "path": ["J2:2-1"]}]


# ---- the arithmetic, from an impedance matrix written by hand

def matrix(f, l1, l2, m, r12, r1=0.1, r2=0.1, z21=None):
    w = 2 * math.pi * f
    z12 = complex(r12, w * m * 1e-9)
    return np.array([[complex(r1, w * l1 * 1e-9), z12], [z21 if z21 is not None else z12, complex(r2, w * l2 * 1e-9)]])


def test_the_numbers_come_from_the_off_diagonal_term():
    res = {"freq_Hz": 1e7, "max_nH": 3, "max_mV": None, "switching": {"current_A": 2.0, "edge_ns": 5.0}}
    r = coupling.coupled(res, matrix(1e7, 50, 20, -2.0, 0.010))
    assert r["M_nH"] == 2.0 and r["k"] == pytest.approx(2 / math.sqrt(50 * 20), rel=1e-3)
    assert r["shared_mOhm"] == 10.0 and r["L_from_nH"] == 50.0 and r["L_to_nH"] == 20.0
    sw = r["switching"]
    assert sw["edge_mV"] == 800.0 and sw["shared_mV"] == 20.0 and sw["victim_mV"] == 820.0     # nH x A / ns = V
    assert r["status"] == "ok" and r["over"] == [] and "notes" not in r


def test_limits_on_m_and_on_the_victim():
    res = {"freq_Hz": 1e7, "max_nH": 1.5, "max_mV": 500, "switching": {"current_A": 2.0, "edge_ns": 5.0}}
    r = coupling.coupled(res, matrix(1e7, 50, 20, 2.0, 0.010))
    assert r["over"] == ["max_nH", "max_mV"] and r["status"] == "over"


def test_without_the_edge_only_the_shared_copper_gives_a_voltage():
    res = {"freq_Hz": 1e7, "max_nH": None, "max_mV": None, "switching": {"current_A": 2.0}}
    sw = coupling.coupled(res, matrix(1e7, 50, 20, 2.0, 0.010))["switching"]
    assert sw == {"current_A": 2.0, "shared_mV": 20.0}


def test_a_solver_whose_two_halves_disagree_says_so():
    w = 2 * math.pi * 1e7
    res = {"freq_Hz": 1e7, "max_nH": None, "max_mV": None}
    r = coupling.coupled(res, matrix(1e7, 50, 20, 2.0, 0.0, z21=complex(0, w * 2.2e-9)))
    assert r["M_nH"] == 2.1 and "differ by 9%" in r["notes"][0]


# ---- the entries

@pytest.mark.parametrize("cp, says", [
    ({"to": "two"}, "needs `from`"),
    ({"from": "one"}, "needs `to`"),
    ({"from": "uno", "to": "two"}, "'uno', which is not the name of any [[loop]] (there are: 'one', 'two')"),
    ({"from": "one", "to": "one"}, "the same loop"),
    ({"from": "one", "to": "two", "max_mV": -1}, "max_mV must be a number above zero"),
    ({"from": "one", "to": "two", "max_nH": "1"}, "max_nH must be a number above zero"),
    ({"from": "one", "to": "two", "max_mV": 5}, "max_mV needs the loop 'one' to give current_A and edge_ns"),
])
def test_entries_that_cannot_be_used_are_errors(cp, says):
    res, m = coupling.prepare(None, cp, {"loop": LOOPS})
    assert m is None and res["status"] == "error" and says in res["detail"]
    assert coupling.rows([res])[0][-1].startswith("ERROR: ")


def test_a_fault_in_the_aggressor_loop_is_named():
    loops = [dict(LOOPS[0], edge_ns=5), LOOPS[1]]          # an edge with no current
    res, _ = coupling.prepare(None, {"from": "one", "to": "two"}, {"loop": loops})
    assert res["status"] == "error" and res["detail"].startswith("loop 'one': the loop needs current_A")


def test_a_loop_with_no_name_goes_by_its_port():
    loops = [{"port": "P1:1-2", "path": ["J1:2-1"]}, LOOPS[1]]
    first, second, sw = coupling.inputs({"from": "P1:1-2", "to": "two"}, loops)
    assert first is loops[0] and second is loops[1] and sw == {}


# ---- the solver

def neumann(r1, r2):
    """Mutual inductance in nH of two closed rectangles of thin wire (x0, y0, x1, y1 in mm), both taken
    the same way round: Neumann's double integral, in closed form for each pair of parallel sides."""
    def h(u, d):
        return u * math.asinh(u / d) - math.hypot(u, d)

    def sides(x0, y0, x1, y1):
        pts = [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
        return [(pts[k], pts[(k + 1) % 4]) for k in range(4)]
    total = 0.0
    for p, q in sides(*r1):
        for s, t in sides(*r2):
            ax = 0 if p[1] == q[1] else 1
            if (s[1] == t[1]) != (ax == 0):
                continue                              # at right angles: dl1 . dl2 = 0
            (a1, a2), (b1, b2) = sorted((p[ax], q[ax])), sorted((s[ax], t[ax]))
            sign = math.copysign(1, q[ax] - p[ax]) * math.copysign(1, t[ax] - s[ax])
            d = max(abs(p[1 - ax] - s[1 - ax]), 1e-9)
            total += sign * (h(a2 - b1, d) - h(a1 - b1, d) - h(a2 - b2, d) + h(a1 - b2, d))
    return 1e-7 * total * 1e-3 * 1e9                  # mu0 / 4 pi in H/m, mm, to nH


def solved(tmp_path, text, cp, loops=LOOPS, **cfg):
    p = tmp_path / "t.kicad_pcb"
    p.write_text(text)
    return coupling.solve(*coupling.prepare(board.load(p), cp, dict(cfg, loop=loops)))


@solver
@pytest.mark.parametrize("gap", [2.0, 5.0, 20.0])
def test_two_rectangles_side_by_side_match_neumann(tmp_path, gap):
    r = solved(tmp_path, two_loops(gap=gap), {"from": "one", "to": "two"}, freq=1e6)
    exact = abs(neumann((100, 100, 120, 110), (100, 110 + gap, 120, 120 + gap)))      # 3.25, 1.34, 0.149 nH
    assert r["status"] == "ok" and r["M_nH"] == pytest.approx(exact, rel=0.01)
    assert r["L_from_nH"] == pytest.approx(r["L_to_nH"], rel=1e-3) and r["shared_mOhm"] < 0.01
    assert r["k"] == pytest.approx(r["M_nH"] / r["L_from_nH"], rel=0.01) and "notes" in r and not r["notes"]


@solver
def test_each_loop_is_closed_through_its_port(tmp_path):
    from kicad_physics.checks import loop
    p = tmp_path / "t.kicad_pcb"
    p.write_text(rectangle_loop())
    alone = loop.run(board.load(p), dict(LOOPS[0]), {"freq": 1e6})["L_nH"]       # opened at its port: 51.6
    r = solved(tmp_path, two_loops(gap=20.0), {"from": "one", "to": "two"}, freq=1e6)
    assert alone < r["L_from_nH"] < 1.05 * alone                                  # plus the port's 1 mm


@solver
def test_copper_the_loops_share_gives_its_resistance(tmp_path):
    loops = [{"name": "one", "port": "P1:1-2", "path": ["J1:2-1"], "current_A": 1, "edge_ns": 10},
             {"name": "two", "port": "P2:1-2", "path": ["J2:2-1"]}]
    dc = 10 / (5.8e4 * 0.3 * 0.035) * 1e3            # 10 mm of 0.3 mm track, 35 um thick: 16.4 mOhm
    low = solved(tmp_path, shared_return(), {"from": "one", "to": "two", "freq": 1e4}, loops)
    high = solved(tmp_path, shared_return(), {"from": "one", "to": "two"}, loops, freq=1e7)
    assert low["shared_mOhm"] == pytest.approx(dc, rel=0.02) and high["shared_mOhm"] > 1.1 * dc    # skin effect
    assert low["switching"]["shared_mV"] == pytest.approx(dc, rel=0.02)
    assert low["switching"]["victim_mV"] == pytest.approx(low["switching"]["edge_mV"] + dc, rel=0.01)
    assert low["k"] > 0.1                             # the shared stretch is a fifth of each loop


SIDECAR = """freq = 1e6
[[loop]]
name = "switcher"
port = "P1:1-2"
path = ["J1:2-1"]
current_A = 2
edge_ns = 5
[[loop]]
name = "sensor"
port = "P2:1-2"
path = ["J2:2-1"]
[[coupling]]
name = "switcher into sensor"
from = "switcher"
to = "sensor"
"""


@solver
def test_the_loops_command_runs_the_couplings(tmp_path, capsys):
    board_file = tmp_path / "t.kicad_pcb"
    board_file.write_text(two_loops(gap=5.0))
    (tmp_path / "t.physics.toml").write_text(SIDECAR + "max_mV = 500\n")
    assert cli.main(["loops", str(board_file)]) == 1                    # 1.34 nH x 2 A / 5 ns = 536 mV
    out = capsys.readouterr().out
    assert "| Coupling | From | To | M (nH) | k | Shared R (mΩ) | At the victim (mV) | Limit | Result |" in out
    assert "| switcher into sensor | switcher | sensor | 1.34 |" in out and "| 500 mV | OVER LIMIT |" in out
    folder = tmp_path / "t.physics" / "loops"
    summary = json.loads((folder / "summary.json").read_text())
    (c,) = summary["couplings"]
    assert summary["status"] == "fail" and c["over"] == ["max_mV"] and c["switching"]["edge_mV"] == 536.0
    assert (folder / c["plot"]).stat().st_size > 1000 and (folder / c["model"]).read_text().count(".external") == 2
    md = (folder / "report.md").read_text()
    assert "## Coupling between loops" in md and "## Coupling: switcher into sensor" in md
    assert "| M × dI/dt across the victim's port | 536 mV |" in md

    (tmp_path / "t.physics.toml").write_text(SIDECAR + "max_mV = 600\n")
    assert cli.main(["loops", str(board_file), "--no-record"]) == 0
    out = capsys.readouterr().out
    assert "- coupling switcher into sensor: now ok, was over the limit" in out
    assert cli.main(["loops", str(board_file), "--loop", "switch"]) == 0     # one of its loops only: left out
    out = capsys.readouterr().out
    assert "Coupling between loops" not in out and "in that record, not in the sidecar" not in out
    assert cli.main(["all", str(board_file)]) == 0
    summary = json.loads((folder / "summary.json").read_text())
    assert summary["couplings"][0]["status"] == "ok"
    assert cli.main(["loops", str(board_file), "--no-record"]) == 0
    assert "No loop or coupling has moved since the record of" in capsys.readouterr().out


@solver
def test_a_coupling_that_names_no_loop_fails_the_run(tmp_path, capsys):
    board_file = tmp_path / "t.kicad_pcb"
    board_file.write_text(two_loops())
    (tmp_path / "t.physics.toml").write_text(SIDECAR.replace('to = "sensor"', 'to = "sensr"'))
    assert cli.main(["loops", str(board_file), "--no-record"]) == 1
    assert "| ERROR: `to` names 'sensr', which is not the name of any [[loop]]" in capsys.readouterr().out


@solver
def test_a_coupling_whose_boxes_cut_off_the_return_is_widened(tmp_path):
    loops = [{"name": "out", "port": "P1:1-2", "path": ["J1:2-1"], "margin": 3.0},
             {"name": "beside", "port": "P2:1-2", "path": ["J2:2-1"], "margin": 3.0}]
    cp = {"from": "out", "to": "beside"}
    narrow = solved(tmp_path, out_and_back_beside(), dict(cp, margin_check=False), loops=loops, freq=1e7)
    wide = solved(tmp_path, out_and_back_beside(), cp, loops=loops, freq=1e7)
    assert narrow["status"] == wide["status"] == "ok"
    assert narrow["margins_mm"] == [3.0, 3.0] and "margin_check" not in narrow and "widen" not in narrow
    assert min(wide["margins_mm"]) > 3.0 and abs(wide["margin_check"]["moved_pct"]) <= coupling.WIDEN_PCT
    assert wide["M_nH"] < 0.9 * narrow["M_nH"]       # the return under the far end of the track is in the box
    assert any("set margin =" in n for n in wide["notes"])


@solver
def test_a_coupling_whose_wider_solve_fails_keeps_its_result(tmp_path, monkeypatch):
    real, calls = fasthenry.matrix, []

    def flaky(*a, **k):
        calls.append(1)
        if len(calls) > 1:
            raise fasthenry.SolverError("fasthenry ran over 1800 s; use a coarser mesh or a smaller margin")
        return real(*a, **k)
    monkeypatch.setattr(fasthenry, "matrix", flaky)
    loops = [{"name": "out", "port": "P1:1-2", "path": ["J1:2-1"], "margin": 3.0},
             {"name": "beside", "port": "P2:1-2", "path": ["J2:2-1"], "margin": 3.0}]
    r = solved(tmp_path, out_and_back_beside(), {"from": "out", "to": "beside"}, loops=loops, freq=1e7)
    assert r["status"] == "ok" and r["M_nH"] > 0 and r["margins_mm"] == [3.0, 3.0]
    assert r["margin_check"]["margins_mm"] == [6.0, 6.0] and "ran over" in r["margin_check"]["error"]
    assert any(n.startswith("the box check stopped at 3 and 3 mm") for n in r["notes"])
