"""kicad-physics: physics checks on a KiCad board, read straight from the .kicad_pcb.

    kicad-physics selftest board.kicad_pcb     does the reader see every net as one piece of copper?
    kicad-physics loops board.kicad_pcb        loop inductance of the loops named in board.physics.toml
    kicad-physics all board.kicad_pcb          the self-test, then every check the sidecar file defines
    kicad-physics fasthenry                    build the FastHenry solver the loop check uses

Each check prints a Markdown table and writes a study record (report, plots, numbers, inputs) into
<board>.physics/<check>/ beside the board, or under --out DIR.

Exit code 0: every check passed. 1: a check failed (a net is split, a loop is open or over its limit).
2: the board, the sidecar file or a solver couldn't be used.
"""
import argparse
import json
import sys
import tomllib
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import __version__, board as kboard, report
from .checks import loop, selftest
from .geometry import Copper
from .solvers import fasthenry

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

    def folder(self, check):
        return None if self.a.no_record else report.record_folder(self.bpath, check, self.a.out)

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
    print(selftest.table(res))
    folder = run.folder("selftest")
    page = selftest.write_record(folder, run.board, run.copper, res, run.prov, run.cpath) if folder else None
    return res, page


def do_loops(run):
    a, b, cfg = run.a, run.board, run.cfg
    loops = cfg.get("loop", [])
    only = getattr(a, "loop", None)
    if only:
        loops = [l for l in loops if any(t.lower() in l.get("name", "").lower() for t in only)]
    if not loops:
        raise UsageError(f"{run.cpath} lists no loops" + (" matching --loop" if only else ""))
    binary = fasthenry.find_binary(getattr(a, "fasthenry", None))
    if not b.fills:
        print("note: the board has no filled pours saved in it; only tracks and vias are modelled", file=sys.stderr)
    prepared = [loop.prepare(b, lp, cfg, run.copper) for lp in loops]
    keep = getattr(a, "keep", None)
    with ThreadPoolExecutor(max(1, getattr(a, "jobs", 2))) as ex:      # the solver runs are what take the time
        results = list(ex.map(lambda rm: loop.solve(*rm, binary=binary, keep=keep), prepared))
    print(loop.table(results))
    note = (f"FastHenry (binary SHA-256 `{report.sha256(binary)[:16]}…`; `kicad-physics fasthenry` builds it from "
            f"{fasthenry.REPO} at commit {fasthenry.REV})")
    folder = run.folder("loops")
    page = loop.write_record(folder, b, run.copper, run.cpath, prepared, run.prov, note) if folder else None
    return results, note, page


def cmd_selftest(a, argv):
    run = Run(a, argv, need_sidecar=False)
    res, page = do_selftest(run)
    run.done(dict(run.prov, check="selftest", status=res["status"], selftest=res), [("selftest", page)])
    return 0 if res["status"] == "ok" else 1


def cmd_loops(a, argv):
    run = Run(a, argv, need_sidecar=True)
    results, note, page = do_loops(run)
    ok = all(r["status"] == "ok" for r in results)
    run.done(dict(run.prov, check="loops", solver=note, status="ok" if ok else "fail", loops=results),
             [("loops", page)])
    return 0 if ok else 1


def cmd_all(a, argv):
    run = Run(a, argv, need_sidecar=False)
    res, page = do_selftest(run)
    summary = dict(run.prov, check="all", selftest=res)
    ok = res["status"] == "ok"
    pages = [("selftest", page)]
    if run.cfg.get("loop"):
        print()
        results, note, page = do_loops(run)
        summary.update(solver=note, loops=results)
        ok = ok and all(r["status"] == "ok" for r in results)
        pages.append(("loops", page))
    else:
        print("note: no [[loop]] tables in the sidecar file, so the loop check has nothing to do", file=sys.stderr)
    summary["status"] = "ok" if ok else "fail"
    run.done(summary, pages)
    return 0 if ok else 1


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

    def drc_option(p):
        p.add_argument("--drc", metavar="FILE", help="KiCad's DRC report of this board (kicad-cli pcb drc --format "
                                                     "json): nets it lists as unconnected are unrouted, not "
                                                     "reader gaps")

    drc_option(check("selftest", "does the reader see every net as one piece of copper?",
                     "Check the reader against the board: on a routed board every net's pads are joined by copper. "
                     "A net the reader sees in pieces is unrouted, or the reader has missed copper.", cmd_selftest))
    loop_options(check("loops", "loop inductance of the switching loops, solved with FastHenry",
                       "Loop inductance of each loop in the sidecar file's [[loop]] tables.", cmd_loops))
    p = check("all", "the self-test, then every check the sidecar file defines",
              "Run the self-test, then each check that has tables in the sidecar file.", cmd_all)
    drc_option(p)
    loop_options(p)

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
