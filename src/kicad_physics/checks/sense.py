"""Sense taps: what the copper adds to the voltage a current-sense amplifier sees.

A sense resistor sits in a power path, and two thin tracks (the taps) carry the voltage across it to
an amplifier. The amplifier sees the resistor's own drop only if each tap leaves from the resistor's
pad. Where a tap joins the power copper some way off, the drop in the copper between that point and
the pad is measured too, and the current reads high by that much.

Each side of the resistor is one net, and is solved as a rail (rail.py): the current runs from `from`
to the resistor's pad on the first net, and from its other pad to `to` on the second. A tap carries
no current, so the pad it ends on sits at the voltage of the place it joins the power copper, and the
solution gives that voltage directly.
"""
import numpy as np

from ..solvers import dc
from . import rail
from .rail import RailError


def _specs(value):
    return [value] if isinstance(value, str) else list(value)


def _one_net(board, specs, what):
    pads = [p for s in specs for p in rail.parse_pads(board, s)]
    nets = sorted({p.net for p in pads})
    if len(nets) != 1 or not nets[0]:
        raise RailError(f"the pads of `{what}` must be on one net; these are on {', '.join(nets) or 'none'}")
    return pads, nets[0]


def _plan(board, sn):
    """Read a [[sense]] table: (resistor ref, milliohms, amps, [side, side]), a side being a dict with
    the rail table to solve, the tap's pads and label, and which end of the rail the resistor is."""
    for key in ("resistor", "mOhm", "current_A", "from", "to", "taps"):
        if key not in sn:
            raise RailError(f"a sense table needs `{key}`. It takes: resistor = \"R1\", mOhm, current_A, from and "
                            f"to (where the current comes from and goes to), and taps (the two pads the sense "
                            f"lines end on)")
    ref, mohm, amps = str(sn["resistor"]), float(sn["mOhm"]), float(sn["current_A"])
    if mohm <= 0 or amps <= 0:
        raise RailError("`mOhm` and `current_A` must be more than zero")
    own = {name: ps for (r, name), ps in board.pads.items() if r == ref}
    if not own:
        raise RailError(f"no part {ref} on the board")
    _, net_in = _one_net(board, _specs(sn["from"]), "from")
    _, net_out = _one_net(board, _specs(sn["to"]), "to")
    if net_in == net_out:
        raise RailError(f"`from` and `to` are both on {net_in}: they belong on the two sides of {ref}")
    taps = [(s, *_one_net(board, [s], "taps")) for s in _specs(sn["taps"])]
    # a four-terminal resistor has sense pads of its own, on nets of their own: a tap on one of those
    # nets has none of the power copper inside it
    kelvin = [(s, pads, tap_net) for s, pads, tap_net in taps if tap_net not in (net_in, net_out)
              and any(p.net == tap_net for ps in own.values() for p in ps)]
    sides = []
    for net, end in ((net_in, "to"), (net_out, "from")):
        names = sorted(name for name, ps in own.items() if any(p.net == net for p in ps))
        if not names:
            where = ", ".join(sorted({p.net for ps in own.values() for p in ps if p.net}))
            raise RailError(f"{ref} has no pad on {net}, the net of `{'from' if end == 'to' else 'to'}` (its pads "
                            f"are on {where})")
        mine = [(s, pads) for s, pads, tap_net in taps if tap_net == net]
        if not mine and kelvin:
            tap, _, tap_net = kelvin.pop(0)
            sides.append({"net": net, "tap": tap, "own_pad_net": tap_net})
            continue
        if len(mine) != 1:
            raise RailError(f"`taps` needs one pad on each side of {ref}; {len(mine)} of them are on {net}. Where a "
                            f"filter resistor sits in a sense line, name its pad on the power net")
        there = f"{ref}:{','.join(names)}"
        table = {"name": (f"{sn['from'] if isinstance(sn['from'], str) else ', '.join(sn['from'])} to {there}"
                          if end == "to" else
                          f"{there} to {sn['to'] if isinstance(sn['to'], str) else ', '.join(sn['to'])}"),
                 "from": _specs(sn["from"]) if end == "to" else [there],
                 "to": [there] if end == "to" else _specs(sn["to"]), "current_A": amps}
        table.update({k: sn[k] for k in ("mesh", "temp_C", "plating_um", "mesh_check") if k in sn})
        sides.append({"net": net, "resistor_end": end, "table": table, "tap": mine[0][0], "tap_pads": mine[0][1],
                      "resistor_pads": [p for name in names for p in own[name] if p.net == net]})
    return ref, mohm, amps, sides


