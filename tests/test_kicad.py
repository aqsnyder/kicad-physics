"""The reader and the checks against KiCad 9, 10 or 11 itself, on its demo boards and on boards made here. Skipped where
no kicad-cli is found (KICAD_CLI or PATH), unless KICAD_PHYSICS_REQUIRE_KICAD=1 is set: then they fail, as in CI, which
runs them in KiCad's own images."""
import json
import os
import re
import shutil
import subprocess
import uuid
from dataclasses import astuple, replace
from pathlib import Path

import pytest

from kicad_physics import board
from kicad_physics.checks import clearance, selftest
from kicad_physics.geometry import Copper
from kicad_physics.sexpr import find, findall, parse

from boards import (FORMATS, FOUR_LAYERS, antenna_corner, custom_part, drawn, dump, edge_rect, nodes,
                    pad_beside_a_track, part, pcb4, pour, rectangle_loop, rule_area, saved_by, side_by_side, stackup,
                    track, unused_lands_off, via_between)

CLI = shutil.which(os.environ.get("KICAD_CLI", "kicad-cli"))
MAJOR = int(subprocess.run([CLI, "version"], capture_output=True, text=True).stdout.split(".")[0]) if CLI else 0
DEMOS = Path(CLI).resolve().parents[1] / "share" / "kicad" / "demos" if CLI else Path()
REQUIRED = os.environ.get("KICAD_PHYSICS_REQUIRE_KICAD")
if MAJOR not in FORMATS:
    if REQUIRED:
        raise RuntimeError(f"KICAD_PHYSICS_REQUIRE_KICAD is set, but there is no kicad-cli of KiCad {[*FORMATS]} here")
    pytest.skip("no kicad-cli of KiCad 9, 10 or 11", allow_module_level=True)


def kicad(*args):
    run = subprocess.run([CLI, "pcb", *map(str, args)], capture_output=True, text=True)
    assert run.returncode == 0, run.stdout + run.stderr


def drc(p):
    """KiCad's DRC report on a board."""
    out = p.with_suffix(".drc.json")
    kicad("drc", "--format", "json", "--severity-all", "-o", out, p)
    return out


def rows(b):
    """All that the reader found, in an order of its own and without KiCad's identifiers."""
    def plain(v):
        if isinstance(v, float):
            return round(v, 6) + 0.0
        return tuple(map(plain, v)) if isinstance(v, (list, tuple)) else v
    items = {"pads": b.all_pads(), "tracks": b.tracks, "vias": b.vias, "fills": b.fills}
    return {**{k: sorted(plain(astuple(replace(o, uuid=""))) for o in found) for k, found in items.items()},
            "areas": sorted(plain(astuple(a)) for a in b.areas), "edge": sorted(map(plain, b.edge)),
            "stack": b.stack, "mask": b.mask, "z": b.z, "t": b.t, "notes": b.notes}


def write(tmp_path, text):
    """A board of boards.py in the format of the KiCad under test, with what KiCad needs and the reader does not: layers
    besides the copper, a real identifier for each item, and the settings of a pour."""
    root = parse(saved_by(text, MAJOR))
    find(root, "layers").extend([["25", '"Edge.Cuts"', "user"], ["1", '"F.Mask"', "user"], ["3", '"B.Mask"', "user"]])
    count = 0
    for n in nodes(root):
        if n[0] == "zone" and findall(n, "filled_polygon"):
            n.insert(-1, ["hatch", "edge", "0.5"])
            n.insert(-1, ["filled_areas_thickness", "no"])
            n.insert(-1, ["fill", "yes", ["thermal_gap", "0.5"], ["thermal_bridge_width", "0.5"]])
            n.insert(-1, ["polygon", find(find(n, "filled_polygon"), "pts")])
        if n[0] in ("footprint", "pad", "segment", "via", "zone") or n[0].startswith("gr_") and find(n, "layer"):
            count += 1
            n[:] = [c for c in n if c[0] != "uuid"] + [["uuid", f'"{uuid.UUID(int=count)}"']]
    p = tmp_path / "t.kicad_pcb"
    p.write_text(dump(root))
    return p


@pytest.mark.parametrize("name", ["pic_programmer/pic_programmer", "complex_hierarchy/complex_hierarchy",
                                  "interf_u/interf_u", "stickhub/StickHub", "multichannel/multichannel_mixer-unrouted"])
