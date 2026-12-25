# Four-lane protocol processor

Four identical lanes each run one 16-bit instruction per 60 MHz clock from their own 256-word memory. A lane has
eight 16-bit registers, eight lane pins that map to any chip pins, an 8-pin parallel bus and two 4-entry FIFOs to the
host. Programs state *when* a pin changes, and the lane meets that clock exactly.

## Time

Each lane counts clocks since its last **deadline**. `adv N` waits until N clocks after the last deadline, which
becomes the new deadline, so instructions in between do not add up to drift. Instructions marked `t` do the same with
the `tick` value and then act on that very clock, in one instruction.

- A new deadline is also set when a lane starts, when `wait` sees an edge it had to wait for, and when `pull`,
  `push` or `await` had to wait. A `wait` whose level is already present does not change the deadline, unless `sync` is given.
- After `wait`, the deadline is the clock that first saw the edge on the chip pin. `adv 100` and then `set` changes a pin exactly 100
  clocks after that clock, which is 100 to 101 clocks after the edge itself.
- If a deadline has already passed, the instruction runs at once, the lane sets its `late` flag, and the next deadline still counts
  from the planned time. Branches take one clock whether taken or not.
- Inputs are seen 3 clocks late. Where a `set` would change a pin at clock T, an `in` reads the pin as it was at clock T - 3.
  The earliest answer to an edge, `wait` and then `set`, changes a pin 4 clocks after the clock that saw the edge.

## Instructions

`rD, rA, rB` are registers `r0` to `r7`. `P` is a pin name.

| Instruction | Meaning |
|---|---|
| `out P, rD [msb] [inv] [keep] [t] [ck]` | Drive P with bit 0 of rD (bit 15 with `msb`), then shift rD by one towards that end. `keep` does not shift |
| `in rD, P [msb] [inv] [t] [ck]` | Shift P into rD at bit 15 moving right, or with `msb` at bit 0 moving left |
| `set P, 0/1/rD/par [inv] [t] [ck]` | Drive P with a constant, bit 0 of a register or the parity flag |
| `dir P, 0/1/rD [t] [ck]` | Release (0) or drive (1) P without changing its value |
| `wait P, 0/1 [rL] [sync]` | Wait for a level. With rL, give up rL clocks after the deadline and set the flag |
| `adv N/rD`, `tick N/rD` | Move the deadline (N to 4095) and wait; set the period used by `t` (N to 511) |
| `pull rD`, `push rD` | Take a value from the host, give one to it. Both wait if necessary |
| `trypull rD`, `trypush rD` | The same without waiting. The flag is 1 if it worked |
| `add sub and or xor shl shr eq ltu lts andn rD, rA, rB` | rD = rA op rB. `eq`, `ltu` and `lts` (signed) give 1 or 0 |
| `add/sub/and/or/xor/shl/shr/eq/ltu rD, rA, N` | With a constant: -64 to 63 for add, 0 to 127 for the others. Two words if rD and rA differ |
| `mov parity rev swap rD, rA` | Copy, parity of all bits, reversed bits, swapped bytes |
| `crc rD, rA, rB` | rA shifted right by one, xor rB if bit 0 of rA was 1 |
| `li rD, N` | Any 16-bit constant. Two words above 1023 |
| `jmp L`, `call L`, `ret`, `jr rD` | `call` saves the return address in r7 |
| `djnz rD, L` | Subtract 1 from rD, branch unless it became 0 |
| `bz bnz rD, L`, `bl bh P, L` | Branch if a register is zero or not zero, or if a pin is low or high (within 64 words) |
| `inb rD`, `outb rD` | Read or write the 8 bus pins at once |
| `elapsed rD` | Clocks since the last deadline, at most 65535 |
| `flags rD` | Bit 0 is the parity flag, bit 1 the flag of `wait` with a limit, `trypull` and `trypush` |
| `par 0/1` | Set the parity flag. Every bit moved by `out` or `in` without `keep` is xored into it |
| `signal N`, `await N` | Raise one of 8 events shared by all lanes; wait for one and clear it |
| `halt`, `nop` | Stop with the pins left as they are; do nothing for one clock |

`ck` is `ck0`, `ck1` or `ckt`: in the same clock, also set the pin declared with `clock` to 0, to 1, or toggle it.

## Assembler directives

| Directive | Meaning |
|---|---|
| `lane N` | What follows runs on lane N (0 to 3). All lanes start at their first instruction |
| `pin NAME uio3 [od]` | Map a lane pin. With `od`, 1 releases the pin. A pin is not driven before its first `out` or `set`. Uses r0 |
| `clock NAME uo1 [od]` | The same for the pin that `ck` changes |
| `bus [D] uio0 [out]` | The 8 bus pins, named D0 to D7 if D is given, are uio0 and the next 7 in the order uio0-7, uo0-7, ui0-7; `out` drives them. Uses r0 |
| `reg NAME r1`, `NAME = 60*8`, `L:` | Name a register, a constant, a label. A number can be an expression with + - * // and no spaces |
| `host in N`, `host out N` | Lanes that receive the host's values and answer it. Both are lane 0 if not given |

`uio` pins work in both directions, `uo` are outputs that read 1 until driven, and `ui` are inputs. `uo0` and `ui0` to `ui2` belong to the host.
Lanes can share a pin: it is low if any lane drives it low. The host can start a lane long before it sends a value.

## Example

Send 8N1 serial frames at 115200 baud, 521 clocks per bit:

```
lane 0
pin TX uio0
reg d r1
reg n r2
  li r3, 521
  tick r3
  set TX, 1
loop:
  pull d
  set TX, 0        ; start bit
  li n, 8
b: out TX, d t     ; each bit exactly 521 clocks after the last
  djnz n, b
  set TX, 1 t      ; stop bit
  adv r3
  jmp loop
```
