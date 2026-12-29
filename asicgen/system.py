"""The combined design system: a model picks a processor, a generator builds it, and a model improves the result.

    python -m asicgen.system RUN start [--designer RUN] [--model qwen4-35b] [--finalists 1]
    python -m asicgen.system RUN step|show

DESIGN    the design agent proposes tables and sees each generated chip measured (gen/designer.py)
BUILD     the generator writes the best tables as complete chips, and their programs run on the Verilog (gen/design.py)
IMPROVE   the improver rewrites the modules of each chip, and only proven equal ones stay (improver.py)
LAYOUT    every chip goes through the whole layout flow twice, as generated and as improved
CHOOSE    the best chip that passes routing, precheck and its programs on the final netlist

A step does the next piece of work and stops where it has to wait: for a GPU slot, or for the designs to be pushed, because
layouts run from the repository. No stage sees a hidden protocol.
"""
import argparse
import datetime
import json
import os
import subprocess
import time
from pathlib import Path

from . import improver, model_test, optimizer
from .contract import ROOT
from .gen import design as generator
from .gen.designer import Designer

WORKFLOW = "layout.yaml"
NEEDED_NS = 1000 / 60                      # the clock that every program assumes


def _git(*args):
    return subprocess.run(["git", *args], capture_output=True, text=True, cwd=ROOT)


class Layouts(optimizer.Actions):
    """Full layout runs of whole designs on GitHub Actions."""

    def branch(self):
        return _git("branch", "--show-current").stdout.strip()

    def pushed(self, design):
        """Whether the branch on GitHub holds exactly the design on disk."""
        if _git("status", "--porcelain", "--", design).stdout or _git("fetch", "-q", "origin", self.branch()).returncode:
            return False
        here, there = (_git("rev-parse", f"{r}:{design}") for r in ("HEAD", "FETCH_HEAD"))
        return here.returncode == there.returncode == 0 and here.stdout == there.stdout

    def submit(self, design):
        at = datetime.datetime.now(datetime.UTC) - datetime.timedelta(minutes=1)
        body = dict(ref=self.branch(), inputs=dict(design=design))
        self.gh(f"repos/{optimizer.REPO}/actions/workflows/{WORKFLOW}/dispatches", "-X", "POST", "--input", "-", stdin=json.dumps(body))
        return at.strftime("%Y-%m-%dT%H:%M:%SZ")

    def result(self, design, since):
        """None while the run goes on, or its measurements and the outcome of each check."""
        runs = json.loads(self.gh(f"repos/{optimizer.REPO}/actions/workflows/{WORKFLOW}/runs?event=workflow_dispatch&per_page=50"))["workflow_runs"]
        mine = [r for r in runs if r["display_title"] == f"layout {design}" and r["created_at"] >= since]
        if not mine or mine[-1]["status"] != "completed":      # the oldest one since then is the one that this run started
            return None
        jobs = {j["name"]: j for j in json.loads(self.gh(f"repos/{optimizer.REPO}/actions/runs/{mine[-1]['id']}/jobs"))["jobs"]}
        log = self.gh(f"repos/{optimizer.REPO}/actions/jobs/{jobs['gds']['id']}/logs") if "gds" in jobs else ""
        return dict(run=mine[-1]["id"], metrics=optimizer.metrics(log), checks={n: j["conclusion"] for n, j in jobs.items()})


def judge(result, clock_ns):
    """Period, area and what is wrong with a finished layout."""
    m, bad = result["metrics"], [f"{n}: {c}" for n, c in result["checks"].items() if c != "success"]
    bad += [f"no {n} job" for n in ("gds", "precheck", "gates") if n not in result["checks"]]
    if "timing__setup__ws" not in m or "timing__hold__ws" not in m:
        return dict(period=None, area=None, problems=bad + ["no timing"])
    period = optimizer.reached(dict(clock_ns=clock_ns), m)
    if period > NEEDED_NS:
        bad.append(f"{period:.2f} ns is too slow")
    return dict(period=round(period, 2), area=round(m.get("design__instance__area__stdcell", 0)), problems=bad + optimizer.problems(m))


