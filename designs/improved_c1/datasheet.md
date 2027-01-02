## How it works

Each of the 4 lanes runs its own program of 16-bit words from a 256-word memory. An instruction takes one clock per word, and
drives pins at exact clock distances. A host loads programs and exchanges values over SPI. The Verilog is generated from
`table.json` by `asicgen/gen`, whose compiler also writes the programs. Besides the base instructions the lanes have:

| Name | Meaning |
|---|---|
| x0 | `(set P0 E1) (adv E2)` |
| x1 | `(set P0 (and|xor E2 1))` |
| x2 | `(oe P0 0) (adv K1)` |
| x3 | `(oe P0 1) (adv K1)` |
| x4 | `(let R0 (or (shl (in P1) 7) (shr R0 1)))` |
| x5 | `(adv K0)` |
| x6 | `(push (in P0)) (adv K1)` |
| x7 | `(let R0 (or (in P1) (shl R0 1)))` |
| x8 | `(oe P0 (xor E1 1))` |
| x9 | `(set P0 (shr R1 7))` |
| x10 | `(set P0 1) (adv K1)` |
| x11 | `(let R0 (shl|shr R0 1)) (adv K2)` |

## How to test

Load a compiled program over the host link and start its lane.

## External hardware

An SPI host. Open-drain protocols need pull-up resistors.
