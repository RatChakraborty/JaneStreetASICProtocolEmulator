"""Assembler for the generated chips: python -m asicgen.gen.asm TABLE.json PROGRAM [--list]

Prints the program image as JSON, which tools/protohost.py loads into a chip. --list shows every word instead. The manual that
manual.py writes for a chip explains the language. It is the compiler's, plus control lines for what that cannot express:

    lane                   what follows belongs to the next lane
    pin NAME uio3          name a chip pin, before the first lane
    name:                  label
    jmp name / nop / halt
    brz r name             jump if the register is 0
    djnz r name            subtract 1 and jump unless the result is 0
    rep N name             repeat everything up to the label N times without any cost per round
"""
import json
import re
import sys
from pathlib import Path

from ..tio import mine
from ..tio.lang import LEAVES, OPS, parse
from . import table
from .compiler import BANK, CompileError, Lane, leaves, link, place

BASE = {"ui": 0, "uo": 8, "uio": 16}
OPERANDS = {"jmp": ["name"], "brz": ["r", "name"], "djnz": ["r", "name"], "rep": ["N", "name"], "nop": [], "halt": []}
FORMS = {"set": "pe", "oe": "pe", "let": "re", "adv": "e", "wait": "pk", "pull": "r", "push": "e"}


def check(t):
    """Raise CompileError if a statement is not one of the language's."""
    op, args = t[0], t[1:]
    if op == "seq":
        for x in args:
            check(x)
        return None
    if op in ("loop", "repeat", "if"):
        if len(args) != {"loop": 1, "repeat": 2, "if": 3}[op]:
            raise CompileError(f"wrong number of parts in ({op} ...)")
        for x in args[op in ("repeat", "if"):]:
            if x[0] != "seq":
                raise CompileError(f"({op} ...) needs (seq ...) for its branches")
            check(x)
        return expression(args[0]) if op in ("repeat", "if") else None
    if op in OPERANDS:
        raise CompileError(f"{op} cannot stand inside another statement. Use labels with {'rep or ' * (op == 'nop')}djnz instead of the statement around it")
    if op not in FORMS:
        raise CompileError(f"unknown statement ({op} ...)")
    if len(args) != len(FORMS[op]):
        raise CompileError(f"({op} ...) takes {len(FORMS[op])} operand{'s' * (len(FORMS[op]) > 1)}")
    for kind, x in zip(FORMS[op], args):
        if kind == "e":
            expression(x)
        elif x[0] != kind:
            raise CompileError(f"({op} ...) needs " + {"p": "a pin, in upper case", "r": "a register, in lower case", "k": "0 or 1"}[kind]
                               + f" where it has {x[1] if x[0] in LEAVES else 'an expression'}")


def expression(x):
    if x[0] == "p":
        raise CompileError(f"write (in {x[1]}) to read a pin")
    if x[0] in LEAVES:
        if x[0] == "k" and x[1] > 65535:
            raise CompileError(f"{x[1]} does not fit into 16 bits")
        return
    if x[0] == "in" and len(x) == 2 and x[1][0] == "p":
        return
    if x[0] not in OPS or len(x) != 3:
        raise CompileError(f"unknown expression ({x[0]} ...)")
    expression(x[1])
    expression(x[2])


def pieces(x):
    """A line outside of any statement, cut into labels, control lines and statements. Control lines may be in parentheses."""
    out = []
    while x := x.strip():
        label = re.match(r"\w+:", x)
        if label:
            end = label.end()
        elif x[0] == "(":
            depth = 0
            for k, c in enumerate(x):
                depth += {"(": 1, ")": -1}.get(c, 0)
                if depth == 0:
                    break
            if depth:
                return [*out, x]                     # goes on in the next line
            end = k + 1
        else:
            return [*out, x]
        piece, x = x[:end], x[end:]
        if x and x[0] == ")":
            return [*out, piece + x]                 # one too many, for the message about it
        inner = piece.strip("() ")
        out.append(inner if piece[0] == "(" and "(" not in inner and inner.split()[:1] and inner.split()[0] in OPERANDS else piece)
    return out


