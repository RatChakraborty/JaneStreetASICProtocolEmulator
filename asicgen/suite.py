"""Test suites: input sequences with recorded expected outputs, and how strong they are.

Expected outputs are plain data once a suite is frozen, so grading RTL never runs the
reference model's code.
"""
import ast
import copy
import json
import random
import zlib

from . import contract as contracts
from . import sandbox

RESET = 2


def encode(contract, vectors):
    return ["".join(format(v[p.name], f"0{p.width}b") for p in contract.inputs) for v in vectors]


def decode(contract, rows):
    out = []
    for r in rows:
        pos, v = 0, {}
        for p in contract.inputs:
            v[p.name] = int(r[pos:pos + p.width], 2)
            pos += p.width
        out.append(v)
    return out


class Suite:
    """Stands in for a reference model class in harness.simulate."""

    def __init__(self, contract, scenarios, table, source="", info=None):
        self.contract, self.scenarios, self.table = contract, scenarios, table
        self.source, self.info = source, info or {}
        self._by_vectors = {tuple(encode(contract, v)): table[n] for n, v in scenarios.items()}

    def rows_for(self, vectors):
        text, pos, rows = self._by_vectors[tuple(encode(self.contract, vectors))], 0, []
        while pos < len(text):
            row = {}
            for p in self.contract.outputs:
                s = text[pos:pos + p.width]
                row[p.name] = None if "-" in s else int(s, 2)
                pos += p.width
            rows.append(row)
        return rows

    def save(self, path):
        c = self.contract
        d = dict(contract=dict(name=c.name, ports=[vars(p) for p in c.ports], behavior=c.behavior,
                               area_budget_um2=c.area_budget_um2, clock_ns=c.clock_ns),
                 info=self.info, source=self.source,
                 scenarios={n: dict(inputs=" ".join(encode(c, v)), outputs=self.table[n])
                            for n, v in self.scenarios.items()})
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(d, indent=1) + "\n")

    @classmethod
    def load(cls, path):
        d = json.loads(path.read_text())
        c = contracts.parse(d["contract"])
        s = d["scenarios"]
        return cls(c, {n: decode(c, x["inputs"].split()) for n, x in s.items()},
                   {n: x["outputs"] for n, x in s.items()}, d["source"], d["info"])


# ---- comparing recorded outputs

ONES, MASK = str.maketrans("-", "0"), str.maketrans("01-", "110")


def bits(table, names):
    """All outputs as one (value, specified) pair of big integers, so comparing is cheap."""
    s = "1" + "".join(table[n] for n in names)
    return int(s.translate(ONES), 2), int(s.translate(MASK), 2)


def differ(a, b):
    """Nonzero if both specify a bit and disagree on it."""
    return (a[0] ^ b[0]) & a[1] & b[1]


def first_difference(contract, a, b, scenarios):
    """Earliest disagreement as (scenario, cycle, after_edge, port, value a, value b)."""
    best, ow = None, sum(p.width for p in contract.outputs)
    for n in scenarios:
        d = differ(bits(a, [n]), bits(b, [n]))
        if not d:
            continue
        k = len(a[n]) - d.bit_length()
        if best is None or k < best[1]:
            best = (n, k)
    if best is None:
        return None
    n, k = best
    row, pos = divmod(k, ow)
    for p in contract.outputs:
        if pos < p.width:
            break
        pos -= p.width
    start = k - pos
    return n, row // 2, bool(row % 2), p.name, a[n][start:start + p.width], b[n][start:start + p.width]


# ---- stimuli

def standard(contract, stable=(), seed=0):
    """Input sequences every module gets, whatever the verifier model writes.

    Inputs in stable keep one value per sequence, because the contract does not say what
    happens when they change at a bad moment.
    """
    r = random.Random(zlib.crc32(contract.name.encode()) + seed)
    free = [p for p in contract.inputs if p.name != "rst_n" and p.name not in stable]
    held = [p for p in contract.inputs if p.name in stable]
    idle = {p.name: 0 for p in contract.inputs} | {"rst_n": 1}

    def value(p, prob):
        if p.width == 1:
            return int(r.random() < prob)
        return r.choice((0, 1, (1 << p.width) - 1)) if r.random() < .15 else r.randrange(1 << p.width)

    def seq(k, cycles, fn):
        hold = {p.name: min((0, 1, 2, 5)[k % 4], (1 << p.width) - 1) for p in held}
        return [{**idle, **hold, "rst_n": 0}] * RESET + [{**idle, **hold, **fn(c)} for c in range(cycles)]

    def noise(prob):
        return lambda c: {p.name: value(p, prob) for p in free}
    out = {"std_idle": seq(1, 6, lambda c: {})}
    for k, prob in enumerate((.5, .1, .9, .3)):
        out[f"std_random{k}"] = seq(k, 300, noise(prob))
    # Every input that is 1 bit wide gets its own probability, which reaches full and empty states.
    for k in range(4):
        probs = {p.name: r.choice((.05, .3, .7, .95)) for p in free}
        out[f"std_mixed{k}"] = seq(k, 300, lambda c, q=probs: {p.name: value(p, q[p.name]) for p in free})
    for k, p in enumerate(q for q in free if q.width == 1):
        out[f"std_only_{p.name}"] = seq(k, 60, lambda c, p=p: {q.name: value(q, 0) for q in free} | {p.name: 1})
        out[f"std_pulse_{p.name}"] = seq(k, 80, lambda c, p=p: {
            q.name: value(q, 0) for q in free} | {p.name: int(c in (2, 40))})
    for k in range(3):
        v = seq(k, 120, noise(.5))
        for c in (r.randrange(8, 40), r.randrange(50, 90)):
            v[c] = {**v[c], "rst_n": 0}
        out[f"std_reset{k}"] = v
    return out


