"""Training examples for repairing RTL: a broken module, the tools' feedback, the cause and the fix.

    python -m asicgen.train.repair ROWS.jsonl OUT_DIR [--modules N] [--bugs N]

The correct modules come from VeriThoughts (data.py), whose answers DeepSeek-R1 wrote and which are marked formally equivalent
to a human design. Each gets one to three bugs of the kinds that models make, and the evaluator's own simulation and
feedback decide whether a bug shows. Modules that name one of the evaluation's modules or protocols are left out.
"""
import argparse
import difflib
import gzip
import json
import random
import re
import subprocess
import tempfile
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from .. import harness, score, synth, validate
from ..contract import Contract, Port
from . import data

# The evaluation's own modules and protocols, seen and unseen, by the words that name them.
BANNED = re.compile(r"uart|fifo|serial_?(tx|rx)|ps_?2|i2s|dmx|mdio|\blin\b|quadrature|encoder_ab|dht|qspi|spi|i2c|8080|lcd|"
                    r"wiegand|one_?wire|ws28|manchester|usb|\bcan\b_|can_bus|jtag|swd|infrared|nec_", re.I)
RESETS = re.compile(r"^(i_)?(a|s|n)?_?(rst|reset|clr|clear|resetn|rstn|nrst)(_?[nbi])?$", re.I)
CYCLES, SCENARIOS = 120, 6


def ports_of(rtl, name):
    """Port list with real widths, from Yosys. None if it does not elaborate."""
    with tempfile.TemporaryDirectory() as td:
        Path(td, "d.sv").write_text(rtl)
        r = synth._yosys(f"read_verilog -sv d.sv; hierarchy -check -top {name}; proc; write_json o.json", td, 60)
        if r.returncode:
            return None
        ps = json.loads(Path(td, "o.json").read_text())["modules"][name]["ports"]
    return [Port(n, p["direction"], len(p["bits"])) for n, p in ps.items()]


def scenarios(contract, seed):
    """Random input sequences. Resets are active at the start and rarely after that."""
    r, out = random.Random(seed), {}
    resets = {p.name: int(re.search(r"n$|_n|^n|b$", p.name, re.I) is not None) for p in contract.inputs
              if p.width == 1 and RESETS.match(p.name)}
    for k in range(SCENARIOS):
        hold, rows, v = (1, 1, 3, 8, 20, 2)[k], [], {}
        bias = {p.name: r.choice((0.1, 0.5, 0.5, 0.9)) for p in contract.inputs}
        for c in range(CYCLES):
            for p in contract.inputs:
                if p.name in resets:
                    v[p.name] = resets[p.name] ^ int(c < 3 or r.random() < 0.01)
                elif c == 0 or r.random() < 1 / hold:
                    v[p.name] = int(r.random() < bias[p.name]) if p.width == 1 else r.choice(
                        (r.getrandbits(p.width), r.getrandbits(p.width), r.randrange(4), (1 << p.width) - 1)) % (1 << p.width)
            rows.append(dict(v))
        out[f"random_{k}"] = rows
    return out


class Recorded:
    """Outputs of the correct module, in the form harness.expected reads. Unknown values are not checked."""

    def __init__(self, rows):
        self.rows = rows

    def rows_for(self, vectors):
        return self.rows[id(vectors)]


def record(rtl, contract, tests):
    """Simulate the correct module. None if it does not run or says too little."""
    rows, known, total, values = {}, 0, 0, set()
    with tempfile.TemporaryDirectory() as td:
        work = Path(td)
        (work / "dut.sv").write_text(rtl)
        (work / "tb.sv").write_text(harness._testbench(contract))
        r = subprocess.run([*harness.CAP, "iverilog", "-g2012", "-s", "asicgen_tb", "-o", "s.vvp", "dut.sv", "tb.sv"], cwd=work,
                           capture_output=True, text=True, timeout=20)
        if r.returncode:
            return None
        for vectors in tests.values():
            (work / "v.txt").write_text("\n".join(
                "".join(format(v[p.name], f"0{p.width}b") for p in contract.inputs) for v in vectors) + "\n")
            out = subprocess.run(["vvp", "-n", "s.vvp", f"+n={len(vectors)}", "+vec=v.txt"], cwd=work,
                                 capture_output=True, text=True, timeout=20).stdout
            got = re.findall(r"^R([01xzXZ]+)$", out, re.M)
            if len(got) != 2 * len(vectors):
                return None
            rows[id(vectors)] = []
            for g in got:
                pos, row = 0, {}
                for p in contract.outputs:
                    b = g[pos:pos + p.width]
                    pos += p.width
                    row[p.name] = int(b, 2) if set(b) <= {"0", "1"} else None
                    total, known = total + 1, known + (row[p.name] is not None)
                rows[id(vectors)].append(row)
                values.add(tuple(row.values()))
    return Recorded(rows) if known > 0.6 * total and len(values) > 3 else None


