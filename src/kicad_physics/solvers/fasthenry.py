"""Run FastHenry on a model and read the port impedance back."""
import math
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path


class SolverError(Exception):
    pass


REPO = "https://github.com/ediloren/FastHenry2.git"
REV = "363e43e"                  # Linux/Unix version 3.0.1 on the master branch
CFLAGS = "-O2 -fcommon -std=gnu89 -w -DFOUR -m64"    # the old C needs -fcommon and gnu89 with a current gcc
DEFAULT_DIR = Path.home() / ".local" / "bin"


def find_binary(explicit=None):
    for c in (explicit, os.environ.get("FASTHENRY"), shutil.which("fasthenry"), DEFAULT_DIR / "fasthenry"):
        if c and Path(c).is_file():
            return str(c)
    raise SolverError("fasthenry not found. Build it with `kicad-physics fasthenry`, or put your own on PATH, "
                      "set FASTHENRY=/path/to/fasthenry or pass --fasthenry")


def build(dest=None):
    """Clone FastHenry at the pinned commit, build it and copy the binary into `dest`. Returns its path."""
    dest = Path(dest) if dest else DEFAULT_DIR
    for tool in ("git", "make", "cc"):
        if not shutil.which(tool):
            raise SolverError(f"building FastHenry needs git, make and a C compiler; {tool} isn't on PATH")
    with tempfile.TemporaryDirectory(prefix="fasthenry-build-") as tmp:
        src = Path(tmp) / "FastHenry2"
        steps = (["git", "clone", "-q", REPO, str(src)], ["git", "-C", str(src), "checkout", "-q", REV],
                 ["make", "-C", str(src), "fasthenry", f"CFLAGS={CFLAGS}"])
        for cmd in steps:
            r = subprocess.run(cmd, capture_output=True, text=True)
            if r.returncode != 0:
                tail = "\n".join((r.stdout + r.stderr).strip().splitlines()[-20:])
                raise SolverError(f"{' '.join(cmd[:2])} failed:\n{tail}")
        dest.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src / "bin" / "fasthenry", dest / "fasthenry")
    return dest / "fasthenry"


def _currents(folder):
    """The filament currents FastHenry wrote with `-d grids`: a line per filament in Jreal.mat and
    Jimag.mat, its start in m and the real or imaginary part of its current density in A/m2."""
    import numpy as np
    try:
        re_j, im_j = (np.loadtxt(folder / name, ndmin=2) for name in ("Jreal.mat", "Jimag.mat"))
    except (OSError, ValueError):
        return None
    if re_j.shape != im_j.shape or re_j.shape[1] != 6:
        return None
    return re_j[:, :3] * 1e3, (re_j[:, 3:] + 1j * im_j[:, 3:]) * 1e-6


def solve(text, freq, binary=None, keep=None, timeout=1800, currents=False):
    """Returns (R ohm, L henry) seen at the model's port at `freq`.

    With currents=True a third item: what FastHenry found in each filament with one volt across the
    port, as (points, density): where each filament starts, in mm, n x 3, and its complex current
    density, in A/mm2, n x 3, in the order FastHenry holds them. None when this fasthenry wrote none."""
    exe = find_binary(binary)
    tmp = Path(tempfile.mkdtemp(prefix="loop-inductance-"))
    try:
        z = _impedances(_run(tmp, text, exe, keep, timeout, ["-d", "grids"] if currents else []))
        if z.shape != (1, 1):
            raise SolverError(f"the model has {len(z)} ports; solve() takes one")
        re_z, im_z = z[0, 0].real, z[0, 0].imag
        if not currents:
            return re_z, im_z / (2 * math.pi * freq)
        return re_z, im_z / (2 * math.pi * freq), _currents(tmp)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


ORDER = 4      # multipole order for a matrix: at FastHenry's own 2, Z12 and Z21 of two loops 20 mm apart differ by 10 %


def matrix(text, freq, binary=None, keep=None, timeout=1800, order=ORDER):
    """The impedance matrix between the model's ports at `freq`, in ohms, complex, n x n: its diagonal
    is each port's own impedance, and Im(Z[i, j]) / (2 pi f) the mutual inductance between ports i and j.

    The solver works out one column of the matrix at a time, and the field between ports far apart comes
    from its multipole expansion, of `order`. Too low an order shows as Z[i, j] and Z[j, i] that differ,
    though the copper makes them equal."""
    exe = find_binary(binary)
    tmp = Path(tempfile.mkdtemp(prefix="loop-inductance-"))
    try:
        return _impedances(_run(tmp, text, exe, keep, timeout, ["-o", str(order)]))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _run(tmp, text, exe, keep, timeout, args):
    """Run fasthenry on `text` in the folder `tmp`. Returns the text of the Zc.mat it writes."""
    (tmp / "loop.inp").write_text(text)
    try:
        r = subprocess.run([exe] + args + ["loop.inp"], cwd=tmp, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise SolverError(f"fasthenry ran over {timeout} s; use a coarser mesh or a smaller margin") from None
    zc = tmp / "Zc.mat"
    if keep:
        keep = Path(keep)
        keep.parent.mkdir(parents=True, exist_ok=True)
        keep.write_text(text)
    if r.returncode != 0 or not zc.is_file():
        tail = "\n".join((r.stdout + r.stderr).strip().splitlines()[-6:])
        raise SolverError(f"fasthenry failed:\n{tail}")
    return zc.read_text()


def _impedances(zc):
    """The last impedance matrix in the text of a Zc.mat: a header that gives its size, then the rows."""
    import numpy as np
    heads = list(re.finditer(r"Impedance matrix for frequency\s*=\s*\S+\s+(\d+)\s*x\s*(\d+)", zc))
    if not heads:
        raise SolverError("no impedance in fasthenry's Zc.mat")
    rows, cols = int(heads[-1].group(1)), int(heads[-1].group(2))
    m = re.findall(r"([-+]?[\d.]+(?:e[-+]?\d+)?)\s*([-+][\d.]+(?:e[-+]?\d+)?)j", zc[heads[-1].end():], flags=re.I)
    if len(m) < rows * cols:
        raise SolverError(f"fasthenry's Zc.mat has {len(m)} of the {rows * cols} impedances it announces")
    return np.array([complex(float(a), float(b)) for a, b in m[:rows * cols]]).reshape(rows, cols)
