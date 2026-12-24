"""Heat: how hot the board and the parts on it get once everything has settled.

A [[heat]] table of the sidecar file is one case: the watts each part gives off, the air around the board,
and what must not get too hot. The watts go into the copper under the parts' pads, the board is solved
(solvers/heat.py), and the result is the temperature of all the copper, of each part's pads, and where the
hottest point is. A case can add the heat the rails' own copper makes (`rails`), taken from the DC solve.
"""
import fnmatch
import math
from dataclasses import dataclass, field

import numpy as np

from ..geometry import Copper
from ..solvers import heat
from . import rail
from .loop import slug

STILL_AIR = 10.0            # W/(m2 K): a board in still air loses about this from each face, radiation included
METAL_K, INSULATION_UM, INSULATION_K = 150.0, 100.0, 2.0      # a metal core nobody has described: aluminium
                                                              # under 100 um of 2 W/(m K) insulation
SOLVER = "built in: the board as a network of thermal conductances, solved by conjugate gradients (SciPy)"


class ThermalError(Exception):
    pass


@dataclass
class Solved:
    """One solved case, as the drawing needs it."""
    model: object
    rise: np.ndarray                # K over the air, of every node
    ambient: float
    sources: list                   # [(label, [pads], W)]
    hottest: tuple = None           # (layer, x, y)
    rails: list = field(default_factory=list)       # [(layer index, x, y, W)]: the rails' copper loss


def _stack(board, copper, cfg):
    """(the sheets between the copper layers, notes) from the board's stack-up and the [thermal] table."""
    t = cfg.get("thermal", {})
    kz = float(t.get("laminate_W_mK", 0.3)) * 1e-3
    kxy = float(t.get("laminate_in_plane_W_mK", t.get("laminate_W_mK", 0.3))) * 1e-3
    materials = {k: float(v) * 1e-3 for k, v in t.get("materials", {}).items()}
    named = {k.lower() for k in materials}
    notes, core = [], None
    mc = t.get("metal_core")
    dielectrics = [e for e in board.stack if e["name"] not in board.copper and (e.get("thickness") or 0) > 0]
    metal = [e for e in dielectrics if any(w in str(e.get("material") or "").lower() for w in ("alumin", "metal"))
             and not named & {str(e.get("material") or "").lower(), e["name"].lower(), e["layer"].lower()}]
    if mc is not None or metal:
        mc = mc or {}
        whole = {e["layer"] for e in dielectrics}
        names = sorted(whole | {e["name"] for e in dielectrics})
        layer = mc.get("layer") or (metal[0]["layer"] if metal else names[0] if len(whole) == 1 else None)
        if layer not in names:
            raise ThermalError("[thermal.metal_core] needs `layer`: the name of the stack-up layer that is the metal "
                               f"({', '.join(map(repr, names)) or 'the board file has no stack-up'})")
        core = {"layer": layer, "k": float(mc.get("W_mK", METAL_K)) * 1e-3,
                "insulation_mm": float(mc.get("insulation_um", INSULATION_UM)) / 1000,
                "insulation_k": float(mc.get("insulation_W_mK", INSULATION_K)) * 1e-3}
        assumed = [f"{label} {value}" for key, label, value in (
            ("W_mK", "metal of", f"{METAL_K:g} W/(m K)"), ("insulation_um", "insulation", f"{INSULATION_UM:g} µm thick"),
            ("insulation_W_mK", "insulation of", f"{INSULATION_K:g} W/(m K)")) if key not in mc]
        if assumed:
            notes.append(f"the stack-up's {layer!r} is taken as a metal core, with values that are assumed, not "
                         f"read: {', '.join(assumed)}. Set [thermal.metal_core] from the board's data sheet")
    try:
        return heat.sheets(board, copper, kz, kxy, materials, core), notes
    except heat.HeatError as e:
        raise ThermalError(str(e)) from None


def _model(board, copper, cfg, mesh, cache):
    """The board cut up on a grid of `mesh` mm; kept in `cache`, since every case of a run can share it."""
    plating = float(cfg.get("thermal", {}).get("plating_um", 20.0))
    if mesh not in cache:
        gaps, notes = _stack(board, copper, cfg)
        try:
            cache[mesh] = heat.Model(board, copper, mesh, gaps, plating / 1000)
        except heat.HeatError as e:
            raise ThermalError(str(e)) from None
        cache[mesh].notes += notes
    return cache[mesh]


