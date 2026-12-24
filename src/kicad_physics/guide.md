# Running a study with kicad-physics

For a person or an agent working on a KiCad board. `kicad-physics guide` prints this text.

## The order of work

1. **See where things stand.** `kicad-physics status BOARD.kicad_pcb` says, without running anything,
   whether each check has a study record, whether it passed, and whether it was made from the board
   file and the sidecar file as they are now. A record marked STALE describes an older board.
2. **Change the layout, fill the zones, save.** The tool reads the copper as saved in the file,
   pour fill included. A board saved with unfilled or out-of-date zones gives results for copper
   that isn't there.
3. **Try the change against the record.** `kicad-physics all BOARD.kicad_pcb --no-record` runs every
   check and, under each table, says what moved since the record in `BOARD.physics/`, without
   touching that record. Repeat steps 2 and 3 until the layout is where you want it. `--loop TEXT`,
   `--rail TEXT`, `--case TEXT` or `--line TEXT` narrows a run to the loops, rails, heat cases or
   lines whose name contains TEXT.
4. **Record it.** `kicad-physics all BOARD.kicad_pcb` writes the records. Commit them in the same
   commit as the board file, so the record's board checksum matches the board beside it.

## Before you trust a number

- **Run the self-test first** (`all` does). Every check works from the copper the reader finds. A net
  listed as SPLIT is either unrouted or copper the reader missed. Give it KiCad's own answer:
  `kicad-cli pcb drc --format json -o drc.json BOARD.kicad_pcb`, then `--drc drc.json`. A net that
  KiCad calls connected and the self-test calls split is a reader gap: don't use results on that net.
- **Read the reader notes.** A line `not read: N ...` names copper the tool did not take in (shapes
  drawn inside footprints, for one) or, where it says `read with` or `read as`, took in a simpler form.
  If the loop you are studying runs through such copper, its number is wrong.
- **Read the notes on each loop.** `margin raised` is harmless: the box grew to hold the copper that
  closes the loop. `neck(s) ... bridged with a single bar` and `connection(s) to a pour ... modelled as
  a single bar` mean the number rests on an approximation there. Set a smaller `mesh` for that loop
  and run it again; if the inductance moves by more than a few percent, keep the smaller mesh.
  Every loop is also solved again in a box further out (`margin_check`), because a box that cuts off
  the return current spreading in a pour raises the inductance, and the area even more. Where the
  inductance moves by more than 5 % or the area by more than 10 %, the wider box is kept and checked
  in turn, and the note `the box was taken out from A to B mm` names the `margin` to write on the
  loop so later runs start there. `still moves` means it never settled: set a larger `margin`
  yourself. A coupling is checked the same way, with both loops' boxes widened, and settles when M
  moves by 10 % or less; its note names the margin for each loop. `the box check stopped` means the
  wider solve failed, most often by running over the solver's time: the result stands, from the box it
  had, and may read high. A solve that fails outright makes that loop or coupling `error`, and the
  rest of the run goes on.
- **Read the notes on each rail.** Every rail is solved twice, on its grid and on one twice as
  coarse, and `mesh_check.moved_pct` says how far the drop moved. A note `the drop moves N % between
  ...` means the copper has detail the grid does not settle (a neck, the end of a slot, a short narrow
  bridge): set the `mesh` it names for that rail and run again.
- **Read the notes on each heat case.** A case is solved twice as well, and `the hottest point's rise
  moves N % between ...` names the `mesh` to set. `taken as a metal core, with values that are assumed`
  means the insulation and the metal were guessed: get them from the board's data sheet and set
  `[thermal.metal_core]`, because the answer scales with them. `the rails were solved with their
  copper at ...` means the copper is hot enough to raise its own loss: set `temp_C` for the rails to
  the temperature found and run again.
