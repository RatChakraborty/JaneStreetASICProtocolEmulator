"""Verification agent: turns a module contract into a frozen test suite.

    python -m asicgen.verifier RUN start --modules sync_fifo uart_tx
    python -m asicgen.verifier RUN start --architect ARCH_RUN
    python -m asicgen.verifier RUN step|show
    python -m asicgen.verifier RUN check --coder CODER_RUN

It sees the contract and never any RTL. Several reference models are written independently
and executed on the same inputs. A model is accepted when most of them agree and when the
tests catch bugs injected into it. Two strong groups that disagree mean the contract can
be read two ways, which goes back to the architect.
"""
import argparse
import hashlib
import json
import re
from concurrent.futures import ThreadPoolExecutor

from . import contract as contracts
from . import harness, kaggle, sandbox, validate
from . import suite as suites
from .contract import ROOT

KERNEL = "asicgen-verifier"
MIN_VOTES, LEAD, MIN_STRENGTH, MAX_SCENARIOS = 3, 2, 0.8, 24
CLEAR, MAX_QUESTIONS, OPINIONS = 4, 24, 9

SYSTEM = ("You are a verification engineer. From a hardware module's contract you write a Python reference "
          "model and test inputs. You never see the hardware. Follow the contract's exact words, cycle by "
          "cycle. Answer with one ```python block.")

FORMAT = '''Write three things in plain Python:

class Model with
- __init__(self): the state before any reset.
- outputs(self, i): returns a dict with every output for the current state and current inputs i. It must not
  change the state. Give None for an output whose value the contract leaves unspecified, and before the first
  reset.
- step(self, i): one rising clock edge. Updates the state from inputs i, including rst_n. In hardware everything
  happens at once, so first work out every condition from the state before the edge, store them in local variables,
  and only then change the state. An update must not affect a condition that is checked after it.

The test calls outputs(i), then step(i), then outputs(i) again, once per clock cycle. So a value stored in
step is visible right after that same edge.

STABLE: a list of inputs that the contract says must not change at certain times, or [].

scenarios(): returns a dict of name to a list of input dicts, one per cycle. Omitted inputs are 0, except
rst_n which is 1. Start each with two cycles of rst_n=0. Write 5 to 10 scenarios that aim at the boundary
cases of this contract, each under 600 cycles. Do not give expected values.

Values are non-negative integers that fit the port width, so mask results. Allowed imports: random, enum,
collections.deque. No try, with, yield, print or files.

Example for a different module, an accumulator that adds x when en is 1 and flags overflow for one cycle:
```python
class Model:
    def __init__(self):
        self.total = None
        self.ovf = 0

    def outputs(self, i):
        if self.total is None:
            return {"total": None, "ovf": None}
        return {"total": self.total, "ovf": self.ovf}

    def step(self, i):
        if not i["rst_n"]:
            self.total, self.ovf = 0, 0
        elif self.total is not None:
            s = self.total + (i["x"] if i["en"] else 0)
            self.total, self.ovf = s & 0xFF, int(s > 0xFF)

STABLE = []

def scenarios():
    rst = [{"rst_n": 0}] * 2
    return {
        "overflow": rst + [{"en": 1, "x": 200}] * 3 + [{}] * 2,
        "disabled": rst + [{"en": 0, "x": 7}] * 4,
    }
```'''


def generate(c):
    ports = "\n".join(f"{p.dir} {p.name}, {p.width} bit{'s' if p.width > 1 else ''}"
                      for p in c.ports if p.name != "clk")
    return [{"role": "system", "content": SYSTEM},
            {"role": "user", "content": f"Module {c.name}\n\nPorts besides the clock:\n{ports}\n\n"
                                        f"Contract:\n{c.behavior}\n\n{FORMAT}"}]


def repair(c, source, problem):
    return [*generate(c), {"role": "assistant", "content": f"```python\n{source}\n```"},
            {"role": "user", "content": problem}]


