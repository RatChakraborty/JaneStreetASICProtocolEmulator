; 1 Mb/s, 16 bits with stuffing
lane 0
pin TX uio0
reg d r1
reg n r2
reg last r3
reg run r4
reg b r5
  set TX, 1
  tick 60
  li last, 1
  li run, 0
  pull d
  li n, 16
bit:
  shr b, d, 15
  shl d, d, 1
  set TX, b t
  eq r6, b, last
  bz r6, differs
  add run, run, 1
  eq r6, run, 5
  bz r6, next
  xor last, last, 1
  set TX, last t
differs:
  li run, 1
  bnz r6, next
  mov last, b
next:
  djnz n, bit
  set TX, 1 t
  halt
