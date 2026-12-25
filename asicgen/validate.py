"""Checks that a test suite is fit to be used as a reward."""
import re
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor

from . import harness

SWAPS = [("==", "!="), ("!=", "=="), ("&&", "||"), ("||", "&&"), ("+", "-"), ("-", "+"),
         ("<<", ">>"), (">>", "<<"), ("&", "|"), ("|", "&"), (">=", ">"), ("<", ">=")]
TOKEN = re.compile(r"'[bdh][0-9a-fA-F_]+|===|!==|==|!=|&&|\|\||<<<|>>>|<<|>>|<=|>=|[-+&|<>!~?:]|\w+|\s+|.", re.S)


def mutants(rtl):
    """Single-token bugs in the module body. '<=' is left alone: it is usually assignment."""
    code = harness.strip_comments(rtl)
    start = code.index(";", code.index("module")) + 1
    toks, out = TOKEN.findall(code[start:]), []

    def emit(i, new, why):
        out.append((why, code[:start] + "".join(toks[:i]) + new + "".join(toks[i + 1:])))
    depth = 0
    for i, t in enumerate(toks):
        depth += (t == "[") - (t == "]")
        if depth:
            continue  # ranges and indices mostly give compile errors
        for a, b in SWAPS:
            if t == a:
                emit(i, b, f"{a} -> {b} at token {i}")
        if t in ("!", "~"):
            emit(i, "", f"drop {t} at token {i}")
        if t in ("'b0", "'d0", "'h0"):
            emit(i, t[:2] + "1", f"{t} -> 1 at token {i}")
        if t in ("'b1", "'d1", "'h1"):
            emit(i, t[:2] + "0", f"{t} -> 0 at token {i}")
        if t == "posedge" and "".join(toks[i:i + 3]).endswith("clk"):
            emit(i, "negedge", f"posedge -> negedge at token {i}")
    return out


def kill_rate(good_rtl, contract, model_cls, scenarios, limit=60):
    """Fraction of compiling mutants caught, and the survivors.

    Survivors can be functionally equivalent to the original, so 1.0 may be unreachable.
    """
    ms = mutants(good_rtl)
    ms = ms[::max(1, -(-len(ms) // limit))]
    with ThreadPoolExecutor(4) as ex:
        res = list(ex.map(lambda m: harness.simulate(m[1], contract, model_cls, scenarios, jobs=1), ms))
    done = [(m[0], r) for m, r in zip(ms, res) if r.compiled]
    alive = [why for why, r in done if r.pass_fraction == 1]
    return (1 - len(alive) / len(done) if done else 0.0), len(done), alive


def suspect_scenarios(results, wrong=0.7, trusted=0.25):
    """CorrectBench criterion over many independent RTL samples.

    results holds one SimResult per sample. A scenario most samples fail is suspect,
    unless enough samples pass every scenario.
    """
    rows = [r for r in results if r.compiled]
    if not rows:
        return []
    if sum(r.pass_fraction == 1 for r in rows) / len(rows) > trusted:
        return []
    fails = defaultdict(int)
    for r in rows:
        for s in r.scenarios:
            fails[s.name] += not s.passed
    return [n for n, f in fails.items() if f / len(rows) >= wrong]
