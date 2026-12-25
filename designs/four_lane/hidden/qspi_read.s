lane 0
pin IO0 uio0 od
pin IO1 uio1
pin IO2 uio2
pin IO3 uio3
pin CS uio4
clock SCK uio5
bus uio0
reg d r1
reg e r2
reg n r3
reg q r4
reg m r6
  set CS, 1
  set SCK, 0
  tick 8
  pull d
  pull e
  set CS, 0
  li m, 2
w: li n, 16
b: out IO0, d msb ck0 t
  set SCK, 1 t
  djnz n, b
  mov d, e
  djnz m, w
  li n, 8
z: set IO0, 1 ck0 t
  set SCK, 1 t
  djnz n, z
  li m, 4
byte:
  li q, 0
  li n, 2
r: set SCK, 0 t
  set SCK, 1 t
  nop
  inb r5
  and r5, r5, 15
  shl q, q, 4
  or q, q, r5
  djnz n, r
  push q
  djnz m, byte
  set SCK, 0 t
  set CS, 1 t
  halt
