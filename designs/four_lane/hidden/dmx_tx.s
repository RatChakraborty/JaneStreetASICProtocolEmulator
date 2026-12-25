lane 0
pin TX uio0
reg d r1
reg n r2
  set TX, 1
  tick 240
  li r3, 6300
  pull d
  set TX, 0
  adv r3
  set TX, 1
  adv 900
frame:
  set TX, 0
  li n, 8
b: out TX, d t
  djnz n, b
  set TX, 1 t
  adv 480
  pull d
  jmp frame
