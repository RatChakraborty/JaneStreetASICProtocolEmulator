lane 0
pin D0 uio0
pin D1 uio1
reg a r1
reg c r2
reg n r3
reg b r4
reg p r5
  set D0, 1
  set D1, 1
  li r6, 27000
  pull a
  pull c
  li p, 0xfff
  and p, p, c
  parity p, p
  xor p, p, 1     ; the last bit
  shr b, c, 12
  shl r0, a, 8
  xor b, b, r0
  parity b, b
  call bit
  shl a, a, 8
  li n, 8
x: shr b, a, 15
  shl a, a, 1
  call bit
  djnz n, x
  li n, 16
y: shr b, c, 15
  shl c, c, 1
  call bit
  djnz n, y
  mov b, p
  call bit
  halt
bit:
  set D1, b inv
  set D0, b
  adv 3000
  set D0, 1
  set D1, 1
  adv r6
  ret
