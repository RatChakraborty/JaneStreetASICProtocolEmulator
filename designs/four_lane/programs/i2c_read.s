; 375 kHz, since SCL has to stay low for 1.3 us; start, address, one byte with NACK, stop
lane 0
pin SDA uio0 od
pin SCL uio1 od
reg d r1
reg n r2
reg q r3
  set SDA, 1
  set SCL, 1
  tick 80
  pull d
  set SDA, 0
  set SCL, 0 t
  call send
  li q, 0
  li n, 8
r: set SCL, 1 t
  wait SCL, 1
  adv 40
  in q, SDA msb
  set SCL, 0 t
  djnz n, r
  set SCL, 1 t
  wait SCL, 1
  set SCL, 0 t
  push q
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
