"""kicad-physics: physics checks on a KiCad board, read straight from the .kicad_pcb.

    kicad-physics selftest board.kicad_pcb     does the reader see every net as one piece of copper?
    kicad-physics loops board.kicad_pcb        loop inductance of the loops named in board.physics.toml,
                                               and the coupling between two of them
    kicad-physics rails board.kicad_pcb        DC drop, heat, current density and via current of its rails
    kicad-physics thermal board.kicad_pcb      how hot the board and its parts get, for each case of heat
    kicad-physics returns board.kicad_pcb      where a track's return current cannot follow it in the plane
    kicad-physics impedance board.kicad_pcb    what the routed tracks of a line come to, against its target
    kicad-physics clearance board.kicad_pcb    is the copper far enough apart for the voltage between it?
    kicad-physics keepout board.kicad_pcb      is an area that must stay clear of copper clear on every layer?
    kicad-physics all board.kicad_pcb          the self-test, then every check the sidecar file defines
    kicad-physics status board.kicad_pcb       are the study records there, passing, and made from this board?
    kicad-physics guide                        how to run a study, for a person or an agent
    kicad-physics fasthenry                    build the FastHenry solver the loop check uses

Each check prints a Markdown table and writes a study record (report, plots, numbers, inputs) into
<board>.physics/<check>/ beside the board, or under --out DIR. Where a record is already there, the check
also says what has changed since it.

Exit code 0: every check passed. 1: a check failed (a net is split; a loop, a coupling, a rail, a heat case
or a line is open, in error or over a limit; more return-path findings than allowed; copper too close for its
voltage; copper in a keep-out), or for status, a record is missing, failing or out of date. 2: the board, the sidecar file or a
solver couldn't be used.
"""
import argparse
import json
import sys
import tomllib
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import __version__, board as kboard, report
from .checks import clearance, coupling, impedance, keepout, loop, rail, returns, selftest, sense, thermal
from .geometry import Copper
from .solvers import fasthenry, peec

PROG = "kicad-physics"


class UsageError(Exception):
    pass


def sidecar(bpath, explicit=None, needed=True):
    """The board's sidecar file: -c FILE, else <board>.physics.toml, else the older <board>.loops.toml."""
    if explicit:
        p = Path(explicit)
        if not p.is_file():
            raise UsageError(f"no sidecar file at {p}")
        return p
    new, old = bpath.with_suffix(".physics.toml"), bpath.with_suffix(".loops.toml")
    if new.is_file():
        return new
    if old.is_file():
        print(f"note: reading {old.name}; rename it to {new.name} (the old name stops working after 0.2)",
              file=sys.stderr)
        return old
    if needed:
        raise UsageError(f"no sidecar file at {new}. See the README for its format")
    return None


