"""A loop's switching edge: the arithmetic, which needs no solver."""
import math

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

