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
   touching that record. Repeat steps 2 and 3 until the layout is where you want it.
4. **Record it.** `kicad-physics all BOARD.kicad_pcb` writes the records. Commit them in the same
   commit as the board file, so the record's board checksum matches the board beside it.

## Before you trust a number

- **Run the self-test first** (`all` does). Every check works from the copper the reader finds. A net
  listed as SPLIT is either unrouted or copper the reader missed. Give it KiCad's own answer:
  `kicad-cli pcb drc --format json -o drc.json BOARD.kicad_pcb`, then `--drc drc.json`. A net that
  KiCad calls connected and the self-test calls split is a reader gap: don't use results on that net.
- **Read the reader notes.** A line `not read: N ...` names copper the tool did not take in (shapes
  drawn inside footprints, for one). If the loop you are studying runs through such copper, its number
  is wrong.
- **Read the notes on each loop.** `margin raised` is harmless: the box grew to hold the copper that
  closes the loop. `neck(s) ... bridged with a single bar` and `connection(s) to a pour ... modelled as
  a single bar` mean the number rests on an approximation there. Set a smaller `mesh` for that loop
  and run it again; if the inductance moves by more than a few percent, keep the smaller mesh.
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

## Reading the result

Take numbers from `summary.json`, not from the report pages. Its `schema` number goes up only when a
key changes meaning or goes away.

| Key | Meaning |
|---|---|
| `status` | `ok` or `fail`, for the whole record |
| `board.sha256`, `board.git` | the board file the record was made from |
| `sidecar.sha256` | the sidecar file it was made from |
| `selftest.split[]` | nets in more than one piece: `net`, `pieces` (pads in each piece), `unrouted` (`null` means unexplained) |
| `selftest.notes[]` | what the reader did not read |
| `loops[]` | per loop: `name`, `status` (`ok`, `over`, `open`, `error`), `L_nH`, `R_mOhm`, `max_nH`, `notes[]`, `margin_mm`, `mesh_mm`, `plot`, `model` |
| `loops_since`, `selftest.since` | what moved since the record that was there before: `record` (its time), `board_changed`, and per loop `change` (`same`, `moved`, `new`) with `was_L_nH` and `was_status` |

`report.md` is the same record as text, and each loop has a PNG that shows the copper the model used:
look at it when a number surprises you.

## What the numbers leave out

Loop inductance is the copper's share: every part is a short between its pad centres, so package and
capacitor inductance come on top. There is no dielectric, so no capacitance and no resonance. Copper
on nets outside the loop is not there, and neither are eddy currents in pours beyond the meshed box.
Vias are solid bars. No result here has been checked on a bench for your board: compare layouts of the
same loop with it, and treat the absolute value as an estimate.

## What to commit

- `BOARD.physics.toml`, beside the board.
- `BOARD.physics/<check>/`: `report.md`, `summary.json`, the PNG files and `inputs/`.
- Not `report.html`. It holds the same pictures again inside one file, for handing to someone. Add
  `*.physics/**/report.html` to `.gitignore` and attach it from CI or put it in the release package.

## Exit codes

0: every check passed. 1: a net is split, a loop is open or over its limit, or (`status`) a record is
missing, failing or out of date. 2: the board, the sidecar file or the solver couldn't be used.
