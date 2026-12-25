; 5 MHz, 8 bits, TMS high with the last one
lane 0
pin TDI uio0
pin TDO uio1
pin TMS uio2
clock TCK uio3
reg d r1
reg q r2
reg n r3
  set TCK, 0
  set TMS, 0
  tick 6
  pull d
  li n, 7
b: out TDI, d ck0 t
  set TCK, 1 t
  nop
  in q, TDO
  djnz n, b
  out TDI, d ck0 t
  set TMS, 1
  set TCK, 1 t
  nop
  in q, TDO
  set TCK, 0 t
  shr q, q, 8
  push q
  halt
