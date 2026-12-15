"""A loop's switching edge: the arithmetic, which needs no solver."""
import math

import numpy as np
import pytest

from kicad_physics.checks import loop


def test_the_edge_of_a_switching_loop():
    """10 nH turning 2 A off: the units fall out whole, and the ringing peak follows the edge's length."""
    e = loop.at_the_edge({"current_A": 2.0}, 10.0)
    assert e == {"energy_nJ": 20.0}                                           # L I2 / 2
    e = loop.at_the_edge({"current_A": 2.0, "edge_ns": 5.0, "switch_kHz": 500.0}, 10.0)
    assert e["spike_V"] == e["overshoot_V"] == 4.0 and e["loss_mW"] == 10.0   # L I / T; 20 nJ x 500 kHz
    e = loop.at_the_edge({"current_A": 2.0, "node_pF": 100.0}, 10.0)
    assert e["ring_MHz"] == pytest.approx(159.2, abs=0.1) and e["ring_ohm"] == 10.0
    assert e["overshoot_V"] == 20.0                                           # stopped at once: I sqrt(L / C)
    w = 1e9                                                                   # rad/s for 10 nH and 100 pF
    fast = loop.at_the_edge({"current_A": 2.0, "node_pF": 100.0, "edge_ns": 0.01}, 10.0)
    assert fast["overshoot_V"] == pytest.approx(20.0, abs=0.01)               # a very fast edge is the same
    mid = loop.at_the_edge({"current_A": 2.0, "node_pF": 100.0, "edge_ns": 2.0}, 10.0)
    assert mid["overshoot_V"] == pytest.approx(2 * 10 * 2 / 2.0 * math.sin(w * 2e-9 / 2), abs=0.01)
    slow = loop.at_the_edge({"current_A": 2.0, "node_pF": 100.0, "edge_ns": 20.0}, 10.0)
    assert slow["spike_V"] == 1.0 and slow["overshoot_V"] == 2.0              # a slow edge rings to twice L dI/dt


def test_the_ringing_peak_matches_a_time_stepped_circuit():
    """The switch's current falls in a straight line while the loop's current charges the node."""
    l, c, i0, t_edge = 10e-9, 100e-12, 2.0, 2e-9
    dt, v, il, peak = 1e-13, 0.0, i0, 0.0
    for k in range(int(40e-9 / dt)):
        isw = max(0.0, i0 * (1 - k * dt / t_edge))
        v += dt * (il - isw) / c
        il -= dt * v / l
        peak = max(peak, v)
    e = loop.at_the_edge({"current_A": i0, "node_pF": 100.0, "edge_ns": 2.0}, 10.0)
    assert e["overshoot_V"] == pytest.approx(peak, rel=0.002)



def test_what_a_loop_radiates_by_hand():
    """10 mm2 carrying 3.5 A, switched at 400 kHz with 10 ns edges, 3 m away: 480 A I f0 / (c2 edge r) is
    2.49 uV/m at the peak, 1.76 uV/m rms, and the level is reached at 1 / (pi x 10 ns)."""
    sw = {"current_A": 3.5, "edge_ns": 10.0, "switch_kHz": 400.0}
    e = loop.emission(sw, 10.0)
    assert e == {"field_uV_m": 1.76, "field_dBuV_m": 4.9, "field_from_MHz": 31.8}
    assert loop.emission(sw, 20.0)["field_dBuV_m"] == pytest.approx(4.9 + 6.02, abs=0.06)        # twice the area
    assert loop.emission(dict(sw, edge_ns=5.0), 10.0)["field_dBuV_m"] == pytest.approx(4.9 + 6.02, abs=0.06)
    assert loop.emission(dict(sw, edge_ns=5.0), 10.0)["field_from_MHz"] == 63.7
    assert loop.emission({"current_A": 3.5, "edge_ns": 10.0}, 10.0) == {}             # how often is not known
    assert loop.emission({"current_A": 3.5, "switch_kHz": 400.0}, 10.0) == {}
    assert loop.emission(sw, None) == {}                                              # nor is the area


@pytest.mark.parametrize("duty", [0.5, 0.31, 0.08])
def test_no_harmonic_of_a_trapezoid_radiates_more_than_the_level_given(duty):
    """The harmonics of a trapezoid, taken from the wave itself, each radiated as a small loop over a
    floor: none is above the level, and the strongest beyond the corner comes close to it."""
    amps, f0, edge, area, r, n = 2.0, 400e3, 5e-9, 50e-6, 3.0, 1 << 16
    t = np.arange(n) / (n * f0)
    wave = amps * np.clip(np.minimum(t / edge, (duty / f0 + edge - t) / edge), 0.0, 1.0)
    peak = 2 * np.abs(np.fft.rfft(wave))[1:2500] / n                  # the amplitude of harmonics 1 to 2499
    f = f0 * np.arange(1, 2500)                                       # up to 1 GHz
    field = 2 * 120 * math.pi ** 2 * (f / loop.C0) ** 2 * area * peak / r / math.sqrt(2)      # V/m, rms
    level = loop.emission({"current_A": amps, "edge_ns": edge * 1e9, "switch_kHz": f0 / 1e3}, area * 1e6)
    assert field.max() <= level["field_uV_m"] * 1e-6 * 1.005
    beyond = f > level["field_from_MHz"] * 1e6
    assert field[beyond].max() >= 0.9 * level["field_uV_m"] * 1e-6
    assert field[f < 0.1 * level["field_from_MHz"] * 1e6].max() < 0.11 * level["field_uV_m"] * 1e-6   # 20 dB a decade


