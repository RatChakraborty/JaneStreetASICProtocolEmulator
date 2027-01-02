# Generated protocol emulator with 4 lanes and deep queues

The chip has 4 identical lanes. Each runs its own program from its own memory of 256 words of 16 bits, at 60 MHz. Programs state *when* a
pin changes, and the lane meets that clock exactly. A lane has 8 registers of 16 bits, can use 8 pins, and has two queues of 128 values, one from the
host and one to it. This manual and the assembler are made from `table.json`, which also defines the hardware.

`python asm.py PROGRAM > program.json` writes the program for `tools/protohost.py`, whose first lines show how to load it and exchange values. And `python asm.py PROGRAM --list` shows every instruction with its address
and its clocks.

## A program

```asm
pin TX uo1
lane
(set TX 1)
loop:
(pull d)
(set TX 0) (adv 521)                                  ; start bit
(repeat 8 (set TX (and d 1)) (let d (shr d 1)) (adv 521))
(set TX 1) (adv 521)                                  ; stop bit
jmp loop
```

This sends the host's values as 8N1 serial frames at 115200 baud, 521 clocks per bit.

- `pin NAME uo1` names a chip pin. Pin names are in upper case. All pin lines come before the first `lane`.
- `lane` starts the program of the next lane, counting from lane 0. Text after `;` is a comment.
- The host's values go to the first lane that has a `pull`, and answers come from the first lane that has a `push`. The host can also name
  another lane: `chip.send(5, channel=2)`.
- Free pins: `ui3` to `ui7` are inputs, `uo1` to `uo7` outputs, and `uio0` to `uio7` work both ways. The others belong to the host link.

## Statements

Statements are in parentheses, one or more on a line, and a statement may go on over several lines.

| Statement | Meaning |
|---|---|
| `(set P e)` | Drive pin P with bit 0 of e |
| `(oe P e)` | Open drain: drive P low if bit 0 of e is 1, release it if it is 0. **1 pulls the line low** |
| `(let r e)` | Assign a register. Registers are names in lower case, at most 8 in a lane |
| `(adv e)` | Move the deadline e clocks forward and wait for it |
| `(wait P 0)`, `(wait P 1)` | Wait until the pin has this level, which must be 0 or 1. The deadline becomes this moment |
| `(pull r)` | Take the next value from the host, and wait for it if there is none |
| `(push e)` | Give a value to the host. Waits while the queue is full |
| `(repeat n s1 s2 ...)` | Do the statements n times, 1 to 255 or a register |
| `(loop s1 s2 ...)` | Do them forever |
| `(if e (seq ...) (seq ...))` | The first branch if e is not 0, else the second. Both are needed, and `(seq)` is an empty one |

An expression is a register, a number up to 65535, `(in P)` for the level of a pin, or `(op a b)` with `add sub and or xor shl shr eq`. Values have 16 bits
without a sign. `eq` gives 1 or 0. `shl` and `shr` shift by the low 4 bits of a register. There is no "less than": compare with
`(shr (sub a b) 15)`, which is 1 if a is smaller, for values below 32768.

Control lines are not statements and cannot stand inside one, so none fits into a `repeat` or an `if`. Parentheses around them are allowed:

| Line | Meaning |
|---|---|
| `name:` | A label |
| `jmp name` | Go to the label |
| `brz r name` | Go there if register r is 0 |
| `djnz r name` | Subtract 1 from r, and go there unless it is now 0 |
| `rep N name` | Repeat what follows, up to the label, N times. N is a number up to 255 or a register that is not 0. The label marks the **end** of the repeated part, so it comes later. Costs nothing per round |
| `nop`, `halt` | Do nothing for one clock; stop the lane and leave its pins as they are |

```asm
pin MISO ui3
pin READY uo1
lane
loop:
(let n 100)
again:
(let x (in MISO))
brz x low
(set READY 1)
jmp loop
low:
djnz n again              ; gives up after 100 looks
(set READY 0)
jmp loop
```

`rep` in use:

```asm
rep 16 done
(set CLK 1) (adv 10)
(set CLK 0) (adv 10)
done:                     ; 16 pulses, and then the program goes on here
```

## Time