def _pads(board, spec):
    """The pads a `watts` key names: every pad of part 'REF', or the pads 'REF:PAD' or 'REF:PAD,PAD'."""
    spec = str(spec).strip()
    if ":" in spec:
        try:
            return rail.parse_pads(board, spec)
        except rail.RailError as e:
            raise ThermalError(str(e)) from None
    pads = [p for (ref, _), ps in board.pads.items() if ref == spec for p in ps if p.layers]
    if not pads:
        raise ThermalError(f"no part {spec} with copper pads on the board (a `watts` key is a part, as U1, or "
                           f"pads of it, as U1:9)")
    return pads


def _load(model, sources, points):
    """([(node, W)] for the solve, the nodes [(node, mm2)] of each source, W that found no copper)."""
    q, where, lost = [], [], 0.0
    for label, pads, watts in sources:
        nodes = [x for p in pads for x in model.pad(p)]
        total = sum(a for _, a in nodes)
        if not total > 0:
            raise ThermalError(f"{label}: there is no copper under its pads for the heat to go into")
        q += [(n, watts * a / total) for n, a in nodes]
        where.append(nodes)
    for li, x, y, w in points:
        node = model.at(li, x, y, reach=model.mesh)
        if node is None:
            lost += w
        else:
            q.append((node, w))
    return q, where, lost


def _rail_points(board, cfg, copper, wanted):
    """The copper loss of the rails `wanted` (True for all) as points [(layer index, x, y, W)], with
    [{name, W}] and notes."""
    rails = cfg.get("rail", [])
    if wanted is not True:
        names = [str(w) for w in wanted]
        missing = [w for w in names if w not in [str(r.get("name")) for r in rails]]
        if missing:
            raise ThermalError(f"`rails` names {', '.join(repr(m) for m in missing)}, which the sidecar file has no "
                               f"[[rail]] for")
        rails = [r for r in rails if str(r.get("name")) in names]
    points, listed, notes = [], [], []
    for r in rails:
        res, sv = rail.run(board, {k: v for k, v in r.items() if not k.startswith("fault")} | {"mesh_check": False},
                           cfg, copper)
        if sv is None:
            notes.append(f"rail {res['name']!r} was not solved ({res.get('detail', res['status'])}), so its heat is "
                         f"left out")
            continue
        n, s = sv.network, sv.solution
        for bar, w in zip(s.bar, s.loss):
            i, j = n.segs[bar][:2]
            (_, la, xa, ya), (_, lb, xb, yb) = n.keys[i], n.keys[j]
            if la == lb:
                points.append((board.copper.index(la), (xa + xb) / 2, (ya + yb) / 2, float(w)))
            else:                                    # a via: half at each end
                points += [(board.copper.index(la), xa, ya, float(w) / 2), (board.copper.index(lb), xb, yb, float(w) / 2)]
        listed.append({"name": res["name"], "W": round(float(s.loss.sum()), 5), "current_A": res["current_A"],
                       "copper_at_C": res["temp_C"]})
    return points, listed, notes


def _part_rises(board, model, rise):
    """{ref: (K, x, y, layer)}: for every part, the rise of the hottest of its pads."""
    out = {}
    for (ref, _), pads in board.pads.items():
        for p in pads:
            for layer in p.layers:
                if layer in board.copper:
                    node = model.at(board.copper.index(layer), p.x, p.y, reach=0.05)
                    if node is not None and (ref not in out or rise[node] > out[ref][0]):
                        out[ref] = (float(rise[node]), p.x, p.y, layer)
    return out


LIMITS = ("max_C", "max_rise_K", "part_max_C")


