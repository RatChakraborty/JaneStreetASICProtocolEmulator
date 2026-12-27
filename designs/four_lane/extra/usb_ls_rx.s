; Low speed. Gives the host the bytes after SYNC two at a time, the first in the low half, because single bytes would come
; faster than the host link takes them. A packet ends with 256 plus the last byte, or with 512 if no byte is left.
; Every edge sets the deadline again, so the sender's clock may be off. No edge 20 clocks after a bit has begun means a 1.
lane 0
pin DP uio0
pin DM uio1
reg d r1
reg n r2
reg ones r3
reg lim r4
reg head r6             ; 1 until SYNC has passed
idle:
  li head, 1
  li n, 8
  li ones, 0
  wait DP, 0
  wait DP, 1
rose:                   ; an edge is a 0, unless six 1s came before it
  li lim, 60
  eq r5, ones, 6
  li ones, 0
  bnz r5, high
  call emit
high:
  wait DP, 0 lim
  flags r5
  and r5, r5, 2
  bz r5, fell
  add lim, lim, 40
  add ones, ones, 1
  li r5, 1
  call emit
  jmp high
fell:
  li lim, 60
  eq r5, ones, 6
  li ones, 0
  bl DM, end            ; both wires low
  bnz r5, low
  call emit
low:
  wait DP, 1 lim
  flags r5
  and r5, r5, 2
  bz r5, rose
  bl DM, end
  add lim, lim, 40
  add ones, ones, 1
  li r5, 1
  call emit
  jmp low
end:
  eq r5, n, 8
  shr d, d, 8           ; a single byte is in the high half
  shl r5, r5, 8
  or d, d, r5
  bnz r5, give
  li d, 512
give:
  push d
  wait DM, 1
  jmp idle
; adds the bit in r5
emit:
  shr d, d, 1
  shl r5, r5, 15
  or d, d, r5
  djnz n, done
  li n, 16
  bnz head, skip
  push d
skip:
  li head, 0
done:
  ret
