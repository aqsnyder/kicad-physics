"""A track's impedance from its cross-section, against the cases that have a textbook answer."""
import math

import pytest
from scipy.special import ellipk

from kicad_physics.solvers import tline
from kicad_physics.solvers.tline import Section


def stripline(w, b, er):
    """A thin strip midway between two planes b apart: exact, by conformal mapping (Cohn 1954)."""
    k, kp = 1 / math.cosh(math.pi * w / (2 * b)), math.tanh(math.pi * w / (2 * b))
    return 30 * math.pi / math.sqrt(er) * ellipk(k * k) / ellipk(kp * kp)


def coupled_stripline(w, s, b, er):
    """Two thin strips s apart midway between two planes: exact odd and even mode (Cohn 1955)."""
    a, c = math.tanh(math.pi * w / (2 * b)), math.tanh(math.pi * (w + s) / (2 * b))
    return [30 * math.pi / math.sqrt(er) * ellipk(1 - k * k) / ellipk(k * k) for k in (a / c, a * c)]


def microstrip(w, h, er):
    """A thin strip on a dielectric over a plane, air above: Hammerstad and Jensen 1980, good to 0.2 %."""
    u = w / h
    f = 6 + (2 * math.pi - 6) * math.exp(-(30.666 / u) ** 0.7528)
    z1 = 60 * math.log(f / u + math.sqrt(1 + (2 / u) ** 2))
    a = 1 + math.log((u ** 4 + (u / 52) ** 2) / (u ** 4 + 0.432)) / 49 + math.log(1 + (u / 18.1) ** 3) / 18.7
    b = 0.564 * ((er - 0.9) / (er + 3)) ** 0.053
    ee = (er + 1) / 2 + (er - 1) / 2 * (1 + 10 / u) ** (-a * b)
    return z1 / math.sqrt(ee), ee


@pytest.mark.parametrize("w, b", [(0.2, 0.6), (0.1, 0.6), (0.6, 0.4)])
def test_a_stripline_matches_the_exact_answer(w, b):
    got = tline.impedance(Section(w, 0.0, ((b / 2, 4.3),), ((b / 2, 4.3),)))
    assert got["Z0"] == pytest.approx(stripline(w, b, 4.3), rel=0.002)
    assert got["er_eff"] == pytest.approx(4.3, rel=1e-6)                 # one dielectric: the wave is in it
    assert got["ps_mm"] == pytest.approx(1e3 * math.sqrt(4.3) / 299.792458, rel=1e-6)


@pytest.mark.parametrize("w, s, b", [(0.2, 0.2, 0.6), (0.15, 0.1, 0.4)])
def test_a_pair_between_planes_matches_the_exact_answer(w, s, b):
    got = tline.impedance(Section(w, 0.0, ((b / 2, 4.3),), ((b / 2, 4.3),), gap=s))
    odd, even = coupled_stripline(w, s, b, 4.3)
    assert got["Zodd"] == pytest.approx(odd, rel=0.002) and got["Zeven"] == pytest.approx(even, rel=0.002)
    assert got["Zdiff"] == 2 * got["Zodd"] and got["Zcommon"] == got["Zeven"] / 2
    far = tline.impedance(Section(w, 0.0, ((b / 2, 4.3),), ((b / 2, 4.3),), gap=6 * b))
    assert far["Zodd"] == pytest.approx(stripline(w, b, 4.3), rel=0.002)  # far apart, each is alone
    assert far["Zeven"] == pytest.approx(far["Zodd"], rel=0.002)


@pytest.mark.parametrize("w, h", [(0.2, 0.23), (0.4, 0.2), (3.0, 1.5)])
def test_a_microstrip_matches_the_published_fit(w, h):
    got = tline.impedance(Section(w, 0.0, ((h, 3.9),), ((None, 1.0),)))
    z, ee = microstrip(w, h, 3.9)
    assert got["Z0"] == pytest.approx(z, rel=0.004) and got["er_eff"] == pytest.approx(ee, rel=0.004)


def grounded_coplanar(w, s, h, er):
    """A thin strip with ground s away on both sides and a plane h under it: the usual formula (Wadell),
    which takes the slots as magnetic walls and is good to a percent or so."""
    def ratio(k):
        return ellipk(k * k) / ellipk(1 - k * k)
    a, b = w / 2, w / 2 + s
    r, r1 = ratio(a / b), ratio(math.tanh(math.pi * a / (2 * h)) / math.tanh(math.pi * b / (2 * h)))
    return 60 * math.pi / math.sqrt((1 + er * r1 / r) / (1 + r1 / r)) / (r + r1)