def test_a_demo_board_reads_as_kicad_reads_it(tmp_path, name):
    source, p = DEMOS / f"{name}.kicad_pcb", tmp_path / "t.kicad_pcb"
    if not source.exists() and not REQUIRED:
        pytest.skip("KiCad's demo boards are not installed")
    shutil.copy(source, p)
    if MAJOR >= 10:                                   # KiCad 9 has no such command
        kicad("upgrade", "--force", p)
        assert board.load(p).version.startswith(FORMATS[MAJOR])
    b = board.load(p)
    assert rows(b) == rows(board.load(source))
    for older in ("10.0", "9.0") if MAJOR == 11 else ():
        q = tmp_path / f"for-{older}.kicad_pcb"
        kicad("downgrade", "--target", older, "--force", "-o", q, p)
        assert rows(board.load(q)) == rows(b)
    res = selftest.run(b, drc=drc(p))                 # which nets hang together, by the reader and by KiCad
    assert (res["status"], res["joined_but_open_in_kicad"]) == ("ok", []) and res["nets_checked"] > 20
    assert bool(res["split"]) == name.endswith("unrouted")


@pytest.mark.skipif(MAJOR < 10, reason="kicad-cli of KiCad 9 cannot save a board")
def test_kicad_saves_the_boards_of_these_tests_with_the_same_copper(tmp_path):
    arm = [(-0.2, -0.2), (3, -0.2), (3, 0.2), (-0.2, 0.2)]
    area = part("U7", 120, 115, [("1", 1, 0, "A")], rot=90)[:-1] + rule_area("", ["F.Cu"], 119, 112, 122, 116) + ")"
    p = write(tmp_path, pcb4(stackup(*FOUR_LAYERS), *antenna_corner(), area,
                             custom_part("Q1", 110, 118, "A", arm, rot=90)))
    before = rows(board.load(p))
    kicad("upgrade", "--force", p)
    after = board.load(p)
    assert after.version == f"{FORMATS[MAJOR]} (KiCad {MAJOR}.0)" and rows(after) == before


def test_kicad_plots_the_lands_that_the_reader_finds(tmp_path):
    off, neither = unused_lands_off(), unused_lands_off(ends=False)
    hole = (' (footprint "t:J{0}" (layer "F.Cu") (at {0} 110) (property "Reference" "J{0}") (pad "1" thru_hole {1}'
            ' (at 0 0) (size 2 3) (drill {2}) (layers "*.Cu" "*.Mask") {3} (net "A")))')
    items = [via_between("A", 101, 100), via_between("A", 102, 100, more=off), via_between("A", 103, 100, more=neither),
             track("A", 103, 100, 103, 105), track("A", 102, 100, 102, 105, layer="In1.Cu"),
             via_between("A", 104, 100, more=unused_lands_off(poured=["In2.Cu"])), via_between("A", 105, 100, more=off),
             track("A", 105.4, 100, 105.4, 105, layer="In2.Cu"),
             hole.format(110, "rect", "1", off), hole.format(120, "oval", "oval 1 2", neither),
             track("A", 110, 110, 110, 115, layer="In2.Cu"), track("A", 120, 111, 120, 115, layer="In1.Cu")]
    if MAJOR <= 10:                                   # vias that touch: KiCad 11 asks on which layers they do
        items += [via_between("A", 107, 100, more=off), via_between("A", 107.5, 100, more=off)]
    if MAJOR >= 10:
        items += [via_between("A", 109, 100, more="(start_end_only yes)"), track("A", 109, 100, 109, 105, layer="In1.Cu")]
    p = write(tmp_path, pcb4(edge_rect(95, 95, 130, 120), stackup(*FOUR_LAYERS), *items))
    b = board.load(p)
    kicad("export", "gerbers", "--layers", ",".join(b.copper), "-o", tmp_path, p)
    seen = set()
    for layer in b.copper:
        (gerber,) = tmp_path.glob(f"t-{layer.replace('.', '_')}.*")
        flashes = re.findall(r"^X(-?\d+)Y(-?\d+)D03\*", gerber.read_text(), re.M)
        lands = {(o.x, o.y) for o in b.vias + b.all_pads() if layer not in o.bare}
        assert {(int(x) / 1e6, -int(y) / 1e6) for x, y in flashes} == lands
        seen.add(len(lands))
    assert len(seen) > 2


def test_the_selftest_and_drc_agree_on_a_net_that_was_cut(tmp_path):
    cut = rectangle_loop().replace(track("B", 120.0, 110.0, 120.0, 100.0), "")
    p = write(tmp_path, cut)
    res = selftest.run(board.load(p), drc=drc(p))
    assert res["status"] == "ok" and [(s["net"], s["unrouted"]) for s in res["split"]] == [("B", "kicad")]


HV = "/pwr/HV{A} +"


