# Layout

`python -m layout.assemble designs/four_lane OUT` writes a Tiny Tapeout project for one design. The workflow in
`.github/workflows/layout.yaml` does this and then runs the official flow and precheck for SG13CMOS5L.

A design directory has the RTL, with memories as `sram_256x16` blocks, and `layout.json` with the project's text, the
clock period, the size in tiles and a position for each memory. `sram_macro.v` wraps the foundry's SRAM as `sram_256x16`.

`vendor/` holds files from [ttihp-cmos5l-sram-example](https://github.com/TinyTapeout/ttihp-cmos5l-sram-example) at commit
15ac9bc, unchanged, under its Apache 2.0 license (`vendor/LICENSE`).

## The memory's abstract

`assemble.py` changes one thing in the foundry's abstract of the SRAM. Each supply column is split in two, and the
abstract blocks Metal4 in the gap. The power stripes have to cross the gap, so the flow's power check reports shorts and
stops, for the unchanged SRAM example as well. `tools/probe_memory.py` reads the real layout and finds no metal there
except the ground columns, so the block is removed and the check stays on. `sram-example.yaml` builds the example with only this
change, to separate problems of the flow from problems of our design.

## Trying variants

`layout-variants.yaml` builds every entry of `variants.json`, each a set of changes to the design's `layout.json`, and
prints area, timing, routing errors and the time of each step.
