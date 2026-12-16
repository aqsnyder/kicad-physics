"""Coupling between two loops: what the switching edge of one loop puts across another.

Both loops go into one FastHenry model, each opened at its own port, and the solver gives the 2 x 2
impedance matrix between the two ports. Its off-diagonal term is the voltage at one port for one ampere in
the other loop, with nothing drawn at the first port (an open input). Its imaginary part over omega is
the mutual inductance M, through the field and through any copper the two loops share; its real part is
the resistance of that shared copper.

Each loop is closed in the model: its port's part is a bar from pad to pad like the other parts, and the
port is opened where that bar meets the second pad. The switch carries the current, and the victim's
input sees the field across it, so the part's own stretch belongs to both loops.
"""
import math
from pathlib import Path

from . import loop

LIMITS = ("max_nH", "max_mV")
WORDS = {"ok": "ok", "over": "over the limit", "open": "open", "error": "in error"}


def _sig(v, n=3):
    return float(f"{v:.{n}g}")


def _limit(cp, k):
    v = cp.get(k)
    if v is not None and (isinstance(v, bool) or not isinstance(v, (int, float)) or not v > 0):
        raise ValueError(f"{k} must be a number above zero, not {v!r}")
    return v


def inputs(cp, tables):
    """The [[loop]] tables a [[coupling]] table names, checked: (from, to, the switching entries of `from`).
    Raises ValueError with what is wrong."""
    names = {t.get("name", t.get("port")): t for t in tables}      # a loop with no name goes by its port
    names.pop(None, None)
    ends = []
    for k in ("from", "to"):
        v = cp.get(k)
        if not isinstance(v, str) or not v:
            raise ValueError(f"a coupling needs `{k}`, the name of a [[loop]]: "
                             + ("the loop whose current switches" if k == "from" else "the loop that picks it up"))
        if v not in names:
            raise ValueError(f"`{k}` names {v!r}, which is not the name of any [[loop]]"
                             + (f" (there are: {', '.join(repr(n) for n in names)})" if names else ""))
        ends.append(names[v])
    if cp["from"] == cp["to"]:
        raise ValueError("`from` and `to` name the same loop")
    for k in LIMITS:
        _limit(cp, k)
    try:
        sw = loop.edge_inputs(ends[0])
    except ValueError as e:
        raise ValueError(f"loop {cp['from']!r}: {e}") from None
    if cp.get("max_mV") is not None and ("current_A" not in sw or "edge_ns" not in sw):
        raise ValueError(f"max_mV needs the loop {cp['from']!r} to give current_A and edge_ns: the current its "
                         f"switch turns off and how fast it falls")
    return ends[0], ends[1], sw


def _ends(lp, cfg):
    margin, mesh = lp.get("margin", cfg.get("margin")), lp.get("mesh", cfg.get("mesh"))
    return (lp["port"], lp["path"], None if margin is None else float(margin), None if mesh is None else float(mesh))


def prepare(b, cp, cfg, copper=None):
    """Read one [[coupling]] table `cp` of the sidecar file `cfg` and build the model of its two loops.
    Returns (result so far, Model or None)."""
    tables = cfg.get("loop", [])
    res = {"name": cp.get("name") or f"{cp.get('from')} into {cp.get('to')}", "from": cp.get("from"),
           "to": cp.get("to"), "max_nH": cp.get("max_nH"), "max_mV": cp.get("max_mV"),
           "widen": bool(cp.get("margin_check", cfg.get("margin_check", True)))}
    try:
        first, second, sw = inputs(cp, tables)
    except ValueError as e:
        res.update(status="error", detail=str(e))
        return res, None
    freq = float(cp.get("freq", first.get("freq", cfg.get("freq", 1e7))))
    res["freq_Hz"] = freq
    if sw:
        res["switching"] = {k: sw[k] for k in ("current_A", "edge_ns") if k in sw}
    try:
        m = loop.build_pair(b, _ends(first, cfg), _ends(second, cfg), freq=freq,
                            margin=float(cfg.get("margin", 4.0)), mesh=float(cfg.get("mesh", 0.5)), copper=copper)
    except KeyError as e:
        res.update(status="error", detail=f"a loop it names needs a {e.args[0]!r} entry")
        return res, None
    except loop.LoopError as e:
        res.update(status="open", detail=str(e))
        return res, None
    res.update(filaments=m.filaments, nets=m.nets, mesh_mm=m.mesh, notes=m.notes)
    return res, m


