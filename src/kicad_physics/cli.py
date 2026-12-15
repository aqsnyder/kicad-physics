"""kicad-physics: physics checks on a KiCad board, read straight from the .kicad_pcb.

    kicad-physics loops board.kicad_pcb        loop inductance of the loops named in board.physics.toml
    kicad-physics fasthenry                    build the FastHenry solver the loop check uses

Exit code 0: every check passed. 1: a check failed (a loop is open or over its limit).
2: the board, the sidecar file or a solver couldn't be used.
"""
import argparse
import json
import sys
import tomllib
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import __version__, board as kboard
from .checks import loop
from .solvers import fasthenry

PROG = "kicad-physics"


class UsageError(Exception):
    pass


def sidecar(bpath, explicit=None):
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
    raise UsageError(f"no sidecar file at {new}. See the README for its format")


def load_board(path):
    bpath = Path(path)
    if not bpath.is_file():
        raise UsageError(f"no board at {bpath}")
    try:
        return kboard.load(bpath)
    except ValueError as e:
        raise UsageError(str(e)) from None


def cmd_loops(a):
    bpath = Path(a.board)
    b = load_board(bpath)
    cpath = sidecar(bpath, a.config)
    cfg = tomllib.loads(cpath.read_text(encoding="utf-8"))
    loops = cfg.get("loop", [])
    if a.loop:
        loops = [l for l in loops if any(t.lower() in l.get("name", "").lower() for t in a.loop)]
    if not loops:
        raise UsageError(f"{cpath} lists no loops" + (" matching --loop" if a.loop else ""))
    binary = fasthenry.find_binary(a.fasthenry)
    if not b.fills:
        print("note: the board has no filled pours saved in it; only tracks and vias are modelled", file=sys.stderr)
    with ThreadPoolExecutor(max(1, a.jobs)) as ex:
        results = list(ex.map(lambda lp: loop.run(b, lp, cfg, binary, a.keep), loops))
    print(loop.table(results))
    if a.json:
        Path(a.json).write_text(json.dumps({"board": str(bpath), "loops": results}, indent=1) + "\n")
    return 0 if all(r["status"] == "ok" for r in results) else 1


def cmd_fasthenry(a):
    print(f"installed {fasthenry.build(a.dir)}")
    return 0


def parser():
    ap = argparse.ArgumentParser(prog=PROG, description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--version", action="version", version=__version__)
    sub = ap.add_subparsers(dest="command", metavar="COMMAND", required=True)

    p = sub.add_parser("loops", help="loop inductance of the switching loops, solved with FastHenry",
                       description="Loop inductance of each loop in the sidecar file's [[loop]] tables.")
    p.add_argument("board", help="the .kicad_pcb (pours filled and saved)")
    p.add_argument("-c", "--config", help="sidecar file (default: <board>.physics.toml beside the board)")
    p.add_argument("--loop", action="append", help="only loops whose name contains this text (repeatable)")
    p.add_argument("--json", help="also write the results here")
    p.add_argument("--keep", metavar="DIR", help="keep each loop's FastHenry input in DIR")
    p.add_argument("--fasthenry", help="path to the fasthenry binary (or set FASTHENRY, or put it on PATH)")
    p.add_argument("--jobs", type=int, default=2, help="loops solved at once (default 2)")
    p.set_defaults(func=cmd_loops)

    p = sub.add_parser("fasthenry", help="build the FastHenry solver from source at a pinned commit",
                       description="Clone FastHenry at a pinned commit, build it and install the binary. Needs git, "
                                   "make and a C compiler; takes about 20 seconds. FastHenry is a separate program "
                                   "under its own terms and is never shipped with kicad-physics: read its licence "
                                   "before you rely on it (see the README).")
    p.add_argument("dir", nargs="?", help=f"where the binary goes (default {fasthenry.DEFAULT_DIR}, which the loop "
                                          "check also searches)")
    p.set_defaults(func=cmd_fasthenry)
    return ap


def main(argv=None):
    a = parser().parse_args(argv)
    try:
        return a.func(a)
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
