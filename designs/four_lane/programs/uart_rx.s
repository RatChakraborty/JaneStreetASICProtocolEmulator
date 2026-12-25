; 115200 baud, 8N1
lane 0
pin RX uio0
bit = 521
reg d r1
reg n r2
  li r3, bit
  tick r3
loop:
  wait RX, 0
  adv 260
  li n, 8
b: in d, RX t
  djnz n, b
  adv r3
  shr d, d, 8
  push d
  jmp loop
