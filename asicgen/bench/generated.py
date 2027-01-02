"""Runs the hand-written programs on a generated chip: python -m asicgen.bench.generated DESIGN_DIR [TASK ...] [--macro]

They cover what the compiler's own programs do not: the extra protocols, streaming Manchester code, the hidden protocols,
and on chips with deep queues fast data, SPI targets and a CAN node. The
assembler is asicgen/gen/asm.py. This file is apart from it, because agents may not import anything that knows the hidden tasks.
"""
import argparse
import json
import sys
import zlib
from pathlib import Path

from ..gen import table
from ..gen.asm import assemble
from ..gen.compiler import CompileError
from . import burst, chipbench, extra, hidden, more

HERE = Path(__file__).parent / "programs"
SETS = {"extra": list(extra.TASKS), "visible": ["manchester_tx"], "hidden": list(hidden.TASKS)}
BURST = {"burst": list(burst.TASKS), "more": list(more.TASKS)}  # only for chips with deep queues


def ethernet(frame, small=()):
    """Program that sends a frame of up to 60 bytes at 10 Mb/s for every value from the host. Its data lie in program memory.

    Between two levels are 3 clocks: one sets the pin and two are left to load the next word or start the next loop. A pin takes bit 0 of
    a register, and the first level of a word is known here, so no chip needs an added instruction. Labels keep the assembler from
    joining statements that have to take a clock each. small lists the constants that the chip loads in one clock."""
    data = frame.ljust(60, b"\0")
    data += zlib.crc32(data).to_bytes(4, "little")
    runs = []
    for i in range(0, len(data), 2):
        w = int.from_bytes(data[i:i + 2], "little")
        if w == 0 and runs:
            runs[-1][1] += 16              # shifting leaves zeros behind, so they need no word of their own
        else:
            runs.append([w, 16])
    out = ["""(set TX 0) (let c 15) (let h 3)
loop:
(pull d)
(wait TX 0)               ; true at once: the deadline is now
rep 31 pre                ; preamble 1 0 1 0 ... 1 1
(adv 6) (set TX 1) (adv 6) (set TX 0)
pre:
(adv 6) (set TX 1) (adv h) (set TX 0) (adv h) (set TX 1)"""]
    for k, (w, n) in enumerate(runs):
        out.append(f"""(let d {w}){chr(10) + "nop" if w in small else ""}
(set TX {1 - w % 2})
{"nop" + chr(10) + "rep c" if n == 16 else f"rep {n - 1}"} b{k}
(set TX d)
s{k}:
(let d (shr d 1))
x{k}:
(let x (xor d 1))
i{k}:
(set TX x)
nop
nop
b{k}:
(set TX d)
e{k}:""")
    return "\n".join(out) + """
nop
nop
(set TX 1)                ; end of frame
rep 10 high
nop
nop
high:
(set TX 0)
rep 120 gap
nop
nop
nop
nop
nop
gap:
jmp loop
"""


def source(d, name):
    if name == "ethernet_tx":
        return ethernet(extra.ARP, table.Table(d).small)
    return next(HERE.glob(f"*/{name}.txt")).read_text()


def programs(d, names=()):
    """({set of checkers: {task: job}}, {task: why it does not fit the chip})."""
    sets = SETS | (BURST if d.get("fifo") == 128 else {})
    jobs, bad = {w: {} for w in sets}, {}
    for n in names or [n for ns in sets.values() for n in ns]:
        which = next(w for w in sets if n in sets[w])
        try:
            jobs[which][n] = assemble(d, source(d, n), chipbench.tasks_of(which)[n]["pins"])
        except CompileError as e:
            bad[n] = str(e)
    return jobs, bad


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("design")
    ap.add_argument("tasks", nargs="*")
    ap.add_argument("--macro", action="store_true", help="use the foundry's model of the memory")
    a = ap.parse_args()
    jobs, bad = programs(json.loads((Path(a.design) / "table.json").read_text()), a.tasks)
    for n, why in bad.items():
        print(f"{n:14}   - words  FAIL  {why}")
    for which, js in jobs.items():
        for n, r in (chipbench.run(a.design, list(js), which=which, programs=js, macro=a.macro) if js else {}).items():
            print(f"{n:14} {js[n]['words']:3} words  {'pass' if r['passed'] else 'FAIL'}  {r['reason'][:400]}")
            bad |= {} if r["passed"] else {n: r["reason"]}
    return bool(bad)


if __name__ == "__main__":
    sys.exit(main())