def extract(text):
    blocks = re.findall(r"```(?:python|py)?\s*\n(.*?)```", text, re.S)
    return next((b.strip() for b in reversed(blocks) if "class Model" in b), None)


def _inputs_text(c, vectors, upto):
    """Inputs up to a cycle, with repeated cycles merged."""
    runs = []
    for k, v in enumerate(vectors[:upto + 1]):
        if runs and runs[-1][2] == v:
            runs[-1][1] = k
        else:
            runs.append([k, k, v])
    lines = [f"cycle {a}{f' to {b}' if b > a else ''}: " + " ".join(f"{p.name}={v[p.name]}" for p in c.inputs)
             for a, b, v in runs]
    return "\n".join((["..."] if len(lines) > 24 else []) + lines[-24:])


def _value(s):
    return "None" if "-" in s else str(int(s, 2))


def dispute(c, scenarios, mine, other):
    """Text for the smallest input sequence on which two models disagree."""
    n, cyc, after, port, a, b = suites.first_difference(c, mine, other, scenarios)
    return (f"For the inputs\n{_inputs_text(c, scenarios[n], cyc)}\nthe value of {port} in cycle {cyc}, "
            f"{'after' if after else 'before'} the clock edge, is", _value(a), _value(b))


def problem_text(c, scenarios, mine, other):
    head, a, b = dispute(c, scenarios, mine, other)
    return (f"Another engineer wrote a model of the same contract, and the two disagree.\n{head} {a} in your "
            f"model and {b} in theirs.\n\nEither one can be wrong. Quote the sentence of the contract that "
            "decides this, count the cycles, and say which value is right. If no sentence decides it, the right "
            "value is None. Then give the complete Python block again, corrected where needed.")


def judge(c, cands, stable, extra):
    """Run every candidate on the same inputs and group the ones that agree.

    cands maps id to (source, weight). Returns (inputs, tables, groups, errors), where groups
    is a list of (weight, ids) with the heaviest first.
    """
    scen = {**suites.standard(c, stable), **suites.usable(c, extra, stable)}
    ids = list(cands)
    tables, errors = {}, {}
    for i, t in zip(ids, sandbox.run([cands[i][0] for i in ids], c, scen)):
        if "error" in t:
            errors[i] = t["error"]
        elif why := _empty(c, t):
            errors[i] = why
        else:
            tables[i] = t
    packed = {i: suites.bits(t, list(scen)) for i, t in tables.items()}
    left, groups = list(tables), []
    while left:
        def group(lead):
            g = [lead]
            for j in left:
                if j != lead and not any(suites.differ(packed[j], packed[k]) for k in g):
                    g.append(j)
            return g
        best = max((group(i) for i in left), key=lambda g: sum(cands[i][1] for i in g))
        groups.append((sum(cands[i][1] for i in best), best))
        left = [i for i in left if i not in best]
    return scen, tables, sorted(groups, key=lambda g: -g[0]), errors


def _empty(c, table):
    """A model that says None or one constant everywhere agrees with everyone, so it gets no vote."""
    text, ow, pos = "".join(table.values()), sum(p.width for p in c.outputs), 0
    for p in c.outputs:
        seen = {text[k + pos:k + pos + p.width] for k in range(0, len(text), ow)}
        if len({s for s in seen if "-" not in s}) < 2:
            return (f"in all test sequences output {p.name} is only ever {', '.join(sorted(map(_value, seen)))}, "
                    "so the model does not describe it")
        pos += p.width
    return None


def representative(tables, group):
    """The member closest to the group's majority on what is specified and what is not."""
    masks = {i: suites.bits(tables[i], list(tables[i]))[1] for i in group}
    return min(group, key=lambda i: (sum((masks[i] ^ masks[j]).bit_count() for j in group), i))


