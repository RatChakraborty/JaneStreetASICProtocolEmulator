"""Evolves design tables without a language model: python -m asicgen.gen.evolve RUN start --from RUN_OR_TABLE ... | run --hours H | show

It continues where the design agent and the instruction search stopped. A child changes a good table a little: it adds, drops, swaps or
varies an instruction, changes a constant, or takes instructions from a second parent. Counting a table's program words takes
milliseconds and measuring its area takes seconds, so many children are drawn, and a linear model of the area, learned from all
tables measured so far, picks the ones worth measuring. The held-out families only count at the end.

The goal is not the design agent's. By that cost a chip without any added instruction beats every table with four lanes, because it
counts area, of which the chip has plenty, and not speed. Here the score is, in percent of the chip without added instructions,
70% the clocks that the busiest loop of a program needs, which limit the fastest bit rate it can reach, and 30% the program words, both
as geometric means over protocol families. The compiler cannot load bytes fast enough for 10 Mb/s Manchester code with any
table, so that task runs the hand-written program, which tells the tables apart. Area counts little, and delay only above a limit that is known to survive layout.
"""
import argparse
import collections
import functools
import json
import math
import os
import random
import re
import statistics
import tempfile
import time
from concurrent.futures import FIRST_COMPLETED, ProcessPoolExecutor, wait
from pathlib import Path

from .. import files, isa, synth
from ..architect import HELD_OUT
from ..bench import chipbench
from ..contract import ROOT
from ..tio import mine
from ..tio.corpus import PROGRAMS
from . import asm, compiler, designer, measure, search, table

SHOWN = [n for n in PROGRAMS if PROGRAMS[n]["family"] not in HELD_OUT]
LATE = [n for n in PROGRAMS if n not in SHOWN]
ELITE, DRAWS = 24, 60
BY_HAND = {"manchester_tx": ROOT / "asicgen" / "bench" / "programs" / "visible" / "manchester_tx.txt"}
PLAIN_LANE, DELAY_PS = 42804, 5900               # um^2 without added instructions; a table with 5.94 ns reached 13.5 ns after layout
CONSTANTS = [0, 1, 2, 3, 4, 5, 6, 7, 8, 10, 12, 15, 16, 20, 24, 40, 60, 75, 255]


def key(d):
    return json.dumps([d["fast_loops"], d["pin_slots"], d["fifo"], sorted(d["small"]), sorted(i["semantics"] for i in d["instructions"])])


def full(d):
    d = {**table.DEFAULT, **{k: v for k, v in d.items() if k in table.DEFAULT}}
    return dict(d, instructions=[dict(name=f"x{k}", semantics=i["semantics"]) for k, i in enumerate(d["instructions"])])


def loops(t):
    """The bodies of the innermost loops with a count, which carry a program's bits."""
    if isinstance(t, tuple):
        if t[0] == "repeat" and not mine.contains(t[2], "repeat"):
            yield t[2]
        for x in t[1:]:
            yield from loops(x)


def static(d, names=SHOWN):
    """{program: (clocks of its busiest loop, words)} by the compiler alone. A program that does not compile fills a memory."""
    t, out = table.Table(d), {}
    for n in names:
        p = PROGRAMS[n]["prog"]
        pins = {q: 0 for q in compiler.leaves(p, "p", {})}
        try:
            words, clocks = compiler.size(compiler.Lane(t, p, pins).code), 1
            for body in loops(p):
                ln = compiler.Lane(t, p, pins)
                ln.depth = 1
                clocks = max(clocks, compiler.size(ln.body(body)))
            out[n] = clocks, words
        except compiler.CompileError:
            out[n] = 100, compiler.BANK
    return out


@functools.cache
def plain(names):
    return static(full({"instructions": []}), names)


