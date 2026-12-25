; Mode 0, 8 bits
lane 0
pin CS uio0
pin SCK uio1
pin MOSI uio2
pin MISO uio3
reg d r1
reg q r2
reg n r3
loop:
  wait CS, 1
  pull q
  shl q, q, 8
  li d, 0
  li n, 8
  wait CS, 0
  out MISO, q msb
b: wait SCK, 1
  in d, MOSI msb
  wait SCK, 0
  out MISO, q msb
  djnz n, b
  push d
  jmp loop
