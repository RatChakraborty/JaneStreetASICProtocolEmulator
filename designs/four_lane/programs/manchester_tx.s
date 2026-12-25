; 10 Mb/s: a new level every 3 clocks, bytes back to back
lane 0
pin TX uio0
reg d r1
reg n r2
  set TX, 0
  tick 3
  pull d
  adv 1500        ; the host link is slower than the line, so let the FIFO fill first
  li n, 8
b: out TX, d inv keep t
  out TX, d t
  djnz n, b
  pull d
  out TX, d inv keep t
  li n, 7
  out TX, d t
  jmp b