def score(d, lane, failed, logic_ps, names=SHOWN):
    """Percent of the chip without added instructions. Lower is better."""
    now, base, fams = static(d, names), plain(tuple(names)), collections.defaultdict(list)
    for n in names:
        fams[PROGRAMS[n]["family"]].append([math.log(a / b) for a, b in zip(now[n], base[n])])
    clocks, words = (statistics.mean(statistics.mean(x[k] for x in f) for f in fams.values()) for k in (0, 1))
    chip = d["lanes"] * (lane + 2 * designer.QUEUE_UM2[d["fifo"]] + designer.SRAM_UM2) + designer.HOST_UM2
    out = (70 * math.exp(clocks) + 30 * math.exp(words) + 5 * lane / PLAIN_LANE - 5 + 5 * failed + max(0, logic_ps - DELAY_PS) / 50
           + 1000 * (chip > designer.ROOM_UM2))
    return round(out, 2)


def by_hand(d):
    """Words of each hand-written program, or a full memory if it does not fit."""
    out = {}
    for n, path in BY_HAND.items():
        try:
            out[n] = asm.assemble(d, path.read_text(), chipbench.tasks_of("visible")[n]["pins"])["words"]
        except compiler.CompileError:
            out[n] = compiler.BANK
    return out


def evaluate(d, names=SHOWN):
    """Synthesize the lane and run the programs on the chip."""
    os.nice(5)
    t = table.Table(d)
    jobs, bad = measure.programs(t, {n: [measure.settle(PROGRAMS[n]["prog"])] for n in names}, "visible")
    for n in BY_HAND.keys() & set(names):
        try:
            jobs[n] = asm.assemble(d, BY_HAND[n].read_text(), chipbench.tasks_of("visible")[n]["pins"])
            bad.pop(n, None)
        except compiler.CompileError as e:
            bad[n] = str(e)
    with tempfile.TemporaryDirectory() as td:
        measure.write(t, td)
        s = synth.synthesize(Path(td, "lane.sv").read_text(), "lane", measure.CLOCK_NS)
        if not s.ok:
            return dict(ok=False, why=s.log[-200:])
        res = chipbench.run(td, list(jobs), jobs=1, which="visible", programs=jobs)
    failed = sorted([*bad, *(n for n, r in res.items() if not r["passed"])])
    now = static(d, names)
    return dict(ok=True, lane=round(s.area_um2), logic_ps=round(s.delay_ps), clocks=sum(c for c, _ in now.values()),
                words=sum(w for _, w in now.values()), hand=by_hand(d), failed=failed, cost=score(d, s.area_um2, len(failed), s.delay_ps, names))


class Area:
    """Ridge regression of the lane's area on which instructions a table has."""

    def fit(self, rows):
        import numpy as np
        self.at = {f: i for i, f in enumerate(sorted({f for d, _ in rows for f in self.parts(d)}))}
        x = np.array([[f in p for f in self.at] for p in (set(self.parts(d)) for d, _ in rows)], float)
        y = np.array([a for _, a in rows], float)
        self.mean = y.mean() - 250 * x.sum(1).mean()          # an instruction that was never measured counts as 250 um^2
        self.w = 250 + np.linalg.solve(x.T @ x + 0.5 * np.eye(len(self.at)), x.T @ (y - self.mean - 250 * x.sum(1)))
        return self

    @staticmethod
    def parts(d):
        return [i["semantics"] for i in d["instructions"]]

    def __call__(self, d):
        return self.mean + sum(self.w[self.at[p]] if p in self.at else 250 for p in self.parts(d))


def vary(text, rng):
    """The same instruction with one operand of another kind, or with a constant in place of an operand and the reverse."""
    holes = sorted(set(re.findall(r"\b[RKE]\d\b", text)))
    if holes and rng.random() < 0.7:
        h = rng.choice(holes)
        return re.sub(rf"\b{h}\b", rng.choice([k + h[1] for k in "RKE"] + ["1", "0"]), text)
    nums = re.findall(r"(?<=\s)\d+(?=[\s)])", text)
    if nums:
        return re.sub(rf"(?<=\s){rng.choice(nums)}(?=[\s)])", rng.choice(["E3", "K3", "1", "7", "15", "0"]), text, count=1)
    return text


