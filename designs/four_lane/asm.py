"""Assembler for the four-lane design.

    python asm.py program.s        prints the chip evaluator's JSON for the program

Directives: "lane N" starts the program of a lane, "pin NAME uio3 [od]" maps the next of the lane's 8 pins
("clock NAME uo1" maps pin 7, which side effects drive), "bus [D] uio0 [out]" puts the bus on 8 pins, named D0 to D7, "reg NAME r1" names a
register and "NAME = 521" a constant. "host in N" and "host out N" name the lanes that exchange values with the host.
"""
import json
import re
import sys

ALU = {n: i for i, n in enumerate("add sub and or xor shl shr eq ltu lts parity rev crc swap andn mov".split())}
IMM = {"add": 0, "and": 1, "or": 2, "xor": 3, "shl": 4, "shr": 5, "eq": 6, "ltu": 7}
UNARY = {"parity", "rev", "swap", "mov"}
SYS = {"pull": 0, "push": 1, "trypull": 2, "trypush": 3, "halt": 4, "signal": 5, "await": 6, "par": 7}
FN = {"jr": 0, "inb": 1, "outb": 2, "elapsed": 3, "flags": 4}
ORDER = [f"{k}{i}" for k in ("uio", "uo", "ui") for i in range(8)]
SIDE = {"ckt": 1, "ck0": 2, "ck1": 3}


class AsmError(ValueError):
    pass


def chip_pin(name):
    m = re.fullmatch(r"(uio|uo|ui)([0-7])", name)
    if not m:
        raise AsmError(f"{name!r} is not a chip pin")
    n = {"uio": 0, "uo": 8, "ui": 16}[m[1]] + int(m[2])
    if n in (8, 16, 17, 18):
        raise AsmError(f"{name} belongs to the host link")
    return n


class Lane:
    def __init__(self):
        self.words, self.fix, self.labels, self.pins, self.regs, self.consts = [], [], {}, {}, {}, {}

    def reg(self, t, must=True):
        t = self.regs.get(t, t)
        if re.fullmatch(r"r[0-7]", t):
            return int(t[1])
        if must:
            raise AsmError(f"{t!r} is not a register")
        return None

    def pin(self, t):
        if t not in self.pins:
            raise AsmError(f"{t!r} is not a mapped pin")
        return self.pins[t]

    def num(self, t, lo, hi):
        if "**" in t or len(t) > 60 or not re.fullmatch(r"[\w+\-*/()]+", t):
            raise AsmError(f"bad number {t!r}")
        try:
            n = eval(re.sub(r"[A-Za-z_]\w*", self._const, t), {"__builtins__": {}})  # numbers and operators only
        except (SyntaxError, ArithmeticError, TypeError):
            raise AsmError(f"bad number {t!r}") from None
        if not isinstance(n, int):
            raise AsmError(f"{t} is not a whole number, use // to divide")
        if not lo <= n <= hi:
            raise AsmError(f"{t} = {n} is outside {lo}..{hi}")
        return n

    def _const(self, m):
        if re.fullmatch(r"x[0-9a-fA-F]+|b[01]+", m[0]):
            return m[0]
        if m[0] not in self.consts:
            raise AsmError(f"unknown name {m[0]!r}")
        return str(self.consts[m[0]])

    def emit(self, w):
        self.words.append(w & 0xFFFF)

    def load(self, rd, n):
        self.emit(6 << 13 | rd << 10 | n & 0x3FF)
        if n >> 10:
            self.emit(7 << 13 | 7 << 10 | rd << 7 | n >> 10)

    def statement(self, op, a, flags):
        if op == "pin" or op == "clock":
            slot = 7 if op == "clock" else len([p for p in self.pins.values() if p != 7])
            if slot > 7 or a[0] in self.pins:
                raise AsmError("no lane pin left, or the name is taken")
            self.pins[a[0]] = slot
            self.load(0, chip_pin(a[1]) | ("od" in flags) << 5)
            self.emit(7 << 13 | 7 << 10 | 1 << 6 | 5 << 3 | slot)
            return
        if op == "bus":
            self.load(0, chip_pin(a[-1]) | ("out" in flags) << 5)
            self.emit(7 << 13 | 7 << 10 | 1 << 6 | 6 << 3)
            return
        if op == "reg":
            self.regs[a[0]] = a[1]
            return
        side = sum(SIDE[f] for f in flags if f in SIDE) << 7
        common = side | ("t" in flags) << 9 | ("inv" in flags) << 10
        if op in ("out", "in"):
            p, r = (a[0], a[1]) if op == "out" else (a[1], a[0])
            self.emit((op == "in") << 12 | ("msb" in flags) << 11 | common | ("keep" in flags) << 6
                      | self.pin(p) << 3 | self.reg(r))
        elif op in ("set", "dir"):
            r = self.reg(a[1], must=False)
            if r is not None:
                src = 2 << 11 | r
            elif a[1] == "par":
                src = 3 << 11
            else:
                src = self.num(a[1], 0, 1) << 11
            self.emit(1 << 13 | src | common | (op == "dir") << 6 | self.pin(a[0]) << 3)
        elif op == "wait":
            limit = self.reg(a[2]) if len(a) > 2 else 0
            self.emit(2 << 13 | self.num(a[1], 0, 1) << 12 | ("sync" in flags) << 11 | (len(a) > 2) << 10
                      | self.pin(a[0]) << 3 | limit)
        elif op == "adv":
            r = self.reg(a[0], must=False)
            self.emit(3 << 13 | (1 << 12 | r if r is not None else self.num(a[0], 0, 4095)))
        elif op == "tick":
            r = self.reg(a[0], must=False)
            self.emit(3 << 13 | 1 << 12 | (2 << 9 | r if r is not None else 1 << 9 | self.num(a[0], 0, 511)))
        elif op in SYS:
            low = 0 if op == "halt" else self.num(a[0], 0, 7) << 3 if op in ("signal", "await", "par") else self.reg(a[0])
            self.emit(3 << 13 | 1 << 12 | 3 << 9 | SYS[op] << 6 | low)
        elif op == "li":
            self.load(self.reg(a[0]), self.num(a[1], -32768, 65535) & 0xFFFF)
        elif op in ALU:
            self.alu(op, a)
        elif op in FN:
            self.emit(7 << 13 | 7 << 10 | self.reg(a[0]) << 7 | 1 << 6 | FN[op] << 3)
        elif op == "nop":
            self.emit(4 << 13 | ALU["mov"] << 9)
        elif op == "ret":
            self.emit(7 << 13 | 7 << 10 | 7 << 7 | 1 << 6)
        elif op in ("jmp", "call"):
            self.fix.append((len(self.words), a[0], False))
            self.emit(7 << 13 | (6 if op == "call" else 0) << 10)
        elif op in ("djnz", "bz", "bnz", "bl", "bh"):
            what = self.pin(a[0]) if op in ("bl", "bh") else self.reg(a[0])
            self.fix.append((len(self.words), a[1], True))
            self.emit(7 << 13 | {"djnz": 1, "bz": 2, "bnz": 3, "bl": 4, "bh": 5}[op] << 10 | what << 7)
        elif op == "word":
            self.emit(self.num(a[0], 0, 65535))
        else:
            raise AsmError(f"unknown instruction {op!r}")

    def alu(self, op, a):
        rd, ra = self.reg(a[0]), self.reg(a[1])
        rb = 0 if op in UNARY else self.reg(a[2], must=False)
        if rb is not None:
            return self.emit(4 << 13 | ALU[op] << 9 | rd << 6 | ra << 3 | rb)
        if op == "sub":
            op, n = "add", -self.num(a[2], -63, 64)
        elif op in IMM:
            n = self.num(a[2], *((-64, 63) if op == "add" else (0, 15) if op in ("shl", "shr") else (0, 127)))
        else:
            raise AsmError(f"{op} needs registers")
        if rd != ra:
            self.emit(4 << 13 | ALU["mov"] << 9 | rd << 6 | ra << 3)
        self.emit(5 << 13 | IMM[op] << 10 | rd << 7 | n & 0x7F)

    def finish(self):
        for at, label, relative in self.fix:
            if label not in self.labels:
                raise AsmError(f"unknown label {label!r}")
            to = self.labels[label]
            if relative:
                to -= at
                if not -64 <= to <= 63:
                    raise AsmError(f"branch to {label} is too far")
                to &= 0x7F
            self.words[at] |= to
        if len(self.words) > 256:
            raise AsmError(f"program has {len(self.words)} words, 256 fit")
        return self.words


