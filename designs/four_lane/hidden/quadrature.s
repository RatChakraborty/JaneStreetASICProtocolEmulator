; The encoder can change faster than the host reads, so steps wait in a register, one bit each.
lane 0
pin A uio0
pin B uio1
bus uio0
reg v r1
reg last r2
reg x r3
reg steps r4      ; waiting steps, oldest in bit 0: 1 is down
reg count r5
reg pos r6        ; last position the host was given
  li last, 0
  li steps, 0
  li count, 0
  li pos, 0
loop:
  inb v
  and v, v, 3
  shr x, v, 1
  xor v, v, x     ; Gray code to binary
  sub x, v, last
  mov last, v
  and x, x, 3
  bz x, send
  shr x, x, 1     ; 1 becomes 0 (up), 3 becomes 1 (down)
  shl x, x, count
  or steps, steps, x
  add count, count, 1
send:
  bz count, loop
  and x, steps, 1
  shl x, x, 1
  sub x, pos, x
  add x, x, 1
  trypush x
  flags r7
  and r7, r7, 2
  bz r7, loop
  mov pos, x
  shr steps, steps, 1
  sub count, count, 1
  jmp loop
