"""Mine reusable instructions from the protocol corpus.

Candidates come from anti-unification of statement windows: two windows with the same
shape merge into a pattern whose differing parts become operands. Selection is greedy on

    area(instructions) + SRAM area of an average program + penalty for missed deadlines

in um^2 per lane. Instruction area is the synthesized datapath plus estimated register
ports and sequencing. Rewrites beyond operand ordering are not explored, so this is
simpler than the e-graph methods that inspired it (babble, ISAMORE).

Two patterns that differ only in an operator merge into one with a selectable operator,
written ("sel", ops, i, a, b). Zero-overhead loops (FAST_LOOPS) compete as a candidate too.

Pattern holes are ("?", kind, i) with kind P (pin), R (register), K (constant) or
E (register, constant or computed value).
"""
import json
import math
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

from .. import synth
from ..contract import ROOT
from .corpus import PROGRAMS, execute
from .lang import LEAVES, OPS

WORD = 16
OPCODE_BITS = 5
MAX_EXTRA = 13                                 # 32 opcodes minus the base set
SRAM_UM2_PER_BIT = 236.8 * 118.78 / (256 * 16)  # RM_IHPSG13_1P_256x16 macro footprint
MISS_PENALTY = 3000.0                          # um^2 per clock a program is late
HOLE_BITS = {"P": 3, "R": 3, "K": 5, "E": 4, "S": 1}   # E is one flag bit plus register or 0..7
MAX_WINDOW = 6
FAST_LOOPS = "zero-overhead loops"
KIND = {"p": "P", "r": "R", "k": "K"}


def hole(kind, i):
    return ("?", kind, i)


BASE = {
    **{f"let_{op}": (("let", hole("R", 0), (op, hole("E", 1), hole("E", 2))),) for op in OPS},
    "let_in": (("let", hole("R", 0), ("in", hole("P", 1))),),
    "let": (("let", hole("R", 0), hole("E", 1)),),
    "set": (("set", hole("P", 0), hole("E", 1)),),
    "oe": (("oe", hole("P", 0), hole("E", 1)),),
    "adv": (("adv", hole("E", 0)),),
    "wait": (("wait", hole("P", 0), hole("K", 1)),),
    "pull": (("pull", hole("R", 0)),),
    "push": (("push", hole("E", 0)),),
}


# ---------------------------------------------------------------- patterns

def seqs_in(t, path=()):
    """Every sequence node with its path, outermost first."""
    if t[0] == "seq":
        yield path, t
        for i, s in enumerate(t[1:], 1):
            yield from seqs_in(s, path + (i,))
    elif t[0] == "repeat":
        yield from seqs_in(t[2], path + (2,))
    elif t[0] == "if":
        yield from seqs_in(t[2], path + (2,))
        yield from seqs_in(t[3], path + (3,))
    elif t[0] == "loop":
        yield from seqs_in(t[1], path + (1,))


def contains(t, op):
    return isinstance(t, tuple) and (t[0] == op or any(contains(x, op) for x in t[1:]))


def windows(prog):
    out = set()
    for _, s in seqs_in(prog):
        for i in range(1, len(s)):
            for n in range(1, MAX_WINDOW + 1):
                w = s[i:i + n]
                if len(w) == n and not any(contains(x, "loop") for x in w):
                    out.add(w)
    return out


def anti_unify(a, b, table, sel=False):
    """Most specific pattern matching both terms, or None if the statements differ.

    With sel, differing operators become a selectable operator instead of an E operand.
    """
    if a == b and a[0] == "k":
        return a
    if a[0] in LEAVES and a[0] == b[0]:
        return table.setdefault((a, b), hole(KIND[a[0]], len(table)))
    if a[0] == b[0] and len(a) == len(b) and a[0] not in LEAVES:
        parts = [anti_unify(x, y, table, sel) for x, y in zip(a[1:], b[1:])]
        return None if None in parts else (a[0], *parts)
    if sel and a[0] in OPS and b[0] in OPS:
        i = table.setdefault((a[0], b[0], "op"), len(table))
        parts = [anti_unify(x, y, table, sel) for x, y in zip(a[1:], b[1:])]
        return ("sel", tuple(sorted((a[0], b[0]))), i, *parts)
    stmt = {"seq", "set", "oe", "let", "adv", "wait", "pull", "push", "repeat", "if", "loop"}
    if a[0] in stmt or b[0] in stmt or "p" in (a[0], b[0]):
        return None
    return table.setdefault((a, b), hole("E", len(table)))