- A lane counts the clocks since its last **deadline**. `(adv 100)` waits until 100 clocks after it, and that becomes the new deadline. Work between two deadlines
  does not add up to drift, as long as it takes fewer clocks than the distance between them. The statement after an `adv` always acts at the
  same distance from the deadline, so in `(set TX 0) (adv 521) (set TX 1)` within a chain of deadlines the pin changes exactly 521 clocks later.
- If the deadline has already passed, the lane goes on at once, and the next deadline still counts from the planned time. A lane that is late
  shortens the next interval. Leave a few clocks of room after a loop starts, because starting it takes 1 or 2 clocks.
- `wait` always sets the deadline, also when the level is already there. So a `wait` for a level that is known sets the deadline to now.
- `pull` sets the deadline when it had to wait. If the value was already there it does not, and `push` never does. After a `push` that may have waited, or after
  a `pull` in a loop, use a `wait` for a known level before the next exact interval.
- Without `adv`, time follows from the number of words: every instruction takes one clock per word. `asm.py --list` shows them.
- Pin levels are seen 2 to 3 clocks late.

## More pins than one lane has

A lane can use 8 different pins, and every name in its statements counts, inputs too. A protocol with more pins needs two lanes. The host's values
reach only one of them, so that lane passes on what the other needs, over spare pins or over pins that the other device ignores at that moment. Here
lane 1 drives a pin with the highest bit of every value that lane 0 gets:

```asm
pin BIT uo1
pin GO uo2
pin EXTRA uo3
lane
(set GO 0)
loop:
(pull d)
(set BIT (shr d 15)) (adv 4) (set GO 1)               ; BIT is steady before GO rises
(adv 20) (set GO 0) (adv 20)
jmp loop
lane
loop:
(wait GO 0) (wait GO 1)
(let b (in BIT)) (set EXTRA b)
jmp loop
```

## What an instruction costs

An instruction is one word, and one more for every number that is not in this list: **0, 1, 4, 8, 6, 24, 75**. `(wait P k)` always takes one word. The assembler looks for the fewest words. These groups
of statements take **one word**, if they stand next to each other in this order. P is any pin, R any register, K a number up to 30, E a register or
a number from the list, and `a|b` means either:

- `(let R (op E E))` for every operator
- `(let R0 (in P1))`
- `(let R0 E1)`
- `(set P0 E1)`
- `(oe P0 E1)`
- `(adv E0)`
- `(wait P0 K1)`
- `(pull R0)`
- `(push E0)`

Added for this chip:

- `(set P0 (shr R1 7)) (let R1 (shl R1 K2))`
- `(adv E0) (let R1 (or (shl (in P2) 7) (shr R1 1)))`
- `(set P0 (and R1 1)) (let R1 (shr R1 1)) (adv E2)`
- `(oe P0 (xor (shr R1 7) 1)) (let R1 (shl R1 1)) (adv E2)`
- `(set P0 (xor (and R1 1) 1)) (adv K2) (set P0 (and R1 1)) (let R1 (shr R1 1)) (adv K2)`
- `(let R0 (or (shl (in P1) 7) (shr R0 K2)))`
- `(let R0 (or (in P1) (shl R0 1)))`
- `(set P0 E1) (adv E2)`
- `(adv E0) (oe P1 E2)`
- `(adv E0) (set P1 E2)`
- `(oe P0 K1) (wait P0 1) (adv 75) (oe P0 1)`
- `(set P0 E1) (let R2 (shr|sub R2 1))`

An expression inside another one, such as `(set P (and (shr d 3) 1))`, takes one more word per operation and a register that the program does not use.
A `repeat`, `rep` or `loop` costs one or two words once. `if` costs one word and one or two jumps.

## Limits

- `repeat`, `rep` and `loop` can be two deep in all. For more, count with a register and `djnz`.
- Never jump into or out of a `repeat`, `rep` or `loop`: the lane would still count its rounds. Use labels, `djnz` and `jmp` for a loop that ends early.
- A label may not be the target of a jump from another lane.
- An output `uo` reads 1 until it is driven, and an open-drain pin is released at the start.
- If two lanes drive one pin, it is low when either drives it low. Lanes start at slightly different times, up to about 700 clocks apart, lane 0 last.
- Lanes can talk to each other over pins that are not used otherwise: one sets a pin, and another reads it 2 to 3 clocks later.
- The host needs up to about 1000 clocks to fetch a value, so a lane that must not wait should not `push` more than 128 values at once.
