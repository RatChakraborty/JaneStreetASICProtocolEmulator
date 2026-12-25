"""Cycle-accurate Python model of one lane, written from ISA.md and used to check the RTL.

step() takes what the lane sees in a clock and returns what it does at that clock edge.
"""
M = 0xFFFF


def signed(v):
    return v - 65536 if v & 0x8000 else v


class Lane:
    def __init__(self):
        self.r = [0] * 8
        self.map, self.od = [0] * 8, [0] * 8
        self.val, self.drv = [1] * 8, [0] * 8
        self.bus_base, self.bus_val, self.bus_drv = 0, 255, 0
        self.run = self.late = self.par = self.flag = 0
        self.pc = self.el = self.tick = 0
        self.held = False  # the current instruction has already waited

    def start(self, entry):
        self.run, self.late, self.pc, self.el, self.par, self.flag, self.held = 1, 0, entry, 0, 0, 0, False

    def put(self, p, bit):
        self.val[p], self.drv[p] = bit, 0 if self.od[p] and bit else 1

    def step(self, w, pins, fin, fin_ok, fout_ok, events):
        """Run instruction word w for one clock. Returns {effect: value}."""
        fx = {}
        if not self.run:
            return fx
        r, el = self.r, self.el
        self.el = min(el + 1, M)
        lane_in = [pins >> (m if m < 24 else 0) & 1 for m in self.map]
        kind, x, y, z = w >> 13, w >> 6 & 7, w >> 3 & 7, w & 7
        nxt = self.pc + 1 & 255

        def blocked():
            self.held = True
            return fx

        def deadline(n, now):
            """Wait for the deadline n clocks after the last. now: act in the deadline's own clock."""
            if el + (0 if now else 1) < n:
                return False
            late = el + (0 if now else 1) - n
            if late:
                self.late = 1
            self.el = min(late + (1 if now else 0), M)
            return True

        if kind in (0, 1):
            if w >> 9 & 1 and not deadline(self.tick, True):
                self.held = False
                return fx
            inv, msb = w >> 10 & 1, w >> 11 & 1
            side = w >> 7 & 3
            if side:
                clock = {1: 1 - self.val[7], 2: 0, 3: 1}[side]
            if kind == 0:
                a, keep = r[z], w >> 6 & 1
                if w >> 12 & 1:
                    bit = moved = lane_in[y] ^ inv
                else:
                    bit = a >> 15 if msb else a & 1
                    moved = 0
                    self.put(y, bit ^ inv)
                if not keep:
                    r[z] = (a << 1 & M | moved) if msb else (a >> 1 | moved << 15)
                    self.par ^= bit
            else:
                src = w >> 11 & 3
                bit = [0, 1, r[z] & 1, self.par][src] ^ inv
                if w >> 6 & 1:
                    self.drv[y] = bit
                else:
                    self.put(y, bit)
            if side:
                self.put(7, clock)
        elif kind == 2:
            hit = lane_in[y] == w >> 12 & 1
            limited = w >> 10 & 1
            if not hit and not (limited and el >= r[z]):
                return blocked()
            if hit and (self.held or w >> 11 & 1):
                self.el = 4
            if limited:
                self.flag = int(not hit)
        elif kind == 3 and not w >> 12 & 1:
            if not deadline(w & 4095, False):
                self.held = False
                return fx
        elif kind == 3:
            sub = w >> 9 & 7
            if sub == 0:
                if not deadline(r[z], False):
                    self.held = False
                    return fx
            elif sub == 1:
                self.tick = w & 511
            elif sub == 2:
                self.tick = r[z]
            elif sub == 3:
                if (x == 0 and not fin_ok) or (x == 1 and not fout_ok) or (x == 6 and not events >> y & 1):
                    return blocked()
                if x in (0, 1, 6) and self.held:
                    self.el = 0
                if x in (0, 2) and fin_ok:
                    r[z], fx["pop"] = fin, 1
                if x == 2:
                    self.flag = fin_ok
                if x == 1 or x == 3 and fout_ok:
                    fx["push"] = r[z]
                if x == 3:
                    self.flag = fout_ok
                if x == 4:
                    self.run = 0
                    self.el = el
                    self.held = False
                    return fx  # stops before moving on
                if x == 5:
                    fx["set"] = 1 << y
                if x == 6:
                    fx["clear"] = 1 << y
                if x == 7:
                    self.par = y & 1
        elif kind in (4, 5):
            if kind == 4:
                op, rd, a, b = w >> 9 & 15, x, r[y], r[z]
            else:
                op = [0, 2, 3, 4, 5, 6, 7, 8][w >> 10 & 7]
                rd, a, b = w >> 7 & 7, r[w >> 7 & 7], w & 127
                if op == 0 and b & 64:
                    b |= 0xFF80
            r[rd] = [lambda: a + b, lambda: a - b, lambda: a & b, lambda: a | b, lambda: a ^ b,
                     lambda: a << (b & 15), lambda: a >> (b & 15), lambda: int(a == b), lambda: int(a < b),
                     lambda: int(signed(a) < signed(b)), lambda: bin(a).count("1") & 1,
                     lambda: int(f"{a:016b}"[::-1], 2), lambda: a >> 1 ^ (b if a & 1 else 0),
                     lambda: a >> 8 | a << 8, lambda: a & ~b, lambda: a][op]() & M
        elif kind == 6:
            r[w >> 10 & 7] = w & 1023
        else:
            c, i, rel = w >> 10 & 7, w >> 7 & 7, w & 127
            near = self.pc + (rel - 128 if rel & 64 else rel) & 255
            a = r[i]
            if c == 0:
                nxt = w & 255
            elif c == 1:
                r[i] = a - 1 & M
                nxt = near if r[i] else nxt
            elif c in (2, 3):
                nxt = near if (a == 0) == (c == 2) else nxt
            elif c in (4, 5):
                nxt = near if lane_in[i] == c - 4 else nxt
            elif c == 6:
                r[7], nxt = nxt, w & 255
            elif not w >> 6 & 1:
                r[i] = (w & 63) << 10 | a & 1023
            else:
                f = y
                if f == 0:
                    nxt = a & 255
                elif f == 1:
                    r[i] = sum((pins >> (p if (p := (self.bus_base + k) % 32) < 24 else 0) & 1) << k for k in range(8))
                elif f == 2:
                    self.bus_val = a & 255
                elif f == 3:
                    r[i] = el
                elif f == 4:
                    r[i] = self.flag << 1 | self.par
                elif f == 5:
                    self.map[z], self.od[z], self.drv[z] = a & 31, a >> 5 & 1, 0
                elif f == 6:
                    self.bus_base, self.bus_drv = a & 31, a >> 5 & 1
        self.held = False
        self.pc = nxt
        return fx

    def state(self):
        def num(b):
            return sum(v << i for i, v in enumerate(b))
        return (self.run, self.late, self.pc, self.el, self.tick, self.par, self.flag, *self.r, *self.map, num(self.od),
                num(self.val), num(self.drv), self.bus_base, self.bus_val, self.bus_drv)
