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

## Results

Four-lane design, 42% placement density, worst case at 1.08 V and 125 °C. All builds have 0 routing errors and match
the circuit.

| Clock | Changes | Setup slack, worst case |
|---|---|---|
| 16 ns | none | -5.5 ns |
| 22 ns | none | -5.5 ns |
| 16 ns | more margin before routing | -2.8 ns |
| 16 ns | measured wire values | -4.3 ns |
| 16 ns | measured wire values, second optimization after global routing | -0.5 ns |
| 16.6 ns | the same with 0.5 and 0.8 ns of extra margin | +0.3 ns, hold +0.1 ns, precheck passes |
| 20 ns | as 16.6 ns | +0.7 ns |
| 16 ns | as 16.6 ns | -0.3 ns |
| 16 ns | 2.0 and 1.5 ns of extra margin | -1.1 ns |
| 15.1 ns | as 16.6 ns | -1.2 ns |

The optimizer stops when its own estimate meets the clock, so a slower clock alone did not help. With these settings the RTL reaches its limit
between 16 and 16.6 ns, so 66 MHz in the worst case needs a shorter path after the memory read. The `gates`
job of `layout.yaml` runs the design's 26 programs on the routed netlist. All pass on the 16.6 ns build.

The optimizer (`python -m asicgen.optimizer`) starts the same workflow with its own variants. `runs/opt-1` has every
point it tried with all measurements.
