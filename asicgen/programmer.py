"""The programming agent: writes the hidden protocols for a finished design, from its ISA document alone.

    python -m asicgen.programmer RUN start DESIGN_DIR
    python -m asicgen.programmer RUN step

DESIGN_DIR holds the RTL, ISA.md and asm.py. `python asm.py FILE` prints the chip evaluator's JSON, or
fails with the error as its last line. Every design gets the same model, samples and rounds. A task is solved
when a program passes on the RTL, and then gets no more samples.
"""
import argparse
import hashlib
import json
import re
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import files, kaggle
from .bench import chipbench
from .contract import ROOT

KERNEL = "asicgen-programmer"
KINDS = {"out": "output, on any free uo or uio pin", "in": "input, on any free ui or uio pin",
         "od": "open drain with an external pull-up, on any free uio pin"}
SYSTEM = ("You write assembly programs for a protocol emulator chip. Use only the instructions and directives in its "
          "manual, exactly as written there. Plan the timing first: count the clocks between pin changes. "
          "Answer with one ```asm block that holds the whole program.")
SETTING = """How the program runs:
- Its lanes are started once and must then handle everything. Outputs must be at their idle levels within 300 clocks.
- Values from the host arrive at least 600 clocks after the start, and possibly late. Wait for them.
- The host needs up to about 1000 clocks to fetch a value, and a FIFO holds only a few.
- The free chip pins are ui3 to ui7 (inputs), uo1 to uo7 (outputs) and uio0 to uio7 (both ways).
- One clock is 16.67 ns: 60 clocks are 1 microsecond."""


def generate(isa, task):
    pins = "\n".join(f"- {p}: {KINDS[k]}" for p, k in task["pins"].items())
    return [{"role": "system", "content": SYSTEM},
            {"role": "user", "content": f"{isa}\n\n# Your task\n\n{task['text']}\n\nMap exactly these pin names:\n{pins}\n\n{SETTING}"}]


def repair(isa, task, source, feedback):
    return generate(isa, task) + [
        {"role": "assistant", "content": f"```asm\n{source}\n```"},
        {"role": "user", "content": f"That program does not work yet.\n{feedback}\n\nFind the cause and give the whole "
                                    "corrected program in one ```asm block."}]


def extract(text):
    blocks = re.findall(r"```[\w-]*\s*\n(.*?)```", text, re.S)
    return blocks[-1].strip() if blocks else None


def assemble(design, source):
    """The program as the evaluator takes it. Raises ValueError with the assembler's message."""
    with tempfile.TemporaryDirectory() as td:
        f = Path(td, "program.s")
        f.write_text(source)
        try:
            r = subprocess.run([sys.executable, str(Path(design, "asm.py").resolve()), str(f)], capture_output=True,
                               text=True, timeout=20)
        except subprocess.TimeoutExpired:
            raise ValueError("the assembler did not finish") from None
    if r.returncode:
        raise ValueError((r.stderr.strip().splitlines() or ["the assembler failed"])[-1][:500])
    return json.loads(r.stdout)