def canonical(win):
    """Number holes by first use."""
    names = {}

    def go(t):
        if t[0] == "?":
            return hole(t[1], names.setdefault(t[2], len(names)))
        if t[0] == "sel":
            return ("sel", t[1], names.setdefault(t[2], len(names)), go(t[3]), go(t[4]))
        return t if t[0] == "k" else (t[0], *(go(x) for x in t[1:]))
    return tuple(go(s) for s in win)


def lift(win):
    """Pattern with every constant turned into an operand too."""
    table = {}

    def go(t):
        if t[0] in LEAVES:
            return table.setdefault(t, hole(KIND[t[0]], len(table)))
        return (t[0], *(go(x) for x in t[1:]))
    return canonical(tuple(go(s) for s in win))


def match(pat, term, env, top):
    if pat[0] == "?":
        kind = pat[1]
        if kind != "E" and KIND.get(term[0]) != kind:
            return False
        if kind == "E" and (term[0] == "p" or term[0] not in LEAVES and not top):
            return False  # a computed operand is read before the instruction starts
        return env.setdefault(pat[2], (kind, term))[1] == term
    if pat[0] == "k" or term[0] in LEAVES:
        return pat == term
    if pat[0] == "sel":
        return (term[0] in pat[1] and env.setdefault(pat[2], ("S", term[0]))[1] == term[0]
                and all(match(p, t, env, top) for p, t in zip(pat[3:], term[1:])))
    if pat[0] != term[0] or len(pat) != len(term):
        return False
    inner = top and pat[0] not in ("seq", "repeat", "if")
    return all(match(p, t, env, inner) for p, t in zip(pat[1:], term[1:]))


def match_window(pat, stmts):
    env = {}
    if len(pat) != len(stmts):
        return None
    for i, (p, s) in enumerate(zip(pat, stmts)):
        if not match(p, s, env, i == 0):
            return None
    return env


def expr_words(e):
    """Words to compute an expression into a temporary with base instructions."""
    if e[0] in LEAVES:
        return 0
    if e[0] == "in":
        return 1
    return operand_words([("R", None), ("E", e[1]), ("E", e[2])])


def operand_words(ops):
    """Instruction words including long constants and computed operands."""
    n = OPCODE_BITS + sum(HOLE_BITS[k] for k, _ in ops)
    words = math.ceil(n / WORD)
    for kind, t in ops:
        if t is None or kind == "S":
            continue
        if t[0] == "k":
            words += t[1] >= (8 if kind == "E" else 32)
        elif t[0] not in LEAVES:
            words += expr_words(t)
    return words


# ---------------------------------------------------------------- programs