class System:
    def __init__(self, name, root=ROOT / "runs", designs="designs", layouts=None, backend=None):
        self.name, self.root, self.designs, self.path = name, Path(root), designs, Path(root) / name / "system.json"
        self.layouts, self.agents = layouts or Layouts(), dict(root=self.root, **({"backend": backend} if backend else {}))
        self.s = json.loads(self.path.read_text()) if self.path.exists() else None

    def save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.s, indent=1) + "\n")
        os.replace(tmp, self.path)

    def start(self, designer=None, model="qwen4-35b", finalists=1):
        """designer names a run of the design agent to continue. Otherwise a new one starts."""
        if self.s:
            raise RuntimeError("run exists")
        if designer and not (self.root / designer / "designer.json").exists():
            raise RuntimeError(f"no design run {designer}")
        self.s = dict(stage="DESIGN", designer=designer or f"{self.name}-design", model=model, finalists=finalists, chips=[], chosen=None)
        self.save()

    def step(self):
        """Go on until something has to be waited for or the run is finished."""
        while True:
            stage = self.s["stage"]
            if stage in ("DONE", "FAILED"):
                return "finished: " + self.show()
            said = getattr(self, stage.lower())()
            self.save()
            if said:
                return said

    def design(self):
        d = Designer(self.s["designer"], **self.agents)
        if not d.s:
            d.start(self.s["model"])
        said = d.step()
        if not said.startswith("finished"):
            return said
        good = sorted((c for c in d.s["pool"] if c["ok"]), key=lambda c: c["cost"] + c["held_out_cost"])
        if not good:
            self.s.update(stage="FAILED", why="the design agent found no valid table")
            return None
        self.s["chips"] = [dict(table=c["id"], design=f"{self.designs}/{self.name}_{c['id']}", layouts={}) for c in good[:self.s["finalists"]]]
        self.s["stage"] = "BUILD"

    def build(self):
        pool = {c["id"]: c for c in Designer(self.s["designer"], **self.agents).s["pool"]}
        for c in self.s["chips"]:
            generator.design(pool[c["table"]]["table"], ROOT / c["design"])
            c["failed"] = improver.programs_pass(ROOT / c["design"], improver.read(ROOT / c["design"]))
        lost = [c for c in self.s["chips"] if c["failed"]]
        self.s["chips"] = [c for c in self.s["chips"] if not c["failed"]]
        self.s.update(stage="IMPROVE" if self.s["chips"] else "FAILED", dropped=lost, **({} if self.s["chips"] else {"why": "programs fail on the generated chip"}))

    def improve(self):
        for c in self.s["chips"]:
            if "improved" in c:
                continue
            imp = improver.Improver(f"{self.name}-improve-{c['table']}", **self.agents)
            if not imp.s:
                imp.start(c["design"], self.s["model"])
            said = imp.step()
            if not said.startswith("finished"):
                return said
            c["estimate"], c["improved"] = dict(before=imp.s["base"], after=imp.s["now"]), None
            if imp.s["modules"] != improver.read(ROOT / c["design"]):
                c["improved"] = c["design"] + "_improved"
                imp.write(ROOT / c["improved"])
            self.save()
        self.s["stage"] = "LAYOUT"

    def layout(self):
        """Each chip is laid out with and without the rewrites, so the improver's effect is measured on the real thing."""
        versions = [(c, v) for c in self.s["chips"] for v in (c["design"], c["improved"]) if v]
        todo = [v for c, v in versions if v not in c["layouts"]]
        if todo and (missing := [v for v in todo if not self.layouts.pushed(v)]):
            return "waiting: commit and push " + " ".join(missing)
        for c, v in versions:
            if v not in c["layouts"]:
                c["layouts"][v] = dict(since=self.layouts.submit(v))
                self.save()
        for c, v in versions:
            r = c["layouts"][v]
            if "checks" not in r:
                found = self.layouts.result(v, r["since"])
                if not found:
                    return "waiting: layout of " + v
                r.update(found, **judge(found, json.loads((ROOT / v / "layout.json").read_text())["clock_ns"]))
                self.save()
        self.s["stage"] = "CHOOSE"

    def choose(self):
        """Area and period count the same, relative to the first chip as generated."""
        done = [(v, r) for c in self.s["chips"] for v, r in c["layouts"].items()]
        good = [(v, r) for v, r in done if not r["problems"]]
        if not good:
            self.s.update(stage="FAILED", why="no layout passes every check: " + "; ".join(f"{v}: {', '.join(r['problems'])}" for v, r in done))
            return None
        first = good[0][1]
        best = min(good, key=lambda x: x[1]["area"] / first["area"] + x[1]["period"] / first["period"])
        self.s.update(stage="DONE", chosen=best[0])

    def show(self):
        rows = [f"stage {self.s['stage']}" + (f", chosen {self.s['chosen']}" if self.s["chosen"] else "") + (f", {self.s['why']}" if self.s.get("why") else "")]
        for c in self.s["chips"]:
            for v, r in c["layouts"].items():
                rows.append(f"  {v}: " + (f"{r['period']} ns, {r['area']} um^2, {', '.join(r['problems']) or 'passes'}" if "checks" in r else "in layout"))
        return "\n".join(rows)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("run")
    ap.add_argument("action", choices=["start", "step", "show"])
    ap.add_argument("--designer", help="continue this run of the design agent")
    ap.add_argument("--model", default="qwen4-35b", choices=model_test.MODELS)
    ap.add_argument("--finalists", type=int, default=1, help="chips to improve and lay out")
    a = ap.parse_args()
    s = System(a.run)
    if a.action != "start" and not s.s:
        ap.error(f"there is no run named {a.run}")
    if a.action == "start":
        s.start(a.designer, a.model, a.finalists)
    if a.action == "show":
        return print(s.show())
    while True:
        said = s.step()
        print(said, flush=True)
        if not said.startswith("waiting: layout"):
            return None
        time.sleep(300)


if __name__ == "__main__":
    main()
