lane 0
pin WS uio0
pin SD uio1
clock BCLK uio2
reg d r1
reg q r2          ; what is left of the previous sample, one bit
reg w r3
reg n r4
  set BCLK, 0
  li w, 1
  li q, 0
  tick 20
loop:
  pull d
  xor w, w, 1
  set WS, w
  out SD, q msb
  set BCLK, 1 t
  li n, 15
b: out SD, d msb ck0 t
  set BCLK, 1 t
  djnz n, b
  mov q, d
  set BCLK, 0 t
  jmp loop
