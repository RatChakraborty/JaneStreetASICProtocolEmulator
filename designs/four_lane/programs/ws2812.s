; 1.25 us per bit, high for 0.4 or 0.8 us
lane 0
pin DO uio0
reg d r1
reg n r2
  set DO, 0
  tick 24
loop:
  pull d
  shl d, d, 8
  li n, 8
b: set DO, 1
  out DO, d msb t
  set DO, 0 t
  adv 27
  djnz n, b
  jmp loop