def join(a, b, rng):
    """Two instructions in one. Operands of the second get new numbers, and pins may be shared."""
    used = [int(x) for x in re.findall(r"\b[PRKE](\d)\b", a)]
    n = max(used, default=-1) + 1
    names = {h: h[0] + str(n + i) for i, h in enumerate(sorted(set(re.findall(r"\b[PRKE]\d\b", b))))}
    for kind in "PR":
        old, own = [h for h in names if h[0] == kind], re.findall(rf"\b{kind}\d\b", a)
        if old and own and rng.random() < 0.7:
            names[old[0]] = own[0]
    return a + " " + re.sub(r"\b[PRKE]\d\b", lambda m: names[m[0]], b)


def child(parents, bank, rng):
    d = json.loads(json.dumps(rng.choice(parents)))
    ins = [i["semantics"] for i in d["instructions"]]
    for _ in range(rng.choice([1, 1, 2, 2, 3])):
        op = rng.random()
        if op < 0.25:
            ins.append(rng.choice(bank))
        elif op < 0.45 and ins:
            ins.pop(rng.randrange(len(ins)))
        elif op < 0.60 and ins:
            ins[rng.randrange(len(ins))] = rng.choice(bank)
        elif op < 0.72 and ins:
            k = rng.randrange(len(ins))
            ins[k] = vary(ins[k], rng)
        elif op < 0.82 and ins:
            base = ["(adv E0)", "(adv K0)", "(pull R0)", *ins]
            pair = rng.choice(ins), rng.choice(base)
            ins.append(join(*(pair if rng.random() < 0.6 else pair[::-1]), rng))
        elif op < 0.90:
            other = [i["semantics"] for i in rng.choice(parents)["instructions"]]
            ins += rng.sample(other, min(len(other), 2))
        else:
            free = [c for c in CONSTANTS if c not in d["small"]]
            d["small"][rng.randrange(7)] = rng.choice(free)
    d["instructions"] = [dict(name="x", semantics=t) for t in dict.fromkeys(ins)]
    return full(d)


