"""Batch controller: generate, grade, repair. Ordinary code decides every step.

    python -m asicgen.controller RUN step    grade finished work and submit the next job
    python -m asicgen.controller RUN show

With --adapter TAG, the coder uses the tuned model published as that release.
With --suites VERIFIER_RUN, modules are graded by the suites that run produced instead of
the handwritten ones in contracts/.

State lives in runs/RUN/state.json, so a run continues after an interruption.
"""
import argparse
import hashlib
import json
from concurrent.futures import ThreadPoolExecutor

from . import coder, contract, kaggle, score, suite
from .contract import ROOT


class Run:
    def __init__(self, name, backend=kaggle, root=ROOT / "runs"):
        self.dir, self.backend, self.root = root / name, backend, root
        self.path = self.dir / "state.json"
        self.s = json.loads(self.path.read_text()) if self.path.exists() else None

    def start(self, modules, model, samples=16, rounds=3, parents=4, suites=None, adapter=None):
        if self.s:
            raise RuntimeError("run exists")
        self.s = dict(model=model, samples=samples, rounds=rounds, parents=parents, round=0, job=None, suites=suites,
                      adapter=adapter, jobs=[], modules={m: dict(state="GENERATE", pool=[]) for m in modules})
        self.save()

    def save(self):
        self.dir.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(self.s, indent=1) + "\n")

    def spec(self, name):
        """(contract, reference model, scenarios) of a module."""
        if not self.s.get("suites"):
            return contract.load(name)
        s = suite.Suite.load(self.root / self.s["suites"] / "suites" / f"{name}.json")
        return s.contract, s, s.scenarios

    def select(self, pool):
        """Repair parents: distinct designs over the correctness gate, best first.

        A design that works but fails synthesis usually needs one small fix, so tests passed count before that.
        """
        need = score.gate(self.s["round"] - 1, self.s["rounds"], theta_min=0.0)
        seen, out = set(), []
        for c in sorted(pool, key=lambda c: (-c["correctness"], -c["synth"], -c.get("match", 0), c["area_um2"])):
            key = (c["correctness"], c["feedback"])
            if c["rtl"] and key not in seen and (c["correctness"] >= need or not out):
                seen.add(key)
                out.append(c)
        return out[:self.s["parents"]]

    def requests(self):
        reqs, k, tuned = [], self.s["samples"], self.s.get("adapter")
        first, again = (coder.generate_tuned, coder.repair_tuned) if tuned else (coder.generate, coder.repair)
        # The tuned model reasons at length before it writes.
        opts = dict(temperature=0.6, max_tokens=8000) if tuned else {}
        for name, m in self.s["modules"].items():
            c = self.spec(name)[0]
            if m["state"] == "GENERATE":
                reqs.append(kaggle.request(f"{name}/new", first(c), n=k, **opts))
            elif m["state"] == "REPAIR":
                ps = self.select(m["pool"])
                if not ps:
                    reqs.append(kaggle.request(f"{name}/new", first(c), n=k, **opts))
                reqs += [kaggle.request(f"{name}/{p['id']}", again(c, p["rtl"], p["feedback"]),
                                        n=max(1, k // len(ps)), **opts) for p in ps]
        return reqs

    def grade(self, texts):
        for name in {k.split("/")[0] for k in texts}:
            m, spec = self.s["modules"][name], self.spec(name)
            jobs = [(k.split("/")[1], t) for k, ts in texts.items() if k.startswith(name + "/") for t in ts]

            def one(job):
                rtl = coder.extract(job[1], name)
                r = score.score(rtl, *spec) if rtl else score.Score(False, False, 0, 0, 0, 0, "no module in reply")
                return dict(id=hashlib.sha256((rtl or job[1]).encode()).hexdigest()[:10], parent=job[0],
                            round=self.s["round"], rtl=rtl, **vars(r))
            with ThreadPoolExecutor(4) as ex:
                known = {c["id"] for c in m["pool"]}
                new = list(ex.map(one, jobs))
            m.setdefault("history", []).append(dict(
                round=self.s["round"], samples=len(new), compiled=sum(c["lint"] for c in new),
                synthesized=sum(c["synth"] for c in new), correct=sum(c["correctness"] == 1 and c["synth"] for c in new),
                best=max((c["correctness"] for c in new), default=0)))
            for c in new:
                if c["id"] not in known:
                    known.add(c["id"])
                    m["pool"].append(c)
            m["state"] = "PASS" if any(c["correctness"] == 1 and c["synth"] for c in m["pool"]) else "REPAIR"

    def step(self):
        """Collect a finished job if there is one, then submit the next. Returns a status line."""
        s = self.s
        if s["job"]:
            d = self.backend.wait(s["job"]["ref"], s["job"]["id"])
            self.grade(d["texts"])
            s["jobs"].append(dict(id=s["job"]["id"], log=d["log"]))
            s["job"], s["round"] = None, s["round"] + 1
            if s["round"] >= s["rounds"]:
                for m in s["modules"].values():
                    if m["state"] == "REPAIR":
                        m["state"] = "ESCALATE"
            self.save()
        reqs = self.requests()
        if not reqs:
            return "finished"
        jid = f"{self.dir.name}-r{s['round']}"
        # A tuned run has its own kernel, so it can run next to an untuned one.
        extra = dict(adapter=s["adapter"], context=13000, kernel="asicgen-tuned") if s.get("adapter") else {}
        s["job"] = dict(id=jid, ref=self.backend.submit(jid, s["model"], reqs, seed=s.get("seed", 0) + s["round"], **extra))
        self.save()
        return f"submitted {jid} with {sum(r['n'] for r in reqs)} samples"

    def show(self):
        for name, m in self.s["modules"].items():
            print(name, m["state"])
            for h in m.get("history", []):
                print("  ", h)
            ok = [c for c in m["pool"] if c["correctness"] == 1 and c["synth"]]
            if ok:
                b = min(ok, key=lambda c: c["area_um2"])
                print(f"   best {b['id']}: {b['area_um2']:.0f} um^2, {b['delay_ps']:.0f} ps")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("run")
    ap.add_argument("action", choices=["start", "step", "show"])
    ap.add_argument("--modules", nargs="+")
    ap.add_argument("--model", default=kaggle.CODER_7B)
    ap.add_argument("--samples", type=int, default=16)
    ap.add_argument("--rounds", type=int, default=3)
    ap.add_argument("--suites", help="verifier run whose test suites grade the modules")
    ap.add_argument("--adapter", help="release that holds a LoRA adapter for the model")
    a = ap.parse_args()
    run = Run(a.run)
    if a.action != "start" and not run.s:
        ap.error(f"there is no run named {a.run}")
    if a.action == "start" and not a.modules:
        ap.error("start needs --modules")
    if a.action == "start":               # before anything is saved, so that the same name can start again
        files = [f"runs/{a.suites}/suites/{m}.json" if a.suites else f"contracts/{m}/contract.json" for m in a.modules]
        if missing := [f for f in files if not (ROOT / f).exists()]:
            ap.error(f"there is no {' and no '.join(missing)}")
    if a.action == "start":
        run.start(a.modules, a.model, a.samples, a.rounds, suites=a.suites,
                  adapter=kaggle.release_adapter(a.adapter) if a.adapter else None)
        print(run.step())
    elif a.action == "step":
        print(run.step())
    run.show()


if __name__ == "__main__":
    main()
