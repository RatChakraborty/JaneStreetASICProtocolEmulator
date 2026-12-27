; A device at address 0x42. Written bytes go to the host, and reads are answered with the host's values.
; It holds SCL low while the host has nothing to give or takes nothing.
lane 0
pin SDA uio0 od
pin SCL uio1 od
reg d r1
reg n r2
reg first r3
reg rw r4
  set SDA, 1
  set SCL, 1
idle:
  wait SCL, 1
  wait SDA, 1
  wait SDA, 0
  bl SCL, idle
start:                  ; SDA fell while SCL is high
  li first, 1
byte:
  wait SCL, 0
  li d, 0
  wait SCL, 1
  bh SDA, hi            ; in the first bit, a change of SDA means stop or a new start
lo:
  bl SCL, more
  bl SDA, lo
  jmp idle
hi:
  bl SCL, one
  bh SDA, hi
  jmp start
one:
  li d, 1
more:
  li n, 7
b: wait SCL, 1
  in d, SDA msb
  wait SCL, 0
  djnz n, b
  bz first, data
  li first, 0
  and rw, d, 1
  shr d, d, 1
  eq d, d, 0x42
  bz d, idle
  set SDA, 0            ; acknowledge
  wait SCL, 1
  wait SCL, 0
  bnz rw, send
  set SDA, 1
  jmp byte
data:
  set SCL, 0
  set SDA, 0
  push d
  adv 10
  set SCL, 1
  wait SCL, 1
  wait SCL, 0
  set SDA, 1
  jmp byte
send:
  set SCL, 0
  pull d
  shl d, d, 8
  out SDA, d msb
  elapsed r5            ; let SDA settle for 10 clocks before SCL may rise
  add r5, r5, 10
  adv r5
  set SCL, 1
  li n, 7
s: wait SCL, 1
  wait SCL, 0
  out SDA, d msb
  djnz n, s
  wait SCL, 1
  wait SCL, 0
  set SDA, 1
  wait SCL, 1
  li d, 0
  in d, SDA msb
  wait SCL, 0
  bz d, send
  jmp idle
