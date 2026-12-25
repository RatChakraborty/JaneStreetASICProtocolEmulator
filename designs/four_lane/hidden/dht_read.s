lane 0
pin DATA uio0 od
reg q r1
reg n r2
reg m r3
  set DATA, 1
  li r4, 62000
loop:
  pull q
  set DATA, 0
  adv r4
  set DATA, 1
  wait DATA, 1
  wait DATA, 0
  wait DATA, 1
  wait DATA, 0
  li m, 5
byte:
  li q, 0
  li n, 8
b: wait DATA, 1
  adv 2700
  in q, DATA msb
  wait DATA, 0
  djnz n, b
  push q
  djnz m, byte
  jmp loop