class Evolution:
    def __init__(self, name, root=ROOT / "runs"):
        self.path = Path(root) / name / "evolve.json"
        self.s = json.loads(self.path.read_text()) if self.path.exists() else None

    def save(self):
        rows = ",\n".join(json.dumps(a) for a in self.s["archive"])
        files.replace(self.path, json.dumps({k: v for k, v in self.s.items() if k != "archive"})[:-1] + f', "archive": [\n{rows}\n]}}\n')

    def start(self, sources, seed=0):
        if self.s:
            raise RuntimeError("run exists")
        tables = []
        for src in sources:
            p = Path(src)
            if p.suffix == ".json":
                tables.append(json.loads(p.read_text()))
            elif (ROOT / "runs" / src / "evolve.json").exists():
                tables += [a["table"] for a in Evolution(src).elite()]
            else:
                tables += [c["table"] for c in json.loads((ROOT / "runs" / src / "designer.json").read_text())["pool"] if c["ok"]]
        tables = [dict(full(t), lanes=4, fifo=4) for t in tables]
        bank = {i["semantics"] for t in tables for i in t["instructions"]}
        for p in mine.candidates(mine.load()):
            if p != mine.FAST_LOOPS and (t := search.pattern_text(p)):
                bank.add(t)
        self.s = dict(sources=list(sources), seed=seed, tried=0, hours=0.0, bank=sorted(bank), start=tables, archive=[])
        self.save()

    def elite(self):
        return sorted((a for a in self.s["archive"] if a["ok"]), key=lambda a: a["cost"])[:ELITE]

    def draw(self, rng, seen, area):
        """The most promising of many children that were not measured before."""
        parents, best = [a["table"] for a in self.elite()], None
        limit = {}                                     # with this many words the program has failed before, so it will again
        for a in (a for a in self.s["archive"] if a["ok"]):
            for n in BY_HAND.keys() & set(a["failed"]):
                limit[n] = min(limit.get(n, compiler.BANK), a["hand"][n])
        weights = [math.exp(-k / 8) for k in range(len(parents))]
        for _ in range(DRAWS):
            pick = rng.choices(parents, weights, k=3)
            d = child(pick, self.s["bank"], rng)
            if key(d) in seen:
                continue
            try:
                late = sum(w >= limit.get(n, compiler.BANK) for n, w in by_hand(d).items())
                guess = score(d, area(d), late, 0) + rng.gauss(0, 0.7)
            except (isa.SpecError, ValueError, KeyError):
                continue
            best = min(best or (guess, d), (guess, d), key=lambda x: x[0])
        return best

    def run(self, hours, workers=3, log=print):
        s, t0, base = self.s, time.time(), self.s["hours"]
        rng = random.Random(f"{s['seed']}-{s['tried']}-{len(s['archive'])}")
        seen = {key(a["table"]) for a in s["archive"]}
        first = [d for d in {key(d): d for d in s["start"]}.values() if key(d) not in seen]
        area, saved = None, 0
        with ProcessPoolExecutor(workers, max_tasks_per_child=1) as ex:
            jobs = {}
            while True:
                while len(jobs) < workers and time.time() - t0 < hours * 3600:
                    if first:
                        d, guess = first.pop(0), None
                    elif len([a for a in s["archive"] if a["ok"]]) < 4:
                        break
                    else:
                        found = self.draw(rng, seen, area)
                        if not found:
                            continue
                        guess, d = found
                    seen.add(key(d))
                    jobs[ex.submit(evaluate, d)] = d, guess
                if not jobs:
                    break
                for f in wait(jobs, return_when=FIRST_COMPLETED).done:
                    d, guess = jobs.pop(f)
                    r, now = f.result(), self.elite()
                    s["tried"] += 1
                    s["archive"].append(dict(r, id=f"e{s['tried']}", table=d, guess=guess and round(guess, 2)))
                    if r["ok"] and (not now or r["cost"] < now[0]["cost"]):
                        log(f"{s['tried']:5} {base + (time.time() - t0) / 3600:.2f} h  cost {r['cost']}, lane {r['lane']}, {r['logic_ps']} ps, {r['clocks']} clocks, "
                            f"{r['words']} words, fails {r['failed']}", flush=True)
                    ok = [(a["table"], a["lane"]) for a in s["archive"] if a["ok"]]
                    if len(ok) >= 4:
                        area = Area().fit(ok[-600:])
                if time.time() - saved > 60:
                    s["hours"], saved = round(base + (time.time() - t0) / 3600, 3), time.time()
                    self.save()
        s["hours"] = round(base + (time.time() - t0) / 3600, 3)
        self.save()

    def show(self, n=8):
        print(f"{self.s['tried']} tables in {self.s['hours']} h")
        for a in self.elite()[:n]:
            print(f"  {a['id']:6} cost {a['cost']}, lane {a['lane']}, {a['logic_ps']} ps, {a['clocks']} clocks, {a['words']} words, fails {a['failed']}, small {a['table']['small']}")
            print("         " + " | ".join(i["semantics"] for i in a["table"]["instructions"]))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("run")
    ap.add_argument("action", choices=["start", "run", "show"])
    ap.add_argument("--from", dest="sources", nargs="+", default=[])
    ap.add_argument("--hours", type=float, default=1)
    ap.add_argument("--workers", type=int, default=3)
    ap.add_argument("--seed", type=int, default=0)
    a = ap.parse_args()
    e = Evolution(a.run)
    if a.action == "start":
        e.start(a.sources, a.seed)
    elif a.action == "run":
        e.run(a.hours, a.workers)
    e.show()


if __name__ == "__main__":
    main()