@pytest.mark.parametrize("w, s, h, er", [(0.2, 0.2, 0.23, 3.9), (0.5, 0.1, 1.0, 4.3), (0.2, 0.1, 0.2, 1.0)])
def test_a_pour_beside_the_track_matches_the_coplanar_formula(w, s, h, er):
    got = tline.impedance(Section(w, 0.0, ((h, er),), ((None, 1.0),), side=s))
    assert got["Z0"] == pytest.approx(grounded_coplanar(w, s, h, er), rel=0.015)


def test_a_pour_on_one_side_is_half_way():
    alone = tline.impedance(Section(0.2, 0.035, ((0.2, 4.3),), ((None, 1.0),)))
    both = tline.impedance(Section(0.2, 0.035, ((0.2, 4.3),), ((None, 1.0),), side=0.15))
    one = tline.blend(alone, both)
    assert both["Z0"] < one["Z0"] < alone["Z0"] and one["Z0"] == pytest.approx((alone["Z0"] + both["Z0"]) / 2, rel=0.01)
    assert tline.blend(both, both)["Z0"] == pytest.approx(both["Z0"], rel=1e-12)
    far = tline.impedance(Section(0.2, 0.035, ((0.2, 4.3),), ((None, 1.0),), side=3.0))
    assert far["Z0"] == pytest.approx(alone["Z0"], rel=0.002)             # a pour far away is no pour


def test_what_moves_the_impedance_moves_it_the_right_way():
    def z(**kw):
        d = dict(w=0.2, t=0.035, h=0.2, er=4.3, mask=None)
        d.update(kw)
        coat = None if d["mask"] is None else (d["mask"], 3.3)
        return tline.impedance(Section(d["w"], d["t"], ((d["h"], d["er"]),), ((None, 1.0),), coat=coat))["Z0"]
    base = z()
    assert z(w=0.3) < base < z(w=0.15)                        # wider is lower
    assert z(h=0.1) < base < z(h=0.4)                         # closer to the plane is lower
    assert z(er=4.8) < base < z(er=3.6)                       # more dielectric is lower
    assert z(t=0.07) < base < z(t=0.0)                        # thicker copper is lower
    assert 0.94 * base < z(mask=0.04) < z(mask=0.02) < 0.995 * base     # solder mask takes a few percent off
    one = Section(0.2, 0.035, ((0.2, 4.3),), ((0.4, 4.3),))
    two = Section(0.2, 0.035, ((0.2, 4.3),), ((0.4, 4.3), (None, 1.0)))
    assert tline.impedance(one)["Z0"] < tline.impedance(two)["Z0"]      # a second plane lowers it
    tight = tline.impedance(Section(0.2, 0.035, ((0.2, 4.3),), ((None, 1.0),), gap=0.1))
    loose = tline.impedance(Section(0.2, 0.035, ((0.2, 4.3),), ((None, 1.0),), gap=0.5))
    assert tight["Zdiff"] < loose["Zdiff"] < 2 * base * 1.001           # a tighter pair is lower
    assert tight["Zeven"] > loose["Zeven"]


def test_the_width_for_a_target():
    sec = Section(0.2, 0.035, ((0.2, 4.3),), ((None, 1.0),))
    w = tline.width_for(sec, 50.0, "Z0")
    assert tline.impedance(Section(w, 0.035, sec.base, sec.cover))["Z0"] == pytest.approx(50.0, rel=0.002)
    assert 0.3 < w < 0.45                                     # a 50 ohm track on 0.2 mm is near twice as wide
    pair = Section(0.2, 0.035, ((0.2, 4.3),), ((None, 1.0),), gap=0.15)
    w = tline.width_for(pair, 90.0, "Zdiff")
    assert tline.impedance(Section(w, 0.035, pair.base, pair.cover, gap=0.15))["Zdiff"] == pytest.approx(90.0, rel=0.002)
    assert tline.width_for(sec, 500.0, "Z0") is None and tline.width_for(sec, 2.0, "Z0") is None


def test_a_section_that_is_no_line_is_refused():
    with pytest.raises(tline.LineError, match="no plane"):
        tline.impedance(Section(0.2, 0.035, ((1.5, 4.3), (None, 1.0)), ((None, 1.0),)))
    with pytest.raises(tline.LineError, match="width"):
        tline.impedance(Section(0.0, 0.035, ((0.2, 4.3),), ((None, 1.0),)))
    with pytest.raises(tline.LineError, match="thick"):
        tline.impedance(Section(0.2, 0.1, ((0.2, 4.3),), ((0.1, 4.3),)))
    with pytest.raises(tline.LineError, match="outer layer"):
        tline.impedance(Section(0.2, 0.035, ((0.2, 4.3),), ((0.3, 4.3),), coat=(0.02, 3.3)))
