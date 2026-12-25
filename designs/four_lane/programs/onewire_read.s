lane 0
us = 60
pin DQ uio0 od
reg q r1
reg n r2
  set DQ, 1
  adv 1000
  li n, 8
b: set DQ, 0
  adv 3*us
  set DQ, 1
  adv 9*us
  in q, DQ
  adv 58*us
  djnz n, b
  shr q, q, 8
  push q
  halt
