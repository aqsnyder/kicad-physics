# kicad-physics

**Physics checks on a KiCad board, read straight from the `.kicad_pcb`.**

KiCad's DRC checks that the copper is legal. It can't tell you what the copper does: how much inductance
a switching loop has, where a rail drops, what gets hot. This tool reads the board file, works those
things out from the real copper, and gives each one a number, a pass or fail, and a study record you can
file with the design.

Eight checks are in this version:

| Check | Command | What it tells you |
|---|---|---|
| Reader self-test | `kicad-physics selftest` | Whether the tool sees every net on the board as one piece of copper. Run it first: every other check trusts the copper it finds. |
| Loop inductance | `kicad-physics loops` | The inductance, in nH, of each switching loop you name, solved from the tracks, vias and pours with FastHenry, and the area its current encloses. Say what switches in a loop and it adds the overshoot, the ring frequency and what the loop radiates by itself, so the loops can be ranked. Name two loops as a pair and it gives the coupling between them: how many mV a switching edge puts across a sensitive input. |
| DC rails | `kicad-physics rails` | For each rail you name and the current it carries: the voltage lost in the copper, its resistance and heat, where the current density peaks, and the current in every via. Also whether the copper outlasts the fuse in a fault, and what the copper adds to a current-sense reading. |
| Heat | `kicad-physics thermal` | For each case you describe (what each part gives off, the air around the board): the temperature of the copper on every layer, the hottest point, and each part's pads and junction. Metal-core boards included. |
| Return paths | `kicad-physics returns` | Where a track's return current cannot follow it: tracks that cross a split or a gap in the plane next to them or run off its edge, and layer changes with nothing close by to take the return across. |
| Impedance | `kicad-physics impedance` | For each line you name, a single track or a pair: the impedance of its tracks as routed, from their width, the planes and pours round them and the board's own stack-up, and how much of the line's length is off its target. |
| Clearance | `kicad-physics clearance` | For the nets whose voltages you give: whether the copper round them is as far away as IPC-2221B asks for that voltage, on every layer, with a pad counted as open copper. Writes the same demands as KiCad custom rules. |
| Keep-outs | `kicad-physics keepout` | For each area you say must stay clear, an antenna's above all: the copper that lies inside it on any layer, by layer and net. |

`kicad-physics all` runs them all, `kicad-physics status` says whether a board's study records are
still about the board as it is now, and `kicad-physics guide` prints how to run a study, for a person
or an agent.

```
$ kicad-physics all hw/tag-board/tag-board.kicad_pcb
Self-test of the reader: 41 nets with two or more pads, 41 read as one piece of copper.

| Loop | L (nH) | Limit (nH) | R (mΩ) | Area (mm²) | Result |
|---|---|---|---|---|---|
| EPD boost: Q2, D1, VGH cap C14 | 51.6 | 8 | 238 | 200.0 | OVER LIMIT |
| Module supply: U1 VDD, C5 (100n) | 3.8 | 5 | 15 | 4.5 | ok |

| Rail | Net | I (A) | R (mΩ) | Drop (mV) | Loss (mW) | Peak (A/mm²) | Largest via (A) | Result |
|---|---|---|---|---|---|---|---|---|
| 3V3: regulator to the module and the sensor | `+3V3` | 0.53 | – | 10.8 | 5 | 36 | 0.27 | ok |
| 3V3: regulator to the module, transmit burst | `+3V3` | 1.2 | 17.84 | 21.4 | 26 | 82 | 0.62 | OVER LIMIT: drop 21.4 mV, limit 15 |

| Case | Air (°C) | Heat (W) | Hottest (°C) | Rise (K) | Hottest at | Result |
|---|---|---|---|---|---|---|
| Transmitting, in a closed case at 40 °C | 40 | 0.605 | 99.0 | 59.0 | U2 on F.Cu | OVER: the hottest copper is at 99.0 °C, over 85 °C |
selftest: study record at hw/tag-board/tag-board.physics/selftest/report.html
loops: study record at hw/tag-board/tag-board.physics/loops/report.html
rails: study record at hw/tag-board/tag-board.physics/rails/report.html
thermal: study record at hw/tag-board/tag-board.physics/thermal/report.html
```

![A loop's page in the study record: the copper of the loop's nets on each layer, the parts of the loop,
the box the pours were meshed in, and where the loop is on the board](docs/loop-figure.png)

## Install

```
pip install git+https://github.com/aqsnyder/kicad-physics
kicad-physics fasthenry       # builds the loop solver into ~/.local/bin (or the folder you name)
```

Python 3.11 or newer, with numpy, scipy, shapely and matplotlib (pip installs them). No KiCad install
is needed: only the board file is read. Boards saved by KiCad 9, 10 and 11 are read (tested with 9.0.9,
10.0.9 and 11.0.0 RC1).

