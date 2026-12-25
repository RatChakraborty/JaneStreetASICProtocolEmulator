; 3 MHz: 8 request bits, turnaround, 3 acknowledge bits
lane 0
pin DIO uio0
clock CLK uio1
reg d r1
reg q r2
reg n r3
  set CLK, 0
  tick 10
  pull d
  li n, 8
b: out DIO, d ck0 t
  set CLK, 1 t
  djnz n, b
  set CLK, 0 t
  dir DIO, 0
  set CLK, 1 t
  li q, 0
  li n, 3
a: set CLK, 0 t
  in q, DIO msb ck1 t
  djnz n, a
  set CLK, 0 t
  push q
  halt
