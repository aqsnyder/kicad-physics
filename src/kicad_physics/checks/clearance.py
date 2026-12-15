"""Clearance: is the copper far enough apart for the voltage between it?

KiCad's own clearance is one number for a net class. What a board needs depends on the voltage between
each two pieces of copper, on whether they are inside the board, under solder mask or bare, and on whether
one of them is a pad. This check takes a table of net voltages from the sidecar file, measures the real
gap between every net that has a voltage and all the copper near it, layer by layer, and holds each gap
against the spacing IPC-2221B asks for that voltage. It also writes the same demands as KiCad custom
rules, so that KiCad's DRC enforces them while the board is being routed.

The spacings are IPC-2221B's table 6-1 (revision B, 2012; revision C of 2023 changed the columns), for
product in general. They are not a safety standard's creepage and clearance: mains and anything a person
can touch need IEC 62368-1 or the standard of the product.
"""
import fnmatch
import json
import math
from collections import Counter
from pathlib import Path

import numpy as np
import shapely

STANDARD = "IPC-2221B table 6-1"
COLUMNS = ("B1", "B2", "B3", "B4", "A5", "A6", "A7")
TABLE = [           # up to this many volts (DC or AC peak): the least spacing in mm, by column
    (15, 0.05, 0.1, 0.1, 0.05, 0.13, 0.13, 0.13),
    (30, 0.05, 0.1, 0.1, 0.05, 0.13, 0.25, 0.13),
    (50, 0.1, 0.6, 0.6, 0.13, 0.13, 0.4, 0.13),
    (100, 0.1, 0.6, 1.5, 0.13, 0.13, 0.5, 0.13),
    (150, 0.2, 0.6, 3.2, 0.4, 0.4, 0.8, 0.4),
    (170, 0.2, 1.25, 3.2, 0.4, 0.4, 0.8, 0.4),
    (250, 0.2, 1.25, 6.4, 0.4, 0.4, 0.8, 0.4),
    (300, 0.2, 1.25, 12.5, 0.4, 0.4, 0.8, 0.8),
    (500, 0.25, 2.5, 12.5, 0.8, 0.8, 1.5, 0.8)]
PER_VOLT = (0.0025, 0.005, 0.025, 0.00305, 0.00305, 0.00305, 0.00305)     # added for each volt over 500
MEANS = {"B1": "inside the board", "B2": "outer layer, bare, up to 3050 m", "B3": "outer layer, bare, above 3050 m",
         "B4": "outer layer, under solder mask", "A5": "outer layer, conformal coating",
         "A6": "at a pad, bare, up to 3050 m", "A7": "at a pad, conformal coating"}
DEFAULTS = {"coated": True, "conformal": False, "altitude_m": 0.0, "rules_above_mm": None}
KICAD_CLEARANCE = 0.2                               # what a new KiCad project asks between any two nets


class ClearanceError(Exception):
    pass


def spacing(volts, column):
    """The least spacing in mm between two conductors `volts` apart, in a column of the table."""
    c = COLUMNS.index(column)
    for top, *row in TABLE:
        if volts <= top:
            return row[c]
    return round(TABLE[-1][1 + c] + (volts - 500) * PER_VOLT[c], 4)


def need(st, volts, outer, pad):
    """(the least spacing in mm, the column of the table it comes from) for two conductors `volts` apart
    on an outer or inner layer, with a pad among them or not."""
    if not outer:
        cols = ["B1"]
    elif st["conformal"] and (pad or not st["coated"]):
        cols = ["A7" if pad else "A5"]
    elif pad:                                       # a pad is open copper whatever covers the tracks
        cols = ["B3"] if st["altitude_m"] > 3050 else (["A6"] if st["coated"] else ["A6", "B2"])
    elif st["coated"]:
        cols = ["B4"]
    else:
        cols = ["B3" if st["altitude_m"] > 3050 else "B2"]
    return max((spacing(volts, c), c) for c in cols)