# ---------------------------------------------------------------- bugs

WHY = {
    "operator": "The operator is wrong",
    "constant": "The constant is off by one, so the limit is reached one step too early or too late",
    "missing": "The assignment is missing, so the register keeps its old value",
    "condition": "The condition is inverted",
    "late": "The output goes through an extra register, so it changes one clock too late",
    "signal": "The wrong signal is used",
    "width": "The register is one bit too narrow, so its highest bit is lost",
    "blocking": "A blocking assignment in clocked logic lets later statements see the new value in the same clock",
}


def tidy(code):
    lines = [x.rstrip() for x in harness.strip_comments(code).strip().splitlines()]
    return "\n".join(x for x in lines if x.strip()) + "\n"


def bugs(code):
    """Every single bug as (kind, broken code). The code is tidy, one statement per line as its author wrote it."""
    out, start = [], code.index(";", code.index("module")) + 1
    head, body = code[:start], code[start:]

    def emit(kind, a, b, new):
        out.append((kind, head + body[:a] + new + body[b:]))
    for why, new in validate.mutants(code):
        out.append(("constant" if "'" in why else "operator", new))
    for m in re.finditer(r"(?<![\w'\[:.])(\d+'d)?(\d+)\b(?!\s*[':\]])", body):
        n = int(m[2])
        if 0 < n < 1 << 16:
            for k in (n - 1, n + 1):
                emit("constant", *m.span(), (m[1] or "") + str(k))
    for m in re.finditer(r"^[ \t]*[\w\[\]:]+\s*<=[^;]*;\n", body, re.M):
        before = body[:m.start()].rstrip()
        if before.endswith(("begin", ";", "end")):
            emit("missing", *m.span(), "")
    for m in re.finditer(r"\bif\s*\((\w+)\)", body):
        emit("condition", *m.span(), f"if (!{m[1]})")
    clock = re.search(r"always\S*\s*@\s*\(([^)]*)\)", body)
    for m in re.finditer(r"^([ \t]*)assign\s+(\w+)\s*=\s*([^;]+);", body, re.M):
        if clock and "edge" in clock[1] and (w := re.search(rf"output\s+(?:wire\s+|logic\s+)?(\[[^\]]*\]\s*)?{m[2]}\b", code)):
            q, edge = f"{m[2]}_q", re.search(r"(posedge|negedge)\s+clk", clock[1])
            if edge and q not in code:
                i = m[1]
                emit("late", *m.span(), f"{i}reg {w[1] or ''}{q};\n{i}always @({edge[0]}) {q} <= {m[3]};\n{i}assign {m[2]} = {q};")
    widths = {}
    for m in re.finditer(r"\b(?:reg|wire|logic|input|output)\s+(?:reg\s+|wire\s+|logic\s+)?(\[[^\]]*\])?\s*([\w,\s]+?)(?=[;=)\n]|,\s*\n)", code):
        for n in re.findall(r"\w+", m[2]):
            if n not in ("input", "output", "reg", "wire", "logic", "clk"):
                widths.setdefault(m[1] or "", []).append(n)
    same = {n: [x for x in ns if x != n] for ns in widths.values() for n in ns}
    for m in re.finditer(r"(?:<=|=)\s*([^;=]+);", body):
        for w in re.finditer(r"\b[a-zA-Z_]\w*\b", m[1]):
            for other in same.get(w[0], ())[:3]:
                emit("signal", m.start(1) + w.start(), m.start(1) + w.end(), other)
    for m in re.finditer(r"\breg\s*\[(\d+):0\]", body):
        if int(m[1]) > 1:
            emit("width", m.start(1), m.end(1), str(int(m[1]) - 1))
    for m in re.finditer(r"^([ \t]*[\w\[\]:]+\s*)<=([^;]*;)", body, re.M):
        emit("blocking", *m.span(), f"{m[1]}={m[2]}")
    return out


