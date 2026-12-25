lane 0
bus D uio0 out
pin DC uo1
clock WR uo2
reg d r1
  set WR, 1
  tick 8
loop:
  pull d
  outb d
  shr d, d, 8
  set DC, d ck0 t
  set WR, 1 t
  adv 4
  jmp loop
