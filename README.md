# kicad-physics

**Physics checks on a KiCad board, read straight from the `.kicad_pcb`.**

KiCad's DRC checks that the copper is legal. It can't tell you what the copper does: how much inductance
a switching loop has, where a rail drops, what gets hot. This tool reads the board file, works those
things out from the real copper, and gives each one a number, a pass or fail, and a study record you can
file with the design.

Three checks are in this version:

| Check | Command | What it tells you |
|---|---|---|
| Reader self-test | `kicad-physics selftest` | Whether the tool sees every net on the board as one piece of copper. Run it first: every other check trusts the copper it finds. |
| Loop inductance | `kicad-physics loops` | The inductance, in nH, of each switching loop you name, solved from the tracks, vias and pours with FastHenry. |
| DC rails | `kicad-physics rails` | For each rail you name and the current it carries: the voltage lost in the copper, its resistance and heat, where the current density peaks, and the current in every via. Also whether the copper outlasts the fuse in a fault, and what the copper adds to a current-sense reading. |

`kicad-physics all` runs them all, `kicad-physics status` says whether a board's study records are
still about the board as it is now, and `kicad-physics guide` prints how to run a study, for a person
or an agent. Copper heating is being built next.

```
$ kicad-physics all hw/tag-board/tag-board.kicad_pcb
Self-test of the reader: 41 nets with two or more pads, 41 read as one piece of copper.

| Loop | L (nH) | Limit (nH) | R (mΩ) | Result |
|---|---|---|---|---|
| EPD boost: Q2, D1, VGH cap C14 | 51.6 | 8 | 238 | OVER LIMIT |
| Module supply: U1 VDD, C5 (100n) | 3.5 | 5 | 15 | ok |

| Rail | Net | I (A) | R (mΩ) | Drop (mV) | Loss (mW) | Peak (A/mm²) | Largest via (A) | Result |
|---|---|---|---|---|---|---|---|---|
| 3V3: regulator to the module and the sensor | `+3V3` | 0.53 | – | 10.8 | 5 | 36 | 0.27 | ok |
| 3V3: regulator to the module, transmit burst | `+3V3` | 1.2 | 17.84 | 21.4 | 26 | 82 | 0.62 | OVER LIMIT: drop 21.4 mV, limit 15 |
selftest: study record at hw/tag-board/tag-board.physics/selftest/report.html
loops: study record at hw/tag-board/tag-board.physics/loops/report.html
rails: study record at hw/tag-board/tag-board.physics/rails/report.html
```

![A loop's page in the study record: the copper of the loop's nets on each layer, the parts of the loop,
the box the pours were meshed in, and where the loop is on the board](docs/loop-figure.png)

## Install

```
pip install git+https://github.com/aqsnyder/kicad-physics
kicad-physics fasthenry       # builds the loop solver into ~/.local/bin (or the folder you name)
```

Python 3.11 or newer, with numpy, scipy, shapely and matplotlib (pip installs them). No KiCad install
is needed: only the board file is read. Boards saved by KiCad 9 and 10 are read.

