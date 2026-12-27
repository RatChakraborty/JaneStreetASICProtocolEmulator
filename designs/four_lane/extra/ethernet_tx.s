; An Ethernet frame of 64 bytes at 10 Mb/s, one for every value from the host. Written by ethernet.py
; Manchester code: a new level every 3 clocks. The next word is loaded between two levels.
lane 0
pin TX uio0
reg d r1
reg n r2
  set TX, 0
  tick 3
loop:
  pull d
  adv 9
  li n, 31
p: set TX, 0 t          ; preamble: 1 0 1 0 ... 1 1
  set TX, 1 t
  set TX, 1 t
  set TX, 0 t
  djnz n, p
  set TX, 0 t
  set TX, 1 t
  set TX, 0 t
  li n, 15
  set TX, 1 t
  li d, 0xffff
b0: out TX, d inv keep t
  out TX, d t
  djnz n, b0
  out TX, d inv keep t
  li n, 15
  out TX, d t
  li d, 0xffff
b1: out TX, d inv keep t
  out TX, d t
  djnz n, b1
  out TX, d inv keep t
  li n, 15
  out TX, d t
  li d, 0xffff
b2: out TX, d inv keep t
  out TX, d t
  djnz n, b2
  out TX, d inv keep t
  li n, 15
  out TX, d t
  li d, 0x0002
b3: out TX, d inv keep t
  out TX, d t
  djnz n, b3
  out TX, d inv keep t
  li n, 15
  out TX, d t
  li d, 0x0000
b4: out TX, d inv keep t
  out TX, d t
  djnz n, b4
  out TX, d inv keep t
  li n, 15
  out TX, d t
  li d, 0x0100
b5: out TX, d inv keep t
  out TX, d t
  djnz n, b5
  out TX, d inv keep t
  li n, 15
  out TX, d t
  li d, 0x0608
b6: out TX, d inv keep t
  out TX, d t
  djnz n, b6
  out TX, d inv keep t
  li n, 15
  out TX, d t
  li d, 0x0100
b7: out TX, d inv keep t
  out TX, d t
  djnz n, b7
  out TX, d inv keep t
  li n, 15
  out TX, d t
  li d, 0x0008
b8: out TX, d inv keep t
  out TX, d t
  djnz n, b8
  out TX, d inv keep t
  li n, 15
  out TX, d t
  li d, 0x0406
b9: out TX, d inv keep t
  out TX, d t
  djnz n, b9
  out TX, d inv keep t
  li n, 15
  out TX, d t
  li d, 0x0100
b10: out TX, d inv keep t
  out TX, d t
  djnz n, b10
  out TX, d inv keep t
  li n, 15
  out TX, d t
  li d, 0x0002
b11: out TX, d inv keep t
  out TX, d t
  djnz n, b11
  out TX, d inv keep t
  li n, 15
  out TX, d t
  li d, 0x0000
b12: out TX, d inv keep t
  out TX, d t
  djnz n, b12
  out TX, d inv keep t
  li n, 15
  out TX, d t
  li d, 0x0100
b13: out TX, d inv keep t
  out TX, d t
  djnz n, b13
  out TX, d inv keep t
  li n, 15
  out TX, d t
  li d, 0xa8c0
b14: out TX, d inv keep t
  out TX, d t
  djnz n, b14
  out TX, d inv keep t
  li n, 15
  out TX, d t
  li d, 0x0200
b15: out TX, d inv keep t
  out TX, d t
  djnz n, b15
  out TX, d inv keep t
  li n, 15
  out TX, d t
  li d, 0x0000
b16: out TX, d inv keep t
  out TX, d t
  djnz n, b16
  out TX, d inv keep t
  li n, 15
  out TX, d t
  li d, 0x0000
b17: out TX, d inv keep t
  out TX, d t
  djnz n, b17
  out TX, d inv keep t
  li n, 15
  out TX, d t
  li d, 0x0000
b18: out TX, d inv keep t
  out TX, d t
  djnz n, b18
  out TX, d inv keep t
  li n, 15
  out TX, d t
  li d, 0xa8c0
b19: out TX, d inv keep t
  out TX, d t
  djnz n, b19
  out TX, d inv keep t
  li n, 15
  out TX, d t
  li d, 0x0100
b20: out TX, d inv keep t
  out TX, d t
  djnz n, b20
  out TX, d inv keep t
  li n, 143
  out TX, d t
  li d, 0x0000
b21: out TX, d inv keep t
  out TX, d t
  djnz n, b21
  out TX, d inv keep t
  li n, 15
  out TX, d t
  li d, 0x6068
b22: out TX, d inv keep t
  out TX, d t
  djnz n, b22
  out TX, d inv keep t
  li n, 15
  out TX, d t
  li d, 0x46d6
b23: out TX, d inv keep t
  out TX, d t
  djnz n, b23
  out TX, d inv keep t
  out TX, d t
  set TX, 1 t             ; end of frame
  adv 18
  set TX, 0
  adv 600
  jmp loop
