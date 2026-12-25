lane 0
pin MDIO uio0 od
clock MDC uio1
reg d r1
reg q r2
reg n r3
  set MDC, 0
  tick 12
  pull d
  shl d, d, 2
  li n, 32
p: set MDIO, 1 ck0 t
  set MDC, 1 t
  djnz n, p
  li n, 14
b: out MDIO, d msb ck0 t
  set MDC, 1 t
  djnz n, b
  li n, 2
z: set MDIO, 1 ck0 t
  set MDC, 1 t
  djnz n, z
  li n, 16
r: set MDC, 0 t
  set MDC, 1 t
  nop
  in q, MDIO msb
  djnz n, r
  set MDC, 0 t
  push q
  halt