def run(board, sn, cfg, copper=None):
    """Solve one [[sense]] table. Returns (result, [(side index, Solved)] or None): the sides that were
    solved as rails."""
    res = {"name": sn.get("name") or f"sense at {sn.get('resistor', '?')}"}
    if "max_error_pct" in sn:
        res["max_error_pct"] = float(sn["max_error_pct"])
    try:
        ref, mohm, amps, sides = _plan(board, sn)
    except RailError as e:
        res.update(status="error", detail=str(e))
        return res, None
    ideal = amps * mohm
    res.update(resistor=ref, mOhm=mohm, current_A=amps, ideal_mV=round(ideal, 4), sides=[])
    solved, notes, total = [], [], 0.0
    for side in sides:
        if "own_pad_net" in side:
            res["sides"].append({"net": side["net"], "tap": side["tap"], "error_mV": 0.0, "path_mOhm": None,
                                 "own_pad_net": side["own_pad_net"]})
            notes.append(f"the tap at {side['tap']} is on {side['own_pad_net']}, which {ref} has a sense pad of its "
                         f"own on: none of the power copper on {side['net']} is inside the measurement")
            continue
        r, sv = rail.run(board, side["table"], cfg, copper)
        if sv is None:
            res.update(status=r["status"], detail=f"{side['table']['name']}: {r.get('detail', 'not solved')}")
            return res, None
        n, s = sv.network, sv.solution
        at = [float(s.drop[n.pad_node[(id(p), layer)]]) for p in side["tap_pads"] for layer in p.layers
              if (id(p), layer) in n.pad_node]
        at = [v for v in at if np.isfinite(v)]
        if not at:
            res.update(status="open", detail=f"no copper on {side['net']} from the tap at {side['tap']} to {ref}")
            return res, None
        tap = sum(at) / len(at)                      # volts below this side's supply
        err = 1e3 * ((s.drops[0] - tap) if side["resistor_end"] == "to" else tap)
        if abs(err) <= 1e3 * 3 * amps / dc.TIE:      # no more than the tie that holds a pad at one voltage
            err = 0.0
            notes.append(f"the tap at {side['tap']} leaves from the pad of {ref} itself, so no copper is counted on "
                         f"that side. Where on the pad it leaves is not modelled")
        total += err
        sv.taps = [(side["tap"], p) for p in side["tap_pads"]]
        res["sides"].append({"net": side["net"], "tap": side["tap"], "error_mV": round(err, 4),
                             "path_mOhm": r.get("R_mOhm"), "rail": r})
        notes += [f"{side['net']}: {note}" for note in r.get("notes", [])]
        solved.append((len(res["sides"]) - 1, sv))
    res.update(error_mV=round(total, 4), error_pct=round(100 * total / ideal, 2),
               reads_as_mOhm=round(mohm + total / amps, 4), notes=notes)
    over = []
    if "max_error_pct" in res and abs(res["error_pct"]) > res["max_error_pct"]:
        over.append(f"the copper adds {res['error_pct']:.1f} % to the reading, limit {res['max_error_pct']:g}")
    res.update(over=over, status="over" if over else "ok")
    return res, solved


HEAD = ["Sense", "Resistor", "I (A)", "Its own drop (mV)", "Copper adds (mV)", "Error (%)", "Reads as (mΩ)", "Result"]


def _word(r):
    if r["status"] == "ok":
        return "ok" if "max_error_pct" in r else "measured"
    if r["status"] == "over":
        return "OVER LIMIT: " + "; ".join(r["over"])
    return f"{r['status'].upper()}: {r.get('detail', '')}"


def rows(results):
    def num(r, key, fmt):
        return format(r[key], fmt) if r.get(key) is not None else "–"
    return [[r["name"], f"{r['resistor']}, {r['mOhm']:g} mΩ" if "resistor" in r else "–", num(r, "current_A", "g"),
             num(r, "ideal_mV", ".2f"), num(r, "error_mV", ".3f"), num(r, "error_pct", "+.1f"),
             num(r, "reads_as_mOhm", ".3f"), _word(r)] for r in results]


def table(results):
    return rail.markdown(HEAD, rows(results))