def coupled(res, z):
    """Finish a result from the 2 x 2 impedance matrix `z` (ohms, complex) between the two loops' ports,
    the aggressor's first. The units fall out whole: nH x A / ns = V."""
    w = 2 * math.pi * res["freq_Hz"]
    z12 = (z[0, 1] + z[1, 0]) / 2                     # the two agree, as the copper is reciprocal
    m_nh, r12 = abs(z12.imag) / w * 1e9, abs(z12.real)
    l1, l2 = float(z[0, 0].imag / w * 1e9), float(z[1, 1].imag / w * 1e9)
    res.update(M_nH=_sig(m_nh), k=_sig(m_nh / math.sqrt(l1 * l2)) if l1 > 0 and l2 > 0 else None,
               shared_mOhm=_sig(r12 * 1e3), L_from_nH=round(l1, 2), L_to_nH=round(l2, 2))
    apart = abs(z[0, 1] - z[1, 0]) / max(abs(z[0, 1]), abs(z[1, 0]), 1e-30)
    if apart > 0.02:
        res.setdefault("notes", []).append(
            f"the solver's two halves of the coupling differ by {apart:.0%}, though the copper makes them equal: "
            f"their mean is given, and it is no better than that")
    sw = res.get("switching", {})
    if "current_A" in sw:
        i = sw["current_A"]
        sw["shared_mV"] = _sig(r12 * i * 1e3)
        if "edge_ns" in sw:
            sw["edge_mV"] = _sig(m_nh * i / sw["edge_ns"] * 1e3)
            sw["victim_mV"] = _sig(sw["edge_mV"] + sw["shared_mV"])
    over = []
    if res["max_nH"] is not None and res["M_nH"] > float(res["max_nH"]):
        over.append("max_nH")
    if res["max_mV"] is not None and sw.get("victim_mV", 0) > float(res["max_mV"]):
        over.append("max_mV")
    res["over"] = over
    res["status"] = "over" if over else "ok"
    return res


WIDEN_PCT = 10          # a coupling whose M moves by more than this when the boxes are widened is solved wider


def _mutual(z, freq):
    return abs(((z[0, 1] + z[1, 0]) / 2).imag) / (2 * math.pi * freq) * 1e9


def solve(res, m, binary=None, keep=None, widen=None):
    """Solve a prepared coupling and finish its result.

    With `widen`, the two loops are solved again with both boxes further out (`margin_check`), as a
    loop is (see loop.solve): the mutual inductance of loops some way apart comes from the whole of
    each loop's current, the return spread in the pours included, and moves with the boxes more than
    either loop's own inductance does. Where M moves by more than WIDEN_PCT, the wider boxes are used
    and checked in turn, up to loop.WIDENINGS times."""
    from ..solvers import fasthenry
    asked = res.pop("widen", True)       # the sidecar's margin_check
    widen = asked if widen is None else widen
    if m is None:
        return res
    kp = Path(keep) / ("coupling_" + loop.slug(res["name"]) + ".inp") if keep else None
    f = res["freq_Hz"]
    try:
        z = fasthenry.matrix(m.text, f, binary, keep=kp)
    except fasthenry.SolverError as e:                # this coupling fails, not the run
        res.update(status="error", detail=loop._first_line(e), notes=m.notes)
        return res
    if widen and m.inputs:
        first, moved = m.margins, 0.0
        for k in range(loop.WIDENINGS + 1):
            i = m.inputs
            ends = [e[:2] + (loop.wider(g),) + e[3:] for e, g in zip((i["first"], i["second"]), m.margins)]
            try:
                m2 = loop.build_pair(**dict(i, first=ends[0], second=ends[1]))
                z2 = fasthenry.matrix(m2.text, f, binary)
            except (fasthenry.SolverError, loop.LoopError) as e:
                wide = [loop.wider(g) for g in m.margins]
                res["margin_check"] = {"margins_mm": wide, "error": loop._first_line(e)}
                m.notes.append(loop.stopped(m.margins, wide, e, "M and the rest are"))
                moved = 0.0
                break
            a, b = _mutual(z, f), _mutual(z2, f)
            moved = 100 * (b - a) / a if a > 0 else 0.0
            res["margin_check"] = {"margins_mm": list(m2.margins), "M_nH": _sig(b), "moved_pct": round(float(moved), 1)}
            if abs(moved) <= WIDEN_PCT or k == loop.WIDENINGS:
                break
            vars(m).update(vars(m2))
            z = z2
        if m.margins != first:
            m.notes.append(f"M moved by more than {WIDEN_PCT} % when the boxes the pours are meshed in were widened, "
                           f"so they were taken out to {m.margins[0]:g} and {m.margins[1]:g} mm round the two loops' "
                           f"pads: set margin = {m.margins[0]:g} on {res['from']!r} and {m.margins[1]:g} on "
                           f"{res['to']!r} to start there")
        if abs(moved) > WIDEN_PCT:
            m.notes.append(f"with the boxes at {res['margin_check']['margins_mm'][0]:g} and "
                           f"{res['margin_check']['margins_mm'][1]:g} mm M still moves {moved:+.0f} %: set larger "
                           f"margins on both loops")
        res.update(filaments=m.filaments, mesh_mm=m.mesh, notes=m.notes)
        if kp:
            kp.write_text(m.text)
    res["margins_mm"] = list(m.margins)
    return coupled(res, z)