class Prog:
    """A corpus program with its timing demands and a cache of pattern matches."""

    def __init__(self, p):
        self.name, self.family, self.prog = p["name"], p["family"], p["prog"]
        self.seqs = dict(seqs_in(self.prog))
        ok, trace = execute(p)
        if not ok:
            raise ValueError(f"{self.name} fails its checker")
        segs, cur = set(), Counter()
        for x in trace:
            if x[:1] == ("t",):
                segs.add((frozenset(cur.items()), x[1]))
                cur = Counter()
            else:
                cur[x] += 1
        self.segments = [(dict(c), n) for c, n in segs]
        self.cache = {}

    def matches(self, pat):
        if pat not in self.cache:
            out = {}
            for path, s in self.seqs.items():
                for i in range(1, len(s) - len(pat) + 1):
                    env = match_window(pat, s[i:i + len(pat)])
                    if env is not None:
                        out[path, i] = operand_words(list(env.values()))
            self.cache[pat] = out
        return self.cache[pat]

    def compile(self, pats):
        """Cheapest tiling. Returns (words, clocks charged per statement path, uses)."""
        step = 0 if FAST_LOOPS in pats else 1  # cost of closing a loop
        found = [(p, self.matches(p)) for p in pats if p != FAST_LOOPS]
        found = [(p, m) for p, m in found if m]
        charge, uses = {}, Counter()

        def body(path):
            s = self.seqs[path]
            best = [(0, None)] * (len(s) + 1)
            for i in range(len(s) - 1, 0, -1):
                opts = [(m[path, i] + best[i + len(p)][0], (p, m[path, i], len(p)))
                        for p, m in found if (path, i) in m]
                if s[i][0] in ("repeat", "if", "loop"):
                    w = structure(s[i], path + (i,))
                    opts.append((w + best[i + 1][0], (None, 0, 1)))
                best[i] = min(opts, key=lambda o: o[0])
            chosen[path] = best
            return best[1][0] if len(s) > 1 else 0

        def structure(st, path):
            if st[0] == "loop":
                return step + body(path + (1,))
            head = operand_words([("E", st[1])])
            if st[0] == "repeat":
                return head + step + body(path + (2,))
            return head + (len(st[2]) > 1 and len(st[3]) > 1) + body(path + (2,)) + body(path + (3,))

        def commit(path):
            i, s = 1, self.seqs[path]
            while i < len(s):
                pat, words, n = chosen[path][i][1]
                here = path + (i,)
                if pat is not None:
                    charge[here] = words
                    uses[pat] += 1
                elif s[i][0] == "loop":
                    charge[here + ("next",)] = step
                    commit(here + (1,))
                else:
                    charge[here] = operand_words([("E", s[i][1])])
                    if s[i][0] == "repeat":
                        charge[here + ("next",)] = step
                        commit(here + (2,))
                    else:
                        charge[here] += len(s[i][2]) > 1 and len(s[i][3]) > 1
                        commit(here + (2,))
                        commit(here + (3,))
                i += n
        chosen = {}
        words = body(())
        commit(())
        return words, charge, uses

    def late(self, charge):
        """Clocks missed at the worst deadline, and summed over all distinct late ones."""
        over = [max(0, sum(charge.get(p, 0) * c for p, c in seg.items()) - n) for seg, n in self.segments]
        return max(over), sum(over)


# ---------------------------------------------------------------- hardware cost

def holes(pat):
    out = {}

    def go(t):
        if t[0] == "?":
            out[t[2]] = t[1]
        elif t[0] == "sel":
            out[t[2]] = "S"
            go(t[3])
            go(t[4])
        elif t[0] != "k":
            for x in t[1:]:
                go(x)
    for s in pat:
        go(s)
    return out


