"""Physics checks against textbook values. Skipped where fasthenry isn't installed."""
import math

import pytest

from kicad_physics import board, cli
from kicad_physics.checks import loop as model
from kicad_physics.solvers import fasthenry

from boards import rectangle_loop, trace_over_plane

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
