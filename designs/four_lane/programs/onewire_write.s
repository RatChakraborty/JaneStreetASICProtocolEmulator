; Reset, presence, then bytes
lane 0
us = 60
pin DQ uio0 od
reg d r1
reg n r2
reg time r3
  set DQ, 1
  pull d
  set DQ, 0
  li time, 480*us
  adv time
  set DQ, 1
  li time, 70*us
  adv time
  li r4, 0
  in r4, DQ msb
  push r4
  li time, 410*us
  adv time
loop:
  li n, 8
b: set DQ, 0
  adv 6*us
  out DQ, d
  adv 54*us
  set DQ, 1
  adv 10*us
  djnz n, b
  pull d
  jmp loop