def run(board, case, cfg, copper=None, cache=None):
    """Solve one [[heat]] table `case` of the sidecar file `cfg`. Returns (result, Solved or None). `cache`
    is a dict the caller keeps between the cases of one run."""
    copper = copper or Copper(board)
    cache = {} if cache is None else cache
    defaults = cfg.get("thermal", {})

    def setting(key, fallback):
        return case.get(key, defaults.get(key, fallback))
    res = {"name": str(case.get("name") or "heat")}
    res.update({k: case[k] for k in LIMITS if k in case})
    try:
        mesh, ambient = float(setting("mesh", 0.5)), float(setting("ambient_C", 25.0))
        h = float(setting("h_W_m2K", STILL_AIR))
        h_top, h_bottom = float(setting("h_top_W_m2K", h)), float(setting("h_bottom_W_m2K", h))
        if min(h_top, h_bottom) < 0 or mesh <= 0:
            raise ThermalError("mesh must be above zero, and a face's heat transfer cannot be below it")
        watts = case.get("watts", {})
        if not isinstance(watts, dict):
            raise ThermalError("`watts` is a table of parts and what each gives off, as { U1 = 0.8, \"Q1:9\" = 0.3 }")
        sources = [(str(k), _pads(board, k), float(v)) for k, v in watts.items()]
        if any(w < 0 for _, _, w in sources):
            raise ThermalError("a part cannot give off less than nothing")
        points, rails, notes = ([], [], [])
        if case.get("rails"):
            points, rails, notes = _rail_points(board, cfg, copper, case["rails"])
        if not sum(w for _, _, w in sources) + sum(p[3] for p in points) > 0:
            raise ThermalError("the case has no heat in it: give `watts`, or `rails` whose copper carries current")
        model = _model(board, copper, cfg, mesh, cache)
        q, where, lost = _load(model, sources, points)
        rise, out_top, out_bottom = heat.solve(model, q, h_top * 1e-6, h_bottom * 1e-6)
    except (ThermalError, heat.HeatError) as e:
        res.update(status="error", detail=str(e))
        return res, None
    notes = list(model.notes) + notes
    if lost > 0.01 * sum(w for _, w in q):
        notes.append(f"{lost * 1e3:.1f} mW of the rails' copper loss found no copper on the heat grid and is left out")

    # ---- what the solution says
    cu = rise[:model.n_cu]
    k = int(np.argmax(cu))
    top = float(cu[k])
    layer, (x, y) = board.copper[model.on[k]], model.xy[k]
    near = min((p for p in board.all_pads() if layer in p.layers), default=None,
               key=lambda p: math.hypot(p.x - x, p.y - y))
    res.update(status="ok", ambient_C=ambient, h_top_W_m2K=h_top, h_bottom_W_m2K=h_bottom, mesh_mm=mesh,
               nodes=int(model.size), heat_W=round(sum(w for _, w in q), 5),
               parts_W=round(sum(w for _, _, w in sources), 5), hottest_C=round(ambient + top, 2), rise_K=round(top, 2),
               hottest={"layer": layer, "x": round(float(x), 2), "y": round(float(y), 2)},
               out_top_W=round(out_top, 5), out_bottom_W=round(out_bottom, 5))
    if near is not None:
        res["hottest"].update(near=near.ref, pad=f"{near.ref}:{near.name}")
    if rails:
        res.update(copper_W=round(sum(r["W"] for r in rails), 5), rails=rails)
    theta = case.get("junction_K_W", {})
    listed = []
    for (label, pads, w), nodes in zip(sources, where):
        area = sum(a for _, a in nodes)
        mean = sum(rise[n] * a for n, a in nodes) / area
        mean = float(mean)
        row = {"name": label, "W": w, "pads": len(pads), "C": round(ambient + mean, 2),
               "hottest_C": round(ambient + float(max(rise[n] for n, _ in nodes)), 2)}
        if label in theta:
            row.update(junction_K_W=float(theta[label]), junction_C=round(ambient + mean + w * float(theta[label]), 2))
        listed.append(row)
    unknown = [k for k in theta if k not in [s[0] for s in sources]]
    if unknown:
        notes.append(f"junction_K_W names {', '.join(unknown)}, which `watts` does not: a junction is worked out "
                     f"only for a key that both tables have")
    res["sources"] = listed
    parts = _part_rises(board, model, rise)
    ranked = sorted(parts.items(), key=lambda kv: -kv[1][0])
    res["parts"] = [{"ref": ref, "C": round(ambient + v[0], 2)} for ref, v in ranked[:10]]

    # ---- limits
    over = []
    if "max_C" in case and ambient + top > float(case["max_C"]):
        over.append(f"the hottest copper is at {ambient + top:.1f} °C, over {float(case['max_C']):g} °C")
    if "max_rise_K" in case and top > float(case["max_rise_K"]):
        over.append(f"the hottest copper is {top:.1f} K over the air, more than {float(case['max_rise_K']):g} K")
    checked = []
    for pattern, limit in (case.get("part_max_C") or {}).items():
        hits = [ref for ref in parts if fnmatch.fnmatchcase(ref, str(pattern))]
        if not hits:
            notes.append(f"part_max_C names {pattern}, which matches no part with copper pads")
        for ref in hits:
            junction = max((s["junction_C"] for s in listed                 # a source is the part, or pads of it
                            if s["name"].partition(":")[0].strip() == ref and "junction_C" in s), default=None)
            at = junction if junction is not None else ambient + parts[ref][0]
            checked.append({"ref": ref, "C": round(at, 2), "limit_C": float(limit),
                            "of": "junction" if junction is not None else "pads"})
            if at > float(limit):
                over.append(f"{ref} is at {at:.1f} °C ({'junction' if junction is not None else 'its pads'}), over "
                            f"{float(limit):g} °C")
    if checked:
        res["part_limits"] = sorted(checked, key=lambda c: c["limit_C"] - c["C"])
    if over:
        res.update(status="over", over=over)

    # ---- is the grid fine enough? The same case on a grid twice as coarse
    if setting("mesh_check", True):
        try:
            coarse = _model(board, copper, cfg, 2 * mesh, cache)
            q2, _, _ = _load(coarse, sources, points)
            rise2, _, _ = heat.solve(coarse, q2, h_top * 1e-6, h_bottom * 1e-6)
            was = float(rise2[:coarse.n_cu].max())
            pct = 100 * (was - top) / top if top else 0.0
            res["mesh_check"] = {"mesh_mm": 2 * mesh, "hottest_C": round(ambient + was, 2), "moved_pct": round(pct, 1)}
            if abs(pct) > 5:
                notes.append(f"the hottest point's rise moves {abs(pct):.0f} % between a {2 * mesh:g} mm and a "
                             f"{mesh:g} mm grid, so this grid has not settled it. Set mesh = {mesh / 2:g}")
        except (ThermalError, heat.HeatError):
            notes.append(f"the case could not be solved on a {2 * mesh:g} mm grid, so there is no coarser result "
                         f"to compare with")
    cool = sorted({r["copper_at_C"] for r in rails if ambient + top - r["copper_at_C"] > 20})
    if cool:
        more = 100 * 0.00393 * (ambient + top - cool[0]) / (1 + 0.00393 * (cool[0] - 20))
        notes.append(f"the rails were solved with their copper at {cool[0]:g} °C; where it is at the "
                     f"{ambient + top:.0f} °C found here, copper has {more:.0f} % more resistance and makes that "
                     f"much more heat. Set temp_C for the rails and run again")
    res["notes"] = notes
    return res, Solved(model=model, rise=rise, ambient=ambient, sources=sources, hottest=(layer, float(x), float(y)),
                       rails=points)