def places(gap):
    """A net at 400 V, HV, beside others at 0 V, one a place, with the spacing table 6-1 asks for plus `gap`: 0.8 mm
    on the outer layers, 0.25 mm inside the board, 1.5 mm at a pad."""
    k = 0 if gap < 0 else 1
    y, low = 105 + 20 * k, [f"LOW{n}{'-+'[k]}" for n in range(13)]
    items = [*side_by_side(0.8 + gap, nets=(HV, low[0]), y=y), *side_by_side(0.8 + gap, "B.Cu", (HV, low[1]), y=y),
             *side_by_side(0.25 + gap, "In1.Cu", (HV, low[2]), y=y),
             *pad_beside_a_track(1.5 + gap, (HV, low[3]), ref=f"J{k}", y=y + 5),
             via_between(HV, 115, y + 13, more=unused_lands_off()),
             track(low[4], 115.3 + 0.95 + gap, y + 12, 115.3 + 0.95 + gap, y + 14),
             track(low[11], 115.15 + 0.4 + gap, y + 12, 115.15 + 0.4 + gap, y + 14, layer="In1.Cu"),
             f' (footprint "t:R{k}" (layer "F.Cu") (at 180 {y + 5}) (property "Reference" "R{k}") (pad "1" smd custom'
             f' (at 0 0) (size 0.2 0.2) (layers "F.Cu") (net "{HV}") (options (clearance outline) (anchor circle))'
             f' (primitives (gr_circle (center {2 + gap} 0) (end 0 0) (width 0.4) (fill no)))))',
             via_between(low[12], 180 + 2 + gap, y + 5),
             pour(HV, "F.Cu", 130, y, 136, y + 2), track(low[5], 130, y + 2.95 + gap, 136, y + 2.95 + gap),
             drawn(HV, "F.Cu", [(130, y + 8), (136, y + 8), (136, y + 10), (130, y + 10)], width=0.2),
             track(low[6], 130, y + 11.05 + gap, 136, y + 11.05 + gap)]
    if MAJOR >= 10:                                   # a rectangle with rounded corners, and a via off one of them
        off = (2 + 0.1 + 0.8 + gap + 0.3) / 2 ** 0.5
        items += [f' (gr_rect (start 142 {y}) (end 150 {y + 6}) (radius 2) (stroke (width 0.2) (type solid)) (fill yes)'
                  f' (layer "F.Cu") (net "{HV}"))', via_between(low[7], 148 + off, y + 4 + off, bottom="In1.Cu")]
    if MAJOR >= 11:                                   # an ellipse on its side; a footprint that is turned and scaled
        items += [f' (gr_ellipse (center 160 {y + 7}) (major_radius 6) (minor_radius 3) (rotation_angle 90)'
                  f' (stroke (width 0.2) (type solid)) (fill yes) (layer "F.Cu") (net "{HV}"))',
                  track(low[8], 164.05 + gap, y + 5, 164.05 + gap, y + 9),
                  part(f"S{k}", 175, y + 5, [("1", 1, 0, HV)], rot=90),
                  track(low[9], 172, y + 5 - 2 - 0.4 - 1.5 - 0.15 - gap, 178, y + 5 - 2 - 0.4 - 1.5 - 0.15 - gap),
                  track(low[10], 175 + 0.1 + 1.65 + gap, y + 3, 175 + 0.1 + 1.65 + gap, y + 7)]
    return items


def test_kicad_finds_with_the_rules_what_the_check_finds(tmp_path):
    p = write(tmp_path, pcb4(edge_rect(90, 90, 200, 160), stackup(*FOUR_LAYERS), *places(-0.01), *places(0.01)))
    if MAJOR >= 11:
        p.write_text(re.sub(r'(footprint "t:S\d" .*?)\(scale 1 1\)', r"\1(scale 2 0.5)", p.read_text()))
    b = board.load(p)
    res = clearance.run(b, Copper(b), {"clearance": {"volts": {HV: 400}}})
    ours = {tuple(sorted((f["a"], f["b"]))): (f["need_mm"], f["mm"]) for f in res["findings"]}
    assert len(ours) == {9: 9, 10: 10, 11: 13}[MAJOR] and all("-" in "".join(nets) for nets in ours)

    p.with_suffix(".kicad_dru").write_text("(version 1)\n" + res["rules"])
    net, theirs, rules = b.net_of_uuid(), {}, set()
    for v in json.loads(drc(p).read_text())["violations"]:
        m = re.search(r"\(rule '(kicad-physics: .*)' clearance ([\d.]+) mm; actual ([\d.]+) mm\)", v["description"])
        if m:
            rules.add(m[1])
            asked, gap = float(m[2]), pytest.approx(float(m[3]), abs=0.005)
            theirs[tuple(sorted(net[i["uuid"]] for i in v["items"]))] = asked, gap
    assert ours == theirs and len(rules) == 3         # inside the board, on its outer layers, at a pad
