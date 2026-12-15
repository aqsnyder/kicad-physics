"""Self-test: does the reader see every net as one piece of copper?

On a fully routed board, each net's pads are joined by copper. If the reader sees a net in pieces, it is
either really unrouted or the reader has missed some copper, and every other check would be wrong on
that net. KiCad knows which: give its DRC report and the unrouted nets are told apart from reader gaps.
"""
import json
import re
from pathlib import Path

from ..board import Pad
from ..geometry import Copper


def _key(name):
    """Sort R2.1 before R10.1."""
    return [int(t) if t.isdigit() else t for t in re.split(r"(\d+)", name)]


def kicad_unrouted(board, drc_path):
    """The nets KiCad's DRC report (kicad-cli pcb drc --format json) lists unconnected items on."""
    try:
        drc = json.loads(Path(drc_path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise ValueError(f"can't read the DRC report {drc_path}: {e}") from None
    if "unconnected_items" not in drc:
        raise ValueError(f"{drc_path} has no unconnected_items list: make it with "
                         f"`kicad-cli pcb drc --format json`")
    by_uuid = board.net_of_uuid()
    nets = set()
    for u in drc["unconnected_items"]:
        for it in u.get("items", []):
            net = by_uuid.get(it.get("uuid", ""))
            if net is None:                           # an item the reader has no uuid for: read its text
                m = re.search(r"\[(.+?)\]", it.get("description", ""))
                net = m.group(1) if m else None
            if net:
                nets.add(net)
    return nets


def run(board, copper=None, unrouted=(), drc=None):
    """Returns the result as a dict. status is ok when every net is in one piece, or split only where
    `unrouted` (net names) or KiCad's DRC report `drc` says the board is unrouted."""
    copper = copper or Copper(board)
    known = set(unrouted)
    kicad = kicad_unrouted(board, drc) if drc else None
    split, checked, stray = [], 0, 0
    for net in copper.nets():
        islands = copper.islands(net)
        groups = [sorted((f"{p.ref}.{p.name}" for p in isl if isinstance(p, Pad)), key=_key) for isl in islands]
        groups = sorted((g for g in groups if g), key=lambda g: (-len(g), _key(g[0])))
        stray += len(islands) - len(groups)
        if sum(map(len, groups)) < 2:
            continue
        checked += 1
        if len(groups) > 1:
            why = "listed" if net in known else "kicad" if kicad is not None and net in kicad else None
            split.append({"net": net, "pads": sum(map(len, groups)), "pieces": groups, "unrouted": why})
    res = {"nets_checked": checked, "split": split, "copper_without_pads": stray, "drc_report": bool(drc),
           "notes": list(board.notes)}
    if kicad is not None:                             # KiCad sees these open, the reader sees them joined
        res["joined_but_open_in_kicad"] = sorted(kicad - {s["net"] for s in split})
    res["status"] = "ok" if all(s["unrouted"] for s in split) else "fail"
    return res


def since(prev, res, board_sha):
    """Which nets are split now and were not in the record `prev` (an earlier summary.json, or None), and
    the other way round. Nets known to be unrouted don't count."""
    if not prev or "selftest" not in prev:
        return None
    was = {s.get("net") for s in prev["selftest"].get("split", []) if not s.get("unrouted")}
    now = {s["net"] for s in res["split"] if not s["unrouted"]}
    return {"record": prev.get("generated"), "board_changed": (prev.get("board") or {}).get("sha256") != board_sha,
            "newly_split": sorted(now - was), "no_longer_split": sorted(was - now)}


def since_lines(s):
    from .. import report
    if s is None:
        return []
    if not s["newly_split"] and not s["no_longer_split"]:
        return [f"The same nets read as one piece as in {report.since_head(s)}."]
    out = [f"Since {report.since_head(s)}:"]
    if s["newly_split"]:
        out.append("- newly split: " + ", ".join(s["newly_split"]))
    if s["no_longer_split"]:
        out.append("- no longer split: " + ", ".join(s["no_longer_split"]))
    return out


def _pieces(groups):
    out = []
    for g in groups[:4]:
        out.append(", ".join(g[:5]) + (f" and {len(g) - 5} more" if len(g) > 5 else ""))
    if len(groups) > 4:
        out.append(f"{len(groups) - 4} more piece(s)")
    return " / ".join(out)


def table(res):
    """The result as Markdown."""
    n, split = res["nets_checked"], res["split"]
    gaps = [s for s in split if not s["unrouted"]]
    lines = [f"Self-test of the reader: {n} nets with two or more pads, {n - len(split)} read as one piece of copper."]
    if split:
        lines += ["", "| Net | Pads | Pieces | Result |", "|---|---|---|---|"]
        for s in split:
            word = {"listed": "unrouted (listed in the sidecar file)", "kicad": "unrouted (KiCad's DRC agrees)",
                    None: "SPLIT"}[s["unrouted"]]
            lines.append(f"| {s['net']} | {s['pads']} | {len(s['pieces'])} | {word}: {_pieces(s['pieces'])} |")
    if gaps and res["drc_report"]:
        lines += ["", f"{len(gaps)} net(s) are joined in KiCad but split in the reader: the reader is missing copper "
                      f"there, and results on those nets can't be trusted. Please report the board as a bug."]
    elif gaps:
        lines += ["", f"{len(gaps)} net(s) are split. If they are unrouted on the board, pass KiCad's DRC report with "
                      f"--drc, or list them under [selftest] unrouted = [...] in the sidecar file. If the board is "
                      f"fully routed, the reader is missing copper there."]
    for net in res.get("joined_but_open_in_kicad", []):
        lines += ["", f"note: KiCad reports {net} as unconnected, but its copper touches. Is the DRC report from "
                      f"this version of the board?"]
    for note in res["notes"]:
        lines += ["", f"note: {note}"]
    if res.get("since"):
        lines += ["", *since_lines(res["since"])]
    return "\n".join(lines)


def write_record(folder, board, copper, res, prov, sidecar=None):
    """Write the study record of a self-test. Returns the path of report.html."""
    from .. import plot, report
    rec = report.Record(folder)
    if sidecar:
        rec.save("inputs/" + Path(sidecar).name, Path(sidecar).read_text(encoding="utf-8"))
    n, split = res["nets_checked"], res["split"]
    gaps = [s for s in split if not s["unrouted"]]
    blocks = [("status", res["status"] == "ok",
               f"Every one of the {n} nets with two or more pads reads as one piece of copper" if not split else
               f"{n - len(split)} of {n} nets read as one piece; {len(split)} are unrouted on the board" if not gaps else
               f"{len(gaps)} of {n} nets read as more than one piece of copper"),
              ("p", "The self-test checks the reader, not the board: every other check works from the copper the "
                    "reader finds, so a net it sees in pieces would give wrong results. Pads, tracks, vias, pours and "
                    "copper drawn as graphics are compared as exact shapes.")]
    if split:
        blocks.append(("table", ["Net", "Pads", "Pieces", "Result", "The pieces"], [
            [s["net"], s["pads"], len(s["pieces"]),
             {"listed": "unrouted (listed in the sidecar file)", "kicad": "unrouted (KiCad's DRC agrees)",
              None: "SPLIT"}[s["unrouted"]], _pieces(s["pieces"])] for s in split]))
    moved = since_lines(res.get("since"))
    if moved:
        blocks.append(("p", moved[0]))
        if len(moved) > 1:
            blocks.append(("list", [line[2:] for line in moved[1:]]))
    if plot.board_copper(board, copper, rec.dir / "copper.png", [s["net"] for s in split]):
        res["plot"] = "copper.png"
        blocks.append(("img", "copper.png", "All the copper the reader found, layer by layer"))
    blocks.append(("table", ["", ""], [
        ["Pads", sum(len(v) for v in board.pads.values())], ["Track segments", len(board.tracks)],
        ["Vias", len(board.vias)], ["Filled pour outlines", sum(f.kind == "zone" for f in board.fills)],
        ["Copper shapes drawn as graphics", sum(f.kind == "graphic" for f in board.fills)],
        ["Pieces of copper with no pad on them", res["copper_without_pads"]],
        ["Compared with KiCad's DRC report", "yes" if res["drc_report"] else "no"]]))
    notes = list(res["notes"]) + [f"KiCad reports `{x}` as unconnected, but its copper touches"
                                   for x in res.get("joined_but_open_in_kicad", [])]
    if notes:
        blocks += [("h", "Reader notes"), ("list", notes)]
    blocks += [("h", "Where this came from"),
               ("table", ["", ""], [list(row) for row in report.provenance_rows(prov)])]
    summary = dict(prov, check="selftest", status=res["status"], selftest=res)
    return rec.write(f"Reader self-test: {board.path.stem}", blocks, summary)
