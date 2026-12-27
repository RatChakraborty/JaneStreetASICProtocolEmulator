; 100 kHz: write a register number, start again, read two bytes. The host gives address, register and read address.
lane 0
pin SDA uio0 od
pin SCL uio1 od
reg d r1
reg n r2
reg q r3
reg left r4
  set SDA, 1
  set SCL, 1
  tick 300
  pull d
  set SDA, 0
  set SCL, 0 t
  call send
  pull d
  call send
  set SDA, 1
  set SCL, 1 t
  wait SCL, 1
  set SDA, 0 t          ; repeated start
  set SCL, 0 t
  pull d
  call send
  li left, 2
read:
  set SDA, 1
  li q, 0
  li n, 8
r: set SCL, 1 t
  wait SCL, 1
  adv 40
  in q, SDA msb
  set SCL, 0 t
  djnz n, r
  push q
  eq r5, left, 1        ; acknowledge all but the last byte
  set SDA, r5
  set SCL, 1 t
  wait SCL, 1
  set SCL, 0 t
  djnz left, read
  set SDA, 0
  set SCL, 1 t
  wait SCL, 1
  set SDA, 1 t
  halt
; sends d and gives the acknowledge bit to the host
send:
  shl d, d, 8
  li n, 8
s: out SDA, d msb
  set SCL, 1 t
  wait SCL, 1
  set SCL, 0 t
  djnz n, s
  set SDA, 1
  set SCL, 1 t
  wait SCL, 1
  adv 40
  li q, 0
  in q, SDA msb
  push q
  set SCL, 0 t
  ret