def a_loop_as_the_solver_writes_it(amps=2 - 1j):
    """A 10 x 5 mm loop of four bars, open at the port between nodes 0 and 4, and the lines FastHenry
    would write for it: the first bar cut in two pieces, the second with three filaments across."""
    net = {"xyz": {0: (0.5, 0, 0), 1: (10, 0, 0), 2: (10, 5, 0), 3: (0, 5, 0), 4: (0, 0, 0), 5: (0, 0.5, 0)},
           "bars": [(0, 1, 0.5, 0.035, 1), (1, 2, 0.4, 0.035, 3), (2, 3, 0.5, 0.035, 1), (3, 5, 0.5, 0.035, 1)],
           "equiv": [(5, 4)], "port": (4, 0)}
    j = amps / (0.5 * 0.035)
    points = [(0.5, 0, 0), (5.25, 0, 0),                              # two pieces of the first bar
              (10.15, 0, 0), (10, 0, 0), (9.85, 0, 0),                # filaments 0.1, 0.2 and 0.1 mm wide
              (10, 5, 0), (0, 5, 0)]
    density = [(j, 0, 0), (j, 0, 0),
               (0, 1.5 * amps / (0.1 * 0.035) / 4, 0), (0, amps / (0.2 * 0.035) / 2, 0),
               (0, 0.5 * amps / (0.1 * 0.035) / 4, 0), (-j, 0, 0), (0, -j, 0)]
    return net, np.array(points, float), np.array(density, complex)


def test_the_area_of_a_loop_from_the_currents_in_its_bars():
    net, points, density = a_loop_as_the_solver_writes_it()
    assert loop.filament_widths(0.4, 3) == pytest.approx([0.1, 0.2, 0.1])
    assert loop.filament_widths(1.0, 5) == pytest.approx([0.1, 0.2, 0.4, 0.2, 0.1])
    currents = loop.bar_currents(net, points, density)
    assert currents == pytest.approx([2 - 1j] * 4)
    area, through = loop.enclosed_area(net, currents)
    assert through == pytest.approx(2 - 1j)                           # what goes round goes through the port
    assert area == pytest.approx((0, 0, 50.0), abs=1e-9)              # 10 x 5 mm, whatever the current


def test_currents_that_do_not_fit_the_model_are_refused():
    net, points, density = a_loop_as_the_solver_writes_it()
    with pytest.raises(loop.NoCurrents, match="bar 2 of 4"):          # a filament of the second bar is missing
        loop.bar_currents(net, np.delete(points, 3, axis=0), np.delete(density, 3, axis=0))
    with pytest.raises(loop.NoCurrents, match="belong to no bar"):
        loop.bar_currents(net, np.vstack([points, [(3, 3, 0)]]), np.vstack([density, [(0, 0, 0)]]))
    with pytest.raises(loop.NoCurrents, match="currents at a node"):  # a bar that loses a tenth on the way
        loop.enclosed_area(net, np.array([2, 2, 1.8, 1.8], complex))


@pytest.mark.parametrize("lines, says", [
    ({"max_dBuV_m": 30, "current_A": 2, "edge_ns": 5}, "max_dBuV_m needs edge_ns"),
    ({"max_dBuV_m": 30, "current_A": 2, "switch_kHz": 400}, "max_dBuV_m needs edge_ns"),
    ({"max_dBuV_m": "30 dB", "current_A": 2, "edge_ns": 5, "switch_kHz": 400}, "max_dBuV_m must be a number"),
    ({"max_dBuV_m": 30, "edge_ns": 5, "switch_kHz": 400}, "needs current_A"),
])
def test_a_field_limit_needs_the_edge_and_how_often(lines, says):
    with pytest.raises(ValueError, match=says):
        loop.edge_inputs(lines)
    assert loop.edge_inputs({"max_dBuV_m": -3, "current_A": 2, "edge_ns": 5, "switch_kHz": 400})    # below 1 uV/m


@pytest.mark.parametrize("check, says", [
    ({"moved_pct": 1.0}, ""),
    ({"moved_pct": 8.0}, "the inductance +8 %"),
    ({"moved_pct": 1.0, "area_mm2": 10.0, "area_moved_pct": -20.0}, "the area -20 %"),
    ({"moved_pct": 1.0, "area_mm2": 1.5, "area_moved_pct": -40.0}, ""),        # 1 mm2 less: too small to count
    ({"moved_pct": -6.0, "area_mm2": 30.0, "area_moved_pct": 12.0}, "the inductance -6 % and the area +12 %"),
])
def test_what_a_margin_check_counts_as_moving(check, says):
    from kicad_physics.checks import loop
    assert loop._moves(check) == says


def test_a_box_is_widened_by_half_and_at_least_3_mm():
    from kicad_physics.checks import loop
    assert [loop.wider(m) for m in (2, 4, 6, 9)] == [5, 7, 9, 13.5]
