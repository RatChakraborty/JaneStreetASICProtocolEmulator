"""Track A from the instruction set to checked modules, with one model for every agent: architect, then verifier, then coder.

Each stage is the agent that the project uses anyway, in a run of its own beside this one. The architect goes on from the shared run."""
import json
from pathlib import Path

from asicgen.architect import Architect
from asicgen.contract import ROOT
from asicgen.controller import Run
from asicgen.verifier import Verifier

MODEL = "qwen4-35b"
PARTS = ("arch", "verify", "code")


class TrackA:
    def __init__(self, name, root=ROOT / "runs", **more):
        self.name, self.root, self.more, self.path = name, Path(root), more, Path(root) / name / "track.json"
        self.s = json.loads(self.path.read_text()) if self.path.exists() else None

    def save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(self.s, indent=1) + "\n")

    def part(self, which):
        return {"arch": Architect, "verify": Verifier, "code": Run}[which](f"{self.name}-{which}", root=self.root, **self.more)

    @property
    def agent(self):
        return self.part(self.s["part"]) if self.s["part"] in PARTS else self

    def start(self, shared):
        a = self.part("arch")
        a.s = shared
        a.save()
        self.s = dict(part="arch")

    def seeded(self, agent):
        agent.s["seed"] = self.s["seed"]
        agent.save()

    def end(self, why):
        self.s.update(part="end", why=why)
        self.save()
        return "finished: " + why

    def step(self):
        while True:
            if self.s["part"] == "end":
                return "finished: " + self.s["why"]
            a = self.agent
            if self.s["part"] == "arch" and "seed" not in a.s:
                self.seeded(a)
            said = a.step()
            if self.s["part"] == "arch" and said in ("DONE", "FAILED"):
                if said == "FAILED":
                    return self.end("the architect found no plan that passes the checks")
                v = self.part("verify")
                if not v.s:
                    v.start([{"clock_ns": 16, **m} for m in a.spec()["modules"]], MODEL)
                    self.seeded(v)
                self.s["part"] = "verify"
            elif self.s["part"] == "verify" and said == "finished":
                ready = [n for n, m in a.s["modules"].items() if m["state"] == "READY"]
                if not ready:
                    return self.end(f"no accepted tests for any of {len(a.s['modules'])} modules")
                c = self.part("code")
                if not c.s:
                    c.start(ready, MODEL, suites=a.name)
                    self.seeded(c)
                self.s["part"] = "code"
            elif self.s["part"] == "code" and said == "finished":
                states = [m["state"] for m in a.s["modules"].values()]
                return self.end(f"{states.count('PASS')} of {len(self.part('verify').s['modules'])} planned modules are written and pass their tests")
            else:
                return f"{self.s['part']}: {said}"
            self.save()
