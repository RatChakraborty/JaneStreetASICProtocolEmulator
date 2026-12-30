"""The design table and the instruction format that follows from it.

    {"lanes": 1, "fast_loops": true, "pin_slots": 8, "fifo": 4, "small": [0, 1, 2, 4, 6, 7, 8],
     "instructions": [{"name": "out_lsb", "semantics": "(set P0 (and R0 1)) (let R0 (shr R0 1))"}]}

Instructions are written in the timed-I/O language, as the architect's are (isa.py). Every instruction, base or added,
becomes a list of steps. rtl.py turns steps into hardware and compiler.py picks instructions for a program, so the two
cannot disagree about what an instruction does.

A word is a 5-bit opcode and 11 operand bits. Operands that do not fit go to a second word. A constant that is not
available in its field sets the field to its highest value and follows in a word of its own.
"""
from dataclasses import dataclass, field

from .. import isa
from ..tio import mine

LONG_K, LONG_E = 31, 15
CONTROL = ("misc", "djnz", "brz", "rep")
MISC = {"jmp": 0, "halt": 1, "map": 2, "nop": 3}        # bits 10:9 of misc
LIMITS = {"pin_slots": (8, 16), "fifo": (4, 8, 128)}
DEFAULT = {"lanes": 1, "fast_loops": True, "pin_slots": 8, "fifo": 4, "small": [0, 1, 2, 4, 6, 7, 8],
           "instructions": []}


@dataclass
class Step:
    """What happens in one clock, and what the processor then waits for."""
    acts: list = field(default_factory=list)
    wait: tuple = None                         # ("adv", e) or ("wait", pin, level)
    load: tuple = None                         # (counter, count) at the start of a repeat
    loop: tuple = None                         # (counter, first step) at the end of a repeat

    def has(self, op):
        return any(mine.contains(a, op) for a in self.acts)


@dataclass
class Instr:
    name: str
    code: int
    pattern: tuple
    fields: dict                               # hole number: (kind, word, lowest bit)
    words: int                                 # without long constants
    steps: list


def steps_of(pat):
    out, cur = [], [Step()]

    def close():
        out.append(cur[0])
        cur[0] = Step()

    def go(stmts, depth):
        for s in stmts:
            op = s[0]
            if op in ("adv", "wait"):
                cur[0].wait = s
                close()
            elif op == "repeat":
                if depth == 2:
                    raise isa.SpecError("repeat can be nested only twice in one instruction")
                cur[0].load = (depth, s[1])
                close()
                first = len(out)
                go(s[2][1:], depth + 1)
                if cur[0].acts or len(out) == first or out[-1].loop:
                    close()
                out[-1].loop = (depth, first)
            else:
                timed = op == "if" and any(mine.contains(s, x) for x in ("adv", "wait", "repeat", "pull", "push"))
                if timed:
                    raise isa.SpecError("an if inside an instruction can hold only set, oe and let")
                if op in ("pull", "push") and cur[0].has(op):
                    close()
                cur[0].acts.append(s)
    go(pat, 0)
    if cur[0].acts or not out:
        close()
    return out


class Table:
    def __init__(self, d):
        d = {**DEFAULT, **d}
        extra = set(d) - set(DEFAULT)
        if extra:
            raise isa.SpecError(f"unknown entries {sorted(extra)}")
        if type(d["lanes"]) is not int or not 1 <= d["lanes"] <= 4:
            raise isa.SpecError("lanes must be 1 to 4")
        for k, ok in LIMITS.items():
            if d[k] not in ok:
                raise isa.SpecError(f"{k} must be {ok[0]} or {ok[1]}")
        small = d["small"]
        if not isinstance(small, list) or len(set(small)) != 7 or not all(type(x) is int and 0 <= x < 65536 for x in small):
            raise isa.SpecError("small must list 7 different constants")
        if type(d["fast_loops"]) is not bool:
            raise isa.SpecError("fast_loops must be true or false")
        self.d, self.lanes, self.small, self.fast = d, d["lanes"], small, d["fast_loops"]
        self.pin_bits = {8: 3, 16: 4}[d["pin_slots"]]
        self.bits = {**mine.HOLE_BITS, "P": self.pin_bits}
        pats = dict(mine.BASE)
        for i in d["instructions"]:
            if not isinstance(i, dict) or not isinstance(i.get("name"), str) or i["name"] in pats:
                raise isa.SpecError("every instruction needs a new name")
            pats[i["name"]] = isa.parse_pattern(str(i.get("semantics", "")))
        self.control = {n: k for k, n in enumerate(CONTROL[:3 + self.fast])}
        if len(pats) + len(self.control) > 32:
            raise isa.SpecError(f"{len(pats) + len(self.control) - 32} instructions too many for a 5-bit opcode")
        self.instrs = {n: self._instr(n, k + len(self.control), p) for k, (n, p) in enumerate(pats.items())}

    def _instr(self, name, code, pat):
        kinds, room, fields = mine.holes(pat), [11], {}
        for i, k in sorted(kinds.items()):
            b = self.bits[k]
            w = next((w for w, r in enumerate(room) if r >= b), None)
            if w is None:
                room.append(16)
                w = len(room) - 1
            room[w] -= b
            fields[i] = (k, w, room[w])
        try:
            return Instr(name, code, pat, fields, len(room), steps_of(pat))
        except isa.SpecError as e:
            raise isa.SpecError(f"instruction {name}: {e}") from None