def datapath(pat):
    """Combinational Verilog for a pattern, one case arm per deadline-separated phase."""
    kinds = holes(pat)
    regs = [i for i, k in kinds.items() if k in "RE"]
    pins = [i for i, k in kinds.items() if k == "P"]
    phases, stats = [[]], Counter()

    def ex(t):
        if t[0] == "?":
            return f"n{t[2]}" if t[1] in "RE" else f"k{t[2]}" if t[1] == "K" else f"pin{t[2]}"
        if t[0] == "k":
            return f"16'd{t[1]}"
        if t[0] == "in":
            return f"{{15'd0, {ex(t[1])}}}"
        if t[0] == "sel":
            x, y = (ex((op, t[3], t[4])) for op in t[1])
            return f"(s{t[2]} ? {y} : {x})"
        v = {"add": "+", "sub": "-", "and": "&", "or": "|", "xor": "^", "shl": "<<", "shr": ">>"}
        a, b = ex(t[1]), ex(t[2])
        if t[0] == "eq":
            return f"{{15'd0, {a} == {b}}}"
        if t[0] in ("shl", "shr") and t[2][0] == "?":
            b += "[3:0]"
        return f"({a} {v[t[0]]} {b})"

    def bit(t):
        return f"1'({ex(t)})"

    def go(s):
        op, out = s[0], phases[-1]
        if op == "seq":
            for x in s[1:]:
                go(x)
        elif op == "set":
            out.append(f"d{s[1][2]} = {bit(s[2])}; e{s[1][2]} = 1'b1;")
        elif op == "oe":
            out.append(f"d{s[1][2]} = 1'b0; e{s[1][2]} = {bit(s[2])};")
        elif op in ("let", "pull"):
            out.append(f"n{s[1][2]} = {ex(s[2]) if op == 'let' else 'host_in'};")
        elif op == "push":
            out.append(f"host_out = {ex(s[1])};")
        elif op == "adv":
            out.append(f"dl = {ex(s[1])};")
            phases.append([])
        elif op == "wait":
            out.append(f"stall = pin{s[1][2]} != {bit(s[2])};")
            phases.append([])
        elif op == "repeat":
            stats["repeat"] += 1
            out.append(f"dl = {ex(s[1])};")
            phases.append([])
            go(s[2])
            phases.append([])
        elif op == "if":
            out.append(f"if ({ex(s[1])} != 16'd0) begin")
            if contains(s, "adv") or contains(s, "wait"):
                stats["branch"] += 1
                out.append("end")
                go(s[2])
                phases.append([])
                go(s[3])
                phases.append([])
            else:
                go(s[2])
                out.append("end else begin")
                go(s[3])
                out.append("end")
    for s in pat:
        go(s)
    phases = [p for p in phases if p]
    stats["phases"] = len(phases)
    ports = ["input [4:0] phase", "input [15:0] host_in", "output reg [15:0] host_out",
             "output reg [15:0] dl", "output reg stall"]
    init = ["host_out = 16'd0; dl = 16'd0; stall = 1'b0;"]
    for i in regs:
        ports += [f"input [15:0] r{i}", f"output reg [15:0] n{i}"]
        init.append(f"n{i} = r{i};")
    ports += [f"input [15:0] k{i}" for i, k in kinds.items() if k == "K"]
    ports += [f"input s{i}" for i, k in kinds.items() if k == "S"]
    for i in pins:
        ports += [f"input pin{i}", f"output reg d{i}", f"output reg e{i}"]
        init.append(f"d{i} = 1'b0; e{i} = 1'b0;")
    arms = "\n".join(f"      5'd{i}: begin {' '.join(p)} end" for i, p in enumerate(phases))
    rtl = ("module dp (" + ", ".join(ports) + ");\n  always @* begin\n    " + " ".join(init)
           + "\n    case (phase)\n" + arms + "\n      default: ;\n    endcase\n  end\nendmodule\n")
    return rtl, kinds, stats


PARTS = {
    "read_port": "module dp(input [127:0] r, input [2:0] a, output [15:0] q); assign q = r[a*16 +: 16]; endmodule",
    "write_port": "module dp(input [127:0] r, input [2:0] a, input we, input [15:0] d, output reg [127:0] q);"
                  " always @* begin q = r; if (we) q[a*16 +: 16] = d; end endmodule",
    "loop_counter": "module dp(input clk, input rst_n, input ld, input en, input [7:0] d, output z); reg [7:0] c;"
                    " assign z = c == 0; always @(posedge clk) if (!rst_n) c <= 0; else if (ld) c <= d;"
                    " else if (en) c <= c - 8'd1; endmodule",
    "fast_loops": "module dp(input clk, input rst_n, input ld, input [7:0] pc, input [7:0] len,"
                  " output hit, output reg [7:0] s); reg [7:0] e; assign hit = pc == e;"
                  " always @(posedge clk) if (!rst_n) begin s <= 0; e <= 0; end"
                  " else if (ld) begin s <= pc; e <= pc + len; end endmodule",
    "phase_state": "module dp(input clk, input rst_n, input clr, input en, output reg [4:0] p);"
                   " always @(posedge clk) if (!rst_n || clr) p <= 0; else if (en) p <= p + 5'd1; endmodule",
}