def items_of(text, first):
    """[(line number, item)] of one lane. Neighboring lines with statements make one item, so the compiler can merge them."""
    out, block, at, depth = [], [], 0, 0

    def close():
        if block:
            try:
                prog = parse(" ".join(block))
                check(prog)
            except (IndexError, TypeError, KeyError):
                raise CompileError(f"line {at}: a statement is not complete") from None
            except ValueError as e:
                raise CompileError(f"line {at}: {e}") from None
            out.append((at, prog))
            block.clear()
    for no, raw in enumerate(text.splitlines(), first):
        x = raw.split(";")[0].strip()
        head, d = 0, depth
        while d and head < len(x):                   # the rest of a statement from the lines before
            d += {"(": 1, ")": -1}.get(x[head], 0)
            head += 1
        for x in [x[:head]] * bool(head) + pieces(x[head:]):
            label, words = re.fullmatch(r"(\w+):", x), x.split()
            if depth == 0 and (label or words[0] in OPERANDS):
                close()
                if not label and len(words) - 1 != len(OPERANDS[words[0]]):
                    raise CompileError(f"line {no}: {x}: write it as {' '.join([words[0], *OPERANDS[words[0]]])}")
                out.append((no, ("label", label[1]) if label else tuple(words)))
                continue
            if depth == 0 and x[0] != "(":
                raise CompileError(f"line {no}: {x!r} is neither a statement in parentheses, a label nor a control line")
            depth += x.count("(") - x.count(")")
            if depth < 0:
                raise CompileError(f"line {no}: a ) without its (")
            at = at if block else no
            block.append(x)
    if depth:
        raise CompileError(f"line {at}: a statement that starts here has no )")
    close()
    return out


def lane(t, items, pin_of):
    """The linked words of one lane."""
    prog = ("seq", *(s for _, i in items if i[0] == "seq" for s in i[1:]))
    ln = Lane(t, ("seq",), pin_of)
    ln.regs, ln.pins = leaves(prog, "r", {}), leaves(prog, "p", {})
    if len(ln.regs) > 8:
        raise CompileError(f"line {items[0][0]}: {len(ln.regs)} registers, but a lane has 8")
    if len(ln.pins) > t.d["pin_slots"]:
        raise CompileError(f"line {items[0][0]}: {len(ln.pins)} pins, but a lane has {t.d['pin_slots']}. Let two lanes share them")
    ctl, labels = t.control, [i[1] for _, i in items if i[0] == "label"]
    code = [ctl["misc"] << 11 | table.MISC["map"] << 9 | s << 5 | pin_of[p] for p, s in ln.pins.items()]
    for k, (no, i) in enumerate(items):
        try:
            line = " ".join(map(str, i)) if i[0] in OPERANDS else ""
            if i[0] == "label" and labels.count(i[1]) > 1:
                raise CompileError(f"label {i[1]} is there twice")
            if i[0] in ("jmp", "brz", "djnz", "rep") and i[-1] not in labels:
                raise CompileError(f"{line}: there is no label {i[-1]}")
            if i[0] in ("brz", "djnz", "rep") and not i[1].isdecimal() and i[1] not in ln.regs:
                raise CompileError(f"{line}: no statement uses a register {i[1]}")
            if i[0] == "rep":
                if i[1].isdecimal() and not 1 <= int(i[1]) <= 255:
                    raise CompileError(f"{line}: the count must be from 1 to 255")
                body = [x for _, x in items[k + 1:]]
                if ("label", i[2]) not in body or all(x[0] == "label" for x in body[:body.index(("label", i[2]))]):
                    raise CompileError(f"{line}: the label must come later, with something to repeat before it. It marks the end of the repeated part")
            if i[0] == "seq":
                code += ln.body(i)
            elif i[0] == "label":
                code.append(i)
            elif i[0] in ("jmp", "nop", "halt"):
                code.append(ln.misc(i[0], *i[1:]))
            elif i[0] == "rep":
                e = ("k", int(i[1])) if i[1].isdecimal() else ("r", i[1])
                f, long, _, _ = ln.value(e, 0)
                code += [("rep", ctl["rep"] << 11 | f << 7, i[2], int(long is not None)), *([] if long is None else [long])]
            else:
                code.append((ctl[i[0]] << 11 | ln.regs[i[1]] << 8, i[2]))
        except CompileError as e:
            raise CompileError(f"line {no}: {e}") from None
    return link([*code, ln.misc("halt")])


