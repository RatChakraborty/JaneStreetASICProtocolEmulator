"""Compile timed-I/O programs for a design table.

Each statement list is covered with the fewest words, using the same matching as the instruction search. The timing
itself is not checked here. Running the program on the chip does that.
"""
from ..tio import mine
from ..tio.lang import LEAVES
from .table import LONG_E, LONG_K, MISC

BANK = 256


class CompileError(ValueError):
    pass


def leaves(t, kind, out):
    if isinstance(t, tuple):
        if t[0] == kind:
            out.setdefault(t[1], len(out))
        elif t[0] not in LEAVES:
            for x in t[1:]:
                leaves(x, kind, out)
    return out


def _safe(ins, env):
    """An instruction reads its registers once per step, so two operands in one register must not hide a write."""
    regs = {i: t[1] for i, (k, t) in env.items() if k in "RE" and t[0] == "r"}
    if len(set(regs.values())) == len(regs):
        return True
    for st in ins.steps:
        written = set()

        def read(t):
            if t[0] == "?":
                return not any(w != t[2] and w in regs and regs.get(t[2]) == regs[w] for w in written)
            return all(read(x) for x in t[1:] if isinstance(x, tuple) and x[0] != "seq") if t[0] != "k" else True

        def act(a):
            if a[0] == "if":
                return read(a[1]) and all(act(x) for x in (*a[2][1:], *a[3][1:]))
            ok = read(a[-1]) if a[0] != "pull" else True
            if a[0] in ("let", "pull"):
                if any(w != a[1][2] and regs[w] == regs[a[1][2]] for w in written):
                    return False
                written.add(a[1][2])
            return ok
        if not all(act(a) for a in st.acts) or st.wait and not all(read(x) for x in st.wait[1:]):
            return False
    return True


class Lane:
    def __init__(self, table, prog, pin_of):
        self.t, self.labels, self.depth, self.memo = table, 0, 0, {}
        self.regs, self.pins = leaves(prog, "r", {}), leaves(prog, "p", {})
        if len(self.regs) > 8:
            raise CompileError(f"{len(self.regs)} registers, but a lane has 8")
        if len(self.pins) > table.d["pin_slots"]:
            raise CompileError(f"{len(self.pins)} pins, but a lane has {table.d['pin_slots']}")
        head = [table.control["misc"] << 11 | MISC["map"] << 9 | s << 5 | pin_of[p] for p, s in self.pins.items()]
        self.code = [*head, *self.body(prog), self.misc("halt")]

    def misc(self, what, label=None):
        w = self.t.control["misc"] << 11 | MISC[what] << 9
        return w if label is None else (w, label)

    def label(self):
        self.labels += 1
        return self.labels

    # ---- operands

    def temp(self, used):
        if len(self.regs) + used >= 8:
            raise CompileError("no register left for an intermediate value")
        return 7 - used

    def value(self, e, used):
        """(field of an E operand, long constant or None, code before it, temporaries in use)."""
        if e[0] == "k":
            return (8 + self.t.small.index(e[1]), None, [], used) if e[1] in self.t.small else (LONG_E, e[1], [], used)
        if e[0] == "r":
            return self.regs[e[1]], None, [], used
        r = self.temp(used)
        return r, None, self.compute(e, r, used), used + 1

    def compute(self, e, r, used):
        """Code that puts an expression into register number r."""
        if e[0] == "in":
            return self.word("let_in", {0: (r, None), 1: (self.pins[e[1][1]], None)})
        fa, la, ca, u = self.value(e[1], used)
        # A computed first operand sits in r itself, so the second one needs the next temporary.
        fb, lb, cb, _ = self.value(e[2], u)
        pat = mine.BASE[f"let_{e[0]}"][0]
        a, b = pat[2][1][2], pat[2][2][2]
        return [*ca, *cb, *self.word(f"let_{e[0]}", {pat[1][2]: (r, None), a: (fa, la), b: (fb, lb)})]

    def word(self, name, ops):
        """Encode an instruction from {hole: (field, long constant)}."""
        ins = self.t.instrs[name]
        ws = [0] * ins.words
        ws[0] = ins.code << 11
        for i, (_, w, lsb) in ins.fields.items():
            ws[w] |= ops[i][0] << lsb
        return ws + [ops[i][1] for i in sorted(ops) if ops[i][1] is not None]

    def use(self, ins, env):
        if not _safe(ins, env):
            return None
        for s in ins.steps:
            if s.load:
                e = s.load[1]
                n = e[1] if e[0] == "k" else env[e[2]][1][1] if env[e[2]][1][0] == "k" else 0
                if not 1 <= n <= 255:
                    return None
        ops, pre, used = {}, [], 0
        try:
            for i, (kind, term) in sorted(env.items()):
                if kind == "P":
                    ops[i] = self.pins[term[1]], None
                elif kind == "R":
                    ops[i] = self.regs[term[1]], None
                elif kind == "S":
                    ops[i] = self._choice(ins.pattern, i, term), None
                elif kind == "K":
                    ops[i] = (term[1], None) if term[1] < LONG_K else (LONG_K, term[1])
                else:
                    f, long, code, used = self.value(term, used)
                    ops[i] = f, long
                    pre += code
        except CompileError:
            return None
        return pre + self.word(ins.name, ops)

    def _choice(self, pat, i, op):
        def find(t):
            if isinstance(t, tuple):
                if t[0] == "sel" and t[2] == i:
                    return t[1].index(op)
                for x in t[1:]:
                    if isinstance(x, tuple) and (r := find(x)) is not None:
                        return r
        return find(("seq", *pat))

    # ---- statements

    def body(self, s):
        """Shortest code for a statement list."""
        n, best = len(s), [None] * len(s) + [[]]
        for i in range(n - 1, 0, -1):
            options = []
            for ins in self.t.instrs.values():
                m = len(ins.pattern)
                if i + m > n or best[i + m] is None:
                    continue
                env = mine.match_window(ins.pattern, s[i:i + m])
                if env is not None and (code := self.use(ins, env)) is not None:
                    options.append(code + best[i + m])
            if s[i][0] in ("repeat", "if", "loop") and best[i + 1] is not None:
                options.append(self.structure(s[i]) + best[i + 1])
            if options:
                best[i] = min(options, key=size)
        if n > 1 and best[1] is None:
            raise CompileError("no instructions cover " + mine.show(s[1:])[:200])
        return best[1] if n > 1 else []

    def structure(self, s):
        if s[0] == "loop":
            if self.t.fast and self.depth < 2:
                try:
                    return self.fast_loop(s[1], ("k", 0))
                except CompileError:
                    pass                     # the body needs both loop levels
            top = self.label()
            return [("label", top), *self.body(s[1]), self.misc("jmp", top)]
        c = self.t.control
        if s[0] == "if":
            cond = s[1]
            r, code = (self.regs[cond[1]], []) if cond[0] == "r" else (self.temp(0), None)
            if code is None:
                code = self.compute(cond, r, 0) if cond[0] not in LEAVES else self.word("let", {0: (r, None), 1: self.value(cond, 0)[:2]})
            no, end = self.label(), self.label()
            yes, other = self.body(s[2]), self.body(s[3])
            code = [*code, (c["brz"] << 11 | r << 8, no), *yes]
            if other:
                code.append(self.misc("jmp", end))
            return [*code, ("label", no), *other, ("label", end)]
        count, items = s[1], s[2][1:]
        if not items or count == ("k", 0):
            return []
        if count[0] == "k" and count[1] > 255:
            raise CompileError("a repeat count is at most 255")
        if not self.t.fast or self.depth >= 2:
            raise CompileError("loops nested more than twice need registers, which is not supported") if self.t.fast \
                else CompileError("only fast loops are supported")
        return self.fast_loop(s[2], count)

    def fast_loop(self, seq, count):
        """A loop in hardware. The constant count 0 means forever, so a register count that can be 0 is tested first."""
        c, depth = self.t.control, self.depth
        self.depth += 1
        try:
            inner = self.body(seq)
        finally:
            self.depth = depth
        if size(inner) > 100 and count == ("k", 0):
            raise CompileError("too long for a fast loop")
        if not size(inner):
            if count == ("k", 0):
                raise CompileError("an endless loop needs a body")
            return []
        end, skip = self.label(), self.label()
        if isinstance(inner[-1], tuple):
            inner = [*inner, self.misc("nop")]      # the last word of a loop must not be a jump or end another loop
        f, long, pre, _ = self.value(count, 0)
        guard = [] if count[0] == "k" else [(c["brz"] << 11 | f << 8, skip)]
        tail = [] if long is None else [long]
        return [*pre, *guard, ("rep", c["rep"] << 11 | f << 7, end, len(tail)), *tail, *inner, ("label", end), ("label", skip)]