class AreaModel:
    """Synthesized area per pattern, cached on disk by the Verilog source."""

    def __init__(self, path=ROOT / ".cache" / "areas.json"):
        self.path = path
        self.db = json.loads(path.read_text()) if path.exists() else {}
        self.memo = {}

    def _areas(self, sources):
        todo = [s for s in dict.fromkeys(sources) if s not in self.db]
        try:
            with ThreadPoolExecutor(4) as ex:
                for s, r in zip(todo, ex.map(lambda s: synth.synthesize(s, "dp"), todo)):
                    if not r.ok:
                        raise RuntimeError(f"datapath failed to synthesize\n{s}\n{r.log}")
                    self.db[s] = r.area_um2
        finally:
            if todo:
                self.path.parent.mkdir(exist_ok=True)
                self.path.write_text(json.dumps(self.db))

    def prepare(self, pats):
        self._areas([*PARTS.values(), *(datapath(p)[0] for p in pats if p != FAST_LOOPS)])

    def __call__(self, pat):
        if pat == FAST_LOOPS:  # start, end and count for two nested loops
            self._areas(PARTS.values())
            return 2 * (self.db[PARTS["fast_loops"]] + self.db[PARTS["loop_counter"]])
        if pat not in self.memo:
            rtl, kinds, stats = datapath(pat)
            self._areas([rtl, *PARTS.values()])
            part = {k: self.db[v] for k, v in PARTS.items()}
            regs = sum(k in "RE" for k in kinds.values())
            writes = len({s[1] for s in walk(pat) if s[0] in ("let", "pull")})
            self.memo[pat] = (self.db[rtl] + part["read_port"] * max(0, regs - 2)
                              + part["write_port"] * max(0, writes - 1)
                              + part["loop_counter"] * stats["repeat"]
                              + (part["phase_state"] if stats["phases"] > 1 else 0))
        return self.memo[pat]


def walk(pat):
    for s in pat:
        yield s
        for x in s[1:]:
            if isinstance(x, tuple) and x[0] in ("seq", "repeat", "if"):
                yield from walk(x[1:] if x[0] == "seq" else (x,))


# ---------------------------------------------------------------- search

def candidates(progs):
    """Patterns used by at least two programs."""
    wins = {p.name: windows(p.prog) for p in progs}
    out = {lift(w) for ws in wins.values() for w in ws}
    names = sorted(wins)
    by_shape = {}
    for n in names:
        for w in wins[n]:
            by_shape.setdefault(tuple(s[0] for s in w), []).append(w)
    for group in by_shape.values():
        for i, a in enumerate(group):
            for b in group[i + 1:]:
                for sel in (False, True):
                    table = {}
                    parts = [anti_unify(x, y, table, sel) for x, y in zip(a, b)]
                    if None not in parts:
                        out.add(canonical(tuple(parts)))
    base = set(BASE.values())
    return [FAST_LOOPS] + sorted((p for p in out - base if sum(bool(q.matches(p)) for q in progs) >= 2), key=str)


def evaluate(progs, extra):
    pats = [*BASE.values(), *extra]
    rows = {}
    for p in progs:
        words, charge, uses = p.compile(pats)
        worst, total = p.late(charge)
        rows[p.name] = dict(words=words, late=worst, late_total=total, uses=uses)
    return rows


def objective(rows, area):
    bits = WORD * sum(r["words"] for r in rows.values()) / len(rows)
    return area + SRAM_UM2_PER_BIT * bits + MISS_PENALTY * sum(r["late_total"] for r in rows.values())


def mine(progs, area_of, cands=None, log=lambda *_: None):
    """Greedy selection. Returns the chosen patterns in order."""
    cands = candidates(progs) if cands is None else cands
    area_of.prepare(cands)
    chosen, area = [], 0.0
    best = objective(evaluate(progs, []), 0.0)
    while len(chosen) < MAX_EXTRA:
        scored = [(objective(evaluate(progs, chosen + [c]), area + area_of(c)), str(c), c)
                  for c in cands if c not in chosen]
        if not scored or min(scored)[0] >= best:
            break
        best, _, c = min(scored)
        chosen.append(c)
        area += area_of(c)
        log(f"J={best:.0f} area={area:.0f} {show(c)}")
    # Drop instructions made redundant by later picks.
    for c in list(chosen):
        rest = [x for x in chosen if x != c]
        j = objective(evaluate(progs, rest), sum(map(area_of, rest)))
        if j <= best:
            chosen, best = rest, j
    return chosen


def show(pat):
    if pat == FAST_LOOPS:
        return pat

    def go(t):
        if t[0] == "sel":
            return f"({'|'.join(t[1])} {go(t[3])} {go(t[4])})"
        if t[0] == "?":
            return f"{t[1]}{t[2]}"
        if t[0] == "k":
            return str(t[1])
        return "(" + " ".join([t[0], *(go(x) for x in t[1:])]) + ")"
    return " ".join(go(s) for s in pat)


def load():
    return [Prog(p) for p in PROGRAMS.values()]