FLAGS = {"od", "msb", "inv", "keep", "t", "sync", "out", *SIDE}


def assemble(text):
    lanes, cur, host, wiring = {}, None, {"in": 0, "out": 0}, {}
    for no, line in enumerate(text.splitlines(), 1):
        line = re.sub(r";.*", "", line).strip()
        try:
            while m := re.match(r"(\w+):\s*", line):
                cur.labels[m[1]] = len(cur.words)
                line = line[m.end():]
            if not line:
                continue
            if m := re.fullmatch(r"(\w+)\s*=\s*(.+)", line):
                cur.consts[m[1]] = cur.num(m[2], -65535, 65535)
                continue
            op, _, rest = line.partition(" ")
            if op == "lane":
                cur = lanes.setdefault(int(rest), Lane())
                continue
            if op == "host":
                way, n = rest.split()
                host[way] = int(n)
                continue
            args = [x for x in re.split(r"[,\s]+", rest.strip()) if x]
            flags = {x for x in args if x in FLAGS and x not in (cur.pins if op != "pin" else {})}
            args = [x for x in args if x not in flags]
            if op in ("pin", "clock", "reg") and rest.split()[0] in FLAGS:
                raise AsmError(f"{rest.split()[0]!r} is a flag, so it cannot be a name")
            if op in ("pin", "clock", "bus"):
                names = [(args[0], args[1])] if op != "bus" else []
                if op == "bus" and len(args) > 1:
                    first = ORDER.index(args[1])
                    names = [(f"{args[0]}{i}", ORDER[first + i]) for i in range(8) if first + i < 24]
                for name, chip in names:
                    if wiring.setdefault(name, chip) != chip:
                        raise AsmError(f"{name} is on two chip pins")
            cur.statement(op, args, flags)
        except (AsmError, IndexError, ValueError, AttributeError) as e:
            raise AsmError(f"line {no}: {line!r}: {e if str(e) else type(e).__name__}") from None
    image = [0] * (256 * (max(lanes) + 1))
    for k, lane in lanes.items():
        w = lane.finish()
        image[256 * k:256 * k + len(w)] = w
    return dict(pins=wiring, image=image, lanes=[dict(channel=k, entry=0) for k in sorted(lanes)],
                words=sum(len(x.words) for x in lanes.values()), **host)


if __name__ == "__main__":
    try:
        print(json.dumps(assemble(open(sys.argv[1]).read())))
    except AsmError as e:
        sys.exit(f"error: {e}")
