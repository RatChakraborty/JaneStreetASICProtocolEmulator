lane 0
pin CLK uio0
pin DAT uio1
reg d r1
reg n r2
loop:
  wait CLK, 0
  wait CLK, 1
  par 0
  li n, 8
b: wait CLK, 0
  in d, DAT
  wait CLK, 1
  djnz n, b
  wait CLK, 0
  in r5, DAT
  wait CLK, 1
  shr d, d, 8
  flags r5        ; odd parity: the flag is 1 if the frame is right
  and r5, r5, 1
  xor r5, r5, 1
  shl r5, r5, 8
  or d, d, r5
  wait CLK, 0
  wait CLK, 1
  push d
  jmp loop
