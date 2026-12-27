; Four protocols at the same time: UART out, UART in, an LED strip and an I2C display
host in 0
host out 1
lane 0                  ; UART out, 115200 baud
pin TX uio0
reg d r1
reg n r2
  li r3, 521
  tick r3
  set TX, 1
  signal 0              ; the host starts this lane last, so the others wait for it
  signal 1
loop:
  pull d
  set TX, 0
  li n, 8
b: out TX, d t
  djnz n, b
  set TX, 1 t
  adv r3
  jmp loop

lane 1                  ; UART in, 115200 baud
pin RX uio1
reg d r1
reg n r2
  li r3, 521
  tick r3
loop:
  wait RX, 1
  wait RX, 0
  adv 260
  li n, 8
b: in d, RX t
  djnz n, b
  shr d, d, 8
  push d
  jmp loop

lane 2                  ; 8 WS2812 LEDs with calculated colors
pin LED uio2
reg c r1
reg d r2
reg n r3
reg k r4
reg step r5
  set LED, 0
  li c, 0x1234
  li step, 0x2F1B
  li k, 12
  await 0
  adv 500
word:
  mov d, c
  add c, c, step
  li n, 16
b: set LED, 1
  adv 24
  out LED, d msb
  adv 24
  set LED, 0
  adv 27
  djnz n, b
  djnz k, word
  halt

lane 3                  ; I2C at 375 kHz: switch a display on
pin SDA uio3 od
pin SCL uio4 od
reg d r1
reg n r2
  set SDA, 1
  set SCL, 1
  tick 80
  await 1
  adv 700
  set SDA, 0
  set SCL, 0 t
  li d, 0x78
  call send
  li d, 0x00
  call send
  li d, 0x8D
  call send
  li d, 0x14
  call send
  li d, 0xAF
  call send
  li d, 0xA5
  call send
  set SDA, 0
  set SCL, 1 t
  wait SCL, 1
  set SDA, 1 t
  halt
send:
  shl d, d, 8
  li n, 8
s: out SDA, d msb
  adv 5
  set SCL, 1 t
  wait SCL, 1
  set SCL, 0 t
  djnz n, s
  set SDA, 1
  adv 5
  set SCL, 1 t
  wait SCL, 1
  set SCL, 0 t
  ret
