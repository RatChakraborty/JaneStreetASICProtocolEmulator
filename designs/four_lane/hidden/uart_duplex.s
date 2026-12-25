host out 1
lane 0
pin TX uio0
reg d r1
reg n r2
  set TX, 1
  tick 60
loop:
  pull d
  set TX, 0
  par 0
  li n, 8
b: out TX, d t
  djnz n, b
  set TX, par t
  set TX, 1 t
  adv 60
  jmp loop

lane 1
pin RX uio1
reg d r1
reg n r2
  tick 60
loop:
  wait RX, 0
  adv 30
  par 0
  li n, 8
b: in d, RX t
  djnz n, b
  in r5, RX t
  shr d, d, 8
  flags r5
  and r5, r5, 1
  shl r5, r5, 8
  or d, d, r5
  adv 60
  push d
  jmp loop