def assemble(d, text, kinds=None):
    """The job for a chip with the design table d. Without pin lines, kinds maps every pin to in, out or od, and the pins are chosen here."""
    t, image, words, given, parts, start = table.Table(d), [], 0, {}, [[]], [1]
    for no, x in enumerate(text.splitlines(), 1):
        w = x.split(";")[0].split()
        if w and re.fullmatch(r"lane\b.*", " ".join(w)):
            parts.append([])
            start.append(no + 1)
        elif w and w[0] == "pin":
            m = re.fullmatch(r"(uio|ui|uo)([0-7])", w[2]) if len(w) == 3 else None
            if not m or not w[1].isupper() or w[1] in given or (m[1], int(m[2])) in {("ui", 0), ("ui", 1), ("ui", 2), ("uo", 0)}:
                raise CompileError(f"line {no}: write pin NAME uio3, with a new name in upper case and a pin that the host link does not use")
            given[w[1]] = m[1], int(m[2])
            parts[-1].append("")
        else:
            parts[-1].append(x)
    lanes = [i for p, n in zip(parts, start) if (i := items_of("\n".join(p), n))]
    if not lanes:
        raise CompileError("the program is empty")
    if len(lanes) > t.lanes:
        raise CompileError(f"{len(lanes)} programs, but the chip has {t.lanes} lanes")
    used = list(leaves(("seq", *(i for ln in lanes for _, i in ln if i[0] == "seq")), "p", {}))
    if given:
        if missing := [p for p in used if p not in given]:
            raise CompileError(f"no pin line for {', '.join(missing)}")
        pins = given
    else:
        # Pins that the protocol does not have connect lanes to each other, over pins of the chip that are otherwise free.
        kinds = kinds or {}
        pins = place({**kinds, **dict.fromkeys((p for p in used if p not in kinds), "out")})
    if len(set(pins.values())) < len(pins):
        raise CompileError("two names for one pin")
    number = {n: BASE[k] + i for n, (k, i) in pins.items()}
    for k, items in enumerate(lanes):
        code = lane(t, items, number)
        image += [0] * (k * BANK - len(image)) + code
        words += len(code)
    push, pull = ([k for k, ln in enumerate(lanes) if any(i[0] == "seq" and mine.contains(i, op) for _, i in ln)] for op in ("push", "pull"))
    return {"pins": {n: f"{k}{i}" for n, (k, i) in pins.items() if given or n in kinds}, "image": image, "words": words,
            "lanes": [{"channel": k, "entry": 0} for k in range(len(lanes))], "in": pull[0] if pull else 0, "out": push[0] if push else 0}


def listing(d, job):
    """Every instruction of an image with its address, words and operands. An instruction takes one clock per word."""
    t, out = table.Table(d), []
    code = {i.code: i for i in t.instrs.values()}
    control = {v: k for k, v in t.control.items()}
    for lane_ in job["lanes"]:
        pc, end = lane_["channel"] * BANK, len(job["image"])
        out.append(f"lane {lane_['channel']}")
        while pc < min(end, (lane_["channel"] + 1) * BANK):
            w = job["image"][pc]
            op, n = w >> 11, 1
            if op in control:
                name = control[op]
                if name == "misc":
                    name = {v: k for k, v in table.MISC.items()}[w >> 9 & 3]
                text = {"jmp": f"to {w & 255}", "map": f"P{w >> 5 & 15} = pin {w & 31}", "brz": f"r{w >> 8 & 7} to {w & 255}",
                        "djnz": f"r{w >> 8 & 7} to {w & 255}"}.get(name, "")
                if name == "rep":
                    e = w >> 7 & 15
                    n += e == table.LONG_E
                    count = job["image"][pc + 1] if e == table.LONG_E else f"r{e}" if e < 8 else t.small[e - 8]
                    text = f"{count or 'forever'}, to {(pc + n - 1 + (w & 127)) % BANK}"
            else:
                ins = code[op]
                ws, name, n, ops = job["image"][pc:pc + ins.words], ins.name, ins.words, []
                for i, (kind, k, lsb) in sorted(ins.fields.items()):
                    v = ws[k] >> lsb & (1 << t.bits[kind]) - 1
                    if kind == "K" and v == table.LONG_K or kind == "E" and v == table.LONG_E:
                        v, n = job["image"][pc + n], n + 1
                    elif kind == "E":
                        v = f"r{v}" if v < 8 else t.small[v - 8]
                    elif kind in "RP":
                        v = f"{kind if kind == 'P' else 'r'}{v}"
                    ops.append(str(v))
                text = ", ".join(ops)
            out.append(f"  {pc % BANK:3}  {n}  {name} {text}".rstrip())
            pc += n
            if control.get(op) == "misc" and w >> 9 & 3 == table.MISC["halt"] and not any(job["image"][pc:(lane_["channel"] + 1) * BANK]):
                break
    return "\n".join(out)


def main(d, args):
    if not args or set(args[1:]) - {"--list"}:
        sys.exit("usage: PROGRAM [--list]")
    try:
        job = assemble(d, Path(args[0]).read_text())
    except (CompileError, OSError) as e:
        sys.exit(f"error: {e}")
    print(listing(d, job) if "--list" in args else json.dumps(job))


if __name__ == "__main__":
    main(json.loads(Path(sys.argv[1]).read_text()), sys.argv[2:])
