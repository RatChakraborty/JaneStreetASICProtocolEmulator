; Low speed, NRZI and bit stuffing. DM is the side-effect pin, so both change on the same clock.
lane 0
pin DP uio0
clock DM uio1
reg d r1
reg n r2
reg ones r3
reg p r4
  set DP, 0
  set DM, 1
  tick 40
  li p, 0
  li ones, 0
loop:
  pull d
  li n, 8
b: and r5, d, 1
  shr d, d, 1
  bz r5, zero
  adv 40
  add ones, ones, 1
  eq r5, ones, 6
  bz r5, next
zero:
  xor p, p, 1
  set DP, p ckt t
  li ones, 0
next:
  djnz n, b
  jmp loop