# ---- words and tables

def _limited(r):
    return any(k in r for k in LIMITS)


def _word(r):
    if r["status"] == "error":
        return f"ERROR: {r.get('detail', '')}"
    if r["status"] == "over":
        return "OVER: " + "; ".join(r["over"])
    return "ok" if _limited(r) else "no limit set"


HEAD = ["Case", "Air (°C)", "Heat (W)", "Hottest (°C)", "Rise (K)", "Hottest at", "Result"]


def rows(results):
    out = []
    for r in results:
        if r["status"] == "error":
            out.append([r["name"], "–", "–", "–", "–", "–", _word(r)])
            continue
        at = r["hottest"]
        out.append([r["name"], f"{r['ambient_C']:g}", f"{r['heat_W']:.3g}", f"{r['hottest_C']:.1f}", f"{r['rise_K']:.1f}",
                    f"{at.get('near', '')} on {at['layer']}".strip(), _word(r)])
    return out


def table(results):
    return rail.markdown(HEAD, rows(results))


def headline(results):
    n = len(results)
    broken = [r for r in results if r["status"] == "error"]
    over = [r for r in results if r["status"] == "over"]
    limited = [r for r in results if _limited(r)]
    cases = "case" if n == 1 else "cases"
    if broken or over:
        parts = ([f"{len(over)} over {'its limit' if len(over) == 1 else 'their limits'}"] if over else []) + (
            [f"{len(broken)} not solved"] if broken else [])
        return f"Of {n} heat {cases}: " + ", ".join(parts)
    if len(limited) == n:
        return "The heat case is within its limits" if n == 1 else f"All {n} heat cases are within their limits"
    if not limited:
        return (f"{'The heat case is' if n == 1 else f'All {n} heat cases are'} solved; no limits are set, so the "
                f"temperatures are estimates only")
    return f"All {n} heat cases are solved, and the {len(limited)} with limits are within them"


