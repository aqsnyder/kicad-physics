# kicad-physics

**Physics checks on a KiCad board, read straight from the `.kicad_pcb`.**

KiCad's DRC checks that the copper is legal. It can't tell you what the copper does: how much inductance
a switching loop has, where a rail drops, what gets hot. This tool reads the board file, works those
things out from the real copper, and gives each one a number, a pass or fail, and a study record you can
file with the design.

Two checks are in this version:

| Check | Command | What it tells you |
|---|---|---|
| Reader self-test | `kicad-physics selftest` | Whether the tool sees every net on the board as one piece of copper. Run it first: every other check trusts the copper it finds. |
| Loop inductance | `kicad-physics loops` | The inductance, in nH, of each switching loop you name, solved from the tracks, vias and pours with FastHenry. |

`kicad-physics all` runs both, `kicad-physics status` says whether a board's study records are still
about the board as it is now, and `kicad-physics guide` prints how to run a study, for a person or an
agent. DC voltage drop, current density and copper heating are being built next.

```
$ kicad-physics all hw/tag-board/tag-board.kicad_pcb
Self-test of the reader: 41 nets with two or more pads, 41 read as one piece of copper.

| Loop | L (nH) | Limit (nH) | R (mΩ) | Result |
|---|---|---|---|---|
| EPD boost: Q2, D1, VGH cap C14 | 51.6 | 8 | 238 | OVER LIMIT |
| Module supply: U1 VDD, C5 (100n) | 3.5 | 5 | 15 | ok |
selftest: study record at hw/tag-board/tag-board.physics/selftest/report.html
loops: study record at hw/tag-board/tag-board.physics/loops/report.html
```

![A loop's page in the study record: the copper of the loop's nets on each layer, the parts of the loop,
the box the pours were meshed in, and where the loop is on the board](docs/loop-figure.png)

## Install

```
pip install git+https://github.com/aqsnyder/kicad-physics
kicad-physics fasthenry       # builds the loop solver into ~/.local/bin (or the folder you name)
```

Python 3.11 or newer, with numpy, shapely and matplotlib (pip installs them). No KiCad install is
needed: only the board file is read. Boards saved by KiCad 9 and 10 are read.

