"""Hand-written programs for a generated chip: python -m asicgen.bench.asm DESIGN_DIR [TASK ...] [--macro]

The language is that of the compiler, plus what it cannot express. One item per line, comments start with ";":
    (set TX 1) (adv 3)     statements, covered with the fewest words as the compiler does; consecutive lines count as one list
    name:                  label
    jmp name / nop / halt
    brz r name             jump if the register is 0
    djnz r name            subtract 1 and jump unless the result is 0
    rep N name             repeat everything up to the label N times without any cost per round
    lane                   the following lines belong to the next lane
"""
import argparse
import json
import re
import sys
import zlib
from pathlib import Path

from ..tio import mine
from ..tio.lang import parse
from . import chipbench, extra, hidden
from ..gen import table
from ..gen.compiler import BANK, CompileError, Lane, leaves, link, place

HERE = Path(__file__).parent / "programs"
SETS = {"extra": list(extra.TASKS), "visible": ["manchester_tx"], "hidden": list(hidden.TASKS)}
CONTROL = re.compile(r"(jmp|brz|djnz|rep|nop|halt)\b(.*)")
OPERANDS = {"jmp": ["name"], "brz": ["r", "name"], "djnz": ["r", "name"], "rep": ["N", "name"], "nop": [], "halt": []}


def lines(text):
    return [x for x in (re.sub(r";.*", "", x).strip() for x in text.splitlines()) if x]


def statements(text):
    try:
        return parse(text)
    except ValueError as e:
        raise CompileError(f"{e}: {text[:200]}") from None


def check(items, regs, pins, pin_of):
    """Names and numbers that the encoder would trip over, or encode as something else."""
    for p in pins:
        if p not in pin_of:
            raise CompileError(f"the task has no pin {p}, only {', '.join(pin_of)}")
    at = {}
    for k, i in enumerate(items):
        if i[0] == "label" and at.setdefault(i[1], k) != k:
            raise CompileError(f"label {i[1]} is there twice")
    for k, (op, *args) in enumerate(items):
        if op not in OPERANDS:
            continue
        line = " ".join([op, *args])
        if len(args) != len(OPERANDS[op]):
            raise CompileError(f"{line}: write it as {' '.join([op, *OPERANDS[op]])}")
        if args and args[-1] not in at:
            raise CompileError(f"{line}: there is no label {args[-1]}")
        if op == "rep" and args[0].isdecimal():
            if not 1 <= int(args[0]) <= 255:
                raise CompileError(f"{line}: the count must be from 1 to 255")
        elif len(args) == 2 and args[0] not in regs:
            raise CompileError(f"{line}: no statement uses a register {args[0]}")
        if op == "rep" and all(i[0] == "label" for i in items[k + 1:at[args[1]]]):
            raise CompileError(f"{line}: the label must come later, with something to repeat before it")


def lane(t, text, pin_of):
    """(linked words, whole program as one statement list) of one lane."""
    items, block = [], []
    for x in [*lines(text), "nop"]:
        c, label = CONTROL.fullmatch(x), re.fullmatch(r"(\w+):", x)
        if not c and not label:
            block.append(x)
            continue
        if block:
            items.append(statements(" ".join(block)))
            block = []
        items.append(("label", label[1]) if label else (c[1], *c[2].split()))
    items.pop()
    prog = ("seq", *(s for i in items if i[0] == "seq" for s in i[1:]))
    ln = Lane(t, ("seq",), pin_of)
    ln.regs, ln.pins = leaves(prog, "r", {}), leaves(prog, "p", {})
    if len(ln.regs) > 8 or len(ln.pins) > t.d["pin_slots"]:
        raise CompileError("too many registers or pins")
    check(items, ln.regs, ln.pins, pin_of)
    ctl, code = t.control, [t.control["misc"] << 11 | table.MISC["map"] << 9 | s << 5 | pin_of[p] for p, s in ln.pins.items()]
    for i in items:
        if i[0] == "seq":
            code += ln.body(i)
        elif i[0] == "label":
            code.append(i)
        elif i[0] in ("jmp", "nop", "halt"):
            code.append(ln.misc(i[0], *i[1:]))
        elif i[0] == "rep":
            f, long, _, _ = ln.value(parse(f"(push {i[1]})")[1][1], 0)
            code += [("rep", ctl["rep"] << 11 | f << 7, i[2], int(long is not None)), *([] if long is None else [long])]
        else:
            code.append((ctl[i[0]] << 11 | ln.regs[i[1]] << 8, i[2]))
    return link([*code, ln.misc("halt")]), prog


def assemble(d, text, kinds):
    """The job for a chip with the design table d, as compiler.compile gives it."""
    t, image, progs, words = table.Table(d), [], [], 0
    # Pins that the protocol does not have connect lanes to each other, over pins of the chip that are otherwise free.
    links = [p for p in dict.fromkeys(re.findall(r"\b[A-Z][A-Z0-9]*\b", " ".join(lines(re.sub(r"(?m)^lane\b.*", "", text))))) if p not in kinds]
    pins = place({**kinds, **dict.fromkeys(links, "out")})
    number = {n: {"ui": 0, "uo": 8, "uio": 16}[k] + i for n, (k, i) in pins.items()}
    parts = [p for p in re.split(r"(?m)^lane\b.*$", text) if lines(p)]
    if len(parts) > t.lanes:
        raise CompileError(f"{len(parts)} programs, but the chip has {t.lanes} lanes")
    for k, p in enumerate(parts):
        code, prog = lane(t, p, number)
        image += [0] * (k * BANK - len(image)) + code
        progs.append(prog)
        words += len(code)
    return {"pins": {n: f"{k}{i}" for n, (k, i) in pins.items() if n in kinds}, "image": image, "words": words,
            "lanes": [{"channel": k, "entry": 0} for k in range(len(parts))], "in": 0,
            "out": next((k for k, p in enumerate(progs) if mine.contains(p, "push")), 0)}


def ethernet(frame, small=()):
    """Program that sends a frame of up to 60 bytes at 10 Mb/s for every value from the host. Its data lie in program memory.

    Between two levels are 3 clocks: one sets the pin and two are left to load the next word or start the next loop.
    small lists the constants that the chip loads in one clock."""
    data = frame.ljust(60, b"\0")
    data += zlib.crc32(data).to_bytes(4, "little")
    runs = []
    for i in range(0, len(data), 2):
        w = int.from_bytes(data[i:i + 2], "little")
        if w == 0 and runs:
            runs[-1][1] += 16              # shifting leaves zeros behind, so they need no word of their own
        else:
            runs.append([w, 16])
    out = ["""(set TX 0)
loop:
(pull d)
(wait TX 0)               ; true at once: the deadline is now
rep 31 pre                ; preamble 1 0 1 0 ... 1 1
(adv 6) (set TX 1) (adv 6) (set TX 0)
pre:
(adv 6) (set TX 1) (adv 3) (set TX 0) (adv 3) (set TX 1)"""]
    for k, (w, n) in enumerate(runs):
        out.append(f"""(let d {w}){chr(10) + "nop" if w in small else ""}
(set TX (xor (and d 1) 1))
rep {n - 1} b{k}
(set TX (and d 1)) (let d (shr d 1))
nop
nop
(set TX (xor (and d 1) 1))
nop
nop
b{k}:
(set TX (and d 1)) (let d (shr d 1))""")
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
    jobs, bad = {w: {} for w in SETS}, {}
    for n in names or [n for ns in SETS.values() for n in ns]:
        which = next(w for w in SETS if n in SETS[w])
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
