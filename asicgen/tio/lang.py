"""Programs are nested tuples, so patterns can be mined from them directly.

Leaves        ("k", n) constant   ("r", name) register   ("p", name) pin
Expressions   ("in", p)  and  (op, a, b) for op in OPS, on 16-bit values
Statements    ("set", p, e)       drive a pin
              ("oe", p, e)        drive low if e is 1, release if 0 (open drain)
              ("let", r, e)       assign a register
              ("adv", e)          move the deadline forward e clocks and wait for it
              ("wait", p, k)      wait until the pin has level k; the deadline becomes now
              ("pull", r)         take a value from the host FIFO (the program ends if empty)
              ("push", e)         give a value to the host FIFO
              ("repeat", e, seq)  ("if", e, seq, seq)  ("loop", seq)
              ("seq", s1, s2, ...)

Statements take no time in the language itself. An instruction set then has to fit the
statements between two deadlines into the clocks available there (see mine.py).
"""
import re

MASK = 0xFFFF
OPS = {
    "add": lambda a, b: a + b, "sub": lambda a, b: a - b,
    "and": lambda a, b: a & b, "or": lambda a, b: a | b, "xor": lambda a, b: a ^ b,
    "shl": lambda a, b: a << b, "shr": lambda a, b: a >> b,
    "eq": lambda a, b: int(a == b),
}
COMMUTES = {"add", "and", "or", "xor", "eq"}
LEAVES = {"k", "r", "p"}


def seq(*xs):
    return ("seq", *xs)


def normalize(t):
    """Order commutative operands so that equal expressions look equal."""
    if t[0] in LEAVES:
        return t
    t = (t[0], *(normalize(x) if isinstance(x, tuple) else x for x in t[1:]))
    if t[0] in COMMUTES and (t[1][0] == "k", str(t[1])) > (t[2][0] == "k", str(t[2])):
        t = (t[0], t[2], t[1])
    return t


def parse(text):
    """Read the s-expression form. Pins are UPPER case and registers lower case. ValueError if the parentheses do not fit."""
    toks = re.findall(r"[()]|[^\s()]+", re.sub(r";[^\n]*", "", text))
    pos = 0

    def item():
        nonlocal pos
        t = toks[pos]
        pos += 1
        if t == ")":
            raise ValueError("there is a ) without its (")
        if t != "(":
            if re.fullmatch(r"\d+", t):
                return ("k", int(t))
            return ("p" if t.isupper() else "r", t)
        if pos >= len(toks) or toks[pos] in "()":
            raise ValueError("a ( needs the name of an operation after it")
        op = toks[pos]
        pos += 1
        args = []
        while pos < len(toks) and toks[pos] != ")":
            args.append(item())
        if pos >= len(toks):
            raise ValueError(f"({op} has no ) at its end")
        pos += 1
        if op in ("repeat", "loop"):  # bodies are implicit sequences
            n = 1 if op == "repeat" else 0
            args = args[:n] + [("seq", *args[n:])]
        return (op, *args)
    out = []
    while pos < len(toks):
        out.append(item())
    return normalize(("seq", *out))


def unparse(t):
    """Inverse of parse, for prompts and reports."""
    if t[0] == "k" or t[0] in ("r", "p"):
        return str(t[1])
    if t[0] in ("repeat", "loop"):
        head = [unparse(t[1])] if t[0] == "repeat" else []
        return "(" + " ".join([t[0], *head, *map(unparse, t[-1][1:])]) + ")"
    return "(" + " ".join([t[0], *map(unparse, t[1:])]) + ")"
