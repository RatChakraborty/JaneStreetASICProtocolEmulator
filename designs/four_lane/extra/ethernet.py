"""Writes the program that sends an Ethernet frame at 10 Mb/s: python ethernet.py FRAME_HEX [PIN] > ethernet_tx.s

The host link is slower than the line, so the frame lies in the lane's memory and the host's values only start it. Frames up to 60 bytes
fit if they end in zeros, as short frames do. The checksum is added here."""
import sys
import zlib


def program(frame, pin="uio0"):
    frame = frame.ljust(60, b"\0")
    zeros = (len(frame) - len(frame.rstrip(b"\0"))) // 2
    data = frame + zlib.crc32(frame).to_bytes(4, "little")
    words = [int.from_bytes(data[i:i + 2], "little") for i in range(0, len(data), 2)]
    head = len(words) - 2 - zeros
    runs = [(w, 16) for w in words[:head]] + ([(0, 16 * zeros)] if zeros else []) + [(w, 16) for w in words[-2:]]
    out = [f"""; An Ethernet frame of {len(data)} bytes at 10 Mb/s, one for every value from the host. Written by ethernet.py
; Manchester code: a new level every 3 clocks. The next word is loaded between two levels.
lane 0
pin TX {pin}
reg d r1
reg n r2
  set TX, 0
  tick 3
loop:
  pull d
  adv 9
  li n, 31
p: set TX, 0 t          ; preamble: 1 0 1 0 ... 1 1
  set TX, 1 t
  set TX, 1 t
  set TX, 0 t
  djnz n, p
  set TX, 0 t
  set TX, 1 t
  set TX, 0 t
  li n, {runs[0][1] - 1}
  set TX, 1 t
  li d, {runs[0][0]:#06x}"""]
    for i, _ in enumerate(runs):
        nxt = runs[i + 1] if i + 1 < len(runs) else None
        out.append(f"b{i}: out TX, d inv keep t\n  out TX, d t\n  djnz n, b{i}\n  out TX, d inv keep t")
        if nxt:
            out.append(f"  li n, {nxt[1] - 1}\n  out TX, d t\n  li d, {nxt[0]:#06x}")
        else:
            out.append("  out TX, d t\n  set TX, 1 t             ; end of frame\n  adv 18\n  set TX, 0\n  adv 600\n  jmp loop")
    return "\n".join(out) + "\n"


if __name__ == "__main__":
    print(program(bytes.fromhex(sys.argv[1]), *sys.argv[2:3]), end="")