WORDS = {"ok": "ok", "over": "over a limit", "error": "in error"}


def since(prev, results, board_sha):
    """What moved since the record `prev` (an earlier summary.json, or None): for each case its earlier
    hottest temperature and result, and whether the rise moved by 2 % or the result changed."""
    if not prev or "heat" not in prev:
        return None
    old = {r.get("name"): r for r in prev["heat"]}
    out = []
    for r in results:
        o = old.pop(r["name"], None)
        if o is None:
            out.append({"name": r["name"], "change": "new"})
            continue
        a, b = r.get("rise_K"), o.get("rise_K")
        moved = r["status"] != o.get("status") or (a is None) != (b is None) or (
            a is not None and abs(a - b) > 0.02 * max(abs(a), abs(b)))
        out.append({"name": r["name"], "change": "moved" if moved else "same", "was_hottest_C": o.get("hottest_C"),
                    "was_rise_K": b, "was_status": o.get("status")})
    return {"record": prev.get("generated"), "board_changed": (prev.get("board") or {}).get("sha256") != board_sha,
            "heat": out, "removed": sorted(n for n in old if n)}


def since_lines(s, results):
    from .. import report
    if s is None:
        return []
    now = {r["name"]: r for r in results}
    out = []
    for row in s["heat"]:
        r = now[row["name"]]
        if row["change"] == "new":
            out.append(f"{row['name']}: new, not in that record")
        elif row["change"] == "moved":
            parts = []
            a, b = r.get("rise_K"), row["was_rise_K"]
            if a is not None and b is not None and abs(a - b) > 0.02 * max(abs(a), abs(b)):
                parts.append(f"hottest {r['hottest_C']:.1f} °C, was {row['was_hottest_C']:.1f}")
            if r["status"] != row["was_status"]:
                parts.append(f"now {WORDS.get(r['status'], r['status'])}, was "
                             f"{WORDS.get(row['was_status'], row['was_status'])}")
            out.append(f"{row['name']}: " + "; ".join(parts))
    out += [f"{name}: in that record, not in the sidecar file now" for name in s["removed"]]
    if not out:
        return [f"No heat case has moved since {report.since_head(s)}."]
    return [f"Since {report.since_head(s)}:"] + [f"- {line}" for line in out]


