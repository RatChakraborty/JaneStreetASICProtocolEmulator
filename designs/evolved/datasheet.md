## How it works

Each of the 4 lanes runs its own program of 16-bit words from a 256-word memory. An instruction takes one clock per word, and
drives pins at exact clock distances. A host loads programs and exchanges values over SPI. The Verilog is generated from
`table.json` by `asicgen/gen`, whose compiler also writes the programs. Besides the base instructions the lanes have:

| Name | Meaning |
|---|---|
| x0 | `(set P0 (shr R0 7)) (let R0 (shl R0 K3))` |
| x1 | `(adv E0) (let R1 (or (shl (in P2) 7) (shr R1 1)))` |
| x2 | `(set P0 (and R0 1)) (let R0 (shr R0 1)) (adv E0)` |
| x3 | `(oe P0 (xor (shr R0 7) 1)) (let R0 (shl R0 1)) (adv E0)` |
| x4 | `(set P0 (xor (and R0 1) 1)) (adv K0) (set P0 (and R0 1)) (let R0 (shr R0 1)) (adv K0)` |
| x5 | `(let R0 (or (shl (in P0) 7) (shr R0 K3)))` |
| x6 | `(let R0 (or (in P0) (shl R0 1)))` |
| x7 | `(set P0 E0) (adv E1)` |
| x8 | `(adv E0) (oe P0 E1)` |
| x9 | `(adv E0) (set P0 E1)` |
| x10 | `(oe P0 K3) (wait P0 1) (adv 75) (oe P0 1)` |
| x11 | `(set P0 E1) (let R2 (shr|sub R2 1))` |

## How to test

`ISA.md` in the design's directory explains how to write a program. Its first example sends serial data at 115200 baud on `uo[1]`. `python asm.py uart.txt >
uart.json` translates it, and `tools/protohost.py` loads it over SPI (`ui[0]` clock, `ui[1]` chip select, `ui[2]` data in, `uo[0]` data out) from the
demo board and exchanges values with it. The clock is 60 MHz, and SPI may run at up to 3.75 MHz.

## External hardware

An SPI host, such as the RP2350 on the demo board, and whatever the loaded protocol talks to. Open-drain protocols need pull-up resistors.