def cause(kind, bad, good):
    """Two sentences that name the wrong line and the right one."""
    a, b = bad.splitlines(), good.splitlines()
    i = next((k for k, (x, y) in enumerate(zip(a, b)) if x != y), min(len(a), len(b)) - 1)
    j = next((k for k, (x, y) in enumerate(zip(a[::-1], b[::-1])) if x != y), 0)
    j = min(j, len(a) - i, len(b) - i)
    wrong, right = (" ".join(x.strip() for x in t[i:len(t) - j]) for t in (a, b))
    if not wrong:
        where = b[i - 1].strip()
        return f"{WHY[kind]}: after `{where}`, `{right}` has to be there."
    return f"{WHY[kind]}: `{wrong}` has to be `{right}`."


def hunks(a, b):
    return sum(t[0] != "equal" for t in difflib.SequenceMatcher(None, a.splitlines(), b.splitlines(), False).get_opcodes())


def run(rtl, c, model, tests):
    """Simulate a broken module. None if it never settles, which one scenario shows sooner than all of them."""
    name = next(iter(tests))
    first = harness.simulate(rtl, c, model, {name: tests[name]}, timeout=2, jobs=1)
    if not first.compiled:
        return first
    return None if "simulation" in first.scenarios[0].actual else harness.simulate(rtl, c, model, tests, timeout=5, jobs=1)


