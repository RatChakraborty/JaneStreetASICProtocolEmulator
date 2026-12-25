; 115200 baud, 8N1
lane 0
pin TX uio0
bit = 521
reg d r1
reg n r2
  li r3, bit
  tick r3
  set TX, 1
loop:
  pull d
  set TX, 0
  li n, 8
b: out TX, d t
  djnz n, b
  set TX, 1 t
  adv r3
  jmp loop