def write_record(folder, board, copper, sidecar, solved, prov, moved=None):
    """Write the study record of a run: `solved` is [(result, Solved or None)]; `moved` is what since()
    returned. Returns the path of report.html."""
    from pathlib import Path

    from .. import plot, report
    rec = report.Record(folder)
    rec.save("inputs/" + Path(sidecar).name, Path(sidecar).read_text(encoding="utf-8"))
    results = [r for r, _ in solved]
    bad = [r for r in results if r["status"] != "ok"]
    blocks = [("status", not bad, headline(results)),
              ("p", "Steady state: the temperature of the board's copper once it has stopped changing, with the "
                    "parts giving off the heat the sidecar file says and both faces of the board losing it to "
                    "the air. The parts' own bodies, and anything bolted to the board, are not in it."),
              ("table", HEAD, rows(results))]
    lines = since_lines(moved, results)
    if lines:
        blocks.append(("p", lines[0]))
        if len(lines) > 1:
            blocks.append(("list", [line[2:] for line in lines[1:]]))
    model = None
    for k, (r, sv) in enumerate(solved, 1):
        blocks.append(("h", r["name"]))
        if sv is None:
            blocks.append(("p", f"{r['status'].upper()}: {r.get('detail', 'not solved')}"))
            continue
        model = sv.model
        stem = f"heat{k}_{slug(r['name'])[:48]}"
        plot.heat(board, sv, r, rec.dir / f"{stem}.png")
        r["plot"] = f"{stem}.png"
        blocks.append(("img", f"{stem}.png", f"{r['name']}: the temperature of the copper, layer by layer"))
        if r["status"] == "over":
            blocks.append(("p", "Over the limit: " + "; ".join(r["over"]) + "."))
        at = r["hottest"]
        facts = [["Heat into the board", f"{r['heat_W']:.3g} W" + (
                      f": {r['parts_W']:.3g} W from the parts and {r['copper_W'] * 1e3:.3g} mW made in the rails' copper"
                      if "copper_W" in r else "")],
                 ["Air", f"{r['ambient_C']:g} °C; the top face loses {r['h_top_W_m2K']:g} W/(m² K) to it and the "
                         f"bottom face {r['h_bottom_W_m2K']:g}"],
                 ["Hottest copper", f"{r['hottest_C']:.1f} °C, {r['rise_K']:.1f} K over the air, on {at['layer']} at "
                                    f"({at['x']:.1f}, {at['y']:.1f}) mm" + (f", by `{at['pad']}`" if "pad" in at else "")],
                 ["Heat leaves by", f"the top face {r['out_top_W']:.3g} W, the bottom face {r['out_bottom_W']:.3g} W"]]
        check = r.get("mesh_check")
        facts.append(["Grid", f"{r['mesh_mm']:g} mm, {r['nodes']} nodes" + (
            f"; on a {check['mesh_mm']:g} mm grid the hottest point is at {check['hottest_C']:.1f} °C "
            f"({check['moved_pct']:+.1f} % of the rise)" if check else "")])
        blocks.append(("table", ["", ""], facts))
        if r["sources"]:
            junction = any("junction_C" in s for s in r["sources"])
            blocks.append(("table", ["Heat from", "W", "Its pads (°C)", "Hottest of them (°C)"] + (
                ["Junction (°C)"] if junction else []),
                [[f"`{s['name']}`", f"{s['W']:g}", f"{s['C']:.1f}", f"{s['hottest_C']:.1f}"] + (
                    [f"{s['junction_C']:.1f} (at {s['junction_K_W']:g} K/W)" if "junction_C" in s else "–"]
                    if junction else []) for s in r["sources"]]))
        if r.get("rails"):
            blocks.append(("table", ["Rail whose copper loss is in the case", "A", "mW"],
                           [[x["name"], f"{x['current_A']:g}", f"{x['W'] * 1e3:.1f}"] for x in r["rails"]]))
        if r.get("part_limits"):
            blocks.append(("table", ["Part with a limit", "At (°C)", "Limit (°C)", "Measured at"],
                           [[f"`{c['ref']}`", f"{c['C']:.1f}", f"{c['limit_C']:g}",
                             "junction" if c["of"] == "junction" else "its hottest pad"] for c in r["part_limits"]]))
        blocks.append(("table", ["The ten hottest parts, by their pads", "°C"],
                       [[f"`{p['ref']}`", f"{p['C']:.1f}"] for p in r["parts"]]))
        if r["notes"]:
            blocks.append(("list", r["notes"]))
    if model is not None:
        sheets = []
        for i, layer in enumerate(board.copper):
            sheets.append([layer, "copper", f"{board.t[layer] * 1000:.0f} µm", f"{heat.K_COPPER * 1e3:g}"])
            if i < len(model.gaps):
                sheets += [[s.name, "sheet", f"{s.d:g} mm", f"{s.kz * 1e3:g}" + (
                    f" through, {s.kxy * 1e3:g} along" if s.kxy != s.kz else "")] for s in model.gaps[i]]
        blocks += [("h", "The board as it was modelled"),
                   ("table", ["Layer", "", "Thickness", "Conductivity, W/(m K)"], sheets)]
    blocks += [("h", "Where this came from"),
               ("table", ["", ""], [list(row) for row in report.provenance_rows(dict(prov, solvers=[SOLVER]))])]
    if board.notes:
        blocks += [("h", "Reader notes"), ("list", board.notes)]
    summary = dict(prov, check="thermal", solver=SOLVER, status="ok" if not bad else "fail", heat=results)
    if moved is not None:
        summary["heat_since"] = moved
    return rec.write(f"Heat: {board.path.stem}", blocks, summary)