def settings(cfg):
    """The [clearance] table of the sidecar file, checked, with the defaults filled in."""
    t = cfg.get("clearance")
    if not isinstance(t, dict):
        raise ClearanceError("the sidecar file needs a [clearance] table with the nets' voltages in `volts`")
    known = [*DEFAULTS, "volts", "accept"]
    unknown = sorted(set(t) - set(known))
    if unknown:
        raise ClearanceError(f"[clearance] has no entry {unknown[0]!r} (it takes {', '.join(known)})")
    st = {}
    for k in ("coated", "conformal"):
        st[k] = t.get(k, DEFAULTS[k])
        if not isinstance(st[k], bool):
            raise ClearanceError(f"{k} must be true or false")
    for k in ("altitude_m", "rules_above_mm"):
        v = t.get(k, DEFAULTS[k])
        if v is not None and (isinstance(v, bool) or not isinstance(v, (int, float)) or v < 0):
            raise ClearanceError(f"{k} must be a number of zero or more, not {v!r}")
        st[k] = v if v is None else float(v)
    volts = t.get("volts")
    if not isinstance(volts, dict) or not volts:
        raise ClearanceError('volts must name at least one net and its voltage, such as volts = { "VBAT*" = 60 }')
    for net, v in volts.items():
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            raise ClearanceError(f"the voltage of {net!r} must be a number, not {v!r}")
    st["volts"] = {str(k): float(v) for k, v in volts.items()}
    accept = t.get("accept", [])
    if not (isinstance(accept, list) and all(isinstance(s, str) for s in accept)):
        raise ClearanceError('accept must be a list of part references or patterns, such as ["Q1", "D*"]')
    st["accept"] = accept
    return st


def project_clearance(board_path):
    """The largest clearance a net class of the KiCad project beside the board asks for, in mm, and the
    name of the project file; (None, None) when there is no project file or it names none."""
    path = Path(board_path).with_suffix(".kicad_pro")
    try:
        classes = json.loads(path.read_text(encoding="utf-8")).get("net_settings", {}).get("classes", [])
        found = [c["clearance"] for c in classes if isinstance(c, dict) and isinstance(c.get("clearance"), (int, float))
                 and not isinstance(c.get("clearance"), bool)]
    except (OSError, ValueError, AttributeError, TypeError):
        return None, None
    return (float(max(found)), path.name) if found else (None, None)


def _items(copper, layer, nets):
    """Every piece of copper on a layer: (shapes, radii, net index, is a pad, what it is, the part of a pad)."""
    shape, r, of, pad, what, ref = [], [], [], [], [], []
    for k, net in enumerate(nets):
        lc = copper.layer(net, layer)
        for i, o in enumerate(lc.items):
            is_pad = i >= len(lc.tracks) and i < len(lc.tracks) + len(lc.pads)
            shape.append(lc.skel[i])
            r.append(lc.r[i])
            of.append(k)
            pad.append(is_pad)
            what.append(f"pad {o.ref}:{o.name}" if is_pad else ("a track" if i < len(lc.tracks) else "a via"))
            ref.append(o.ref if is_pad else "")
        for g in lc.polys:
            if not g.is_empty:
                shape.append(g)
                r.append(0.0)
                of.append(k)
                pad.append(False)
                what.append("a pour")
                ref.append("")
    return (np.array(shape + [None], dtype=object)[:-1], np.array(r, dtype=float), np.array(of, dtype=int),
            np.array(pad, dtype=bool), what, ref)