def examples(job):
    """All examples from one row, or a reason why there are none."""
    row, count, seed = job
    r, good, name = random.Random(seed), tidy(row["generated_verilog"]), row["name"]
    text = re.search(r"always\S*\s*@\s*\(([^)]*)\)", good)
    if not text or "edge clk" not in good:
        return "no clock named clk"
    if set(re.findall(r"(?:pos|neg)edge\s+(\w+)", good)) - {"clk"} - {x for x in re.findall(r"\w+", good) if RESETS.match(x)}:
        return "more than one clock"
    try:
        ports = ports_of(good, name)
        if not ports or any(p.dir == "inout" for p in ports) or not any(p.name == "clk" for p in ports) \
                or sum(p.width for p in ports) > 400:
            return "ports"
        c = Contract(name, tuple(ports), row["question"], 1e9, 16.6)
        if not c.inputs or not c.outputs:
            return "ports"
        tests = scenarios(c, seed)
        model = record(good, c, tests)
        if model is None:
            return "simulation says too little"
        # The recorded answers must accept the module itself.
        if harness.simulate(good, c, model, tests, jobs=1).pass_fraction != 1:
            return "not repeatable"
        kinds = {}
        for kind, code in bugs(good):
            kinds.setdefault(kind, []).append(code)
        found, tried, seen = [], 0, {good}
        while kinds and len(found) < 3 * count and tried < 8 * count:
            tried += 1
            # Kinds are drawn evenly, as single-token swaps would crowd out the others.
            kind = r.choice(sorted(kinds))
            bad = r.choice(kinds[kind])
            whys = [cause(kind, bad, good)]
            sim = run(bad, c, model, tests)
            if sim is None:
                continue
            for _ in range(r.choice((0, 0, 0, 1, 1, 2))):
                more = {}
                for k, x in bugs(bad):
                    if k != "late":
                        more.setdefault(k, []).append(x)
                if not more or not sim.compiled or sim.pass_fraction == 1:
                    break
                k = r.choice(sorted(more))
                worse = r.choice(more[k])
                # Bugs stay on separate lines, and each has to change what the tools report.
                if hunks(worse, good) != len(whys) + 1:
                    continue
                after = run(worse, c, model, tests)
                if after and after.compiled and score.tool_notes(after) != score.tool_notes(sim):
                    whys, bad, sim = [*whys, cause(k, worse, bad)], worse, after
            if bad in seen or sim.compiled and sim.pass_fraction == 1 or not sim.compiled and "error" not in sim.log:
                continue
            seen.add(bad)
            notes = "\n".join(score.tool_notes(sim)) if sim.compiled else sim.log
            match = sum(x.match for x in sim.scenarios) / len(tests) if sim.compiled else 0.0
            found.append(dict(name=name, question=row["question"], bad=bad, good=good, feedback=notes[:3000],
                              cause=" ".join(whys), bugs=len(whys), passed=sim.pass_fraction, match=round(match, 3), seed=seed,
                              ports=[[p.name, p.dir, p.width] for p in ports]))
        # Half are the subtlest ones, since most random bugs break everything at once.
        found.sort(key=lambda x: (-x["passed"], -x["match"]))
        half = found[:(count + 1) // 2]
        rest = found[len(half):]
        out = half + r.sample(rest, min(len(rest), count - len(half)))
        return out or "no bug shows"
    except (subprocess.TimeoutExpired, ValueError, KeyError, RecursionError) as e:
        return type(e).__name__


def messages(x):
    """The conversation the coder's repair prompt will have, and the answer to learn."""
    from .. import coder
    ports = tuple(Port(*p) for p in x["ports"])
    c = Contract(x["name"], ports, x["question"].strip(), 1e9, 16.6)
    return coder.repair(c, x["bad"].strip(), x["feedback"]), f"{x['cause']}\n\n```systemverilog\n{x['good'].strip()}\n```"


def training_rows(path, seed=0):
    """Examples in the form data.encode reads, shuffled so that a shorter run sees the same mix."""
    with gzip.open(path, "rt") as f:
        rows = [json.loads(x) for x in f]
    random.Random(seed).shuffle(rows)
    return [dict(zip(("messages", "answer"), messages(x))) for x in rows]


def fixed(rtl, x):
    """Does an answer repair a held-out example? Runs the same tests against the correct module again."""
    if rtl is None or harness.screen(rtl):
        return False
    c = Contract(x["name"], tuple(Port(*p) for p in x["ports"]), "", 1e9, 16.6)
    tests = scenarios(c, x["seed"])
    return harness.simulate(rtl, c, record(x["good"], c, tests), tests, jobs=1).pass_fraction == 1


def build(rows, modules, count, held_out=60, seed=0, workers=4, log=print):
    """Return (training examples, held-out examples, counts). Held-out modules share no name with training."""
    drop, pool, seen = Counter(), [], set()
    for row in rows:
        why = data.usable({**row, "verified": str(row["verified"]) == "True"})
        key = re.sub(r"\s+", "", row["generated_verilog"] or "")
        if not why and BANNED.search(row["question"] + row["generated_verilog"]):
            why = "names an evaluation module or protocol"
        if not why and ("clk" not in row["generated_verilog"] or len(row["generated_verilog"]) > 8000):
            why = "no clock named clk, or long"
        if not why and key in seen:
            why = "duplicate"
        if why:
            drop[why] += 1
            continue
        seen.add(key)
        pool.append(dict(row, name=data.modules(row["generated_verilog"])[0]))
    random.Random(seed).shuffle(pool)
    log(f"{len(pool)} candidate modules")
    done = []
    with ProcessPoolExecutor(workers) as ex:
        for res in ex.map(examples, [(x, count, seed + i) for i, x in enumerate(pool[:modules])], chunksize=4):
            if isinstance(res, str):
                drop[res] += 1
            else:
                done.append(res)
            if (n := len(done) + sum(drop.values())) % 200 == 0:
                log(n, len(done), flush=True)
    held, names = [], set()
    for res in done:  # one bug from each of many modules that are not trivial
        if len(names) >= held_out:
            break
        if res[0]["name"] not in names and res[0]["good"].count("\n") >= 25:
            names.add(res[0]["name"])
            held.append(res[len(names) % len(res)])
    train = [x for res in done for x in res if x["name"] not in names]
    return train, held, dict(drop, modules=len(done))


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("rows")
    ap.add_argument("out")
    ap.add_argument("--modules", type=int, default=10**9)
    ap.add_argument("--bugs", type=int, default=4)
    a = ap.parse_args()
    train, held, stats = build(data.load(a.rows), a.modules, a.bugs)
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    for n, xs in (("train", train), ("held_out", held)):
        (out / f"{n}.jsonl").write_text("".join(json.dumps(x) + "\n" for x in xs))
    print(json.dumps(dict(stats, train=len(train), held_out=len(held))))