class Run:
    """What every check of one command shares: the board, its copper, the sidecar file and where records go."""

    def __init__(self, a, argv, need_sidecar):
        self.a = a
        self.bpath = Path(a.board)
        if not self.bpath.is_file():
            raise UsageError(f"no board at {self.bpath}")
        try:
            self.board = kboard.load(self.bpath)
        except ValueError as e:
            raise UsageError(str(e)) from None
        self.copper = Copper(self.board)
        self.cpath = sidecar(self.bpath, a.config, needed=need_sidecar)
        self.cfg = tomllib.loads(self.cpath.read_text(encoding="utf-8")) if self.cpath else {}
        self.prov = report.provenance(self.board, self.cpath, " ".join([PROG, *argv]))

    def folder(self, check, part=False):
        """Where this check's record goes, or None for no record. A run narrowed to some of the loops or
        rails (`part`) leaves the board's own record alone, so that record always covers them all; with
        --out it is written, into that folder."""
        if self.a.no_record:
            return None
        if part and not self.a.out:
            print(f"note: {check}: only part of the list was run, so the study record is left as it is "
                  f"(--out DIR writes this part somewhere else)", file=sys.stderr)
            return None
        return report.record_folder(self.bpath, check, self.a.out)

    def previous(self, check):
        """The record of this check that is already there (also read with --no-record), or None."""
        return report.previous(report.record_folder(self.bpath, check, self.a.out))

    def done(self, summary, pages):
        if self.a.json:
            Path(self.a.json).write_text(json.dumps(summary, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
        for check, page in pages:
            if page:
                print(f"{check}: study record at {page}", file=sys.stderr)


def do_selftest(run):
    cfg = run.cfg.get("selftest", {})
    try:
        res = selftest.run(run.board, run.copper, unrouted=cfg.get("unrouted", []), drc=getattr(run.a, "drc", None))
    except ValueError as e:
        raise UsageError(str(e)) from None
    moved = selftest.since(run.previous("selftest"), res, run.prov["board"]["sha256"])
    if moved is not None:
        res["since"] = moved
    print(selftest.table(res))
    folder = run.folder("selftest")
    page = selftest.write_record(folder, run.board, run.copper, res, run.prov, run.cpath) if folder else None
    return res, page


def do_loops(run):
    """The loops and the couplings between them: both are FastHenry solves, and they share a record."""
    a, b, cfg = run.a, run.board, run.cfg
    loops, pairs = cfg.get("loop", []), cfg.get("coupling", [])
    only = getattr(a, "loop", None)
    if only:
        loops = [l for l in loops if any(t.lower() in str(l.get("name", "")).lower() for t in only)]
        names = {l.get("name", l.get("port")) for l in loops}
        pairs = [c for c in pairs if c.get("from") in names and c.get("to") in names]   # both of its loops
    if not loops:
        raise UsageError(f"{run.cpath} lists no loops" + (" matching --loop" if only else ""))
    binary = fasthenry.find_binary(getattr(a, "fasthenry", None))
    check = getattr(a, "cross_check", False)
    if check and peec.version() is None:
        raise UsageError("--cross-check needs PyPEEC: `pip install pypeec` (the solver alone: "
                         "`pip install --no-deps pypeec scilogger scisave joblib`)")
    if not b.fills:
        print("note: the board has no filled pours saved in it; only tracks and vias are modelled", file=sys.stderr)
    prepared = [loop.prepare(b, lp, cfg, run.copper) for lp in loops]
    coupled = [coupling.prepare(b, cp, cfg, run.copper) for cp in pairs]
    keep = getattr(a, "keep", None)
    with ThreadPoolExecutor(max(1, getattr(a, "jobs", 2))) as ex:      # the solver runs are what take the time
        done = [ex.submit(loop.solve, *rm, binary=binary, keep=keep, widen=rm[0].pop("widen")) for rm in prepared]
        done += [ex.submit(coupling.solve, *rm, binary=binary, keep=keep) for rm in coupled]
        solved = [f.result() for f in done]
        if check:                                     # the same loops again, by the other solver
            voxel = [lp.get("voxel_mm", cfg.get("voxel_mm")) for lp in loops]
            list(ex.map(lambda k: loop.cross_check(b, solved[k], prepared[k][1], run.copper, voxel[k]),
                        range(len(prepared))))
    results, couplings = solved[:len(prepared)], solved[len(prepared):]
    print(loop.table(results))
    if couplings:
        print("\nCoupling between loops:\n\n" + coupling.table(couplings))
    prev = run.previous("loops")
    moved = loop.since(prev, results, run.prov["board"]["sha256"])
    if moved is not None:
        moved.update(coupling.since(prev, couplings))
        if only:
            moved["removed"] = moved["couplings_removed"] = []     # the ones left out of this run are not gone
        print("\n" + "\n".join(loop.since_lines(moved, results, couplings)))
    note = (f"FastHenry (binary SHA-256 `{report.sha256(binary)[:16]}…`; `kicad-physics fasthenry` builds it from "
            f"{fasthenry.REPO} at commit {fasthenry.REV})")
    if check:
        note += f", checked with PyPEEC {peec.version()}"
    folder = run.folder("loops", part=bool(only))
    page = loop.write_record(folder, b, run.copper, run.cpath, prepared, run.prov, note, moved,
                             coupled) if folder else None
    return results, couplings, note, moved, page


def do_rails(run):
    """The rails and the sense taps: both are DC solves of the copper, and they share a record."""
    rails, taps = run.cfg.get("rail", []), run.cfg.get("sense", [])
    only = getattr(run.a, "rail", None)
    if only:
        rails = [r for r in rails if any(t.lower() in str(r.get("name", "")).lower() for t in only)]
        taps = [r for r in taps if any(t.lower() in str(r.get("name", "")).lower() for t in only)]
    if not rails and not taps:
        raise UsageError(f"{run.cpath} lists no rails or sense taps" + (" matching --rail" if only else ""))
    if not run.board.fills:
        print("note: the board has no filled pours saved in it; only tracks and vias are modelled", file=sys.stderr)
    solved = [rail.run(run.board, r, run.cfg, run.copper) for r in rails]
    senses = [sense.run(run.board, r, run.cfg, run.copper) for r in taps]
    results, sensed = [r for r, _ in solved], [r for r, _ in senses]
    if results:
        print(rail.table(results))
    if sensed:
        print(("\n" if results else "") + sense.table(sensed))
    for r in results + sensed:
        for note in r.get("notes", []):
            print(f"note: {r['name']}: {note}", file=sys.stderr)
    moved = rail.since(run.previous("rails"), results, run.prov["board"]["sha256"])
    if moved is not None:
        if only:
            moved["removed"] = []                     # the ones left out of this run are not gone
        print("\n" + "\n".join(rail.since_lines(moved, results)))
    folder = run.folder("rails", part=bool(only))
    page = rail.write_record(folder, run.board, run.copper, run.cpath, solved, run.prov, moved, senses) if folder else None
    return results, sensed, moved, page


def do_thermal(run):
    """The heat cases: how hot the board gets with the parts giving off what each case says."""
    cases = run.cfg.get("heat", [])
    only = getattr(run.a, "case", None)
    if only:
        cases = [c for c in cases if any(t.lower() in str(c.get("name", "")).lower() for t in only)]
    if not cases:
        raise UsageError(f"{run.cpath} lists no heat cases" + (" matching --case" if only else ""))
    if not run.board.fills:
        print("note: the board has no filled pours saved in it; only tracks and vias are modelled", file=sys.stderr)
    cache = {}
    solved = [thermal.run(run.board, c, run.cfg, run.copper, cache) for c in cases]
    results = [r for r, _ in solved]
    print(thermal.table(results))
    for r in results:
        for note in r.get("notes", []):
            print(f"note: {r['name']}: {note}", file=sys.stderr)
    moved = thermal.since(run.previous("thermal"), results, run.prov["board"]["sha256"])
    if moved is not None:
        if only:
            moved["removed"] = []                     # the ones left out of this run are not gone
        print("\n" + "\n".join(thermal.since_lines(moved, results)))
    folder = run.folder("thermal", part=bool(only))
    page = thermal.write_record(folder, run.board, run.copper, run.cpath, solved, run.prov, moved) if folder else None
    return results, moved, page


def do_returns(run):
    res, draw = returns.run(run.board, run.copper, run.cfg)
    moved = returns.since(run.previous("returns"), res, run.prov["board"]["sha256"]) if res["status"] != "error" else None
    print(returns.table(res))
    for note in res.get("notes", []):
        print(f"note: {note}", file=sys.stderr)
    if moved is not None:
        print("\n" + "\n".join(returns.since_lines(moved)))
    folder = run.folder("returns")
    page = returns.write_record(folder, run.board, res, draw, run.prov, run.cpath, moved) if folder else None
    return res, moved, page


def do_impedance(run):
    """The controlled-impedance lines: what their tracks come to as routed."""
    only = getattr(run.a, "line", None)
    solved = impedance.run(run.board, run.copper, run.cfg, only)
    if not solved:
        raise UsageError(f"{run.cpath} lists no lines" + (" matching --line" if only else ""))
    results = [r for r, _ in solved]
    print(impedance.table(results))
    for note in dict.fromkeys(n for r in results for n in r.get("notes", [])):
        print(f"note: {note}", file=sys.stderr)
    moved = impedance.since(run.previous("impedance"), results, run.prov["board"]["sha256"])
    if moved is not None:
        if only:
            moved["removed"] = []                     # the ones left out of this run are not gone
        print("\n" + "\n".join(impedance.since_lines(moved, results)))
    folder = run.folder("impedance", part=bool(only))
    page = impedance.write_record(folder, run.board, run.cpath, solved, run.prov, moved) if folder else None
    return results, moved, page


def do_clearance(run):
    res = clearance.run(run.board, run.copper, run.cfg)
    moved = clearance.since(run.previous("clearance"), res, run.prov["board"]["sha256"]) if res["status"] != "error" else None
    print(clearance.table(res))
    for note in res.get("notes", []):
        print(f"note: {note}", file=sys.stderr)
    if moved is not None:
        print("\n" + "\n".join(clearance.since_lines(moved)))
    folder = run.folder("clearance")
    page = clearance.write_record(folder, run.board, run.copper, res, run.prov, run.cpath, moved) if folder else None
    if page:
        print(f"clearance: KiCad rules at {page.parent / 'clearance.kicad_dru'}", file=sys.stderr)
    return res, moved, page


def do_keepout(run):
    solved = keepout.run(run.board, run.copper, run.cfg)
    if not solved:
        raise UsageError(f"{run.cpath} lists no keep-outs")
    results = [r for r, _ in solved]
    print(keepout.table(results))
    for note in dict.fromkeys(n for r in results for n in r.get("notes", [])):
        print(f"note: {note}", file=sys.stderr)
    moved = keepout.since(run.previous("keepout"), results, run.prov["board"]["sha256"])
    if moved is not None:
        print("\n" + "\n".join(keepout.since_lines(moved, results)))
    folder = run.folder("keepout")
    page = keepout.write_record(folder, run.board, run.copper, solved, run.prov, run.cpath, moved) if folder else None
    return results, moved, page


def cmd_selftest(a, argv):
    run = Run(a, argv, need_sidecar=False)
    res, page = do_selftest(run)
    run.done(dict(run.prov, check="selftest", status=res["status"], selftest=res), [("selftest", page)])
    return 0 if res["status"] == "ok" else 1


def cmd_loops(a, argv):
    run = Run(a, argv, need_sidecar=True)
    results, couplings, note, moved, page = do_loops(run)
    ok = all(r["status"] == "ok" for r in results + couplings)
    summary = dict(run.prov, check="loops", solver=note, status="ok" if ok else "fail", loops=results)
    if couplings:
        summary["couplings"] = couplings
    if moved is not None:
        summary["loops_since"] = moved
    run.done(summary, [("loops", page)])
    return 0 if ok else 1


def cmd_rails(a, argv):
    run = Run(a, argv, need_sidecar=True)
    results, sensed, moved, page = do_rails(run)
    ok = all(r["status"] == "ok" for r in results + sensed)
    summary = dict(run.prov, check="rails", solver=rail.SOLVER, status="ok" if ok else "fail", rails=results)
    if sensed:
        summary["senses"] = sensed
    if moved is not None:
        summary["rails_since"] = moved
    run.done(summary, [("rails", page)])
    return 0 if ok else 1


def cmd_thermal(a, argv):
    run = Run(a, argv, need_sidecar=True)
    results, moved, page = do_thermal(run)
    ok = all(r["status"] == "ok" for r in results)
    summary = dict(run.prov, check="thermal", solver=thermal.SOLVER, status="ok" if ok else "fail", heat=results)
    if moved is not None:
        summary["heat_since"] = moved
    run.done(summary, [("thermal", page)])
    return 0 if ok else 1


def cmd_returns(a, argv):
    run = Run(a, argv, need_sidecar=False)
    res, moved, page = do_returns(run)
    ok = res["status"] == "ok"
    summary = dict(run.prov, check="returns", status="ok" if ok else "fail", returns=res)
    if moved is not None:
        summary["returns_since"] = moved
    run.done(summary, [("returns", page)])
    return 0 if ok else 1


def cmd_impedance(a, argv):
    run = Run(a, argv, need_sidecar=True)
    results, moved, page = do_impedance(run)
    ok = all(r["status"] == "ok" for r in results)
    summary = dict(run.prov, check="impedance", solver=impedance.SOLVER, status="ok" if ok else "fail",
                   impedance=results)
    if moved is not None:
        summary["impedance_since"] = moved
    run.done(summary, [("impedance", page)])
    return 0 if ok else 1


def cmd_clearance(a, argv):
    run = Run(a, argv, need_sidecar=True)
    res, moved, page = do_clearance(run)
    ok = res["status"] == "ok"
    summary = dict(run.prov, check="clearance", status="ok" if ok else "fail", clearance=res)
    if moved is not None:
        summary["clearance_since"] = moved
    run.done(summary, [("clearance", page)])
    return 0 if ok else 1


def cmd_keepout(a, argv):
    run = Run(a, argv, need_sidecar=True)
    results, moved, page = do_keepout(run)
    ok = all(r["status"] == "ok" for r in results)
    summary = dict(run.prov, check="keepout", status="ok" if ok else "fail", keepouts=results)
    if moved is not None:
        summary["keepouts_since"] = moved
    run.done(summary, [("keepout", page)])
    return 0 if ok else 1


def cmd_all(a, argv):
    run = Run(a, argv, need_sidecar=False)
    res, page = do_selftest(run)
    summary = dict(run.prov, check="all", selftest=res)
    ok = res["status"] == "ok"
    pages = [("selftest", page)]
    if run.cfg.get("loop"):
        print()
        results, couplings, note, moved, page = do_loops(run)
        summary.update(solver=note, loops=results)
        if couplings:
            summary["couplings"] = couplings
        if moved is not None:
            summary["loops_since"] = moved
        ok = ok and all(r["status"] == "ok" for r in results + couplings)
        pages.append(("loops", page))
    else:
        print("note: no [[loop]] tables in the sidecar file, so the loop check has nothing to do", file=sys.stderr)
    if run.cfg.get("rail") or run.cfg.get("sense"):
        print()
        results, sensed, moved, page = do_rails(run)
        summary["rails"] = results
        if sensed:
            summary["senses"] = sensed
        if moved is not None:
            summary["rails_since"] = moved
        ok = ok and all(r["status"] == "ok" for r in results + sensed)
        pages.append(("rails", page))
    else:
        print("note: no [[rail]] or [[sense]] tables in the sidecar file, so the rail check has nothing to do",
              file=sys.stderr)
    if run.cfg.get("heat"):
        print()
        results, moved, page = do_thermal(run)
        summary["heat"] = results
        if moved is not None:
            summary["heat_since"] = moved
        ok = ok and all(r["status"] == "ok" for r in results)
        pages.append(("thermal", page))
    else:
        print("note: no [[heat]] tables in the sidecar file, so the thermal check has nothing to do", file=sys.stderr)
    if "returns" in run.cfg:
        print()
        res, moved, page = do_returns(run)
        summary["returns"] = res
        if moved is not None:
            summary["returns_since"] = moved
        ok = ok and res["status"] == "ok"
        pages.append(("returns", page))
    else:
        print("note: no [returns] table in the sidecar file, so the return paths are not screened", file=sys.stderr)
    if run.cfg.get("line"):
        print()
        results, moved, page = do_impedance(run)
        summary["impedance"] = results
        if moved is not None:
            summary["impedance_since"] = moved
        ok = ok and all(r["status"] == "ok" for r in results)
        pages.append(("impedance", page))
    else:
        print("note: no [[line]] tables in the sidecar file, so the impedance check has nothing to do", file=sys.stderr)
    if "clearance" in run.cfg:
        print()
        res, moved, page = do_clearance(run)
        summary["clearance"] = res
        if moved is not None:
            summary["clearance_since"] = moved
        ok = ok and res["status"] == "ok"
        pages.append(("clearance", page))
    else:
        print("note: no [clearance] table in the sidecar file, so clearances are not measured", file=sys.stderr)
    if run.cfg.get("keepout"):
        print()
        results, moved, page = do_keepout(run)
        summary["keepouts"] = results
        if moved is not None:
            summary["keepouts_since"] = moved
        ok = ok and all(r["status"] == "ok" for r in results)
        pages.append(("keepout", page))
    else:
        print("note: no [[keepout]] tables in the sidecar file, so no keep-out is checked", file=sys.stderr)
    summary["status"] = "ok" if ok else "fail"
    run.done(summary, pages)
    return 0 if ok else 1


def cmd_status(a, argv):
    """Are the study records there, passing, and made from the board and sidecar file as they are now?
    Reads only the records and two checksums, so it is quick on any board."""
    bpath = Path(a.board)
    if not bpath.is_file():
        raise UsageError(f"no board at {bpath}")
    cpath = sidecar(bpath, a.config, needed=False)
    cfg = tomllib.loads(cpath.read_text(encoding="utf-8")) if cpath else {}
    bsha, csha = report.sha256(bpath), report.sha256(cpath) if cpath else None
    rows, ok, out = [], True, {}
    checks = ["selftest"] + [name for name, tables in (("loops", ("loop",)), ("rails", ("rail", "sense")),
                                                       ("thermal", ("heat",))) if any(cfg.get(t) for t in tables)]
    if "returns" in cfg:
        checks.append("returns")
    if cfg.get("line"):
        checks.append("impedance")
    if "clearance" in cfg:
        checks.append("clearance")
    if cfg.get("keepout"):
        checks.append("keepout")
    for check in checks:
        prev = report.previous(report.record_folder(bpath, check, a.out))
        if prev is None:
            rows.append(f"| {check} | – | – | NO RECORD |")
            out[check] = {"record": None}
            ok = False
            continue
        stale = []
        if (prev.get("board") or {}).get("sha256") != bsha:
            stale.append("the board file has changed")
        if (prev.get("sidecar") or {}).get("sha256") != csha:
            stale.append("the sidecar file has changed")
        passed = prev.get("status") == "ok"
        ok = ok and passed and not stale
        rows.append(f"| {check} | {report.when(prev.get('generated'))} | {'ok' if passed else 'FAIL'} | "
                    f"{'STALE: ' + ' and '.join(stale) if stale else 'current'} |")
        out[check] = {"record": prev.get("generated"), "status": prev.get("status"), "stale": stale}
    print("\n".join(["| Check | Recorded | Result | Record |", "|---|---|---|---|", *rows]))
    if any(o.get("record") is None or o.get("stale") for o in out.values()):
        print(f"\nRun `{PROG} all {a.board}` to bring the records up to date.")
    if a.json:
        Path(a.json).write_text(json.dumps({"schema": report.SCHEMA, "check": "status", "status": "ok" if ok else
                                            "fail", "records": out}, indent=1) + "\n", encoding="utf-8")
    return 0 if ok else 1


def cmd_guide(a, argv):
    from importlib import resources
    print(resources.files("kicad_physics").joinpath("guide.md").read_text(encoding="utf-8"), end="")
    return 0


def cmd_fasthenry(a, argv):
    print(f"installed {fasthenry.build(a.dir)}")
    return 0


def parser():
    ap = argparse.ArgumentParser(prog=PROG, description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--version", action="version", version=__version__)
    sub = ap.add_subparsers(dest="command", metavar="COMMAND", required=True)

    def check(name, help_, description, func):
        p = sub.add_parser(name, help=help_, description=description)
        p.add_argument("board", help="the .kicad_pcb (pours filled and saved)")
        p.add_argument("-c", "--config", help="sidecar file (default: <board>.physics.toml beside the board)")
        p.add_argument("--out", metavar="DIR", help="put study records under DIR (default: <board>.physics beside "
                                                    "the board)")
        p.add_argument("--no-record", action="store_true", help="print the result only; write no study record")
        p.add_argument("--json", metavar="FILE", help="also write the result to FILE")
        p.set_defaults(func=func)
        return p

    def loop_options(p):
        p.add_argument("--loop", action="append", help="only loops whose name contains this text (repeatable)")
        p.add_argument("--keep", metavar="DIR", help="keep each loop's FastHenry input in DIR")
        p.add_argument("--fasthenry", help="path to the fasthenry binary (or set FASTHENRY, or put it on PATH)")
        p.add_argument("--jobs", type=int, default=2, help="loops solved at once (default 2)")
        p.add_argument("--cross-check", action="store_true",
                       help="solve each loop again with PyPEEC, on voxels of the copper, and say how far apart the "
                            "two solvers are (needs `pip install pypeec`)")

    def rail_option(p):
        p.add_argument("--rail", action="append", help="only rails whose name contains this text (repeatable)")

    def case_option(p):
        p.add_argument("--case", action="append", help="only heat cases whose name contains this text (repeatable)")

    def line_option(p):
        p.add_argument("--line", action="append", help="only lines whose name contains this text (repeatable)")

    def drc_option(p):
        p.add_argument("--drc", metavar="FILE", help="KiCad's DRC report of this board (kicad-cli pcb drc --format "
                                                     "json): nets it lists as unconnected are unrouted, not "
                                                     "reader gaps")

    drc_option(check("selftest", "does the reader see every net as one piece of copper?",
                     "Check the reader against the board: on a routed board every net's pads are joined by copper. "
                     "A net the reader sees in pieces is unrouted, or the reader has missed copper.", cmd_selftest))
    loop_options(check("loops", "loop inductance of the switching loops, solved with FastHenry",
                       "Loop inductance of each loop in the sidecar file's [[loop]] tables, and the coupling "
                       "between the two loops of each [[coupling]] table.", cmd_loops))
    rail_option(check("rails", "DC drop, heat, current density and via current of the rails",
                      "Solve each rail in the sidecar file's [[rail]] tables at DC: the drop at each load, the "
                      "resistance, the heat in the copper, the current density and the current in each via.",
                      cmd_rails))
    case_option(check("thermal", "how hot the board and its parts get, for each case of heat",
                      "Solve each case in the sidecar file's [[heat]] tables in steady state: the temperature of "
                      "the copper with the parts giving off the watts the case says, the hottest point, and each "
                      "part's pads.", cmd_thermal))
    check("returns", "where a track's return current cannot follow it in the plane",
          "Screen the copper for return paths: tracks that cross a split or a gap in the plane next to them, run "
          "off its edge, or change layer far from a via that lets the return change plane too. Needs no sidecar "
          "file; a [returns] table in it sets what counts as a plane, which nets to screen and the limit.",
          cmd_returns)
    line_option(check("impedance", "what the routed tracks of a line come to, against its target",
                      "Solve each line in the sidecar file's [[line]] tables: the impedance of its tracks as "
                      "routed, from their width, the planes and pours round them and the board's own stack-up, "
                      "and how much of the line's length is off its target.", cmd_impedance))
    check("clearance", "is the copper far enough apart for the voltage between it?",
          "Measure the gap between every net that has a voltage in the sidecar file's [clearance] table and the "
          "copper near it, hold each against IPC-2221B's spacing for that voltage, and write the same demands as "
          "KiCad custom rules.", cmd_clearance)
    check("keepout", "is an area that must stay clear of copper clear on every layer?",
          "For each [[keepout]] table in the sidecar file (a margin round a part, a box, or a rule area named in "
          "the board): list the copper that lies inside it, layer by layer.", cmd_keepout)
    p = check("all", "the self-test, then every check the sidecar file defines",
              "Run the self-test, then each check that has tables in the sidecar file.", cmd_all)
    drc_option(p)
    loop_options(p)
    rail_option(p)
    case_option(p)
    line_option(p)

    p = sub.add_parser("status", help="are the study records there, passing, and made from this board?",
                       description="Look at the study records of a board without running anything: is there one "
                                   "for each check, did it pass, and was it made from the board file and the "
                                   "sidecar file as they are now?")
    p.add_argument("board", help="the .kicad_pcb")
    p.add_argument("-c", "--config", help="sidecar file (default: <board>.physics.toml beside the board)")
    p.add_argument("--out", metavar="DIR", help="where the records are, if not <board>.physics beside the board")
    p.add_argument("--json", metavar="FILE", help="also write the answer to FILE")
    p.set_defaults(func=cmd_status)

    p = sub.add_parser("guide", help="how to run a study, for a person or an agent",
                       description="Print the guide to running a study: the order of work, what to check before "
                                   "trusting a number, how to read summary.json and what to commit.")
    p.set_defaults(func=cmd_guide)

    p = sub.add_parser("fasthenry", help="build the FastHenry solver from source at a pinned commit",
                       description="Clone FastHenry at a pinned commit, build it and install the binary. Needs git, "
                                   "make and a C compiler; takes about 20 seconds. FastHenry is a separate program "
                                   "under its own terms and is never shipped with kicad-physics: read the note on "
                                   "its licence in the README before you rely on it.")
    p.add_argument("dir", nargs="?", help=f"where the binary goes (default {fasthenry.DEFAULT_DIR}, which the loop "
                                          "check also searches)")
    p.set_defaults(func=cmd_fasthenry)
    return ap


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    a = parser().parse_args(argv)
    try:
        return a.func(a, argv)
    except (UsageError, FileNotFoundError, tomllib.TOMLDecodeError, fasthenry.SolverError) as e:
        print(f"{PROG}: {e}", file=sys.stderr)
        return 2


def legacy_loops_main(argv=None):
    """The 0.1 command, kicad-loop-inductance BOARD ...: kept for one release."""
    print("note: kicad-loop-inductance is now `kicad-physics loops`; the old command goes away after 0.2",
          file=sys.stderr)
    return main(["loops", *(sys.argv[1:] if argv is None else argv)])


def legacy_fasthenry_main(argv=None):
    """The 0.1 command, kicad-loop-inductance-fasthenry [DIR]: kept for one release."""
    print("note: kicad-loop-inductance-fasthenry is now `kicad-physics fasthenry`; the old command goes away "
          "after 0.2", file=sys.stderr)
    return main(["fasthenry", *(sys.argv[1:] if argv is None else argv)])


if __name__ == "__main__":
    sys.exit(main())