def run(board, copper, cfg):
    """Measure the board. Returns the result."""
    try:
        st = settings(cfg)
    except ClearanceError as e:
        return {"status": "error", "detail": str(e), "nets": [], "findings": [], "listed": 0}
    nets = copper.nets() + [""]
    volt, unmatched = {}, []
    for pattern, v in st["volts"].items():
        hit = [n for n in nets if n and fnmatch.fnmatchcase(n, pattern)]
        if not hit:
            unmatched.append(pattern)
        for n in hit:
            volt[n] = v
    if not volt:
        return {"status": "error", "detail": "no net on the board has a name given in `volts`", "nets": [],
                "findings": [], "listed": 0}
    notes = [f"no net on the board is named {p!r}" for p in unmatched]
    if st["rules_above_mm"] is not None:
        st["rules_from"] = "`rules_above_mm` in the sidecar file"
    else:
        st["rules_above_mm"], name = project_clearance(board.path)
        st["rules_from"] = f"the largest clearance of a net class in {name}"
        if name is None:
            st["rules_above_mm"], st["rules_from"] = KICAD_CLEARANCE, "KiCad's own default, as no project file names a net class clearance"
    v_of = np.array([volt.get(n, 0.0) for n in nets])
    given = [k for k, n in enumerate(nets) if n in volt]
    best = {}                                       # (net, net, layer, rule) -> the closest call of that kind
    looked = {}                                     # net -> how far round its copper was searched
    for layer in board.copper:
        shape, r, of, pad, what, ref = _items(copper, layer, nets)
        if not len(shape):
            continue
        outer = layer in (board.copper[0], board.copper[-1])
        tree = shapely.STRtree(shape)
        r_max = float(r.max())
        for a in given:
            mine = np.flatnonzero(of == a)
            if not len(mine):
                continue
            diff_max = float(np.abs(v_of - v_of[a]).max())
            reach = max(need(st, diff_max, outer, p)[0] for p in (False, True))
            looked[nets[a]] = max(looked.get(nets[a], 0.0), reach)
            i, j = tree.query(shape[mine], predicate="dwithin", distance=r[mine] + r_max + reach)
            i = mine[i]
            keep = (of[j] != a) & (v_of[of[j]] != v_of[a])
            i, j = i[keep], j[keep]
            if not len(i):
                continue
            gap = np.maximum(shapely.distance(shape[i], shape[j]) - r[i] - r[j], 0.0)
            for n in range(len(i)):
                p, q = int(i[n]), int(j[n])
                volts = abs(v_of[a] - v_of[of[q]])
                least, rule = need(st, volts, outer, bool(pad[p] or pad[q]))
                first = nets[a] <= nets[of[q]]              # the two nets in the order of their names
                key = (nets[a], nets[of[q]])[::1 if first else -1] + (layer, rule)
                if key not in best or gap[n] - least < best[key][0]:
                    ends = (p, q)[::1 if first else -1]
                    best[key] = (float(gap[n] - least), float(gap[n]), least, float(volts),
                                 [(shape[e], float(r[e]), what[e], ref[e]) for e in ends])
    calls = []
    for (na, nb, layer, rule), (margin, gap, least, volts, ((ga, ra, wa, pa), (gb, rb, wb, pb))) in best.items():
        ends = shapely.get_coordinates(shapely.shortest_line(ga, gb))
        span = math.hypot(*(ends[1] - ends[0]))
        at = ends[0] + (ends[1] - ends[0]) * ((ra + gap / 2) / span if span > 1e-9 else 0.0)
        calls.append({"a": na, "b": nb, "volts": round(volts, 3), "layer": layer, "rule": rule, "mm": round(gap, 3),
                      "need_mm": least, "margin_mm": round(margin, 3), "between": [wa, wb],
                      "x": round(float(at[0]), 3), "y": round(float(at[1]), 3),
                      "same_part": pa if pa and pa == pb else None})
    calls.sort(key=lambda c: (c["margin_mm"], c["a"], c["b"], c["layer"]))
    found = [c for c in calls if c["margin_mm"] < -1e-6]
    for n, f in enumerate(found, 1):
        f["n"] = n
        f["accepted"] = bool(f["same_part"]) and any(fnmatch.fnmatchcase(f["same_part"], p) for p in st["accept"])
    rows = []
    for k in given:
        net = nets[k]
        mine = [c for c in calls if net in (c["a"], c["b"])]
        under = [c for c in mine if c["margin_mm"] < -1e-6 and not c["accepted"]]
        row = {"net": net, "volts": volt[net], "status": "under" if under else "ok", "under": len(under),
               "looked_mm": looked.get(net, 0.0)}
        if mine:
            c = min(mine, key=lambda c: (c.get("accepted", False), c["margin_mm"]))
            row["closest"] = {key: c[key] for key in ("volts", "layer", "rule", "mm", "need_mm", "between", "x", "y")}
            row["closest"]["to"] = c["b"] if c["a"] == net else c["a"]
            if c["a"] != net:
                row["closest"]["between"] = c["between"][::-1]
        rows.append(row)
    listed = sum(not f["accepted"] for f in found)
    return {"status": "under" if listed else "ok", "standard": STANDARD, "nets": rows, "findings": found,
            "listed": listed, "accepted": len(found) - listed,
            "settings": {k: st[k] for k in [*DEFAULTS, "rules_from"]}, "notes": notes,
            "rules": rules(st, volt)}