class Programmer:
    def __init__(self, name, backend=kaggle, root=ROOT / "runs"):
        self.name, self.backend, self.path = name, backend, root / name / "programmer.json"
        self.s = json.loads(self.path.read_text()) if self.path.exists() else None

    def start(self, design, model=kaggle.CODER_32B, samples=8, rounds=3, parents=2, tasks=None):
        if self.s:
            raise RuntimeError("run exists")
        design = Path(design).resolve().relative_to(ROOT)
        # The design must not change while its programs are written.
        self.s = dict(design=str(design), hash=self.digest(design), model=model, samples=samples, rounds=rounds,
                      parents=parents, round=0, job=None, jobs=[],
                      tasks={t: [] for t in tasks or chipbench.tasks_of("hidden")})
        self.save()

    @staticmethod
    def digest(design):
        fs = sorted(p for p in (ROOT / design).iterdir() if p.suffix in (".sv", ".v") or p.name in ("ISA.md", "asm.py"))
        return hashlib.sha256(b"".join(p.read_bytes() for p in fs)).hexdigest()[:16]

    def save(self):
        files.replace(self.path, json.dumps(self.s, indent=1))

    def solved(self, name):
        return next((c for c in self.s["tasks"][name] if c["passed"]), None)

    def select(self, name):
        """Failed programs to repair: running ones first, then those that got furthest."""
        used = {c["parent"] for c in self.s["tasks"][name]}
        cs = [c for c in self.s["tasks"][name] if c["source"] and c["id"] not in used]
        return sorted(cs, key=lambda c: (-c["ran"], c["stuck"], -c["clocks"]))[:self.s["parents"]]

    def requests(self):
        s, out = self.s, []
        if s["round"] >= s["rounds"]:
            return out
        isa = (ROOT / s["design"] / "ISA.md").read_text()
        for name in s["tasks"]:
            if self.solved(name):
                continue
            task, n = chipbench.tasks_of("hidden")[name], s["samples"]
            ps = self.select(name) if s["round"] else []
            fresh = n // 4 if ps else n  # some new attempts in case all parents share a mistake
            if fresh:
                out.append(kaggle.request(f"{name}/new", generate(isa, task), n=fresh))
            out += [kaggle.request(f"{name}/{p['id']}", repair(isa, task, p["source"], p["feedback"]),
                                   n=max(1, (n - fresh) // len(ps)), temperature=0.7) for p in ps]
        return out

    def grade(self, name, parent, text, vvp):
        src = extract(text)
        c = dict(id=hashlib.sha256((src or text).encode()).hexdigest()[:10], parent=parent, round=self.s["round"],
                 source=src, ran=False, stuck=False, passed=False, clocks=0, words=0)
        if not src:
            return dict(c, feedback="The answer had no code block.")
        try:
            p = assemble(ROOT / self.s["design"], src)
            job = chipbench.check_program(name, p)
        except ValueError as e:
            return dict(c, feedback=str(e))
        r = chipbench.simulate(vvp, job, timeout=300)
        why = "" if r["passed"] else (f"On the chip, a checker reports: {r['reason'][:800]}\nThis was {r.get('clocks', 0)} clocks after "
                                      f"the start. The host had received {r['host'][:20]}.")
        return dict(c, ran=True, passed=r["passed"], stuck="time limit" in r["reason"], clocks=r.get("clocks", 0),
                    words=p.get("words", sum(w != 0 for w in p["image"])), feedback=why)

    def step(self):
        """Grade a finished job if there is one, then submit the next. Returns a status line."""
        s = self.s
        if self.digest(s["design"]) != s["hash"]:
            raise RuntimeError("the design changed after the run started")
        if s["job"]:
            d = self.backend.wait(s["job"]["ref"], s["job"]["id"])
            with tempfile.TemporaryDirectory() as td:
                vvp, design = Path(td, "chip.vvp"), ROOT / s["design"]
                error = chipbench.build(sorted([*design.glob("*.sv"), *design.glob("*.v")]), vvp)
                if error:
                    raise RuntimeError(error)
                jobs = [(*k.split("/"), t, vvp) for k, ts in d["texts"].items() for t in ts]
                with ThreadPoolExecutor(4) as ex:
                    done = list(ex.map(lambda j: self.grade(*j), jobs))
            for (name, *_), c in zip(jobs, done):
                if c["id"] not in {x["id"] for x in s["tasks"][name]}:
                    s["tasks"][name].append(c)
            s["jobs"].append(dict(id=s["job"]["id"], log=d["log"]))
            s["job"], s["round"] = None, s["round"] + 1
            self.save()
        reqs = self.requests()
        if not reqs:
            return "finished"
        jid = f"{self.name}-r{s['round']}"
        s["job"] = dict(id=jid, ref=self.backend.submit(jid, s["model"], reqs, context=11000, seed=s.get("seed", 0) + s["round"],
                                                        kernel=KERNEL))
        self.save()
        return f"submitted {jid} with {sum(r['n'] for r in reqs)} samples"

    def show(self):
        for name, cs in self.s["tasks"].items():
            best = self.solved(name)
            print(f"{name:12} {'solved in round %d' % best['round'] if best else 'open':18} programs {len(cs)}, "
                  f"assembled {sum(c['ran'] for c in cs)}")
        print(f"{sum(bool(self.solved(n)) for n in self.s['tasks'])} of {len(self.s['tasks'])} solved")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("run")
    ap.add_argument("action", choices=["start", "step", "show"])
    ap.add_argument("design", nargs="?")
    ap.add_argument("--samples", type=int, default=8)
    ap.add_argument("--rounds", type=int, default=3)
    ap.add_argument("--model", choices=sorted(kaggle.MODELS), help="default: the 32B model of the first test")
    a = ap.parse_args()
    p = Programmer(a.run)
    if a.action != "start" and not p.s:
        ap.error(f"there is no run named {a.run}")
    if a.action == "start" and not a.design:
        ap.error("start needs the directory of a design")
    if a.action == "start":
        p.start(a.design, model=a.model or kaggle.CODER_32B, samples=a.samples, rounds=a.rounds)
    if a.action != "show":
        print(p.step())
    p.show()


if __name__ == "__main__":
    main()