The loop check needs FastHenry, which isn't on PyPI or in the distro repositories and which this
project does not ship (see [Licence](#licence)). `kicad-physics fasthenry` clones it at a pinned commit
and builds it on your machine (needs git, make and a C compiler; about 20 seconds). The tool looks for
`fasthenry` in `--fasthenry`, then `$FASTHENRY`, then `PATH`, then `~/.local/bin`. On Windows, run it
under WSL. The self-test needs no solver.

## The sidecar file

What to check is written in `<board>.physics.toml` beside the board (or `-c FILE`). The self-test
needs no sidecar file; the loop check needs its loops.

```toml
freq = 10e6      # Hz the loops are solved at (default 10 MHz)
margin = 4.0     # mm of pour meshed around each loop's pads (default 4)
mesh = 0.5       # mm pour grid (default 0.5)

[[loop]]
name = "EPD boost: Q2, D1, VGH cap C14"
port = "Q2:3-2"                             # the loop is opened here: L is what this part sees
path = ["R2:1-2", "C14:2-1", "D1:1-2"]     # the other parts, shorted pad to pad
max_nH = 8                                  # optional limit

[selftest]
unrouted = ["/spare/GPIO7"]                 # optional: nets you know are not routed yet
```

## The reader self-test

```
$ kicad-physics selftest hw/tag-board/tag-board.kicad_pcb
Self-test of the reader: 41 nets with two or more pads, 40 read as one piece of copper.

| Net | Pads | Pieces | Result |
|---|---|---|---|
| +3V3 | 7 | 2 | SPLIT: C4.1, C5.1, R7.2, U1.3, U2.8 and 1 more / J3.4 |
```

On a routed board, copper joins every pad of a net. The self-test compares the exact shapes of the
pads, tracks, vias, pours and copper graphics, layer by layer, and lists every net it finds in more
than one piece. Such a net is either really unrouted, or the reader has missed some copper, and then
every other check would be wrong on that net.

KiCad knows which. Give the self-test KiCad's own report and nets KiCad also lists as unconnected are
shown as unrouted instead of failing:

```
kicad-cli pcb drc --format json -o drc.json board.kicad_pcb
kicad-physics selftest board.kicad_pcb --drc drc.json
```

Without KiCad to hand, list the nets you know are open under `[selftest] unrouted` in the sidecar file.

What the reader takes as copper:

- pads: rectangle, rounded rectangle, circle, oval, and custom pads with their polygons (a trapezoid
  or chamfered pad is read as its whole rectangle);
- tracks and arcs, including tracks whose solder mask is opened;
- vias and through-hole pads, which join the layers they span;
- the filled copper of zones, as saved in the board (fill the zones and save before running);
- shapes drawn on a copper layer and given a net: filled ones are copper all over, outlines and lines
  are copper as wide as their stroke.

What it does not read yet is counted and listed in the result and in the study record: copper shapes
drawn inside footprints (antennas, net ties), copper graphics with no net, the line and arc parts of
custom pads, trapezoid and chamfered pads, and per-layer pad stacks (read with their top-layer shape).

## Loop inductance

A DC/DC converter, a boost or a charge pump is only as quiet as its hot loop is small. Name the loop,
and the check takes the tracks, vias and filled pours of its nets, hands them to
[FastHenry](https://github.com/ediloren/FastHenry2) (the inductance solver written at M.I.T.), and
reports the inductance the switch sees. Give a loop a limit and the check fails when layout makes it
worse, on your PC or in CI.

A step is `REF:PAD-PAD`. Write the steps in the order the current goes round, starting at the port: it
leaves the port's second pad, enters the next part at its first pad, and so on back to the port's first
pad. The tool checks that each step ends on the net the next one starts on, and says which hop has no
copper if the loop is open. `freq`, `margin` and `mesh` can also be set per loop. Where a part has
several pads with the same name, the nearest one is used.

### Which loop to name

The hot loop is the one whose current switches on and off each cycle. A loop in series with the power
inductor doesn't count: its few nH add to µH.

| Converter | Hot loop | Port |
|---|---|---|
| Buck | input cap, high-side switch, low-side switch or diode | the IC's VIN and GND pins, through the input cap |
| Boost | switch, diode, output cap | the switch |
| Charge pump | switch, flying cap, diode, reservoir cap | the switch |
| IC decoupling | supply pin, cap, ground pin | the IC's supply and ground pins |

### What the number means

`L` is the inductance of the copper loop at `freq`, with every part in the loop replaced by a short
between its pads. Compare it between layouts of the same loop: halve it and the ringing energy halves.
As a rough guide (*guess*, from typical two-layer layouts), a tight loop of 0402 to 0603 parts lands
at 2 to 6 nH; tens of nH means the parts are spread out or the return path is cut.

`R` is the copper's AC resistance at `freq`.

### What is modelled, and what isn't

- **Tracks and arcs**: every one on the loop's nets, board-wide, cut where tracks, vias and pads meet.
  Copper joins by its width, as on the board, not only where centre lines meet.
- **Vias and through-hole pads**: a solid bar between the layers with the hole's cross-section.
- **Pours and copper graphics**: a grid of filaments within `margin` of the loop's pads. Slots and
  clearances stay open.
- **Parts**: shorts between pad centres, at copper level. Package and capacitor ESL are not included,
  so the result is the layout's share of the loop.
- **Not modelled**: dielectric (no capacitance, so no resonance), copper on nets outside the loop,
  and eddy currents in pours beyond `margin`.

The model is checked against the exact copper before it is solved, so a loop the board closes is not
reported open because of the grid:

- if the copper that closes the loop runs outside the box, `margin` is raised until it is inside;
- a neck of pour that falls between grid nodes is bridged with one bar as wide as the neck, where a
  straight bar fits in the copper;
- a pad or via that lands between grid nodes is joined to the pour with one bar;
- if the grid still can't follow the copper, `mesh` is halved, down to 0.1 mm.

Each of these is written into the result as a note, so you can see when a number rests on one. A finer
`mesh` for that loop models a neck or a thermal spoke better than a single bar does.

### Checked against

| Case | Textbook | Solved |
|---|---|---|
| 20 × 10 mm rectangle of 0.3 mm track | 53.0 nH (Grover) | 51.6 nH |
| 20 mm of 0.3 mm track, 1 mm over a pour | 13.1 nH (microstrip) plus two vias | 14.0 nH |
| The same track with the return 5 mm away on the same layer | | 37.8 nH |
| A 20 mm track over a pour that is cut in two but for a 0.2 mm neck | whole pour: 15.7 nH | 20.7 nH |

These run as tests (`pytest`); they skip where `fasthenry` isn't installed.

Mesh size, on the last case: 21.1 nH at 1 mm, 20.7 at 0.5, 20.2 at 0.25. Solve time grows fast with
the grid (0.1 s, 0.1 s and 11 s here; the whole pour has twice the filaments and takes 4 s at 0.5 mm
and over two minutes at 0.25), so 0.5 mm is the default.

## Study records

Each check writes a folder you can keep with the design data: `<board>.physics/<check>/` beside the
board, or under `--out DIR`.

```
tag-board.physics/
  selftest/
    report.html      the whole record in one file: open it, print it, attach it
    report.md        the same as Markdown, for a pull request or a wiki
    summary.json     every number, for scripts
    copper.png       the copper the reader found, layer by layer
    inputs/          the sidecar file as it was
  loops/
    report.html  report.md  summary.json
    loop1_EPD_boost__Q2__D1__VGH_cap_C14.png      one drawing per loop
    inputs/          the sidecar file and the FastHenry input of each loop
```

Every record says where it came from: the tool version, the board file's name and SHA-256, its git
commit if it is in a repository (and whether the board had uncommitted changes), the sidecar file's
SHA-256, the solver binary's checksum, the command and the time. `report.html` holds its pictures
inside the file and loads nothing from the network.

`--no-record` prints the table and writes nothing.

### Records over time

Commit the record with the board, in the same commit: `report.md`, `summary.json`, the PNG files and
`inputs/`. Leave `report.html` out of the repository (add `*.physics/**/report.html` to `.gitignore`):
it holds the same pictures again in one file, for attaching to a CI run or a release package.

With a record beside the board, the tool can answer two questions that matter while a layout is
changing.

**Is the record still about this board?** `kicad-physics status` reads only the records and two
checksums, so it is quick on any board:

```
$ kicad-physics status hw/tag-board/tag-board.kicad_pcb
| Check | Recorded | Result | Record |
|---|---|---|---|
| selftest | 2026-03-02 14:10 UTC | ok | current |
| loops | 2026-03-02 14:10 UTC | ok | STALE: the board file has changed |

Run `kicad-physics all hw/tag-board/tag-board.kicad_pcb` to bring the records up to date.
```

It exits 1 when a record is missing, failing or stale, so CI can refuse a board whose study was not
redone.

**What did my change do?** Every run compares itself with the record that is already there, and
`--no-record` leaves that record alone, so you can try a layout change against it as often as you
like:

```
$ kicad-physics loops hw/tag-board/tag-board.kicad_pcb --no-record
...
Since the record of 2026-03-02 14:10 UTC (the board file has changed since):
- EPD boost: Q2, D1, VGH cap C14: 7.4 nH, was 51.6 (-86 %); now ok, was over the limit
```

The same comparison goes into `summary.json` (`loops_since`, `selftest.since`) and the reports.

### For agents

`kicad-physics guide` prints a short guide written for an agent, or a person, running a study on a
board: the order of work, what to check before trusting a number, what each note on a result means,
the keys of `summary.json`, and what to commit. `summary.json` carries a `schema` number that goes up
only when a key changes meaning or goes away.

## Options

| Option | |
|---|---|
| `-c FILE` | sidecar file, if not `<board>.physics.toml` |
| `--out DIR` | put the study records under DIR |
| `--no-record` | write no study record |
| `--json FILE` | also write the result to FILE |
| `--drc FILE` | `selftest`, `all`: KiCad's DRC report, to tell unrouted nets from reader gaps |
| `--out DIR`, `--json FILE`, `-c FILE` | `status` takes these three too |
| `--loop TEXT` | `loops`, `all`: only loops whose name contains TEXT (repeatable) |
| `--keep DIR` | `loops`, `all`: keep each loop's FastHenry input in DIR |
| `--fasthenry PATH` | `loops`, `all`: the solver binary |
| `--jobs N` | `loops`, `all`: loops solved at once (default 2) |

Exit code 0: every check passed. 1: a net is split, a loop is open or over its limit, or for `status`
a record is missing, failing or stale. 2: the board, the sidecar file or the solver couldn't be used.

Results go to standard output. The `study record at` lines and notes about the run go to standard
error, so the output can be piped into a file or a CI summary.

## In CI

```yaml
- run: pip install git+https://github.com/aqsnyder/kicad-physics
- run: kicad-physics fasthenry
- run: kicad-physics all hw/my-board/my-board.kicad_pcb --out physics | tee -a "$GITHUB_STEP_SUMMARY"
  shell: bash        # bash runs with pipefail, so the step fails when a check does
- uses: actions/upload-artifact@v4
  if: always()
  with:
    name: physics-study-records
    path: physics
```

No KiCad is needed in the job, the tables land in the run summary, and the study records are kept
with the run.

## Coming from kicad-loop-inductance

This project was `kicad-loop-inductance` up to 0.1.1. In 0.2:

| 0.1 | 0.2 |
|---|---|
| `kicad-loop-inductance board.kicad_pcb` | `kicad-physics loops board.kicad_pcb` |
| `kicad-loop-inductance-fasthenry` | `kicad-physics fasthenry` |
| `<board>.loops.toml` | `<board>.physics.toml`, same contents |

The old commands and the old file name still work in 0.2 and print a note; they go away after it.

Numbers move a little from 0.1, because copper now joins by its exact shape and vias and pads are tied
to the pour they sit on. Loops that 0.1 reported open because of copper drawn as graphics, tracks with
opened solder mask or custom pad shapes are now read.

## Development

```
pip install -e ".[test]"
kicad-physics fasthenry
pytest
```

The tests draw their own small boards (`tests/boards.py`); no board files are kept in the repository.

## Licence

kicad-physics is MIT licensed.

FastHenry is a separate program and is not part of this project. Its source files carry M.I.T.'s 1994
terms, which permit use, copying and modification "for internal, noncommercial purposes" and prohibit
distribution without M.I.T.'s written consent. So kicad-physics ships no FastHenry code and no
FastHenry binary: `kicad-physics fasthenry` fetches the source from its public repository and builds
it on your machine, and whether your use fits those terms is for you to check. A second solver under
an open licence is planned so that the loop check does not depend on it.