def rules(st, volt):
    """The same demands as KiCad custom rules: the text of a .kicad_dru block. One rule for each two
    voltages that need more than `rules_above_mm`, on the inner layers, on the outer layers, and at
    pads. A smaller demand is left to the board's own clearance, which a rule here would loosen."""
    odd = sorted(n for n in volt if "'" in n or '"' in n)       # a rule's condition cannot quote these names
    volt = {n: v for n, v in volt.items() if n not in odd}
    groups = {}
    for net in sorted(volt):
        groups.setdefault(volt[net], []).append(net)
    not_zero = sorted(n for n in volt if volt[n] != 0.0)

    def nets_at(side, v):                           # 0 V is every net with no other voltage given
        if v == 0.0:
            return "(" + " && ".join(f"{side}.NetName != '{n}'" for n in not_zero) + ")"
        return "(" + " || ".join(f"{side}.NetName == '{n}'" for n in groups[v]) + ")"
    values = sorted(set(groups) | {0.0})
    out = []
    for k, va in enumerate(values):
        for vb in values[k + 1:]:
            diff, ca, cb = vb - va, nets_at("A", vb), nets_at("B", va)
            for where, clause, pad in (("inner layers", "(layer inner)", False), ("outer layers", "(layer outer)", False),
                                       ("at pads on the outer layers", "(layer outer)", True)):
                least, rule = need(st, diff, where != "inner layers", pad)
                if least <= st["rules_above_mm"] + 1e-9:
                    continue
                extra = " && (A.Type == 'Pad' || B.Type == 'Pad')" if pad else ""
                out.append(f'(rule "kicad-physics: {vb:g} V to {va:g} V, {where} ({rule}, {diff:g} V apart)"\n'
                           f"  {clause}\n"
                           f'  (condition "{ca} && {cb}{extra}")\n'
                           f"  (constraint clearance (min {least:g}mm)))")
    head = ("# Clearances by voltage, written by kicad-physics from the [clearance] table of the sidecar file.\n"
            f"# Spacings: {STANDARD}. Paste below the (version 1) line of the project's .kicad_dru\n"
            "# (Board Setup, Custom Rules), after the rules that are there: in KiCad the last rule that fits wins.\n"
            f"# No rule is written for a spacing of {st['rules_above_mm']:g} mm or less ({st['rules_from'].replace('`', '')}):\n"
            "# a rule that asks for less than the project already does would loosen it.\n")
    head += "".join(f"# The net {n} has a quote mark in its name, which no rule can hold: it is in none of these.\n"
                    for n in odd)
    if not out:
        return head + "# Nothing here needs more than that, so there is no rule to add.\n"
    return head + "\n".join(out) + "\n"


def _what(c):
    return f"{c['between'][0]} and {c['between'][1]}"


HEAD = ["Net", "V", "Closest call", "Apart by (V)", "Spacing (mm)", "Needs (mm)", "Rule", "Layer", "At (mm)", "Result"]


def rows(res):
    out = []
    for r in res["nets"]:
        c = r.get("closest")
        if c is None:
            out.append([f"`{r['net']}`", f"{r['volts']:g}", f"no copper at another voltage within {r['looked_mm']:g} mm", "–", "–", "–", "–",
                        "–", "–", "ok"])
            continue
        out.append([f"`{r['net']}`", f"{r['volts']:g}", f"to `{c['to'] or '(no net)'}`: {_what(c)}", f"{c['volts']:g}",
                    f"{c['mm']:.3f}", f"{c['need_mm']:g}", c["rule"], c["layer"], f"{c['x']:.1f}, {c['y']:.1f}",
                    "ok" if r["status"] == "ok" else f"TOO CLOSE in {r['under']} place{'s' if r['under'] != 1 else ''}"])
    return out


FOUND = ["#", "Between", "Apart by (V)", "Layer", "It is", "Spacing (mm)", "Needs (mm)", "Rule", "At (mm)"]


def found_rows(res):
    return [[str(f["n"]), f"`{f['a'] or '(no net)'}` and `{f['b'] or '(no net)'}`", f"{f['volts']:g}", f["layer"],
             _what(f) + (" (accepted)" if f["accepted"] else ""), f"{f['mm']:.3f}", f"{f['need_mm']:g}",
             f"{f['rule']}: {MEANS[f['rule']]}", f"{f['x']:.1f}, {f['y']:.1f}"] for f in res["findings"]]


def headline(res):
    if res["status"] == "error":
        return f"The clearances could not be measured: {res['detail']}"
    n = len(res["nets"])
    nets = "net" if n == 1 else "nets"
    if not res["findings"]:
        return f"The copper round the {n} {nets} with a voltage is as far apart as {STANDARD} asks"
    text = f"{res['listed']} place{'s' if res['listed'] != 1 else ''} closer than {STANDARD} asks"
    if res["accepted"]:
        text += f", and {res['accepted']} accepted"
    return text


def table(res, most=30):
    if res["status"] == "error":
        return f"Clearance: ERROR: {res['detail']}"
    from .rail import markdown
    out = [markdown(HEAD, rows(res)), "", headline(res) + "."]
    if res["findings"]:
        out += ["", markdown(FOUND, found_rows(res)[:most])]
        if len(res["findings"]) > most:
            out.append(f"\nand {len(res['findings']) - most} more in the study record.")
    return "\n".join(out)


def _key(f):
    return f["a"], f["b"], f["layer"], f["rule"]