def trim(scen, caught):
    """Keep the standard sequences, then the written ones that catch the most new bugs."""
    keep = [n for n in scen if n.startswith("std_")]
    seen = set().union(*(caught[n] for n in keep)) if keep else set()
    rest = [n for n in scen if n not in keep]
    while rest and len(keep) < MAX_SCENARIOS:
        n = max(rest, key=lambda x: (len(caught[x] - seen), len(caught[x]), -len(scen[x]), x))
        rest.remove(n)
        if not caught[n]:
            break
        keep.append(n)
        seen |= caught[n]
    return {n: scen[n] for n in keep}


def first_split(c, scen, tables):
    """The earliest sample on which the given models disagree: (sequence, cycle, after the edge, output, {value: ids}).
    An unspecified value takes no side."""
    ow = sum(p.width for p in c.outputs)
    for k in range(2 * max(map(len, scen.values()))):
        for n in scen:
            if k >= 2 * len(scen[n]):
                continue
            rows = {i: t[n][k * ow:(k + 1) * ow] for i, t in tables.items()}
            if len(set(rows.values())) < 2:
                continue
            pos = 0
            for p in c.outputs:
                sides = {}
                for i, r in rows.items():
                    if "-" not in (v := r[pos:pos + p.width]):
                        sides.setdefault(v, []).append(i)
                if len(sides) > 1:
                    return n, k // 2, k % 2, p.name, sides
                pos += p.width
    return None


def settle(c, scen, tables, rulings):
    """Drop models at their earliest disagreement until the rest agree. Returns (ids left, open questions, steps).

    A side with CLEAR times the votes of all others wins at once. Otherwise the ruling on that single question decides,
    and while it is missing, the question is collected along with those that follow from either answer.
    """
    ask, steps = {}, []

    def go(alive, note):
        while split := first_split(c, scen, {i: tables[i] for i in alive}):
            n, cyc, after, port, sides = split
            q, order = f"{n}/{cyc}/{after}/{port}", sorted(sides, key=lambda v: -len(sides[v]))
            top, rest = len(sides[order[0]]), sum(len(sides[v]) for v in order[1:])
            win = order[0] if top >= CLEAR * rest else rulings.get(q)
            if win is None and q not in rulings:
                if q in ask or len(ask) >= MAX_QUESTIONS:
                    return None
                ask[q] = dict(sequence=n, cycle=cyc, after=after, port=port, options=sorted(sides))
                for v in order:
                    go([i for i in alive if i not in sum((sides[x] for x in sides if x != v), [])], False)
                return None
            if win not in sides:                 # the ruling supports no model
                return []
            alive = [i for i in alive if i not in sum((sides[x] for x in sides if x != win), [])]
            if note:
                steps.append(dict(question=q, votes={v: len(sides[v]) for v in order}, winner=win, ruled=q in rulings))
        return alive
    return go(list(tables), True), ask, steps


def question(c, scen, q):
    """One small question about the contract. The options are given without saying how many models chose them."""
    values = " or ".join(str(int(v, 2)) for v in q["options"])
    return [{"role": "system", "content": "You are a verification engineer. You read a hardware contract exactly and work "
             "through its behavior clock by clock."},
            {"role": "user", "content": f"Contract of {c.name}:\n{c.behavior}\n\nInputs, where each cycle ends with a rising clock edge that "
             f"sees that cycle's inputs:\n{_inputs_text(c, scen[q['sequence']], q['cycle'])}\n\nWhat is the value of the output {q['port']} "
             + (f"right after the clock edge that ends cycle {q['cycle']}, while the inputs still have that cycle's values?" if q["after"] else
                f"during cycle {q['cycle']}, before the clock edge that ends it?")
             + f" Engineers disagree between {values}. Go through the cycles one at a time and write down the stored state after each edge, "
             "quoting the rule of the contract that you use. Finish with one line: ANSWER: <decimal value>, or ANSWER: None if the contract does "
             "not say."}]