- **`open` is a finding, not an error.** The message names the hop with no copper. Either the path is
  written wrong (check each step's pads and nets) or the board does not join those pads.

## Naming a loop

A loop goes in `BOARD.physics.toml` as a `[[loop]]` table: `name`, `port`, `path`, and `max_nH` once
you know what the layout should hold. A step is `REF:PAD-PAD`. Start at the port and follow the
current: it leaves the port's second pad, enters the next part at its first pad, and so on back to the
port's first pad. Each step must end on the net the next one starts on.

| Converter | Hot loop | Port |
|---|---|---|
| Buck | input cap, high-side switch, low-side switch or diode | the IC's VIN and GND pins, through the input cap |
| Boost | switch, diode, output cap | the switch |
| Charge pump | switch, flying cap, diode, reservoir cap | the switch |
| IC decoupling | supply pin, cap, ground pin | the IC's supply and ground pins |

To set a limit on an existing layout, measure first (no `max_nH`), then set `max_nH` a little above
the measured value, so a later change that makes the loop worse fails the check.

When you know what switches in the loop, add `current_A` (the current the switch turns off), `edge_ns`
(how long it takes to fall), `node_pF` (the capacitance of the switch node) and `switch_kHz`. The
result then carries the overshoot of the switch node at turn-off, the ring frequency, the resistance
that damps it and the energy lost, and `max_overshoot_V` is a limit in volts. With `edge_ns` and
`switch_kHz` it also carries the field the loop radiates by itself at 3 m, and the loops are ranked
by it, the loudest first; `max_dBuV_m` is a limit on it. Take the figures from the data sheets; do
not guess them, and leave them out when you have none: the inductance and the area alone are still
a result.

Every solved loop carries `area_mm2`, the area its current encloses, split into the part that lies
flat on the board and the part that stands between the layers. To shrink the first, bring the parts
together; to shrink the second, bring the return closer under the track (a nearer plane, a via
beside the pad). Report the field as a ranking of the loops and as what a change is worth (half the
area is 6 dB), never as what the board will measure: cables and ringing are not in it.

## Coupling two loops

To ask how much of a switching edge reaches a sensitive input, name the input as a `[[loop]]` too
(port: the input's two pins, or the part across them; path: the parts that close it, such as the
resistor or capacitor at the input), then add a `[[coupling]]` table with `from` (the switching loop's
name) and `to` (the input loop's name). Its result is `M_nH` (the mutual inductance), `k`,
`shared_mOhm` (copper both loops' currents go through) and, when the `from` loop gives `current_A`
and `edge_ns`, `switching.victim_mV`: M × I / edge plus I × shared R, the most the edge puts across
the input while it lasts. `max_mV` and `max_nH` are limits on it.

Compare it with the signal at that input, not with zero: a few mV of spike lasting nanoseconds means
little to a slow amplifier that filters it, and a lot to a comparator or a fast ADC. To shrink it,
move the loops apart, shrink either loop, or give the input its own return so they share no copper;
the study record's figure shows both loops and the nets they share. A coupling runs with `loops` and
`all`; `--loop TEXT` keeps it only when both its loops are in the run.

## Checking a loop with a second solver

`kicad-physics loops --cross-check` solves each loop again with PyPEEC, a voxel solver that shares
nothing with FastHenry but the board reader (`pip install pypeec`, or `pip install
"kicad-physics[peec]"`). Its answer is `cross_check.L_nH` with `apart_pct`, the difference from
FastHenry; a note fires above 10 %. On the textbook boards the two agree within about 1 %. Use it
on a loop whose number a decision rests on, or one whose notes name an approximation: two methods
that agree are worth more than one. It is slow: the voxels are `voxel_mm` on a side (0.1 by
default; set it per loop or for the file), and a loop over a large pour can take minutes and a few
GB. A coarser voxel is quicker; a track narrower than about three voxels is not resolved.

## Naming a rail

A rail goes in `BOARD.physics.toml` as a `[[rail]]` table. It is the copper of one net, between the
pads where current enters it and the pads where it leaves:

```toml
[[rail]]
name = "3V3: regulator to the module and the sensor"
from = ["U2:5"]                              # the regulator's output pin
loads = { "U1:8" = 0.45, "U3:1" = 0.08 }     # amps each load draws
max_drop_mV = 15
```

Use `to = [...]` with `current_A` instead of `loads` when one current flows from one place to
another (a connector to a sense resistor). A terminal is `REF:PAD` or `REF:PAD,PAD,...`. Take the
currents from the datasheets or the power budget, at the worst case you care about; the drop scales
with the current, so a rail solved at 1 A reads as milliohms.

Every pad of a rail must be on the same net. Where the current passes through a fuse, a sense
resistor or a switch, write one rail for each net and add the part's own drop. For a return path,
write a rail on the ground net: `from` the pad the current returns by, `to` the pad it came from.

Limits: `max_drop_mV`, `max_mOhm` (one current only), `max_A_mm2`, `max_via_A`. As with loops, measure
first, then set the limit a little above what a good layout gives.

**A fault.** Add `fault_A` (what a short would draw) and `fault_ms` (how long the fuse or the
protection takes to stop it; take it from the part's time-current curve at that current) to a rail,
and `fault_at = "REF:PAD"` if the short is not at `to`. The rail then fails if its hardest-worked
copper or via would melt in that time with no heat leaving it, or pass `fault_max_C` if set. This is
the worst case, and over seconds it is a pessimistic one.

**A sense resistor.** A `[[sense]]` table reports what the copper adds to a current-sense reading:

```toml
[[sense]]
name = "Charge current: R1"
resistor = "R1"
mOhm = 5
current_A = 10
from = ["P1:1"]              # where the current comes from
to = ["J1:1"]                # where it goes
taps = ["U1:1", "U1:2"]      # the pads the sense lines end on, one on each side
max_error_pct = 1
```

`from` and `to` are on the two nets of the resistor. A tap is the pad a sense line ends on, on the
same net as the resistor's pad: the amplifier's input pin, the power-net pad of a filter resistor in
the line, or the amplifier's ground pin when it measures against ground. To fix an error, move the
place where the sense line joins the power copper onto the resistor's pad.

## Describing a heat case

A `[[heat]]` table is one steady state of the board: what each part gives off, and the air it sits in.

```toml
[[heat]]
name = "Transmitting, in a closed case at 40 °C"
watts = { "U2:2" = 0.35, "U1" = 0.25 }       # a part, or pads of it: REF, or REF:PAD,PAD
rails = ["3V3: regulator to the module and the sensor"]    # or true for every [[rail]] of the file
ambient_C = 40
h_W_m2K = 8
junction_K_W = { "U2:2" = 30 }
max_C = 85
part_max_C = { "U2" = 125 }
```

Work the watts out from each part's losses at the load the case describes, and write in a comment
where each figure came from. Give a part that sheds its heat through a tab or an exposed pad as that
pad; a part given as `REF` shares its heat between all its pads by their area. `rails` adds the loss
the rails make in their own copper; leave out rails that describe the same copper under another load.

`h_W_m2K` is what each face of the board loses to the air per square metre and kelvin: about 10 in
open still air, 5 to 8 inside a small closed case (with `ambient_C` the air inside the case), 25 and
up in moving air, 500 to 2000 on a face pressed to a cold plate (`h_bottom_W_m2K` or
`h_top_W_m2K`). It is the largest unknown: say in the case's name what you assumed, and run a second
case with a lower figure if the margin is thin.

Limits: `max_C` and `max_rise_K` for the hottest copper, `part_max_C` for parts (a junction where
`junction_K_W` gives one for the part, else its hottest pad). Board-wide settings go in `[thermal]`:
`mesh` (0.5), `plating_um`, `laminate_W_mK` (0.3), `materials`, and `[thermal.metal_core]` for a
metal-core board (`layer`, `W_mK`, `insulation_um`, `insulation_W_mK`).

## Screening the return paths

`kicad-physics returns BOARD.kicad_pcb` needs nothing written: it lists the tracks that cross a split
or a gap in the plane next to them or run off its edge, and the layer changes with no via or
capacitor close by to take the return across. Each row has a number, and the same number is on the
layer's drawing. Read the "What was taken as a plane" table first: if a pour is listed there that is
no return plane, name the real ones in `planes`.

The list treats every net alike, so decide per row. Fix the fast and the sensitive ones (clocks, USB,
SPI, an analogue input). For a row you have looked at and can live with, put its net under `accept`,
or under `ignore` if the net should never be screened, and say why in a comment beside it. Then set
`max_listed = 0` in `[returns]`, so that a later layout fails when it adds a place nobody has looked
at. To put a number on a row, name the loop it opens in a `[[loop]]` table.

## Naming a line

A `[[line]]` table names a track or a pair that should have a set impedance: `pair = ["NET_P",
"NET_N"]` for the two nets of one pair, or `nets = [...]` for single tracks, with `ohm` as the target
(differential for a pair). Take the target from the part's data sheet or the bus standard (USB 90 Ω,
most radio feeds 50 Ω, Ethernet and CAN 100 to 120 Ω), not from what the board happens to have.
`kicad-physics impedance BOARD.kicad_pcb` then lists each line by the cross-sections its tracks
really have, longest first, with the impedance of each.

Before you trust it, open the board's stack-up in KiCad (Board Setup, Physical Stackup) and set it
to the fab's: the dielectric thicknesses and permittivities there are the whole basis of the answer,
and KiCad's defaults are not your fab's. The record's rows name the plane each stretch leans on and
how far away it is: a row whose plane is two layers off, or `none`, is a place where the plane next
to the track is cut away, and the return-path screen will show the same place.

A line fails when more of it is off target than `allow_pct` (10 % of its length) or `allow_mm`
allows. Leave room for the breakout at each end and no more. When a line fails, the record gives
the width that would meet the target on its longest off-target stretch; change the track, or the
stack-up with the fab, and run it again. Without `ohm` a line is listed and never fails, which is
the way to see what a board has before deciding what it should have.

## Giving the nets their voltages

A `[clearance]` table gives the voltage of each net that is not near 0 V: `volts = { "VBUS*" = 60,
"/drive/GATE_?" = 12 }`, by name or pattern. Take each from the schematic and the parts' data sheets
as the highest the net sees against ground, DC or AC peak, ringing included; every net not named is
at 0 V. `kicad-physics clearance BOARD.kicad_pcb` then measures the gap from those nets' copper to
all copper at another voltage, on every layer, and holds it against IPC-2221B's table 6-1: `B1`
inside the board, `B4` under solder mask, `A6` at a pad, which is open copper. Set `coated = false`
for a board with no solder mask, `conformal = true` when the assembly is coated, and `altitude_m`
when it is used above 3050 m.

Each row of the second table is one place that is too close, with its board coordinates. Move the
copper, or widen the gap in the layout and run again. Where both are pads of one part the package
sets the gap: a larger package or a coating changes it; `accept = ["REF"]` records that you looked
at the part's rating and live with it. Nothing else can be accepted, so the check passes only when
the layout is right.

The record's `clearance.kicad_dru` holds the same demands as KiCad custom rules. Paste them below
the project's own rules (Board Setup, Custom Rules), refill the zones, and KiCad's DRC and router
keep to them. No rule is written for a spacing at or below the project's largest net class
clearance, because a custom rule would loosen that; the check measures those gaps all the same.
This is not a safety standard's creepage: mains and touchable parts need the product's standard.

## Declaring a keep-out

A `[[keepout]]` table names an area that must hold no copper on any layer: `around = "ANT1"` with
`margin_mm` (the box round that part's pads, widened), or `box = [x0, y0, x1, y1]`, or `area =
"NAME"` for the outline of a rule area with that name in the board. Take the area from the part's
data sheet, not from the rule area somebody drew. `allow_nets` and `allow_parts` name what belongs
inside (an antenna's feed, its matching parts); the pads of the `around` part never count.
`kicad-physics keepout BOARD.kicad_pcb` lists the copper inside by layer and net, and for each clear
layer how near its nearest copper is.

Copper inside is fixed in KiCad, not here: draw or widen a rule area on every copper layer over the
same outline, refill the zones, move the tracks, save, and run it again. Do not allow a net to make
a row go away unless that copper is meant to be there.

## Reading the result

Take numbers from `summary.json`, not from the report pages. Its `schema` number goes up only when a
key changes meaning or goes away.

| Key | Meaning |
|---|---|
| `status` | `ok` or `fail`, for the whole record |
| `board.sha256`, `board.git` | the board file the record was made from |
| `sidecar.sha256` | the sidecar file it was made from |
| `selftest.split[]` | nets in more than one piece: `net`, `pieces` (pads in each piece), `unrouted` (`null` means unexplained) |
| `selftest.notes[]` | what the reader did not read, or read in a simpler form |
| `loops[]` | per loop: `name`, `status` (`ok`, `over`, `open`, `error`), `L_nH`, `R_mOhm`, `area_mm2` (the area the current encloses, with `area_flat_mm2` on the board's layers and `area_standing_mm2` between them), `max_nH`, `max_overshoot_V`, `max_dBuV_m`, `over[]`, `notes[]`, `margin_mm`, `mesh_mm`, `margin_check` (`margin_mm`, `L_nH`, `moved_pct`, `area_mm2`, `area_moved_pct`: the solve in the wider box; or `margin_mm` and `error` when that solve failed), `cross_check` with `--cross-check` (`solver`, `L_nH`, `R_mOhm`, `apart_pct`, `voxel_mm`, `voxels`, `grid`, `notes[]`, or `error`), `plot`, `model` |
| `loops[].switching` | when the loop gives `current_A`: the entries given (`current_A`, `edge_ns`, `node_pF`, `switch_kHz`) and `energy_nJ`, `loss_mW`, `spike_V` (L × dI/dt), `ring_MHz`, `ring_ohm`, `overshoot_V`, and with `edge_ns` and `switch_kHz` what the loop radiates by itself at 3 m: `field_dBuV_m`, `field_uV_m` (rms, the most any harmonic radiates) and `field_from_MHz` (where that level is reached) |
| `rails[]` | per rail: `name`, `status` (`ok`, `over`, `open`, `error`), `net`, `current_A`, `drop_mV` (the largest load's), `R_mOhm` (one current only), `loss_mW`, `peak_A_mm2` with `peak_at` (`layer`, `x`, `y`), `via_max_A` with `via_at`, `vias[]` (the five largest: `x`, `y`, `hole_mm`, `A`), `vias_carrying`, `loads[]` (`pads`, `A`, `drop_mV`), `shares.from[]` and `shares.to[]` (`pad`, `A`: how the current divides between pads), `mesh_mm`, `mesh_check` (`mesh_mm`, `drop_mV`, `moved_pct`), `temp_C`, `plating_um`, the limits that were set, `over[]`, `notes[]`, `detail` (why, when `open` or `error`), `plot` |
| `rails[].fault` | when a fault is declared: `A`, `ms`, `at`, `start_C`, `max_C`, `end_C` (the hottest it gets, 1083 when it melts), `melts`, `melts_after_ms`, and `copper` and `via` (the hardest-worked of each: where, `A_mm2`, `end_C`, `melts_after_ms`) |
| `senses[]` | per sense table: `name`, `status`, `resistor`, `mOhm`, `current_A`, `ideal_mV` (the resistor's own drop), `error_mV` (what the copper adds), `error_pct`, `reads_as_mOhm`, `max_error_pct`, `over[]`, `notes[]`, and `sides[]` (`net`, `tap`, `error_mV`, `path_mOhm`, `rail`: that side solved as a rail, `plot`) |
| `heat[]` | per heat case: `name`, `status` (`ok`, `over`, `error`), `ambient_C`, `h_top_W_m2K`, `h_bottom_W_m2K`, `heat_W` (all the heat in the case), `parts_W`, `copper_W` and `rails[]` (`name`, `W`, `current_A`) when rails are in it, `hottest_C` and `rise_K` (the hottest copper), `hottest` (`layer`, `x`, `y`, `near`: the part, `pad`), `sources[]` (`name`, `W`, `pads`, `C`: its pads on average, `hottest_C`, `junction_C` with `junction_K_W`), `parts[]` (the ten hottest: `ref`, `C`), `part_limits[]` (`ref`, `C`, `limit_C`, `of`: `junction` or `pads`), `out_top_W`, `out_bottom_W`, `mesh_mm`, `nodes`, `mesh_check` (`mesh_mm`, `hottest_C`, `moved_pct`), the limits that were set (`max_C`, `max_rise_K`, `part_max_C`), `over[]`, `notes[]`, `detail` (why, when `error`), `plot` |
| `returns` | the return-path screen: `status` (`ok`, `over`, `error`), `findings[]` (`n`, `kind` (`split`, `gap`, `off`, `via`), `net`, `layer`, `x`, `y`, `what`, `run_mm` (no plane for), `way_mm` (round a gap), `far_mm` (to the nearest return via or part), `accepted`), `listed`, `accepted`, `max_listed`, `counts`, `track_mm`, `off_mm`, `layers[]`, `planes[]`, `layer_changes` (`judged`, `median_mm`, `worst_mm`), `settings`, `notes[]`, `plots[]` |
| `returns_since` | `new[]` and `gone[]`: places listed now and not in the record before, and the other way round, by `kind`, `net` and `layer` |
| `impedance[]` | one entry per line: `name`, `status` (`ok`, `over`, `error` with `detail`), `kind` (`single`, `pair`), `nets`, `target_ohm`, `tolerance_pct`, `ohm` (of the cross-section most of it has; differential for a pair; null with no plane), `low_ohm`, `high_ohm`, `length_mm`, `off_mm` and `allowed_mm` (with a target), `no_plane_mm`, `at_holes_mm` (track ends in the clearance round the line's own vias, not judged), `vias`, `delay_ps`, `net_mm`, `skew_mm` and `skew_ps` (a pair), `fit` (`row`, `width_mm`: the width that would meet the target there), `rows[]` (`n`, `layer`, `planes[]` (`layer`, `net`, `side`, `mm`), `width_mm`, `gap_mm` (null where a pair runs apart), `pour_mm`, `length_mm`, `ohm`, `er_eff`, `ps_mm`, `off_pct`, `on_target`), `notes[]`, `plot` |
| `impedance_since` | per line `change` (`same`, `moved`, `new`) with `was_ohm` and `was_status` |
| `clearance` | `status` (`ok`, `under`, `error` with `detail`), `standard`, `nets[]` (`net`, `volts`, `status`, `under`: places too close and not accepted, `looked_mm`: how far round its copper was searched, `closest`: the place with the least room to spare, with `to`, `volts`, `layer`, `rule`, `mm`, `need_mm`, `between`, `x`, `y`), `findings[]` (`n`, `a` and `b`: the two nets, an empty name for copper with no net, `volts` between them, `layer`, `rule`: the column of the table, `mm`, `need_mm`, `margin_mm`, `between`: what the two pieces are, `x`, `y`, `same_part`, `accepted`), `listed`, `accepted`, `settings` (`coated`, `conformal`, `altitude_m`, `rules_above_mm`, `rules_from`), `rules` (the text of `clearance.kicad_dru`), `notes[]`, `plot` |
| `keepouts[]` | per keep-out: `name`, `status` (`ok`, `over`, `error` with `detail`), `what` (the area in words), `around`, `box` (`x0`, `y0`, `x1`, `y1`), `area_mm2`, `copper_mm2` (inside, summed over the layers), `max_mm2`, `allowed` (`nets`, `parts`), `layers[]` (`layer`, `copper_mm2`, `copper[]`: `net`, `mm2`, `what`, the most copper first; `nearest_mm`: on a clear layer, how far outside the area its nearest copper is, when within 20 mm), `notes[]`, `plot` |
| `keepouts_since` | per keep-out `change` (`same`, `moved`, `new`) with `was_copper_mm2` and `was_status` |
| `clearance_since` | `new[]` and `gone[]`: places too close now and not in the record before, and the other way round, by `a`, `b`, `layer` and `rule` |
| `couplings[]` | per coupling: `name`, `from`, `to`, `status` (`ok`, `over`, `open`, `error` with `detail`), `freq_Hz`, `M_nH`, `k`, `shared_mOhm`, `L_from_nH` and `L_to_nH` (each loop closed through its port's part, in the model of the two), `max_nH`, `max_mV`, `switching` (`current_A`, `edge_ns` of the `from` loop, `edge_mV`: M × dI/dt, `shared_mV`: I × shared R, `victim_mV`: the two added), `over[]`, `notes[]`, `filaments`, `nets`, `mesh_mm`, `margins_mm` (each loop's, as used), `margin_check` (`margins_mm`, `M_nH`, `moved_pct`: the solve with both boxes wider; or `margins_mm` and `error`), `plot`, `model` |
| `loops_since.couplings[]`, `loops_since.couplings_removed` | per coupling `change` (`same`, `moved`: M moved by more than 2 % or the result changed, `new`) with `was_M_nH` and `was_status`; the couplings in the earlier record and not in the sidecar file now |
| `loops_since`, `rails_since`, `heat_since`, `selftest.since` | what moved since the record that was there before: `record` (its time), `board_changed`, and per loop, rail or case `change` (`same`, `moved`, `new`) with `was_L_nH`, `was_drop_mV` or `was_hottest_C`, and `was_status` |

`report.md` is the same record as text. Each loop has a PNG that shows the copper the model used,
each rail one that maps the current density and the voltage drop over its copper, and each heat case
one that maps the temperature of every copper layer: look at it when a number surprises you. `peak_at` and `vias[]` give board coordinates in mm, so you can go to the place
in the layout.

## What the numbers leave out

Loop inductance is the copper's share: every part is a short between its pad centres, so package and
capacitor inductance come on top. There is no dielectric, so no capacitance and no resonance. Copper
on nets outside the loop is not there, and neither are eddy currents in pours beyond the meshed box.
Vias are solid bars. The field a loop radiates is the loop's own, as a small loop carrying a
trapezoid of current: cables, ringing, and the planes and cans that shield it are not in it, so it
ranks the loops and does not predict a measurement. A coupling is magnetic and through shared copper
only: with no dielectric there is no coupling through capacitance, and the victim's input is taken as
open, drawing no current.

A rail's drop is the copper's share as well: connectors, wires, solder and the parts in the path come
on top. It is the DC answer at one copper temperature (`temp_C`, 25 °C unless set; copper gains 0.39 %
per kelvin), with no heating of the copper by its own current. Current density is not temperature.
Pads named in a rail are each held at one voltage; every other pad is plain copper. That includes the
pads of a sense resistor, so a sense error is the copper outside the pads only. A fault result assumes
no heat leaves the copper.

A heat case is a steady state with the air you gave it. The parts' bodies, heat sinks, and the wires
and connectors that carry heat away are not in it, which makes the real board cooler; the air inside
a case warms up, which makes it hotter unless `ambient_C` is that air. The rise over the air scales
almost one for one with `h_W_m2K`, which is known to perhaps 30 %. A pulsed load is taken at the
average power you give it.

An impedance is the cross-section's, solved without loss from the stack-up as saved in the board:
wrong permittivities or thicknesses there give a confident wrong answer. Vias, pads and bends are
not in it, a track's sides are taken as upright, and a pair's two tracks as the same width. A
finished board is commonly within 10 % of its calculated impedance and no closer, unless the fab
builds and tests it as controlled impedance.

The return-path screen judges the copper's shape and nothing else. It does not know which nets are
fast, it counts a plane only on the next copper layer up or down, and its thresholds are judgement.
A clean screen does not make a board quiet, and a listed row is a place to look, not a fault.

A clearance is a gap between two shapes on one layer, held against IPC-2221B's general table for the
voltages you gave. It is as right as those voltages are. It does not judge spacing through the
laminate, slots, the board's edge or the parts' bodies, it takes a via as covered like a track, and
it is not a safety standard's creepage and clearance.

A keep-out result says what copper lies in an area and nothing about what it does there. Copper
drawn inside a footprint is not read, so a printed antenna's own shape is not in it.

No result here has been checked on a bench for your board: compare layouts of the same loop or rail
with it, and treat the absolute value as an estimate.

## What to commit

- `BOARD.physics.toml`, beside the board.
- `BOARD.physics/<check>/`: `report.md`, `summary.json`, the PNG files and `inputs/`.
- Not `report.html`. It holds the same pictures again inside one file, for handing to someone. Add
  `*.physics/**/report.html` to `.gitignore` and attach it from CI or put it in the release package.

## Exit codes

0: every check passed. 1: a net is split, or a loop, a coupling, a rail, a sense tap, a heat case or a line is
open, in error or over its limit, or the return-path screen lists more than `max_listed`, or copper
is closer than its voltage allows, or a keep-out has copper in it, or (`status`) a record is
missing, failing or out of date. 2: the board, the sidecar file or the solver
couldn't be used.
