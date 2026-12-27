; Mode 1 at 7.5 MHz, 8 bits. SCK idles at 0; data is sampled when it falls
lane 0
pin CS uio0
pin MOSI uio1
pin MISO uio2
clock SCK uio3
reg d r1
reg q r2
reg n r3
  set CS, 1
  set SCK, 0
  tick 4
loop:
  pull d
  shl d, d, 8
  set CS, 0
  li q, 0
  li n, 8
b: out MOSI, d msb ck1 t
  set SCK, 0 t
  nop
  in q, MISO msb
  djnz n, b
  set CS, 1 t
  push q
  adv 8
  jmp loop
