# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project uses
[Semantic Versioning](https://semver.org/).

## [0.2.0] - Unreleased

The project is now `kicad-physics`: one command with a check for each question, of which the loop inductance of 0.1 is
one. The README's "Coming from kicad-loop-inductance" lists the old and the new names.

### Added

- KiCad 11 beside KiCad 9 and 10: a footprint's `transform` with its scale, rule areas kept in the footprint's own
  frame, ellipses and elliptical arcs, thieving zones and pads that belong to no component. A board reads the same
  whichever of the three saved it, and KiCad 9, 10 and 11 load the custom rules of the clearance check and find the
  same places with them. Tested with 9.0.9, 10.0.9 and 11.0.0 RC1.
- `kicad-physics selftest`: whether the reader sees every net as one piece of copper, against KiCad's own DRC report
  when it is given (`--drc`).
- `kicad-physics rails`: the drop, resistance, heat, current density and via currents of a supply rail, whether the
  copper outlasts the fuse in a fault, and what the copper adds to a current-sense reading.
- `kicad-physics thermal`: the temperature of the copper on every layer and of each part's pads and junction in steady
  state, metal-core boards included.
- `kicad-physics returns`: tracks whose return current cannot follow them, at splits, gaps, plane edges and layer
  changes.
- `kicad-physics impedance`: the impedance of a line's or a pair's tracks as routed, against its target.
- `kicad-physics clearance`: the gaps round the nets whose voltages are given, against IPC-2221B's table 6-1, and the
  same demands as KiCad custom rules.
- `kicad-physics keepout`: the copper inside an area that must stay clear, on every layer.
- `kicad-physics loops`: the area a loop's current encloses, its overshoot, ring frequency, loss and radiated field
  when the loop says what switches in it, the coupling between two loops, a second solve in a wider box that checks
  the first, and `--cross-check` with a second solver, PyPEEC.
- Study records: each check writes a report, its figures and its inputs into `<board>.physics/`, and a later run says
  what has changed since. `kicad-physics all` runs every check, `kicad-physics status` says whether the records are
  still about the board, and `kicad-physics guide` prints how to run a study.
- The reader takes copper drawn as graphics, rounded rectangles among it, tracks with their solder mask opened,
  custom pads with the shapes drawn in them, and pours and shapes with no net. The board's outline may be drawn in a
  footprint, and gaps in it of less than 0.01 mm are closed, as in KiCad.
- A list, with each result, of what the reader found on the board and leaves out or simplifies: copper drawn in
  footprints, texts on copper layers, line endings, hatched shapes, backdrilled and counterbored holes and padstacks
  with a shape for each layer, for example.

### Changed

- The package and the command are `kicad-physics`, and the sidecar file is `<board>.physics.toml`. The commands and
  the file name of 0.1 still work in 0.2 and print a note.
- Copper joins by its exact shape instead of its centre lines, which moves a loop's inductance a little and closes
  loops that 0.1 reported open. scipy, shapely and matplotlib are needed beside numpy.

### Fixed

- A pad whose copper stands off its hole was read centred on the hole.
- A dielectric pressed from several sheets counted with its first sheet only, which put the copper layers too close
  together.
- A mounting hole with no copper round it was read as a copper pad.
- A via or plated hole whose unused lands are removed was read with a land on every layer.
- A board with teardrops saved by a release candidate of KiCad 9 could not be read.

## [0.1.1] - 2026-12-11

First release, as `kicad-loop-inductance`.

### Added

- The inductance and the resistance of each switching loop named in `<board>.loops.toml`, solved by FastHenry from the
  tracks, arcs, vias, through-hole pads and filled pours of a `.kicad_pcb`, with an optional limit for each loop.
- `kicad-loop-inductance-fasthenry`, which fetches FastHenry at a pinned commit and builds it.

[0.2.0]: https://github.com/aqsnyder/kicad-physics/compare/v0.1.1...HEAD
[0.1.1]: https://github.com/aqsnyder/kicad-physics/releases/tag/v0.1.1
