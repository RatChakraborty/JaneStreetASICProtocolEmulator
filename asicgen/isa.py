"""Instruction sets as data: parsing, limits and measured cost.

An instruction's meaning is written in the timed-I/O language with operands P0 (pin),
R0 (register), K0 (constant 0..31, or an extra word) and E0 (register, small constant or
computed value). That makes a proposed instruction executable by the same compiler model
that evaluates mined ones, so a proposal is measured and not judged by its description.
"""
import re

from .tio import mine
from .tio.lang import OPS, normalize

MAX_NODES = 60
VALUE = {"R", "K", "E"}


class SpecError(ValueError):
    """A problem in a proposal, worded for the model that has to fix it."""


def parse_pattern(text):
    """Parse semantics such as (set P0 (and R0 1)) (let R0 (shr R0 1)) (adv K0)."""
    toks = re.findall(r"[()]|[^\s()]+", text)
    if len(toks) > 400:
        raise SpecError("semantics too long")
    pos, ids = 0, {}

    def item():
        nonlocal pos
        if pos >= len(toks):
            raise SpecError("unbalanced parentheses")
        t = toks[pos]
        pos += 1
        if t == ")":
            raise SpecError("unbalanced parentheses")
        if t != "(":
            if re.fullmatch(r"\d+", t):
                if int(t) > 0xFFFF:
                    raise SpecError(f"constant {t} does not fit in 16 bits")
                return ("k", int(t))
            if not re.fullmatch(r"[PRKE]\d", t):
                raise SpecError(f"unknown operand {t!r}: use P0, R0, K0, E0 or a number")
            return mine.hole(t[0], ids.setdefault(t, len(ids)))
        if pos >= len(toks) or toks[pos] in "()":
            raise SpecError("expected an operation name after '('")
        op = toks[pos]
        pos += 1
        if op in ("?", "k", "sel"):        # these mark operands and choices in a parsed pattern
            raise SpecError(f"unknown operation {op!r}")
        args = []
        while pos < len(toks) and toks[pos] != ")":
            args.append(item())
        if pos >= len(toks):
            raise SpecError("unbalanced parentheses")
        pos += 1
        if op == "repeat" and args:
            args = [args[0], ("seq", *args[1:])]
        if "|" in op:
            ops = tuple(sorted(set(op.split("|"))))
            if len(ops) != 2 or not set(ops) <= set(OPS) or len(args) != 2:
                raise SpecError(f"selectable operator {op!r} needs two operators from {', '.join(OPS)}")
            return ("sel", ops, ids.setdefault((op, pos), len(ids)), *args)
        return (op, *args)
    out = []
    while pos < len(toks):
        out.append(item())
    if not out:
        raise SpecError("empty semantics")
    for s in out:
        _statement(s)
    if sum(1 for _ in _nodes(("seq", *out))) > MAX_NODES:
        raise SpecError("semantics too large for one instruction")
    return mine.canonical(tuple(_norm(s) for s in out))


def _norm(t):
    if t[0] in ("?", "k"):
        return t
    if t[0] == "sel":
        return (*t[:3], *map(_norm, t[3:]))
    return normalize((t[0], *map(_norm, t[1:]))) if t[0] in OPS and not mine.contains(t, "?") else \
        _order((t[0], *map(_norm, t[1:])))


def _order(t):
    """Constants go second in commutative operators, as in normalized programs."""
    if t[0] in ("add", "and", "or", "xor", "eq") and t[1][0] == "k" and t[2][0] != "k":
        return (t[0], t[2], t[1])
    return t


def _nodes(t):
    yield t
    if t[0] not in ("?", "k"):
        for x in t[3:] if t[0] == "sel" else t[1:]:
            yield from _nodes(x)


def _is(t, kinds):
    return t[0] == "?" and t[1] in kinds


def _expr(t):
    if t[0] == "k" or _is(t, VALUE):
        return
    if t[0] == "in" and len(t) == 2 and _is(t[1], {"P"}):
        return
    if t[0] == "sel":
        _expr(t[3])
        _expr(t[4])
        return
    if t[0] in OPS and len(t) == 3:
        _expr(t[1])
        _expr(t[2])
        return
    raise SpecError(f"bad expression {_text(t)}: use an operand, a number, (in P0) or (op a b) "
                    f"with op in {', '.join(OPS)}")


def _text(t):
    return mine.show((t,)) if t[0] not in ("?", "k") or len(t) > 1 else str(t)


def _statement(s):
    op, n = s[0], len(s)
    if op in ("set", "oe") and n == 3 and _is(s[1], {"P"}):
        return _expr(s[2])
    if op == "let" and n == 3 and _is(s[1], {"R"}):
        return _expr(s[2])
    if op in ("adv", "push") and n == 2:
        return _expr(s[1])
    if op == "wait" and n == 3 and _is(s[1], {"P"}) and (s[2][0] == "k" or _is(s[2], {"K"})):
        return None
    if op == "pull" and n == 2 and _is(s[1], {"R"}):
        return None
    if op == "repeat" and n == 3 and len(s[2]) > 1:
        _expr(s[1])
        for x in s[2][1:]:
            _statement(x)
        return None
    if op == "if" and n == 4 and s[2][0] == s[3][0] == "seq":
        _expr(s[1])
        for x in (*s[2][1:], *s[3][1:]):
            _statement(x)
        return None
    raise SpecError(f"bad statement {_text(s)}")


def parse_isa(d):
    """Return (names, patterns) from {"fast_loops": bool, "instructions": [...]}."""
    ins = d.get("instructions")
    if not isinstance(ins, list) or not ins:
        raise SpecError("instructions must be a non-empty list")
    if len(ins) > mine.MAX_EXTRA:
        raise SpecError(f"{len(ins)} instructions, but only {mine.MAX_EXTRA} opcodes are free")
    if not isinstance(d.get("fast_loops"), bool):
        raise SpecError("fast_loops must be true or false")
    out = {}
    for i in ins:
        name = i.get("name") if isinstance(i, dict) else None
        if not isinstance(name, str) or not re.fullmatch(r"[a-z][a-z0-9_]{0,23}", name) or name in out:
            raise SpecError(f"bad or repeated instruction name {name!r}")
        try:
            out[name] = parse_pattern(str(i.get("semantics", "")))
        except SpecError as e:
            raise SpecError(f"instruction {name}: {e}") from None
    if d["fast_loops"]:
        out[mine.FAST_LOOPS] = mine.FAST_LOOPS
    return out


def measure(isa, progs, area_of):
    """Compile every program with the instruction set. Lower cost is better."""
    pats = list(isa.values())
    for name, p in isa.items():
        try:
            area_of.prepare([p])
        except RuntimeError as e:
            raise SpecError(f"instruction {name} does not synthesize: {str(e)[-300:]}") from None
    rows = mine.evaluate(progs, pats)
    area = sum(area_of(p) for p in dict.fromkeys(pats))
    return dict(cost=mine.objective(rows, area), area=area, rows=rows,
                areas={n: area_of(p) for n, p in isa.items()},
                unused=[n for n, p in isa.items() if p != mine.FAST_LOOPS
                        and not any(r["uses"][p] for r in rows.values())])
