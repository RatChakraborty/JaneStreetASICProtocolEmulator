; 9 ms and 4.5 ms leader, then 16 bits coded by the gap
lane 0
us = 60
pin IR uio0
reg d r1
reg n r2
  set IR, 0
  li r3, 900*us
  li r4, 562*us+30
  pull d
  set IR, 1
  li n, 10
a: adv r3
  djnz n, a
  set IR, 0
  li n, 5
c: adv r3
  djnz n, c
  li n, 16
b: set IR, 1
  adv r4
  set IR, 0
  adv r4
  and r5, d, 1
  shr d, d, 1
  bz r5, short
  adv r4
  adv r4
short:
  djnz n, b
  set IR, 1
  adv r4
  set IR, 0
  halt