def usable(contract, scenarios, stable=()):
    """Scenarios that start from reset and keep the stable inputs constant."""
    out = {}
    for n, v in scenarios.items():
        if all(len({x[s] for x in v}) == 1 for s in stable):
            out[n] = v if all(not x["rst_n"] for x in v[:RESET]) and len(v) > RESET else \
                [{**v[0], "rst_n": 0}] * RESET + v
    return out


# ---- strength: bugs injected into the reference model

CMP = {ast.Eq: ast.NotEq, ast.NotEq: ast.Eq, ast.Lt: ast.LtE, ast.LtE: ast.Lt, ast.Gt: ast.GtE, ast.GtE: ast.Gt}
BIN = {ast.Add: ast.Sub, ast.Sub: ast.Add, ast.LShift: ast.RShift, ast.RShift: ast.LShift, ast.BitAnd: ast.BitOr,
       ast.BitOr: ast.BitAnd, ast.BitXor: ast.BitOr}


def _changes(n):
    """(description, function that edits the node in place) for each bug at this node."""
    if isinstance(n, ast.Compare) and type(n.ops[0]) in CMP:
        yield "comparison", lambda x: x.ops.__setitem__(0, CMP[type(x.ops[0])]())
    if isinstance(n, (ast.BinOp, ast.AugAssign)) and type(n.op) in BIN:
        yield "operator", lambda x: setattr(x, "op", BIN[type(x.op)]())
    if isinstance(n, ast.BoolOp):
        yield "and/or", lambda x: setattr(x, "op", ast.Or() if isinstance(x.op, ast.And) else ast.And())
    if isinstance(n, (ast.If, ast.IfExp)):
        yield "inverted condition", lambda x: setattr(x, "test", ast.UnaryOp(ast.Not(), x.test))
    if isinstance(n, ast.Constant) and type(n.value) is int:
        yield "constant + 1", lambda x: setattr(x, "value", x.value + 1)
        if n.value:
            yield "constant - 1", lambda x: setattr(x, "value", x.value - 1)
    if isinstance(n, ast.Constant) and type(n.value) is bool:
        yield "flipped flag", lambda x: setattr(x, "value", not x.value)


def _silent(cls):
    """Nodes whose change can never show: the state before the first reset, and defaults for inputs, which are always given."""
    out = set()
    for n in ast.walk(cls):
        if isinstance(n, ast.FunctionDef) and n.name == "__init__":
            out |= {id(x) for x in ast.walk(n)}
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "get":
            out |= {id(x) for a in n.args[1:] for x in ast.walk(a)}
    return out


def model_mutants(source, limit=60):
    """Sources with one bug each in class Model, with a description."""
    tree = ast.parse(source)
    at = next(k for k, n in enumerate(tree.body) if isinstance(n, ast.ClassDef) and n.name == "Model")
    nodes = list(ast.walk(tree.body[at]))
    skip = _silent(tree.body[at])
    spots = [(k, j) for k, n in enumerate(nodes) if id(n) not in skip for j, _ in enumerate(_changes(n))]
    random.Random(0).shuffle(spots)
    out = []
    for k, j in spots[:limit]:
        t = copy.deepcopy(tree)
        n = list(ast.walk(t.body[at]))[k]
        before = ast.unparse(n).split("\n")[0]
        why, edit = list(_changes(n))[j]
        edit(n)
        out.append((f"line {getattr(n, 'lineno', '?')}, {why}: {before} -> {ast.unparse(n).splitlines()[0]}",
                    ast.unparse(ast.fix_missing_locations(t))))
    return out


def strength(contract, source, scenarios, table, limit=60):
    """Return (kill rate, survivors, bugs each scenario catches).

    Bugs that crash the model, or make it leave most outputs unspecified, are not counted. A survivor can be equivalent to the original.
    """
    ms = model_mutants(source, limit)
    names, caught, total, alive = list(scenarios), {n: set() for n in scenarios}, 0, []
    good = {n: bits(table, [n]) for n in names}
    specified = sum(g[1].bit_count() for g in good.values())
    for k, ((why, _), t) in enumerate(zip(ms, sandbox.run([m[1] for m in ms], contract, scenarios, seconds=2.0))):
        if "error" in t:
            continue
        bad = {n: bits(t, [n]) for n in names}
        if sum(b[1].bit_count() for b in bad.values()) < specified / 2:
            continue
        total += 1
        hit = [n for n in names if differ(good[n], bad[n])]
        for n in hit:
            caught[n].add(k)
        if not hit:
            alive.append(why)
    return (1 - len(alive) / total if total else 0.0), alive, caught