def since(prev, res, board_sha):
    """What changed since the record `prev` (an earlier summary.json, or None): the places that are new
    and the ones that are gone, by the two nets, the layer and the rule."""
    old = (prev or {}).get("clearance")
    if not old or "findings" not in old:
        return None
    was, now = Counter(_key(f) for f in old["findings"]), Counter(_key(f) for f in res["findings"])

    def listing(c):
        return [{"a": a, "b": b, "layer": layer, "rule": rule} for a, b, layer, rule in sorted(c)]
    return {"record": prev.get("generated"), "board_changed": (prev.get("board") or {}).get("sha256") != board_sha,
            "new": listing(now - was), "gone": listing(was - now)}


def since_lines(s):
    from .. import report
    if s is None:
        return []
    if not s["new"] and not s["gone"]:
        return [f"The same places are too close as in {report.since_head(s)}."]

    def say(row):
        return f"{row['a'] or '(no net)'} and {row['b'] or '(no net)'} on {row['layer']} ({row['rule']})"
    return [f"Since {report.since_head(s)}:"] + [f"- new: {say(r)}" for r in s["new"]] + [
        f"- gone: {say(r)}" for r in s["gone"]]


def write_record(folder, board, copper, res, prov, sidecar, moved=None):
    """Write the study record. Returns the path of report.html."""
    from .. import plot, report
    rec = report.Record(folder)
    rec.save("inputs/" + Path(sidecar).name, Path(sidecar).read_text(encoding="utf-8"))
    ok = res["status"] == "ok"
    blocks = [("status", ok, headline(res))]
    if res["status"] != "error":
        st = res["settings"]
        cover = ("under solder mask" if st["coated"] else "bare") + (", and the assembled board is conformally coated"
                                                                     if st["conformal"] else "")
        blocks += [("p", f"Each net below has a voltage in the sidecar file; every other net is taken as 0 V. The gap "
                         f"between its copper and all other copper near it was measured on every layer and held "
                         f"against {STANDARD} for the voltage between the two. Tracks and pours on the outer layers "
                         f"are taken as {cover}; pads are open copper; the board is used "
                         f"{'above' if st['altitude_m'] > 3050 else 'no higher than'} 3050 m. Spacing through the "
                         "laminate from layer to layer is not judged."),
                   ("table", HEAD, rows(res))]
        lines = since_lines(moved)
        if lines:
            blocks.append(("p", lines[0]))
            if len(lines) > 1:
                blocks.append(("list", [line[2:] for line in lines[1:]]))
        if res["findings"]:
            blocks += [("h", "Closer than the standard asks"), ("table", FOUND, found_rows(res))]
            if any(f["same_part"] for f in res["findings"]):
                blocks.append(("p", "Where both are pads of one part, the part's package sets the gap and the layout "
                                    "cannot widen it: choose a package with more room, coat the board, or name the "
                                    "part under `accept` once you have looked at it."))
        name = plot.clearance(board, copper, res, rec.dir / "clearance.png")
        if name:
            res["plot"] = "clearance.png"
            blocks += [("img", "clearance.png", "The nets with a voltage, the other copper, and the places that are "
                                                "too close, numbered as in the table")]
        rec.save("clearance.kicad_dru", res["rules"])
        blocks += [("h", "The same as KiCad rules"),
                   ("p", "`clearance.kicad_dru` in this folder holds these demands as KiCad custom rules, one for each "
                         f"two voltages that need more than {st['rules_above_mm']:g} mm ({st['rules_from']}). Paste it "
                         "into the project's custom rules (Board Setup, Custom Rules), after the rules that are there, "
                         "and KiCad's own DRC holds the board to them while it is routed. A spacing at or below that "
                         "is left to the project's own clearance, because a custom rule replaces a net class's "
                         "clearance even where it asks for less; this check still measures it."),
                   ("h", "The spacings used"),
                   ("table", ["Apart by up to (V)", *[f"{c}: {MEANS[c]}" for c in COLUMNS]],
                    [[f"{top:g}", *[f"{v:g}" for v in row]] for top, *row in TABLE]
                    + [["each volt over 500 adds", *[f"{v:g}" for v in PER_VOLT]]])]
        if res["notes"]:
            blocks.append(("list", res["notes"]))
    blocks += [("h", "Where this came from"),
               ("table", ["", ""], [list(r) for r in report.provenance_rows(prov)])]
    if board.notes:
        blocks += [("h", "Reader notes"), ("list", board.notes)]
    summary = dict(prov, check="clearance", status="ok" if ok else "fail", clearance=res)
    if moved is not None:
        summary["clearance_since"] = moved
    return rec.write(f"Clearance: {board.path.stem}", blocks, summary)
