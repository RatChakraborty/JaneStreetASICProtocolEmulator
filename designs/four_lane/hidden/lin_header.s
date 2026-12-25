lane 0
pin TX uio0
reg d r1
reg n r2
reg i r3
reg p r4
  set TX, 1
  li r5, 3125
  tick r5
  li r6, 43750
loop:
  pull i
  set TX, 0
  adv r6
  set TX, 1
  adv 4000
  li d, 0x55
  call send
  and p, i, 0b010111
  parity p, p
  shl p, p, 6
  or i, i, p
  and p, i, 0b111010
  parity p, p
  xor p, p, 1
  shl p, p, 7
  or d, i, p
  call send
  jmp loop
send:
  set TX, 0
  li n, 8
b: out TX, d t
  djnz n, b
  set TX, 1 t
  adv r5
  ret