def limited(r):
    return any(r.get(k) is not None for k in LIMITS)


def _num(v, fmt="{:g}"):
    return "–" if v is None else fmt.format(float(v))


HEAD = ["Coupling", "From", "To", "M (nH)", "k", "Shared R (mΩ)", "At the victim (mV)", "Limit", "Result"]


def rows(results):
    out = []
    for r in results:
        sw = r.get("switching", {})
        lim = ", ".join(f"{float(r[k]):g} {u}" for k, u in (("max_nH", "nH"), ("max_mV", "mV"))
                        if r.get(k) is not None) or "–"
        cells = [r["name"], str(r.get("from")), str(r.get("to")), _num(r.get("M_nH")), _num(r.get("k")),
                 _num(r.get("shared_mOhm")), _num(sw.get("victim_mV")), lim]
        if "M_nH" in r:
            cells.append({"ok": "ok" if limited(r) else "measured", "over": "OVER LIMIT"}[r["status"]])
        else:
            cells.append(f"{r['status'].upper()}: {r['detail']}")
        out.append(cells)
    return out


def table(results):
    return "\n".join(loop._text(HEAD, rows(results)))


def facts(r, m):
    """The rows of a solved coupling's table of facts."""
    sw = r.get("switching", {})
    out = [["From (the loop whose current switches)", f"{r['from']}: port `{m.pads[0][0].ref}`"],
           ["To (the loop that picks it up)", f"{r['to']}: port `{m.pads[m.ports[1]][0].ref}`"],
           ["Nets", ", ".join(f"`{x}`" for x in m.nets)],
           ["Solved at", f"{r['freq_Hz'] / 1e6:g} MHz"],
           ["Mutual inductance M", f"{r['M_nH']:g} nH"
            + (f" (limit {float(r['max_nH']):g} nH)" if r.get("max_nH") is not None else "")],
           ["Coupling factor k = M / √(L₁ L₂)", f"{r['k']:g}" if r.get("k") is not None else "–"],
           ["Each loop in this model", f"{r['L_from_nH']:.1f} nH and {r['L_to_nH']:.1f} nH, each closed through its "
                                       f"port's part"],
           ["Resistance of the copper they share", f"{r['shared_mOhm']:g} mΩ"]]
    if "current_A" in sw:
        out.append(["Current the aggressor's switch turns off", f"{sw['current_A']:g} A"])
        if "edge_mV" in sw:
            out += [["Time it takes to fall", f"{sw['edge_ns']:g} ns"],
                    ["M × dI/dt across the victim's port", f"{sw['edge_mV']:g} mV"]]
        out.append(["I × shared R", f"{sw['shared_mV']:g} mV"])
        if "victim_mV" in sw:
            out.append(["At the victim's port, the two added", f"{sw['victim_mV']:g} mV"
                        + (f" (limit {float(r['max_mV']):g} mV)" if r.get("max_mV") is not None else "")])
    out.append(["Model", f"{m.filaments} filaments, pours meshed on a {m.mesh:g} mm grid in each loop's box"])
    return out


def since(prev, results):
    """What moved since the record `prev`: per coupling its earlier M and result. None without a record."""
    if not prev or "loops" not in prev:
        return None
    old = {c.get("name"): c for c in prev.get("couplings", [])}
    out = []
    for r in results:
        o = old.pop(r["name"], None)
        if o is None:
            out.append({"name": r["name"], "change": "new"})
            continue
        was = o.get("M_nH")
        moved = r["status"] != o.get("status") or ("M_nH" in r) != (was is not None) or (
            "M_nH" in r and abs(r["M_nH"] - was) > max(0.01, 0.02 * abs(was)))
        out.append({"name": r["name"], "change": "moved" if moved else "same", "was_M_nH": was,
                    "was_status": o.get("status")})
    return {"couplings": out, "couplings_removed": sorted(n for n in old if n)}


def since_lines(s, results):
    """The couplings' part of `since` as lines of text (no heading)."""
    if s is None or "couplings" not in s:
        return []
    now = {r["name"]: r for r in results}
    out = []
    for row in s["couplings"]:
        r = now[row["name"]]
        if row["change"] == "new":
            out.append(f"coupling {row['name']}: new, not in that record")
        elif row["change"] == "moved":
            parts = []
            if "M_nH" in r and row["was_M_nH"] is not None and r["M_nH"] != row["was_M_nH"]:
                parts.append(f"M {r['M_nH']:g} nH, was {row['was_M_nH']:g}")
            if r["status"] != row["was_status"]:
                parts.append(f"now {WORDS.get(r['status'], r['status'])}, was "
                             f"{WORDS.get(row['was_status'], row['was_status'])}")
            out.append(f"coupling {row['name']}: " + "; ".join(parts))
    out += [f"coupling {name}: in that record, not in the sidecar file now" for name in s["couplings_removed"]]
    return out