def size(code):
    return sum(not (isinstance(x, tuple) and x[0] == "label") for x in code)


def link(code):
    at, pc = {}, 0
    for x in code:
        if isinstance(x, tuple) and x[0] == "label":
            at[x[1]] = pc
        else:
            pc += 1
    if pc > BANK:
        raise CompileError(f"{pc} words, but a lane's memory holds {BANK}")
    out = []
    for x in code:
        if isinstance(x, int):
            out.append(x)
        elif x[0] == "rep":
            n = at[x[2]] - 1 - (len(out) + x[3])
            if n > 127:
                raise CompileError("a loop body is longer than 127 words")
            out.append(x[1] | n)
        elif x[0] != "label":
            out.append(x[0] | at[x[1]] % BANK)
    return out


def place(kinds):
    """Give every protocol pin a chip pin. kinds maps the name to in, out or od."""
    free = {"in": [("ui", i) for i in range(3, 8)], "out": [("uo", i) for i in range(1, 8)], "uio": [("uio", i) for i in range(8)]}
    out = {}
    for name, k in sorted(kinds.items(), key=lambda x: x[1] != "od"):
        pool = free.get(k) or free["uio"]
        if not pool:
            raise CompileError("not enough pins")
        out[name] = pool.pop(0)
    return out


def compile(table, progs, kinds):
    """The job for a chip: programs run on lanes 0, 1, ... and lane 0 takes the host's values."""
    if len(progs) > table.lanes:
        raise CompileError(f"{len(progs)} programs, but the chip has {table.lanes} lanes")
    pins = place(kinds)
    number = {n: {"ui": 0, "uo": 8, "uio": 16}[k] + i for n, (k, i) in pins.items()}
    image, words = [], []
    for k, p in enumerate(progs):
        code = link(Lane(table, p, number).code)
        words.append(len(code))
        image += [0] * (k * BANK - len(image)) + code
    return {"pins": {n: f"{k}{i}" for n, (k, i) in pins.items()}, "image": image, "words": sum(words),
            "lanes": [{"channel": k, "entry": 0} for k in range(len(progs))], "in": 0,
            "out": next((k for k, p in enumerate(progs) if mine.contains(p, "push")), 0)}