def ruling(q, texts):
    """The value that most answers give, or None without a clear majority."""
    got = [m[-1] for t in texts if (m := re.findall(r"ANSWER:\W*(\d+|None)", t))]
    width = len(q["options"][0])
    for v in set(got):
        if v != "None" and got.count(v) * 3 >= 2 * len(texts):
            return format(int(v), f"0{width}b")
    return None


class Verifier:
    def __init__(self, name, backend=kaggle, root=ROOT / "runs"):
        self.name, self.backend, self.dir = name, backend, root / name
        self.path = self.dir / "verifier.json"
        self.s = json.loads(self.path.read_text()) if self.path.exists() else None

    def start(self, modules, model=kaggle.CODER_32B, samples=12, rounds=3, parents=4):
        """modules holds contract dictionaries, as in contract.json."""
        if self.s:
            raise RuntimeError("run exists")
        for d in modules:
            contracts.parse(d)
        self.s = dict(model=model, samples=samples, rounds=rounds, parents=parents, round=0, job=None, jobs=[],
                      modules={d["name"]: dict(contract=d, state="WRITE", pool=[], history=[]) for d in modules})
        self.save()

    def resume(self, other):
        """Go on from the models of another run that ended without an accepted one."""
        if self.s:
            raise RuntimeError("run exists")
        self.s = json.loads((self.dir.parent / other / "verifier.json").read_text())
        self.s.update(job=None, jobs=[], source=other)
        for m in self.s["modules"].values():
            if m["state"] in ("FAILED", "AMBIGUOUS"):
                self.examine(m)
        self.save()

    def save(self):
        self.dir.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(self.s, indent=1) + "\n")

    # ---- grading

    def votes(self, pool):
        """Weight per runnable model. A model loses its vote to its corrections, which share one."""
        ok = [c for c in pool if not c["error"]]
        children = {}
        for c in ok:
            children.setdefault(c["parent"], []).append(c["id"])
        return {c["id"]: 1.0 if c["parent"] == "new" else 1 / len(children[c["parent"]])
                for c in ok if c["id"] not in children}

    def add(self, m, texts):
        c, seen = contracts.parse(m["contract"]), len(m["pool"])
        for parent, replies in texts.items():
            for t in replies:
                src, err = extract(t), None
                try:
                    clean = sandbox.screen(src) if src else None
                    err = None if src else "no python block with class Model in the reply"
                except sandbox.ModelError as e:
                    clean, err = None, str(e)
                m["pool"].append(dict(id=f"m{len(m['pool'])}", parent=parent, round=self.s["round"], source=src,
                                      clean=clean, error=err, stable=[], scenarios={},
                                      sha=hashlib.sha256(t.encode()).hexdigest()[:10]))
        new = [x for x in m["pool"][seen:] if x["clean"]]
        for x, p in zip(new, sandbox.run([x["clean"] for x in new], c, plan=True)):
            if "error" in p:  # the model may still be fine without its test inputs
                x["plan_error"] = p["error"]
            else:
                x["stable"] = p["stable"]
                x["scenarios"] = {n: suites.encode(c, v) for n, v in p["scenarios"].items()}

    def assess(self, m):
        """Decide the module's state from every model written so far."""
        c, pool = contracts.parse(m["contract"]), m["pool"]
        votes, by = self.votes(pool), {x["id"]: x for x in pool}
        total = sum(votes.values())
        stable = [p.name for p in c.inputs if total and
                  sum(w for i, w in votes.items() if p.name in by[i]["stable"]) > total / 2]
        extra = {f"{x['id']}_{n}": suites.decode(c, v) for x in pool for n, v in x["scenarios"].items()}
        scen, tables, groups, errors = judge(c, {i: (by[i]["clean"], w) for i, w in votes.items()}, stable, extra)
        for i, e in errors.items():
            by[i]["error"] = e
        w1, w2 = (groups[0][0] if groups else 0), (groups[1][0] if len(groups) > 1 else 0)
        m["problems"] = {x["id"]: f"The model cannot be used: {x['error']}\n\nFix it and give the complete "
                                  "Python block again." for x in pool if x["error"] and x["source"]}
        report = dict(round=self.s["round"], models=len(pool), usable=len(tables),
                      groups=[round(g[0], 2) for g in groups], stable=stable)
        for k, (_, g) in enumerate(groups):
            other = groups[1 if k == 0 else 0][1] if len(groups) > 1 else None
            if other:
                i = representative(tables, g)
                m["problems"][i] = problem_text(c, scen, tables[i], tables[representative(tables, other)])
        done, m["asked"] = False, {}
        # More than half must agree. Several samples can share one mistake, so the largest of many small groups is not enough.
        if w1 >= MIN_VOTES and w1 >= LEAD * w2 and w1 > sum(g[0] for g in groups) / 2:
            done = self.accept(c, m, tables, scen, groups[0][1], [w1, w2], stable, report)
        m["history"].append(report)
        if done:
            m["state"] = "READY"
        elif self.s["round"] + 1 >= self.s["rounds"]:
            strong = w2 >= MIN_VOTES
            m["state"] = "AMBIGUOUS" if strong else "FAILED"
            if strong:
                a, b = (tables[representative(tables, g[1])] for g in groups[:2])
                head, x, y = dispute(c, scen, a, b)
                m["question"] = (f"The contract of {c.name} can be read two ways. {head} {x} for {w1:g} models "
                                 f"and {y} for {w2:g}.")
            self.examine(m)
        else:
            m["state"] = "REVISE"
            m["order"] = [representative(tables, g) for _, g in groups]

    def accept(self, c, m, tables, scen, group, votes, stable, report):
        """Freeze a suite from a group of agreeing models if its tests are strong enough."""
        i, by = representative(tables, group), {x["id"]: x for x in m["pool"]}
        rate, alive, caught = suites.strength(c, by[i]["clean"], scen, tables[i])
        report |= dict(chosen=i, strength=round(rate, 3), survivors=alive[:10])
        if rate < MIN_STRENGTH:
            m["problems"][i] = ("Your model agrees with others, but the tests are too weak. They do not notice "
                                "these changes to the model:\n" + "\n".join(alive[:10]) + "\n\nKeep the model "
                                "as it is and write scenarios that expose them. Give the complete Python "
                                "block again.")
            return False
        kept = trim(scen, caught)
        info = dict(run=self.name, model=i, votes=votes, strength=round(rate, 3), stable=stable)
        suites.Suite(c, kept, {n: tables[i][n] for n in kept}, by[i]["clean"], info).save(self.suite_path(c.name))
        report["scenarios"] = len(kept)
        return True

    def examine(self, m):
        """When no group wins as a whole, settle the models' disagreements one sample at a time."""
        c, by = contracts.parse(m["contract"]), {x["id"]: x for x in m["pool"]}
        stable = m["history"][-1]["stable"]
        extra = {f"{x['id']}_{n}": suites.decode(c, v) for x in m["pool"] for n, v in x["scenarios"].items()}
        scen, tables, _, _ = judge(c, {x["id"]: (x["clean"], 1) for x in m["pool"] if x["clean"] and not x["error"]}, stable, extra)
        if not tables:
            return
        rulings = m.setdefault("rulings", {})
        left, ask, steps = settle(c, scen, tables, rulings)
        if ask and not rulings:
            m["asked"] = {q: dict(d, messages=question(c, scen, d)) for q, d in ask.items()}
            m["state"] = "ASK"
            return
        report = dict(round="ruled", usable=len(tables), steps=steps, left=left or [], stable=stable)
        m["state"] = "AMBIGUOUS" if m.get("question") else "FAILED"
        if left and self.accept(c, m, tables, scen, left, [len(left), 0], stable, report):
            m["state"] = "READY"
        m["history"].append(report)

    def suite_path(self, module):
        return self.dir / "suites" / f"{module}.json"

    # ---- loop

    def requests(self):
        s, out = self.s, []
        for name, m in s["modules"].items():
            c = contracts.parse(m["contract"])
            if m["state"] == "WRITE":
                out.append(kaggle.request(f"{name}/new", generate(c), n=s["samples"], max_tokens=3000))
            elif m["state"] == "ASK":
                out += [kaggle.request(f"{name}/ask/{q}", d["messages"], n=OPINIONS, temperature=0.7, max_tokens=1500)
                        for q, d in m["asked"].items()]
            elif m["state"] == "REVISE":
                by = {x["id"]: x for x in m["pool"]}
                had = {x["parent"] for x in m["pool"]}
                order = m["order"] + sorted((i for i in m["problems"] if by[i]["error"]),
                                            key=lambda i: -int(i[1:]))
                ps = [i for i in dict.fromkeys(order) if i in m["problems"] and i not in had][:s["parents"]]
                # Fresh samples keep votes coming that no earlier model has influenced.
                fresh = max(MIN_VOTES, s["samples"] // 2) if ps else s["samples"]
                out.append(kaggle.request(f"{name}/new", generate(c), n=fresh, max_tokens=3000))
                out += [kaggle.request(f"{name}/{i}", repair(c, by[i]["source"], m["problems"][i][:5000]),
                                       n=max(1, (s["samples"] - fresh) // len(ps)), temperature=0.7, max_tokens=3000)
                        for i in ps]
        return out

    def step(self):
        s = self.s
        if s["job"]:
            d = self.backend.wait(s["job"]["ref"], s["job"]["id"])
            for name, m in s["modules"].items():
                if m["state"] == "ASK":
                    m["rulings"] = {q: ruling(x, d["texts"].get(f"{name}/ask/{q}", [])) for q, x in m["asked"].items()}
                    m["opinions"] = {q: d["texts"].get(f"{name}/ask/{q}", []) for q in m["asked"]}
                    self.examine(m)
                    continue
                texts = {k.split("/")[1]: v for k, v in d["texts"].items() if k.split("/")[0] == name}
                if texts:
                    self.add(m, texts)
                    self.assess(m)
            s["jobs"].append(dict(id=s["job"]["id"], log=d["log"]))
            s["job"], s["round"] = None, s["round"] + 1
            self.save()
        reqs = self.requests()
        if not reqs:
            return "finished"
        jid = f"{self.name}-r{s['round']}"
        s["job"] = dict(id=jid, ref=self.backend.submit(jid, s["model"], reqs, context=12288, seed=s.get("seed", 0) + s["round"],
                                                        kernel=KERNEL))
        self.save()
        return f"submitted {jid} with {sum(r['n'] for r in reqs)} samples"

    def show(self):
        for name, m in self.s["modules"].items():
            print(name, m["state"], m.get("question", ""))
            for h in m["history"]:
                print("  ", h)


def check(path, rtls):
    """Test a frozen suite against RTL samples written by the coder.

    An RTL sample and the reference model come from separate calls, so a sample that passes
    everything supports both. Scenarios that most samples fail are listed for review.
    """
    su = suites.Suite.load(path)
    with ThreadPoolExecutor(4) as ex:
        res = list(ex.map(lambda r: harness.simulate(r, su.contract, su, su.scenarios, jobs=1), rtls))
    good = [r for r, x in zip(rtls, res) if x.pass_fraction == 1]
    out = dict(samples=len(rtls), compiled=sum(x.compiled for x in res), passing=len(good),
               suspect=validate.suspect_scenarios(res))
    if good:
        out["rtl_kill_rate"], out["rtl_bugs"], out["rtl_survivors"] = validate.kill_rate(
            good[0], su.contract, su, su.scenarios)
    return out


def calibrate(path, trusted, golden):
    """Compare a suite with a handwritten contract and known-good RTL.

    Only measures the agent. The results never reach a prompt or a decision.
    """
    su = suites.Suite.load(path)
    c, model, scen = trusted
    vectors = {n: v for n, v in {**scen, **su.scenarios}.items()}
    ow = [p.width for p in c.outputs]

    def text(rows):
        return "".join("-" * w if r[p.name] is None else format(r[p.name], f"0{w}b")
                       for r in rows for p, w in zip(c.outputs, ow))
    truth = {n: text(harness.expected(c, model, v)) for n, v in vectors.items()}
    [mine] = sandbox.run([su.source], c, vectors)
    diff = suites.first_difference(c, mine, truth, scen) if "error" not in mine else mine
    sim = harness.simulate(golden, su.contract, su, su.scenarios)
    kill, bugs, alive = validate.kill_rate(golden, su.contract, su, su.scenarios)
    return dict(model_matches_trusted=diff is None, first_difference=diff, good_rtl_passes=sim.pass_fraction == 1,
                false_alarms=[r.name for r in sim.scenarios if not r.passed], rtl_kill_rate=round(kill, 3),
                rtl_bugs=bugs, rtl_survivors=alive)


def practice_contract(t):
    return dict(name=t.contract.name, ports=[dict(name=p.name, dir=p.dir, width=p.width) for p in t.contract.ports],
                behavior=t.contract.behavior, area_budget_um2=5000, clock_ns=16.6)


def practice_task(contract):
    """The practice task with this contract, which gives the known right behavior."""
    from .train import tasks
    return next((t for t in tasks.bank(1) if t.contract.behavior == contract["behavior"]), None)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("run")
    ap.add_argument("action", choices=["start", "step", "show", "check", "calibrate"])
    ap.add_argument("--modules", nargs="+", default=[], help="names in contracts/")
    ap.add_argument("--architect", help="run whose block contracts need suites")
    ap.add_argument("--resume", help="earlier run whose models are settled question by question")
    ap.add_argument("--practice", type=int, default=0, help="number of practice modules, whose right behavior is known")
    ap.add_argument("--coder", help="run whose RTL samples check the suites")
    ap.add_argument("--samples", type=int, default=12)
    ap.add_argument("--rounds", type=int, default=3)
    ap.add_argument("--model", default=kaggle.CODER_32B)
    a = ap.parse_args()
    v = Verifier(a.run)
    if a.action != "start" and not v.s:
        ap.error(f"there is no run named {a.run}")
    if a.action == "start":
        ds = [json.loads((ROOT / "contracts" / n / "contract.json").read_text()) for n in a.modules]
        if a.architect:
            from .architect import Architect
            ds += [{"clock_ns": 16, **m} for m in Architect(a.architect).spec()["modules"]]
        if a.practice:
            from .train import tasks
            ds += [practice_contract(t) for t in tasks.bank(1)[:a.practice]]
        if a.resume:
            v.resume(a.resume)
        else:
            v.start(ds, a.model, samples=a.samples, rounds=a.rounds)
    if a.action in ("start", "step"):
        print(v.step())
    if a.action in ("start", "step", "show"):
        return v.show()
    for name in v.s["modules"]:
        if not v.suite_path(name).exists():
            continue
        if a.action == "calibrate":
            t = practice_task(v.s["modules"][name]["contract"])
            r = calibrate(v.suite_path(name), (t.contract, t.model, t.scenarios), t.reference) if t else calibrate(
                v.suite_path(name), contracts.load(name), (ROOT / "tests/rtl" / f"{name}.sv").read_text())
        else:
            pool = json.loads((ROOT / "runs" / a.coder / "state.json").read_text())["modules"][name]["pool"]
            r = check(v.suite_path(name), [x["rtl"] for x in pool if x["rtl"]])
        print(name, json.dumps(r, indent=1))


if __name__ == "__main__":
    main()