The loop check needs FastHenry, which isn't on PyPI or in the distro repositories and which this
project does not ship (see [Licence](#licence)). `kicad-physics fasthenry` clones it at a pinned commit
and builds it on your machine (needs git, make and a C compiler; about 20 seconds). The tool looks for
`fasthenry` in `--fasthenry`, then `$FASTHENRY`, then `PATH`, then `~/.local/bin`. On Windows, run it
under WSL. The self-test and the rail check need no outside solver.

## The sidecar file

What to check is written in `<board>.physics.toml` beside the board (or `-c FILE`). The self-test
and the return-path screen need no sidecar file; the loop check needs its loops, the rail check its
rails, the heat check its cases, the impedance check its lines, the clearance check its voltages and the keep-out check its areas.

```toml
freq = 10e6      # Hz the loops are solved at (default 10 MHz)
margin = 4.0     # mm of pour meshed around each loop's pads (default 4; widened where it matters)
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

- pads: rectangle, rounded rectangle, circle, oval, and custom pads with all the shapes drawn in
  them, at the size a scaled footprint gives them (KiCad 11). KiCad 11.0.0 RC1 scales a custom pad of
  such a footprint twice in its Gerbers, which the reader does not copy. A mounting hole with no copper
  round it is not copper;
- tracks and arcs, including tracks whose solder mask is opened;
- vias and through-hole pads, which join the layers they span. Where KiCad leaves out a land because
  nothing joins the hole on that layer, only the wall of the hole is copper (KiCad 11 leaves out a few
  more than 9 and 10 where vias or plated pads touch each other, and those are read with their lands);
- the filled copper of zones, as saved in the board (fill the zones and save before running);
- shapes drawn on a copper layer, rounded rectangles and KiCad 11's ellipses among them: filled ones
  are copper all over, outlines and lines are copper as wide as their stroke;
- pours and drawn shapes with no net, as copper that belongs to no net: it joins nothing, but it
  carries heat and other copper has to keep its distance from it.

These it does not read yet, or reads in a simpler form. It counts the ones on your board and lists them
in the result and in the study record:

- not read: copper shapes drawn inside footprints (antennas, net ties), texts, dimensions, tables and
  barcodes on copper layers, and the arrows and other endings KiCad 11 can put on a line;
- read in a simpler form: trapezoid and chamfered pads (their whole rectangle), pads and vias with a
  shape for each layer (the top layer's), backdrilled, counterbored and countersunk holes (with the
  copper that the wider drill takes away), through-hole pads whose hole is off their middle (the hole in
  the middle) and hatched shapes (solid copper).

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

`Area` is the area the loop's current encloses, in mm², with the current shared between the copper as
the solver found it at `freq`. A loop of track on one layer encloses the area inside its centre line.
A track over a plane encloses its length times the height between the two, because the return current
gathers under the track. The study record says how much of the area lies flat on the board (bring the
parts together) and how much stands between the layers (bring the return closer). It is what the loop
radiates with and what a field passing through it picks up, so it is worth watching beside the
inductance: a pour can lower the inductance of a loop and leave its area as it was.

### In volts and megahertz

A loop that also says what switches in it is reported in the units you see on a scope:

```toml
[[loop]]
name = "EPD boost: Q2, D1, VGH cap C14"
port = "Q2:3-2"
path = ["R2:1-2", "C14:2-1", "D1:1-2"]
current_A = 1.5              # the current the switch turns off
edge_ns = 8                  # how long that current takes to fall
node_pF = 120                # the capacitance of the switch node: the switch's output, the diode, the copper
switch_kHz = 600             # how often
max_overshoot_V = 6          # optional limit, beside or in place of max_nH
max_dBuV_m = 30              # optional limit on what the loop radiates by itself (see below)
```

| Reported | It is | From |
|---|---|---|
| L × dI/dt | the voltage across the loop while the current falls in a straight line | `current_A`, `edge_ns` |
| Ring | the frequency the loop rings at against the node, 1 / (2π√(LC)) | `node_pF` |
| Damping resistance | √(L/C): the value a snubber's resistor starts from | `node_pF` |
| Overshoot | how far the switch node rises above its rail at turn-off | `edge_ns`, `node_pF`, or both |
| Energy | L I² / 2, lost at every turn-off, and in mW with `switch_kHz` | `current_A` |
| Field at 3 m | what the loop radiates by itself, to rank it against the others | `edge_ns`, `switch_kHz` |

With `edge_ns` alone the overshoot is L × dI/dt. With `node_pF` the node rings, and the overshoot is
the first peak of that ringing with nothing to damp it: I × √(L/C) when the current stops at once,
less when the edge is slow against the ring, and never more than twice L × dI/dt. Every figure comes
from the copper's inductance alone, so the parts' own inductance adds to it; the real peak is
somewhat lower than an undamped one. Take the times and the capacitance from the data sheets at the
voltage the node sits at, or from a scope: the ring frequency of a built board gives back L × C.

### Which loop is the loudest

A loop that gives `edge_ns` and `switch_kHz` also gets the field it radiates by itself, and the loops
are listed with the loudest first:

```
| Loop | L (nH) | Limit (nH) | R (mΩ) | Area (mm²) | Overshoot (V) | Limit (V) | Ring (MHz) | Result |
|---|---|---|---|---|---|---|---|---|
| EPD boost: Q2, D1, VGH cap C14 | 51.0 | 8 | 115 | 200.0 | 19.1 | 6 | 64 | OVER LIMIT |
| 5 V buck: U3, input cap C21 | 3.8 | 5 | 15 | 4.5 | 1.9 | – | – | ok |

What each loop radiates by itself, the loudest first:

| Loop | Field at 3 m (dBµV/m) | Limit (dBµV/m) | From (MHz) | Area (mm²) | Current (A) | Edge (ns) | Switched at (kHz) |
|---|---|---|---|---|---|---|---|
| EPD boost: Q2, D1, VGH cap C14 | 29.0 | – | 40 | 200.0 | 1.5 | 8 | 600 |
| 5 V buck: U3, input cap C21 | 10.6 | – | 80 | 4.5 | 2 | 4 | 1200 |
```

The loop is taken as a small loop aerial carrying a trapezoid of current. Such a loop radiates
E = 120π² × I × A / (λ² × r) at its strongest, and up to twice that with the reflection off the floor
of a test site, so the field rises with the square of the frequency. The harmonics of a trapezoid
fall with the square of the frequency beyond 1 / (π × edge). The two cancel: from that frequency up,
no harmonic radiates more than

    E = 480 × A × I × f / (c² × edge × r)

with A the loop's area, I the current, f how often it switches and r the distance, 3 m here. The
figure given is that level as a receiver reads it (rms, 3 dB below the peak), and `From` is the
frequency where it is reached; below it the field falls away at 20 dB a decade. Twice the area, twice
the current, twice as often or an edge twice as fast are 6 dB each.

Use it to rank the loops and to see what a change is worth. It is not the board's emission:

- cables and copper that the loops disturb usually radiate more than the loops do, and nothing here
  models them (common-mode current);
- a loop that rings puts a peak at `Ring` above this level, the higher the less it is damped;
- a can, a plane of another net over the loop or an enclosure takes some of it away;
- the current is taken to switch between nothing and `current_A`.

For scale, the limits for equipment in the home (CISPR 32 and FCC part 15, class B) are 40 dBµV/m at
3 m from 30 MHz; check the standard that applies to the product for its own figures. `max_dBuV_m`
is a limit of your own for one loop, to hold a layout to what it reached.

### Coupling between two loops

A loop that switches puts part of its edge across every loop near it. To see how much reaches a
sensitive input (a sensor's high-impedance node, an amplifier's input, a reference), name the input as
a loop of its own and the two in a `[[coupling]]` table:

```toml
[[loop]]
name = "sensor input: U5, R12"
port = "U5:3-2"                 # the amplifier's two inputs
path = ["R12:1-2"]

[[coupling]]
name = "EPD boost into the sensor input"
from = "EPD boost: Q2, D1, VGH cap C14"     # the loop whose current switches, a [[loop]] by its name
to = "sensor input: U5, R12"                # the loop that picks it up
max_mV = 5                                  # optional: a limit on the voltage at the victim's port
# max_nH = 0.5                              # optional: a limit on M
# freq = 10e6                               # default: the `from` loop's
```

Both loops go into one FastHenry model, each opened at its own port, and the solver gives the
impedance between the two ports. The `[[loop]]` tables are solved by themselves as well.

| Reported | It is | From |
|---|---|---|
| M | the mutual inductance: the voltage at the victim's port for each ampere per second the aggressor's current changes by, with nothing drawn at that port. It comes through the field and through any copper the loops share | the copper |
| k | M / √(L₁ L₂): 1 would be two loops that are one | the copper |
| Shared R | the resistance of the copper both loops' currents go through, at `freq` | the copper |
| At the victim | M × I / edge plus I × shared R: the most the edge puts across the victim's port while it lasts | `current_A` and `edge_ns` of the `from` loop |

```
Coupling between loops:

| Coupling | From | To | M (nH) | k | Shared R (mΩ) | At the victim (mV) | Limit | Result |
|---|---|---|---|---|---|---|---|---|
| EPD boost into the sensor input | EPD boost: Q2, D1, VGH cap C14 | sensor input: U5, R12 | 0.02 | 0.000896 | 0.000166 | 3.74 | 5 mV | ok |
```

Here a boost loop of 124 mm² switches 1.5 A in 8 ns, and an input loop of 20 mm² sits 25 mm away
from it, centre to centre: 0.02 nH between them, so 3.7 mV across the input while the edge lasts.

Each loop is closed in this model: its port's part is a bar from pad to pad like the others, and the
port is opened where that bar meets the second pad. The switch carries the current, and the victim's
input sees the field across it, so the part's own stretch belongs to both loops. That makes each
loop's own inductance here a little higher than in the loops table.

To shrink a coupling, move the loops apart (M falls with the cube of the distance once they are far
apart against their size), shrink either loop's area, turn one so its area stands at right angles to
the other's, or give the victim its own return so they share no copper. Read it with the victim's
input in mind: an amplifier for a slow signal does not pass a spike of a few nanoseconds, but it can
rectify it into an offset.

What it leaves out: the victim's port is taken as open, so a low-impedance load across it sees less;
there is no dielectric, so no coupling through the electric field (capacitance between the copper);
and the parts are shorts, as in the loops themselves. The solver works out each column of the
impedance matrix by itself and the field between loops far apart from its multipole expansion, which
the check runs at order 4 (FastHenry's own default of 2 gave a coupling 10 % out between two loops
20 mm apart). The two halves should then agree; where they differ by more than 2 % the result says
so.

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
- **The area**: the solver's own currents in every bar of the model (FastHenry's `-d grids`), summed
  as a magnetic moment and closed through the port. A fasthenry that does not write them gives the
  inductance without the area, with a note.

The model is checked against the exact copper before it is solved, so a loop the board closes is not
reported open because of the grid:

- if the copper that closes the loop runs outside the box, `margin` is raised until it is inside;
- a neck of pour that falls between grid nodes is bridged with one bar as wide as the neck, where a
  straight bar fits in the copper;
- a pad or via that lands between grid nodes is joined to the pour with one bar;
- if the grid still can't follow the copper, `mesh` is halved, down to 0.1 mm.

Each of these is written into the result as a note, so you can see when a number rests on one. A finer
`mesh` for that loop models a neck or a thermal spoke better than a single bar does.

Then the box itself is checked. The return current of a loop over a plane spreads out under the loop's
tracks, beyond its pads, and a box that cuts it off raises the inductance. So every loop is solved a second
time with the box taken half as far out again, and at least 3 mm further (`margin_check` in the result
gives that margin, its inductance and area, and how far each moved). Where the inductance moves by more
than 5 %, or the area by more than 10 % (0.8 dB of field), the wider box becomes the loop's model and is
checked in turn, up to three times, and a note names the margin to write on the loop. Write it: a later
run then starts there instead of solving the narrow boxes again.

The area settles more slowly than the inductance. The current a cut-off box forces round its edge
lies far from the loop, so it adds little inductance but a lot of area. On a made-up board, a 0.3 mm
track that runs 8 mm out from its parts and back over a pour:

| Box (mm round the pads) | 3 | 6 | 9 | 13.5 | 20 |
|---|---|---|---|---|---|
| L (nH) | 15.4 | 14.2 | 13.2 | 13.2 | 13.2 |
| Area (mm²) | 28.7 | 19.3 | 7.4 | 5.1 | 5.1 |

Watching the inductance alone, the check would stop at 9 mm with the area half as large again as it
is. That is why the area has a check of its own.

A coupling is checked the same way, with both loops' boxes widened together, until M moves by 10 % or
less (`margin_check`, with `margins_mm`). M between loops some way apart moves with the boxes more than
either loop does: on a made-up board, a loop beside the far end of another's track saw M fall to a fifth
once the pour under that track was in the box.

The check costs a second solve, on a bigger model, and more where it widens; `margin_check = false` (for
one loop or coupling, or at the top of the file) leaves it out once you know the margins they need. A
wider solve that fails, by running over the solver's 30 minutes for one, stops the check and leaves the
result from the box it had, with a note; a loop whose own solve fails is reported as an error and the
other loops still run.

### Checked by a second solver

`--cross-check` solves each loop again with [PyPEEC](https://github.com/otvam/pypeec), a PEEC solver
from Dartmouth College (MPL-2.0), and puts its answer beside FastHenry's:

```
| Loop | L (nH) | PyPEEC (nH) | Limit (nH) | R (mΩ) | Area (mm²) | Result |
|---|---|---|---|---|---|---|
| big | 51.6 | 51.5 (-0.1 %) | – | 98 | 200.0 | measured |
```

The two share nothing but the board. FastHenry gets bars and a grid of filaments over the pours; PyPEEC
gets every voxel whose centre lies in the copper as drawn, in the same box, with each part as a bar
of voxels standing just off its pads. Where they agree, neither the model nor the solver is likely to
be wrong; a note says when they are more than 10 % apart. A few percent between them is the voxels
rounding the copper's edges: `voxel_mm` (default 0.1, at the top of the file or per loop) sets their
size. It is slow on a big loop on a multilayer board, minutes where FastHenry takes seconds: the
voxels fill the box through every layer between the loop's top and bottom copper, at the thickness of
the thinnest copper.

PyPEEC is not installed with kicad-physics: `pip install pypeec`, or for the solver alone, without its
viewers, `pip install --no-deps pypeec` then `pip install scilogger scisave joblib`.

| Case | FastHenry | PyPEEC at 0.1 mm |
|---|---|---|
| 20 × 10 mm rectangle of 0.3 mm track | 51.6 nH | 51.6 nH |
| 20 mm of 0.3 mm track, 1 mm over a pour | 14.0 nH | 14.2 nH |
| The same track with the return 5 mm away on the same layer | 37.8 nH | 37.9 nH |

### Checked against

| Case | Textbook | Solved |
|---|---|---|
| 20 × 10 mm rectangle of 0.3 mm track | 53.0 nH (Grover) | 51.6 nH |
| 20 mm of 0.3 mm track, 1 mm over a pour | 13.1 nH (microstrip) plus two vias | 14.0 nH |
| The same track with the return 5 mm away on the same layer | | 37.8 nH |
| A 20 mm track over a pour that is cut in two but for a 0.2 mm neck | whole pour: 15.7 nH | 20.7 nH |

| Area of the 20 × 10 mm rectangle | 200 mm² | 200.0 mm² |
| Area of the track over the pour, at 10 MHz | 20 × 1 mm standing between the layers | 20.0 mm² standing, 2.6 flat |
| The same at 1 kHz, where the return spreads over the pour | the same standing | 20.0 mm² standing, 6.3 flat |
| Area with the pour cut in two but for the neck | whole pour: 21.4 mm² | 42.6 mm² |

| Coupling between two 20 × 10 mm rectangles of 0.3 mm track, side by side | Neumann's formula | Solved |
|---|---|---|
| 2 mm apart | 3.25 nH | 3.26 nH |
| 5 mm apart | 1.34 nH | 1.34 nH |
| 20 mm apart | 0.149 nH | 0.149 nH |
| Two loops that share 10 mm of a 0.3 mm return track, at 10 kHz | 16.4 mΩ (its DC resistance) | 16.4 mΩ |

These run as tests (`pytest`); they skip where `fasthenry` isn't installed. The overshoot formula is
tested against the same circuit stepped through time, and the field against the harmonics of a
trapezoid taken from the wave itself, each radiated as a small loop: none is above the level given,
and the strongest beyond the corner is within 1 dB of it.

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

## Heat

A regulator's tab on a pour that turned out too small, a sense resistor on an island with two vias to
the plane, a row of LEDs on a metal-core board: how hot they run is set by the copper around them.
Say what each part gives off and what air the board sits in. The check solves the whole board in
steady state, every layer and every via, and reports the temperature of the copper, where the
hottest point is, and each part's pads. Give a case a limit and the check fails when layout makes it
worse.

![A heat case's page in the study record: the temperature of the copper on each layer, the pads of
the parts that give off the heat, and the hottest point](docs/heat-figure.png)

A `[[heat]]` table is one case:

```toml
[[heat]]
name = "Transmitting, in a closed case at 40 °C"
watts = { "U2:2" = 0.35, "U1" = 0.25 }       # what each part gives off: a part, or pads of it
rails = ["3V3: regulator to the module and the sensor"]    # add the heat these rails make in their copper
ambient_C = 40               # the air around the board (default 25)
h_W_m2K = 8                  # what each face loses to that air, per m2 and kelvin (default 10)
junction_K_W = { "U2:2" = 30 }     # from those pads up to the junction, from the data sheet
max_C = 85                   # the hottest copper anywhere on the board
part_max_C = { "U2" = 125 }  # a part: its junction where one is given, else its hottest pad

[thermal]                    # optional: defaults for every case, and what the board is made of
mesh = 0.5                   # mm grid the board is cut into (default 0.5)
plating_um = 20              # wall of a plated hole (default 20)
laminate_W_mK = 0.3          # the laminate's conductivity (default 0.3)
```

**The heat.** A `watts` key is a part (`U1`: the heat is shared between its pads by their area) or
pads of it (`"U2:2"`, `"Q1:5,6,7,8"`: for a part that sheds its heat through a tab or an exposed
pad, name that pad). Take the watts from the part's losses at the load you care about: a regulator's
drop times its current, a sense resistor's I²R, a switch's conduction and switching loss.
`rails = true` adds the copper loss of every `[[rail]]` of the file, at the place in the copper
where it is made; a list of names adds those rails only. Rails that describe the same copper under
two different loads would be counted twice, so name the ones that belong to the case.

**The air.** Each face of the board loses `h_W_m2K` watts per square metre for each kelvin it is
above `ambient_C`. These are rough figures to start from, and the largest unknown in the result:

| Where the board is | `h_W_m2K` | `ambient_C` |
|---|---|---|
| Open, still air | 10 (convection and radiation together) | the room |
| Inside a small closed case | 5 to 8 | the air inside the case, which is warmer than the room |
| Moving air from a fan | 25 and up | the air that reaches the board |
| A face pressed to a cold plate or a case wall through a thermal pad | 500 to 2000 on that face | the plate |

`h_top_W_m2K` and `h_bottom_W_m2K` set the two faces apart. All of these can go in `[thermal]` as
defaults or in a case.

**The limits** are `max_C` (the hottest copper), `max_rise_K` (the same, over the air) and
`part_max_C`, where a key is a part or a pattern (`"C*" = 85`). With `junction_K_W` for a part, its
junction is its pads' temperature plus its watts times that figure; use the data sheet's
junction-to-board or junction-to-case (bottom) value for the pads you named.

### A metal-core board

KiCad's stack-up has no place for the thin insulation between the copper and the metal, so say it in
the sidecar file:

```toml
[thermal.metal_core]
layer = "dielectric 1"       # the stack-up layer that is the metal, with all its sheets (found by
                             # itself when its material is named for aluminium)
W_mK = 150                   # the metal
insulation_um = 100          # the layer between the copper and the metal
insulation_W_mK = 2.0
```

Where the stack-up names a material as aluminium and the table is missing, these values are assumed
and the result carries a note that says so. Any other material can be given a conductivity of its own:
`materials = { "Rogers 4350B" = 0.69 }` in `[thermal]`, by the material's or the layer's name. The name
of a layer pressed from several sheets stands for all of them; one of them is `"dielectric 1, sheet 2"`.

### What is modelled, and what isn't

- **The copper of every net on every layer**, cut into the cells of `mesh`. Cells on the copper's
  edge are cut to the exact copper, as for the rails, so two nets side by side stay apart however
  coarse the grid is, and a track narrower than a cell carries what its copper can. Copper is taken as
  390 W/(m K).
- **The sheets between the copper layers**, from the board's stack-up: each has one temperature per
  cell and carries heat along itself and through itself. Where a layer has no copper, heat passes
  from the sheet above to the sheet below.
- **Vias and plated holes**: the copper of the barrel, with a wall of `plating_um`, between the
  layers the hole joins.
- **The air**: both faces of the board, copper and bare laminate alike. The edges are left out.
- **Not modelled**: the parts' own bodies and the air they shed heat to, heat sinks, and wires and
  connectors that carry heat off the board, all of which make the real board cooler; heating of the
  air, which makes it warmer (give the case the air's real temperature); solder mask; anything that
  changes with time (for a pulsed load, give the average power). Copper's resistance rises with
  temperature, and the rails are not solved again at the temperature found: the result says so when
  the difference matters.

The answer is a steady state and an estimate. `h_W_m2K` is known to perhaps 30 %, and the rise over
the air scales with it almost one for one, so use the check to compare layouts, to find the hot spot
and to see how the heat leaves, and keep a margin on the limit.

The copper's detail is exact on any grid, but the temperature near a small hot pad is only as sharp
as the grid: on a coarse one it reads low. So every case is solved a second time on a grid twice as
coarse, and the record says how far the hottest point moved. When it moves by more than 5 % of its
rise, the result carries a note that says which `mesh` to set. `mesh_check = false` turns that off.

### Checked against

On 35 µm copper, each face losing 10 W/(m² K) unless said:

| Case | Textbook | Solved |
|---|---|---|
| 0.1 W spread over a 20 mm square of pour, the same square on the other side of the board | top 12.82 K, bottom 12.18 K | 12.82, 12.18 K |
| A strip of pour 60 × 3 mm heated at one end, air on one face: at the start, half way, the far end | 9.69, 4.99, 3.70 K (a fin) | 9.66, 5.00, 3.70 K on a 0.5 mm grid; within 0.3 % on 1 and 0.25 mm |
| A round 2 mm source of 0.1 W in an 80 mm square of pour, one face losing 100 W/(m² K): at its edge | 3.04 K (a disc in an endless fin) | 2.93, 3.05 K on a 0.5, 0.25 mm grid |
| The same, 3 and 10 mm from its centre | 1.79, 0.613 K | 1.78, 0.610 K on a 0.5 mm grid |
| 0.5 W over a 20 mm square of copper on 0.1 mm of 2 W/(m K) insulation on 1.5 mm of aluminium, on a cold plate | 1.311 K | 1.311 K |
| Two 5 mm squares of two nets 0.2 mm apart on a 1 mm grid, one heated, laminate that carries nothing | the other stays cold | the other rises less than 0.01 % as much |

These run as tests. The round source shows the limit described above: on the 0.5 mm grid its edge
reads 4 % low.

On three real boards (two of four layers, one of six) the same heat was also given to the
[KiCad_Thermal_Sim](https://github.com/poealex/KiCad_Thermal_Sim) plugin, which works from a raster
of the copper. The hottest point is at the same pad in both. Its rise here is between 4 % below and
12 % above the plugin's, and above it on the two boards where the hot pad stands on a small island
of copper; the plugin's own answer for one such pad rose by 13 % when its raster was halved. On two
of the boards the hottest rise on the default 0.5 mm grid was 2 and 4 % below the result on a
0.25 mm grid. No result has been compared with a measurement yet.

A four-layer board of 80 × 100 mm is 150 000 nodes at 0.5 mm and takes about 10 s; a six-layer
board of 90 × 80 mm is 260 000 nodes and takes about 25 s. A grid of 0.25 mm takes five to eight
times as long.

## Return paths

A signal's return current runs in the plane next to its track, right under it. Where that plane has a
slot, a gap between two pours or an edge under the track, the return has to go round, and the loop
that opens is what radiates, picks up noise and couples into its neighbours. A row of vias whose
clearances have merged into a slot, a split between two grounds, a plane pulled back for an antenna:
none of them is a DRC error, and all of them are easy to route a track across without seeing it.

`kicad-physics returns BOARD` finds those places from the copper. It needs no sidecar file and solves
nothing, so it takes seconds on any board.

![A layer's page in the return-path record: the plane copper next to the layer, its tracks, and the
stretches with no plane under them, numbered as in the table](docs/returns-figure.png)

For each copper layer, the planes are the pours on the copper layer above and the one below. Every
track is checked against them, and each stretch with no plane under it is one of these:

| It | Means | Listed when |
|---|---|---|
| crosses a split | the track leaves one piece of plane and comes down over another, of another net or of the same one: the return has no way across on that layer | always |
| crosses a gap | it crosses a hole in one piece of plane; the return goes round the hole, and the record gives the way round in mm | the way round is `min_way_mm` (2) or more, which leaves out the clearance of a single via or pad |
| runs off the plane | it leaves the plane's edge and stays off | the run is `min_run_mm` (2) or more |
| changes layer with no return path close by | a via takes it between two layers whose planes are not the same piece of copper, so the return has to change plane too. Where both planes are on one net, it does that through a via of that net; where they are not (ground on one side, a supply on the other), through a part between the two nets, which is a decoupling capacitor | the nearest such via or part is further than `via_reach_mm` (5) |

The numbers in the table are the numbers on the drawings. A `[returns]` table in the sidecar file is
optional, and so is every entry in it:

```toml
[returns]
planes = ["GND", "+3V3"]     # the nets whose pours are return planes (default: every pour of 50 mm² or more)
nets = ["/usb/*", "SPI_*"]   # the tracks to screen, by net name or pattern (default: all)
ignore = ["LED_*"]           # tracks to leave out
accept = ["ANT_EN"]          # findings on these nets are looked at and accepted: shown, not counted
max_listed = 0               # limit: fail when more findings than this are not accepted
min_way_mm = 2.0
min_run_mm = 2.0
via_reach_mm = 5.0
plane_mm2 = 50
```

Tracks on a plane's own net are not screened. Without `max_listed` the check lists and never fails.
With the table in the sidecar file, `kicad-physics all` runs the screen too and `status` looks for
its record. A sensible way in: run it once, fix what matters, put what you have looked at and can
live with under `accept` or `ignore`, and set `max_listed = 0` so that a later layout cannot add one
unseen.

### What it is, and what it isn't

- It is a screen of the copper's shape. It says where a return path is broken, not what that costs:
  for a number, name the loop in a `[[loop]]` table (in the loop check's own table above, a 20 mm
  track goes from 14 to 38 nH when its return is moved 5 mm away).
- Every net is treated alike. A reset line across a split matters little and a clock matters a lot:
  use `nets` and `ignore` to say which are which.
- A plane is poured copper on the next copper layer up or down. A track with planes on both sides
  is covered where either has copper under it; a change from one to the other under way is not
  reported. Copper on the track's own layer beside it does not count, and neither does a plane
  two layers away.
- The way round a gap is measured along the gap's edge, which is the path the return takes when the
  hole is a simple shape and somewhat more than it needs for a hole with a waist.
- A via counts as a layer change when tracks of its net end on it on two layers. The plane beside
  each layer is the one found within 1 mm of the via's land. A part "between two nets" is any part
  whose pads are on just those two nets; the record names it, so you can see that it is a capacitor.
- `via_reach_mm`, `min_way_mm` and `min_run_mm` are judgement, not physics: the faster the edges on
  a net, the smaller they should be.

Boards with a known answer run as tests: a track across the middle of a 12 × 1 mm slot (13 mm
round), near its end (3 mm), over a single clearance hole (counted, not listed), from one pour to
another, off a plane's edge, and layer changes with a return via 2 and 8 mm away, beside one plane,
and between planes of two nets with a capacitor 3 and 9 mm away.

## Impedance

A track and the plane next to it are a transmission line. A USB pair should be 90 Ω, an antenna feed
50 Ω, and a line that is not reflects part of every edge. The fab's calculator gives the width for a
target on a given stack-up; it cannot say whether the board was routed that way, all the way: the
neck-down at a connector, the stretch where a pair runs apart, the slot in the plane the line crosses,
the layer where the same width means another impedance.

`kicad-physics impedance BOARD` reads that off the board. It walks each line's tracks as routed, a
quarter of a millimetre at a time, and takes what is there: the track's width and thickness, the
nearest plane under it and over it (through the stack-up saved in the board), a pour beside it on its
own layer, the solder mask, and for a pair the gap to the other track. Every cross-section that
turns up is solved as a field problem, and the line is listed by how much of its length has which
impedance.

```toml
[[line]]
name = "USB to the connector"
pair = ["USB_DP", "USB_DN"]      # the two nets of one pair: the target is differential
ohm = 90                         # optional; without it the line is listed and never fails
# tolerance_pct = 10             # a stretch is on target within this (default 10)
# allow_pct = 10                 # the share of the line's length that may be off target (default 10),
# allow_mm = 4                   # or a length, which wins over allow_pct

[[line]]
name = "Antenna feed"
nets = ["ANT_FEED"]              # single tracks: net names or patterns, each solved on its own
ohm = 50

[impedance]                      # optional, and so is every entry
planes = ["GND", "+3V3"]         # the nets whose pours are planes (default: every pour of 50 mm² or more)
er = 4.3                         # permittivity taken where the stack-up names none
mask_um = 20                     # solder mask over the outer layers (default: the stack-up's own; 0 for none)
mask_er = 3.3
```

```
$ kicad-physics impedance hw/tag-board/tag-board.kicad_pcb
| Line | Target (Ω) | Routed at (Ω) | Off by (%) | Length (mm) | Off target (mm) | Allowed (mm) | Result |
|---|---|---|---|---|---|---|---|
| USB to the connector (pair) | 90 | 92.0 | +2.3 | 30.1 | 2.9 | 3.0 | ok |
| Antenna feed | 50 | 64.4 | +28.7 | 3.2 | 3.2 | 0.3 | OVER |
```

"Routed at" is the impedance of the cross-section most of the line has. The record lists them all,
longest first, and draws the line with the stretches that are off its target marked:

![A line's page in the impedance record: where the pair runs, with the stretch over a slot in its
plane and the fan-out at the IC marked as off target, and the cross-section most of it has, to
scale](docs/impedance-figure.png)

| # | Layer | Its plane | Width (mm) | Gap (mm) | Pour beside it (mm) | Length (mm) | Ω differential | Off target (%) |
|---|---|---|---|---|---|---|---|---|
| 1 | F.Cu | In1.Cu (`GND`) 0.2 mm below | 0.23 | 0.15 | – | 27.2 | 92.0 | +2.3 |
| 2 | F.Cu | In1.Cu (`GND`) 0.2 mm below | 0.23 | 0.75 | – | 1.3 | 117.3 | +30.3 ✗ |
| 3 | F.Cu | In2.Cu (`+3V3`) 1.235 mm below | 0.23 | 0.15 | – | 0.8 | 108.7 | +20.7 ✗ |

Row 2 is the fan-out to the IC's pads and row 3 is 0.8 mm over a slot in the ground plane, where the
nearest plane is the supply plane on the far side of the core. A line fails when more of its length
is off target than `allow_pct` or `allow_mm` lets through, because a real line always has a
breakout and a short one does no harm: what matters is how its length compares with the edge (a
150 ps edge is about 25 mm long on FR4, and a stretch much shorter than a sixth of that is hardly
seen). For a line that fails, the record says what width would meet the target on the longest
stretch that is off it; here the antenna feed would be 50 Ω at 0.34 mm instead of 0.2 mm.

For a pair the record also gives each track's routed length and the difference between them in mm
and in picoseconds, and for every line the delay along its tracks.

### What is modelled, and what isn't

- The stack-up is the one saved in the board (Board Setup, Physical Stackup): the thickness of every
  copper and dielectric layer, each dielectric's permittivity and the solder mask's thickness. A
  board with no stack-up saved is refused. The permittivities are taken as given; FR4's falls by
  several percent from 1 MHz to 1 GHz, and the fab's figure at the signal's frequency is the one
  that counts.
- A plane is poured copper of another net under or over the track's centre line, on the nearest
  layer that has it: where the next layer is cut away, the one beyond it is found. Copper foil
  stands on a core and is pressed into the prepreg, so on an inner layer the track's own height is
  taken out of the prepreg side; on an outer layer it stands in the air under the mask.
- A pour on the track's own layer counts when its edge is within four plane distances of the
  track, on either side or both; further away it changes the answer by less than half a percent.
- A pair is solved as a pair, with the gap it has at each step, up to a gap of 1 mm or five track
  widths. Beyond that its tracks are solved one at a time and the row says `apart`; the differential
  impedance is then twice the single one. Both tracks are taken to have the same width.
- Vias, pads and bends are not in it, and neither is the end of a track inside the hole the planes
  leave round its own via or drilled pad: that length is counted and named, not judged.
- A track's sides are taken as upright (etching leaves the top a little narrower), and a plane that
  ends close beside a track, without the track leaving it, still counts as a whole plane.
- Loss is not solved, so nothing here depends on frequency.

### Checked against

| Case | Textbook | Solved |
|---|---|---|
| Thin strip midway between two planes of εr 4.3: 0.1 and 0.2 mm wide with the planes 0.6 mm apart, 0.6 mm wide with them 0.4 mm apart | 79.05, 59.47, 23.41 Ω: exact (Cohn) | 79.00, 59.43, 23.39 Ω |
| Two thin strips between two planes, odd and even mode | exact (Cohn) | within 0.07 % |
| Thin strip on 0.23 mm of εr 3.9 over a plane, air above | 79.99 Ω (Hammerstad and Jensen, good to 0.2 %) | 79.90 Ω |
| The same 0.4 mm wide on 0.2 mm, and 0.1 mm wide on 1.0 mm | 51.42, 162.03 Ω | 51.36, 161.76 Ω |
| Thin strip with ground 0.2 mm away on both sides and a plane 0.23 mm under it | 75.1 Ω (the grounded coplanar formula, good to a percent or so) | 74.6 Ω |

`tests/test_tline.py` runs these. No measurement on a built board stands behind the numbers yet: a
test coupon from the fab, or a TDR on the first boards, is what would.

## Clearance

KiCad holds any two nets of a net class the same distance apart. What a board needs depends on the
voltage between the two pieces of copper and on where they are: 60 V may run 0.13 mm from a logic
track when both are under solder mask, needs 0.5 mm at the open copper of a pad, and 0.1 mm inside
the board. One number for a net class is either too tight for the pads or wastes the room everywhere
else.

`kicad-physics clearance BOARD` takes the nets' voltages, measures the gap between the copper of
each of those nets and all the copper near it at another voltage, layer by layer, and holds every gap
against the spacing IPC-2221B's table 6-1 asks for that voltage in that place. It then writes the
same demands as KiCad custom rules, so that KiCad's own DRC and its router hold the board to them
from then on.

```toml
[clearance]
volts = { "VBUS" = 60, "SW" = 60, "GATE" = 12 }   # net names or patterns; a net not named is at 0 V
# coated = true           # tracks and pours on the outer layers are under solder mask (default true)
# conformal = false       # the assembled board gets a conformal coating
# altitude_m = 0          # where it is used: above 3050 m bare copper needs more
# accept = ["D1"]         # parts whose own pads are closer than asked, looked at and accepted
# rules_above_mm = 0.2    # write a KiCad rule only for a spacing above this
```

Give each net the highest voltage it sees against the nets left at 0 V, DC or AC peak, ringing and
surges included. Two nets with voltages are held to the difference between them, and two nets at the
same voltage are not compared.

```
$ kicad-physics clearance hw/driver-board/driver-board.kicad_pcb
| Net | V | Closest call | Apart by (V) | Spacing (mm) | Needs (mm) | Rule | Layer | At (mm) | Result |
|---|---|---|---|---|---|---|---|---|---|
| `GATE` | 12 | no copper at another voltage within 0.4 mm | – | – | – | – | – | – | ok |
| `SW` | 60 | to `GND`: pad D1:1 and pad D1:2 | 60 | 0.400 | 0.5 | A6 | F.Cu | 126.5, 106.8 | TOO CLOSE in 1 place |
| `VBUS` | 60 | to `SENSE`: pad J1:1 and a track | 60 | 0.300 | 0.5 | A6 | F.Cu | 104.0, 106.8 | TOO CLOSE in 1 place |

2 places closer than IPC-2221B table 6-1 asks.

| # | Between | Apart by (V) | Layer | It is | Spacing (mm) | Needs (mm) | Rule | At (mm) |
|---|---|---|---|---|---|---|---|---|
| 1 | `SENSE` and `VBUS` | 60 | F.Cu | a track and pad J1:1 | 0.300 | 0.5 | A6: at a pad, bare, up to 3050 m | 104.0, 106.8 |
| 2 | `GND` and `SW` | 60 | F.Cu | pad D1:2 and pad D1:1 | 0.400 | 0.5 | A6: at a pad, bare, up to 3050 m | 126.5, 106.8 |
clearance: KiCad rules at hw/driver-board/driver-board.physics/clearance/clearance.kicad_dru
```

![The clearance record's drawing: the copper of the nets with a voltage on each layer, the other
copper behind it, and the two places that are too close, numbered as in the table](docs/clearance-figure.png)

The first table has a row for each net with a voltage and its closest call, which is the place with
the least room to spare, not the smallest gap. The second lists every place that is too close, once
for each two nets, layer and column of the table, at its tightest spot. Place 1 is a track to move.
Place 2 is the two pads of one diode: its package sets that gap and no layout can widen it. The
choices there are a larger package, a conformal coating (0.13 mm at a coated pad), or, when the part
is rated for the voltage across it and that is good enough for the product, the part's name under
`accept`, which shows the place and no longer fails on it. Only the pads of one part can be accepted.

### The rules for KiCad

`clearance.kicad_dru` in the record holds a rule for each two voltages, for the inner layers, the
outer layers and the pads:

```
(rule "kicad-physics: 60 V to 0 V, at pads on the outer layers (A6, 60 V apart)"
  (layer outer)
  (condition "(A.NetName == 'SW' || A.NetName == 'VBUS') && (B.NetName != 'GATE' && B.NetName != 'SW' && B.NetName != 'VBUS') && (A.Type == 'Pad' || B.Type == 'Pad')")
  (constraint clearance (min 0.5mm)))
(rule "kicad-physics: 60 V to 12 V, at pads on the outer layers (A6, 48 V apart)"
  (layer outer)
  (condition "(A.NetName == 'SW' || A.NetName == 'VBUS') && (B.NetName == 'GATE') && (A.Type == 'Pad' || B.Type == 'Pad')")
  (constraint clearance (min 0.4mm)))
```

Paste them into the project's custom rules (Board Setup, Custom Rules) below the rules that are
there, because in KiCad the last rule that fits wins. Zones filled after that keep these distances
too. A custom rule replaces a net class's clearance even where it asks for less, so no rule is
written for a spacing the project already asks for: the bar is the largest clearance of a net class
in the `.kicad_pro` beside the board, 0.2 mm when there is none, or `rules_above_mm`. The 0.13 mm
that 60 V needs under solder mask is such a spacing here. The check itself measures every gap
against the table whatever the rules say. The rules name the nets as they are on the board today:
run the check again after nets are added or renamed.

### What it is, and what it isn't

- The spacings are IPC-2221B's table 6-1, printed in every record. Every cell of
  `checks/clearance.py`'s table, and the row per volt above 500 V, matches the copy of table 6-1 in
  [Altair's Pollex documentation](https://help.altair.com/pollex/topics/pollex/verification/dfe_ipc_material_r.htm),
  including its worked example (B1 at 600 V: 0.50 mm).
- Revision C of IPC-2221 (2023) changed the columns: solder mask is named in B4, B5 and A8 are new,
  B3 covers vacuum, and [Altium reports](https://resources.altium.com/p/using-an-ipc-2221-calculator-for-high-voltage-design)
  that the step above 500 V changed too. This check follows revision B. Use it where your drawings
  call up 2221B; under 2221C, hold the record against that table.
- It is not a safety standard's creepage and clearance. Mains, and anything a person can touch that
  must stay safe after a fault, need IEC 62368-1 or the standard of the product, with its pollution
  degrees and material groups. This check is for function: that 60 V and 3.3 V do not arc or track
  across a working board.
- Inside the board the column is B1. On the outer layers, tracks, vias and pours are taken as under
  solder mask (B4), or bare with `coated = false` (B2, and B3 above 3050 m). A pad is open copper
  whatever covers the tracks (A6; A7 with `conformal = true`; B3 above 3050 m; on a bare board the
  larger of A6 and B2). The tool does not know of a via left open or a track whose mask is opened:
  such copper needs the pad's spacing.
- The gap is the shortest way between the two shapes on one layer. Spacing from layer to layer
  through the laminate is not judged, and neither is a slot milled between two conductors, which
  lengthens the way along the surface.
- Copper with no net is at 0 V here. The board's edge, mounting hardware and the parts themselves
  (a heat sink, a tall capacitor's can) are not in it.

### Checked against

KiCad's own DRC, with the generated rules pasted in, on boards made for it: tracks, pads, vias,
pours and drawn copper just under and just over each kind of rule, on outer and inner layers, with
two voltages besides zero, and with net names that carry slashes, braces and spaces. KiCad 10.0.7
reported the same places as the check, each with the same spacing asked and the same gap measured.
The same comparison on two real boards, a single-layer one in KiCad 9.0.8 and a six-layer one in
KiCad 10.0.7 with its project's own rules above the generated ones, gave the same places and gaps
within 0.001 mm. KiCad 9.0.9, 10.0.9 and 11.0.0 RC1, each given the same made board with the same
rules, reported the same places as each other and as the check. A zone refilled by KiCad 10.0.7 with
the rules in place kept 0.8 mm from a 400 V track and 1.5 mm from its pad, where it had filled to
0.2 mm without them.

To repeat it on your board, run `kicad-cli pcb drc --all-track-errors`: without that option KiCad
reports one clearance error for each track, and it stops counting at 499 of them.
`tests/test_clearance.py` holds the check to gaps drawn at known distances, and `tests/test_kicad.py`
makes the comparison with KiCad on a smaller board wherever there is a `kicad-cli`.

## Keep-outs

A chip antenna's data sheet draws an area that must hold no copper: no ground under it, no tracks
past it, on any layer. KiCad's rule areas keep the router and the zone filler out of an area, on the
layers they were drawn on. The usual mistake is not copper inside a rule area. It is a rule area that
was drawn on the top layer only, or a little too small, or never: the planes on the inner layers then
run under the antenna and nothing objects.

`kicad-physics keepout BOARD` asks the question from the data sheet's end. You give the area, and it
lists the copper inside it, tracks, pads, vias and pours of every net and of none, on every copper
layer.

```toml
[[keepout]]
name = "Chip antenna"
around = "ANT1"                  # the box round this part's pads,
margin_mm = 3                    # widened by this much on every side
# box = [130.6, 99.4, 141.4, 106.6]   # or a box in board millimetres: x0, y0, x1, y1
# area = "ANT_KEEPOUT"           # or the outline of the rule area that has this name in KiCad
allow_nets = ["ANT_FEED"]        # copper that belongs inside: the feed,
allow_parts = ["C9"]             # and the pads of the matching parts
# layers = ["F.Cu", "In*"]       # judge only these layers (default: all copper layers)
# max_mm2 = 0                    # copper let through, summed over the layers (default: none)
```

```
$ kicad-physics keepout hw/tag-board/tag-board.kicad_pcb
| Keep-out | Area | Size (mm) | Layers | Copper inside, all layers (mm²) | Where | Nearest copper outside (mm) | Result |
|---|---|---|---|---|---|---|---|
| Chip antenna | 3 mm round the pads of ANT1 | 10.8 × 7.2 | 4 | 78.20 | In1.Cu: `GND` (a pour); In2.Cu: `+3V3` (a pour); B.Cu: `LED_K` (a track) | 6.40 on F.Cu | COPPER INSIDE |
```

![A keep-out's drawing: one panel per layer round the antenna, with the ground plane's notch too small
on In1.Cu, the supply plane not notched at all on In2.Cu, and a track passing under the antenna on
B.Cu](docs/keepout-figure.png)

The top layer is clear and was the only one anybody looked at. The ground plane's notch stops 1.4 mm
short of the area, the supply plane has no notch, and a track runs under the antenna on the bottom.
The record has a row for each layer, with the nets and what of each is inside, and for a clear layer
how far outside the area its nearest copper is, which is the room left before it stops being clear.

The pads of the part an area is drawn `around` never count. Everything else has to be allowed by
name: a ground pour that reaches a matching capacitor's pad inside the area is exactly what this is
for. `around` knows the part's pads, not its body or its courtyard: take the margin from the data
sheet's drawing measured from the pads, or give the area as a `box`. With `area`, the outline comes
from the rule area of that name in the board (name it in its properties), which keeps the tool and
KiCad on one outline; the check still looks on every layer, whichever layers the rule area is on.

What it does not do: it does not know what the area is for, so it cannot say how much a piece of
copper matters to an antenna's tuning or pattern, and it reads no copper drawn inside a footprint,
which is what a printed antenna is made of. It is a statement about the copper, with a drawing, to
file next to the antenna's data sheet.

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
    loop1_EPD_boost__Q2__D1__VGH_cap_C14.png      one drawing per loop,
                                                  and one per coupling
    inputs/          the sidecar file and the FastHenry input of each loop and coupling
  rails/
    report.html  report.md  summary.json
    rail1_3V3__regulator_to_the_module_and_the_sensor.png      one drawing per rail,
                                                               and two per sense resistor
    inputs/          the sidecar file
  thermal/
    report.html  report.md  summary.json
    heat1_Transmitting__in_a_closed_case_at_40__C.png        one drawing per case
    inputs/          the sidecar file
  returns/
    report.html  report.md  summary.json
    returns_F_Cu.png                                           one drawing per layer with tracks
    inputs/          the sidecar file, when there is one
  impedance/
    report.html  report.md  summary.json
    line1_USB_to_the_connector.png                             one drawing per line
    inputs/          the sidecar file
  clearance/
    report.html  report.md  summary.json
    clearance.png                                              the nets with a voltage, layer by layer
    clearance.kicad_dru                                        the same demands as KiCad custom rules
    inputs/          the sidecar file
  keepout/
    report.html  report.md  summary.json
    keepout1_Chip_antenna.png                                  one drawing per keep-out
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
| `--case TEXT` | `thermal`, `all`: only heat cases whose name contains TEXT (repeatable) |
| `--line TEXT` | `impedance`, `all`: only lines whose name contains TEXT (repeatable) |
| `--keep DIR` | `loops`, `all`: keep each loop's FastHenry input in DIR |
| `--fasthenry PATH` | `loops`, `all`: the solver binary |
| `--jobs N` | `loops`, `all`: loops solved at once (default 2) |
| `--cross-check` | `loops`, `all`: solve each loop again with PyPEEC and show how far apart the two are |

A run narrowed with `--loop`, `--rail`, `--case` or `--line` prints its result and leaves the board's
study record as it is, so that record always covers every loop, rail, case and line; with `--out DIR`
the part is written there.

Exit code 0: every check passed. 1: a net is split, a loop, a coupling, a rail, a sense tap, a heat case or a line
is open, in error or over its limit, the return-path screen lists more than `max_listed`, copper is
closer than its voltage allows, a keep-out has copper in it, or for `status` a record is missing,
failing or stale. 2: the board, the sidecar file or the solver couldn't
be used.

Results go to standard output. The `study record at` lines and notes about the run go to standard
error, so the output can be piped into a file or a CI summary.

## In CI

```yaml
- run: pip install git+https://github.com/aqsnyder/kicad-physics
- run: kicad-physics fasthenry
- run: kicad-physics all hw/my-board/my-board.kicad_pcb --out physics | tee -a "$GITHUB_STEP_SUMMARY"
  shell: bash        # bash runs with pipefail, so the step fails when a check does
- uses: actions/upload-artifact@v7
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
The tests of the reader, the self-test, the return paths, the clearances and the keep-outs run on each
board three times, as KiCad 9, 10 and 11 save it. `tests/test_kicad.py` compares the reader, the
self-test and the clearance rules with KiCad itself, on its demo boards and on boards made here. It
needs a `kicad-cli` of KiCad 9, 10 or 11 on `PATH` (or named in `KICAD_CLI`) and skips itself without
one; CI runs it in KiCad's own images. Changes are listed in [CHANGELOG.md](CHANGELOG.md).

## Licence

kicad-physics is MIT licensed.

FastHenry is a separate program and is not part of this project. Its source files carry M.I.T.'s 1994
terms, which permit use, copying and modification "for internal, noncommercial purposes" and prohibit
distribution without M.I.T.'s written consent. So kicad-physics ships no FastHenry code and no
FastHenry binary: `kicad-physics fasthenry` fetches the source from its public repository and builds
it on your machine, and whether your use fits those terms is for you to check. A second solver under
an open licence is planned so that the loop check does not depend on it.
