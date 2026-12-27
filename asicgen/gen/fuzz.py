"""Random programs, run in the language's simulator and on the generated chip.

The simulator is the reference model: what a program gives the host must be the same on both. TASKS has the form the
chip bench reads, so the chip is driven through its real host link.
"""
import functools
import random

from ..tio.lang import OPS, normalize
from ..tio.sim import World, program

REGS = "abcd"


def _expr(r, depth):
    if depth == 0 or r.random() < 0.3:
        return ("r", r.choice(REGS)) if r.random() < 0.6 else ("k", r.choice((0, 1, 2, 3, 7, 8, 30, 31, 255, 0x8000, r.randrange(1 << 16))))
    op = r.choice(sorted(OPS))
    a, b = _expr(r, depth - 1), _expr(r, depth - 1)
    if op in ("shl", "shr"):
        b = ("k", r.randrange(16))             # hardware shifts by the low 4 bits only
    return (op, a, b)


def _block(r, n, loops):
    out = []
    for _ in range(n):
        x = r.random()
        if x < 0.5:
            out.append(("let", ("r", r.choice(REGS)), _expr(r, 2)))
        elif x < 0.65:
            out += [("let", ("r", c := r.choice(REGS)), ("and", ("r", c), ("k", 1))), ("let", ("r", c), ("shr", ("r", c), ("k", 1)))]
        elif x < 0.72:
            out.append(("adv", ("k", r.choice((3, 40, 700)))))
        elif x < 0.86 and loops:
            count = ("k", r.randrange(4)) if r.random() < 0.7 else ("and", ("r", r.choice(REGS)), ("k", 3))
            out.append(("repeat", count, ("seq", *_block(r, r.randrange(1, 4), loops - 1))))
        else:
            out.append(("if", _expr(r, 1), ("seq", *_block(r, r.randrange(1, 3), 0)), ("seq", *_block(r, r.randrange(3), 0))))
    return out


def make(seed):
    r = random.Random(seed)
    body = [("pull", ("r", x)) for x in REGS] + _block(r, 7, 2)
    for x in REGS:
        body.append(("push", ("r", x)))
    prog = normalize(("seq", *body, ("wait", ("p", "GO"), ("k", 0)), ("set", ("p", "DONE"), ("k", 0))))
    values = [r.randrange(1 << 16) for _ in REGS]
    out, w = [], World({"GO": 0})
    w.run({"dut": program(w, "dut", prog, values, out, [])}, 10**7)

    def check(w):
        w.drive("peer", "GO", 0)
        yield ("wait", "DONE", 0)
    return prog, dict(name=f"random_{seed}", pins={"GO": "in", "DONE": "out"}, host_in=values, expect=out, limit=60_000, check=check)


class _Made(dict):
    """The listed programs, and any other random_N as soon as somebody asks for it."""
    def __init__(self, part, names):
        self.part = part
        super().__init__({n: _all(n)[part] for n in names})

    def __missing__(self, name):
        self[name] = _all(name)[self.part]
        return self[name]


@functools.lru_cache(400)
def _all(name):
    return make(int(name.removeprefix("random_")))


NAMES = [f"random_{k}" for k in range(160)]
PROGS, TASKS = _Made(0, NAMES), _Made(1, NAMES)