The loop check needs FastHenry, which isn't on PyPI or in the distro repositories and which this
project does not ship (see [Licence](#licence)). `kicad-physics fasthenry` clones it at a pinned commit
and builds it on your machine (needs git, make and a C compiler; about 20 seconds). The tool looks for
`fasthenry` in `--fasthenry`, then `$FASTHENRY`, then `PATH`, then `~/.local/bin`. On Windows, run it
under WSL. The self-test and the rail check need no outside solver.

## The sidecar file

What to check is written in `<board>.physics.toml` beside the board (or `-c FILE`). The self-test
needs no sidecar file; the loop check needs its loops and the rail check its rails.

```toml
freq = 10e6      # Hz the loops are solved at (default 10 MHz)
margin = 4.0     # mm of pour meshed around each loop's pads (default 4)
mesh = 0.5       # mm pour grid (default 0.5)

[[loop]]
name = "EPD boost: Q2, D1, VGH cap C14"
port = "Q2:3-2"                             # the loop is opened here: L is what this part sees
path = ["R2:1-2", "C14:2-1", "D1:1-2"]     # the other parts, shorted pad to pad
max_nH = 8                                  # optional limit

[[rail]]
name = "3V3: regulator to the module, transmit burst"
from = ["U2:5"]                             # the pads where the current enters the copper
to = ["U1:8"]                               # the pads where it leaves
current_A = 1.2
max_drop_mV = 15                            # optional limit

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

## DC rails

A rail that is fine on the schematic can lose its margin in the copper: a long thin track to a module
that pulls an amp in bursts, a sense resistor fed through two small vias, a neck in a pour between two
connectors. Name the rail and the current it carries. The check solves the net's copper as it is
drawn, layer by layer and through the vias, and reports the voltage lost on the way, the heat, the
highest current density and the current in every via. Give a rail a limit and the check fails when
layout makes it worse.

![A rail's page in the study record: the current density in the rail's copper on each layer, the
voltage drop from the supply, the pads the current enters and leaves by, the vias that carry it, and
where the rail is on the board](docs/rail-figure.png)

A rail is the copper of one net between the pads where current enters it (`from`) and the pads where
it leaves. There are two ways to say where it leaves:

```toml
[[rail]]
name = "3V3: regulator to the module, transmit burst"
from = ["U2:5"]
to = ["U1:8"]                # one current; where `to` has several pads the copper decides the split
current_A = 1.2
max_drop_mV = 15

[[rail]]
name = "3V3: regulator to the module and the sensor"
from = ["U2:5"]
loads = { "U1:8" = 0.45, "U3:1" = 0.08 }    # each load draws its own current and gets its own drop
max_drop_mV = 15
max_via_A = 0.5

[rails]                      # optional: defaults for every rail; each can also be set in a rail
mesh = 0.25                  # mm grid the copper is cut into (default 0.25)
temp_C = 25                  # copper temperature (default 25)
plating_um = 20              # wall of a plated hole (default 20)
```

A terminal is `REF:PAD`, or `REF:PAD,PAD,...` for several pads of one part (`U1:17,18,19`). Where a
part has several pads with the same name, all of them are taken. The limits are `max_drop_mV`,
`max_mOhm` (for a rail with one current), `max_A_mm2` and `max_via_A`.

All the pads of a rail must be on one net. A current that passes through a fuse, a sense resistor or
a switch crosses two nets: write a rail for each side, and add the part's own drop yourself.

### What the numbers mean

| Column | |
|---|---|
| Drop | The voltage between the `from` pads and the pads the current leaves by, lost in the copper alone. With `loads`, the largest of them; the record lists each load's. |
| R | Drop over current, for a rail with one current. |
| Loss | The heat made in the rail's copper at that current. |
| Peak | The highest current density, averaged over squares of 0.5 mm. At the corner of a pad or the inside of a bend the density at a point climbs without end as the grid gets finer, so a point value says nothing; the average holds still. |
| Largest via | The most current any one via or plated hole carries. The record lists the five largest, and the figure marks them. |

The record also shows how the current divides between the pads of a terminal that has several, which
tells you whether all the pins of a connector or a power IC are doing their share.

Current density is not temperature: how warm the copper gets depends on how the heat leaves it. Use
the peak to find where the copper is worked hardest and to compare layouts of the same rail.

### Will the copper outlast the fuse?

Give a rail the current a fault would draw and the time the fuse or the protection takes to stop it:

```toml
[[rail]]
name = "3V3: regulator to the module, transmit burst"
from = ["U2:5"]
to = ["U1:8"]
current_A = 1.2
fault_A = 12                 # a short at the module
fault_ms = 40                # until the regulator's limit folds back
# fault_at = "C5:1"          # where the short is, if not at `to`; needed with `loads`
# fault_max_C = 260          # fail above this, not only when the copper melts
```

The check takes the fault current through the same copper, finds the hardest-worked copper and the
hardest-worked via, and works out how hot each gets in that time if none of the heat leaves it
(Onderdonk's equation, the one behind fusing-current tables). The rail fails when the copper would
melt (1083 °C) before the fault is cleared, or passes `fault_max_C` if you set one. Copper that holds
but passes 260 °C gets a note, because the solder and the laminate do not survive that.

```
| Rail | ... | After the fault | Result |
| 3V3: regulator to the module, transmit burst | ... | 203 °C | ok |
```

With no heat leaving, this is the worst case: a real track sheds heat into the board and its
neighbours, the more so the longer the fault. Over tens of milliseconds the difference is small; over
seconds a track survives a good deal more than this says. The copper is taken at `temp_C` when the
fault starts.

### What does the copper add to a current-sense reading?

A sense resistor reads true only if each sense line leaves from the resistor's own pad. Where a line
joins the power copper some way off, the drop in the copper between that point and the pad is
measured as well, and the current reads high.

```toml
[[sense]]
name = "Charge current: R1"
resistor = "R1"
mOhm = 5
current_A = 10
from = ["P1:1"]              # where the current comes from, on the net of one pad of the resistor
to = ["J1:1"]                # where it goes, on the net of the other
taps = ["U1:1", "U1:2"]      # the pads the two sense lines end on
max_error_pct = 1            # optional limit
```

```
| Sense | Resistor | I (A) | Its own drop (mV) | Copper adds (mV) | Error (%) | Reads as (mΩ) | Result |
|---|---|---|---|---|---|---|---|
| Charge current: R1 | R1, 5 mΩ | 10 | 50.00 | 6.415 | +12.8 | 5.642 | OVER LIMIT: the copper adds 12.8 % to the reading, limit 1 |
```

Each side of the resistor is solved as a rail. A sense line carries no current, so the pad it ends on
sits at the voltage of the place where it joins the power copper, and the record shows how much of
each side's copper lies inside the measurement, with a drawing of each side. Where a filter resistor
sits in a sense line, name its pad on the power net as the tap. For a ground-referred amplifier, the
second tap is the amplifier's ground pin.

Two cases come out as zero: a tap that leaves from the resistor's own pad, and a four-terminal
resistor whose sense pads are on nets of their own. The pads of the resistor are each taken at one
voltage, so where on a pad a tap leaves, which matters for resistors of a milliohm or two, is not
modelled.

### What is modelled, and what isn't

- **The net's copper on every layer**: tracks, arcs, filled pours, pads and copper graphics, joined
  into one sheet per layer. Every square of copper counts once: a track drawn inside a pour adds
  nothing to it.
- **The grid**: the sheet is cut into square cells of `mesh`. Cells on an edge are cut to the exact
  copper, so a slanted track carries what a straight one does, a track or a neck narrower than the
  grid carries what its copper can, and a slot of any width stays open.
- **Vias and plated holes**: hollow barrels with a wall of `plating_um`, between the layers they join.
  Current enters a barrel at the wall of its hole. For a hole smaller than a cell, the copper around
  it is corrected for the crowding of current into the hole (the well model of reservoir simulation,
  Peaceman 1978), so the result does not depend on where the hole falls in the grid.
- **Terminals**: the pads of `from`, `to` and each load are each held at one voltage, as a pin or a
  solder joint holds them. Every other pad is plain copper.
- **Copper**: 58 MS/m at 20 °C, 0.393 % more resistance per kelvin, taken at `temp_C` everywhere.
  Layer thickness comes from the board's stackup (35 µm where none is saved).
- **Not modelled**: the parts, connectors, wires and solder; copper on other nets; the copper's own
  heating; anything that changes with frequency. This is the DC answer.

Detail finer than the grid is carried, but the crowding of current around it is resolved only as
finely as the grid: the end of a slot is located to within one cell, and a short bridge much narrower
than a cell reads low. So every rail is solved a second time on a grid twice as coarse, and the record
says how far the drop moved. When it moves by more than 5 %, the result carries a note that says which
`mesh` to set for that rail. `mesh_check = false` turns the second solve off.

### Checked against

All at 20 °C on 35 µm copper, 1 A:

| Case | Textbook | Solved |
|---|---|---|
| 20 mm of 1 mm track at 0, 15, 30, 45 and 90 degrees, 0.5 and 0.25 mm grid | 9.61 mΩ | 9.58 to 9.61 mΩ |
| 20 mm of 0.2 mm track at 30 degrees on a 0.5 mm grid | 48.0 mΩ | 47.7 mΩ |
| A strip of pour 0.6, 3.37 and 6.31 mm wide, off the grid | 16.01, 2.850, 1.522 mΩ | 15.99, 2.850, 1.522 mΩ |
| The 3.37 mm strip with a 1 mm track drawn along it | 2.850 mΩ | 2.850 mΩ |
| Two round 1 mm pads 10 mm apart in a 60 mm square of pour | 0.469 mΩ in an endless sheet | 0.479 mΩ |
| A 3 mm track with one right-angle corner (0.56 of a square) | 4.63 mΩ | 4.61, 4.63 mΩ on a 0.5, 0.25 mm grid |
| The 3.37 mm strip cut by a 0.1 mm slot that leaves 0.4 mm of copper | 4.02 mΩ | 4.03, 3.76, 4.02 mΩ on a 0.5, 0.25, 0.125 mm grid |
| One 0.3 mm via between two 24 mm squares of pour fed at their edges | 2.07 mΩ (barrel 1.37, spreading 0.35 a side) | 2.07, 2.06, 2.07 mΩ on a 0.5, 0.25, 0.125 mm grid |
| The same with a 0.2 mm and a 0.5 mm hole | 2.75, 1.46 mΩ | 2.75, 1.47 mΩ |

| A sense line that joins a 3 mm track 3.9 mm before the resistor's pad, 10 A | 6.40 mV inside the tap | 6.42 mV |
| 50 A for 10 ms through 1 mm of track, from 20 °C | 144 °C (Onderdonk) | 153 °C at the track's end, where the current crowds into the pad |

These run as tests. The slot case shows the limit described above: on the 0.25 mm grid the slot ends
inside a cell and the result is 6 % low.

On seven rails of three real boards the result was also compared with the DC solver of the
[KiCad_Thermal_Sim](https://github.com/poealex/KiCad_Thermal_Sim) plugin, which works from a raster of
the copper and was run at 0.1 mm. The two agree within 1 to 10 %, the plugin the higher on six of the
seven. No result has been compared with a measurement yet.

A rail takes a second or two. The two 24 mm squares above are 20 000 cells and solve in 0.3 s at
0.25 mm; at 0.125 mm they are 78 000 cells and take 1.5 s.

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
  rails/
    report.html  report.md  summary.json
    rail1_3V3__regulator_to_the_module_and_the_sensor.png      one drawing per rail,
                                                               and two per sense resistor
    inputs/          the sidecar file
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

The same comparison goes into `summary.json` (`loops_since`, `rails_since`, `selftest.since`) and the
reports. A rail counts as moved when its drop changes by 1 % or its result changes.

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
| `--rail TEXT` | `rails`, `all`: only rails and sense taps whose name contains TEXT (repeatable) |
| `--keep DIR` | `loops`, `all`: keep each loop's FastHenry input in DIR |
| `--fasthenry PATH` | `loops`, `all`: the solver binary |
| `--jobs N` | `loops`, `all`: loops solved at once (default 2) |

A run narrowed with `--loop` or `--rail` prints its result and leaves the board's study record as it
is, so that record always covers every loop and rail; with `--out DIR` the part is written there.

Exit code 0: every check passed. 1: a net is split, a loop, a rail or a sense tap is open or over its
limit, or for `status` a record is missing, failing or stale. 2: the board, the sidecar file or the solver couldn't
be used.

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
