## How it works

Each of the 4 lanes runs its own program of 16-bit words from a 256-word memory. An instruction takes one clock per word, and
drives pins at exact clock distances. A host loads programs and exchanges values over SPI. The Verilog is generated from
`table.json` by `asicgen/gen`, whose compiler also writes the programs. Besides the base instructions the lanes have:

| Name | Meaning |
|---|---|
| out_lsb | `(set P0 (and R0 1)) (let R0 (shr R0 1))` |
| out_msb | `(set P0 (shr R0 7)) (let R0 (shl R0 1))` |
| in_acc_msb | `(let R0 (or (in P0) (shl R0 1)))` |
| in_acc_lsb | `(let R0 (or (shl (in P0) 7) (shr R0 1)))` |
| inv_out_lsb | `(set P0 (xor (and R0 1) 1))` |
| adv_set | `(adv E0) (set P0 E1)` |
| adv_oe | `(adv E0) (oe P0 E1)` |
| set_adv | `(set P0 E1) (adv E0)` |
| oe_adv | `(oe P0 E1) (adv E0)` |
| push_in | `(push (in P0))` |

## How to test

Load a compiled program over the host link and start its lane.

## External hardware

An SPI host. Open-drain protocols need pull-up resistors.
