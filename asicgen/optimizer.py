"""Layout optimizer: searches the flow's settings for the shortest clock period a design really reaches.

    python -m asicgen.optimizer RUN start --design designs/four_lane [--batch 6] [--rounds 4] [--like RUN] [--min-hold 0.05]
    python -m asicgen.optimizer RUN learn CHANGES_JSON LOG   add a finished build
    python -m asicgen.optimizer RUN step|show|best

Every measurement is a complete layout build on GitHub Actions, up to the timing check on extracted wires. A
Gaussian process learns the cost from all builds, and each batch takes the points with the most expected
improvement. With --like, the builds of another design's finished search guide this one: its two best points go
into the first batch, and its costs are shifted by the mean difference at the points both designs have. Only the flow's settings change. The checks a build has to pass are never part of the search.
"""
import argparse
import json
import math
import re
import subprocess
import time
from pathlib import Path

import numpy as np

from . import files

ROOT = Path(__file__).resolve().parent.parent
REPO, WORKFLOW = "RatChakraborty/JaneStreetASICProtocolEmulator", "layout-variants.yaml"

# name: (low, high, digits) or a list of choices. "default" is what the flow does when nothing is set.
SPACE = {
    "clock_ns": (14.5, 17.0, 1),           # what the flow aims for, not what it reaches
    "density": (36, 50, 0),
    "PL_RESIZER_SETUP_SLACK_MARGIN": (0.0, 2.0, 2),
    "GRT_RESIZER_SETUP_SLACK_MARGIN": (0.0, 2.0, 2),
    "repair_pct": (10, 50, 0),             # how far below the slew and load limits repair stays
    "SYNTH_STRATEGY": ["DELAY 0", "DELAY 1", "DELAY 2", "DELAY 3", "DELAY 4"],
    "after_routing": [False, True],        # repair and optimize again once global routing is known
    "PL_TIMING_DRIVEN": [False, True],
}
DEFAULT = {"clock_ns": 16.6, "density": 42, "PL_RESIZER_SETUP_SLACK_MARGIN": 0.05, "GRT_RESIZER_SETUP_SLACK_MARGIN": 0.025,
           "repair_pct": 20, "SYNTH_STRATEGY": "DELAY 1", "after_routing": False, "PL_TIMING_DRIVEN": False}
FAILED = 5.0                               # ns added to the worst cost so far when a build gives no numbers
MIN_HOLD = 0.05                            # ns
TRIES, PAUSE_S = 5, 60                     # for a question to GitHub that fails, while a build runs for hours


class Missing(RuntimeError):
    """GitHub does not have it, so asking again is of no use."""


def changes(p):
    """The entries of layout.json that a point stands for."""
    c = {k: p[k] for k in ("SYNTH_STRATEGY", "PL_TIMING_DRIVEN", "PL_RESIZER_SETUP_SLACK_MARGIN",
                           "GRT_RESIZER_SETUP_SLACK_MARGIN")}
    c |= {"RUN_POST_GRT_DESIGN_REPAIR": p["after_routing"], "RUN_POST_GRT_RESIZER_TIMING": p["after_routing"],
          "DESIGN_REPAIR_MAX_SLEW_PCT": p["repair_pct"], "DESIGN_REPAIR_MAX_CAP_PCT": p["repair_pct"]}
    return {"clock_ns": p["clock_ns"], "density": p["density"], "config": c}


def metrics(log):
    """Numbers printed by layout/report.py, from a job's log."""
    return {m[1]: float(m[2]) for m in re.finditer(r"METRIC (\S+) (-?[\d.]+(?:e[-+]?\d+)?)\s*$", log, re.M)}


def reached(p, m):
    """Clock period at which the slowest corner would have no slack left."""
    return p["clock_ns"] - m["timing__setup__ws"]


def problems(m):
    """What keeps a build from being used, apart from its speed."""
    out = [k for k in ("route__drc_errors", "design__lvs_error__count", "antenna__violating__nets") if m.get(k, 1) > 0]
    return out + (["hold"] if m["timing__hold__ws"] < 0 else [])


def cost(p, m, min_hold=MIN_HOLD):
    """Period in ns plus penalties, or None for a build that gave no timing."""
    if "timing__setup__ws" not in m or "timing__hold__ws" not in m:
        return None
    c = reached(p, m) + 0.3 * math.log2(1 + m.get("route__drc_errors", 0)) + 0.1 * min(5, m.get("antenna__violating__nets", 0))
    c += 5.0 * max(0.0, min_hold - m["timing__hold__ws"]) + (2.0 if m.get("design__lvs_error__count", 0) else 0.0)
    return c + 0.5 * m.get("design__instance__area__stdcell", 0) / 1e6    # 0.1 ns is worth 0.2 mm^2, so speed decides


def encode(p):
    x = []
    for k, s in SPACE.items():
        x += [float(p[k] == v) * 0.7 for v in s] if isinstance(s, list) else [(p[k] - s[0]) / (s[1] - s[0])]
    return x


def sample(rng, near=None):
    """A random point, or a copy of near with a few settings changed."""
    p = {}
    for k, s in SPACE.items():
        if near and rng.random() > 0.35:
            p[k] = near[k]
        elif isinstance(s, list):
            p[k] = s[rng.integers(len(s))]
        else:
            v = rng.uniform(s[0], s[1]) if not near else near[k] + rng.normal() * 0.15 * (s[1] - s[0])
            v = round(float(min(s[1], max(s[0], v))), s[2])
            p[k] = int(v) if s[2] == 0 else v
    return p


class GP:
    """Gaussian process with a Matern 5/2 kernel. Length scale and noise are chosen by likelihood."""

    def __init__(self, x, y):
        self.x, y = np.array(x), np.array(y)
        self.mean, self.std = y.mean(), max(y.std(), 1e-3)
        z, best = (y - self.mean) / self.std, None
        for ls in (0.3, 0.5, 0.8, 1.2, 2.0, 3.5):
            for noise in (0.01, 0.05, 0.2):
                c = np.linalg.cholesky(self.k(self.x, ls) + noise * np.eye(len(z)))
                a = np.linalg.solve(c.T, np.linalg.solve(c, z))
                # The last term is a mild prior that keeps few points from giving an extreme length scale.
                ll = -0.5 * z @ a - np.log(np.diag(c)).sum() - 0.5 * math.log(ls / 0.9) ** 2
                if best is None or ll > best[0]:
                    best = ll, ls, c, a
        _, self.ls, self.c, self.a = best

    def k(self, q, ls):
        d = math.sqrt(5) * np.sqrt(((q[:, None] - self.x[None]) ** 2).sum(-1)) / ls
        return (1 + d + d * d / 3) * np.exp(-d)

    def predict(self, q):
        k = self.k(np.array(q), self.ls)
        v = np.linalg.solve(self.c, k.T)
        return self.mean + self.std * (k @ self.a), self.std * np.sqrt(np.maximum(1e-9, 1 - (v * v).sum(0)))


def improvement(mu, sd, best):
    z = (best - mu) / sd
    cdf = 0.5 * (1 + np.vectorize(math.erf)(z / math.sqrt(2)))
    return (best - mu) * cdf + sd * np.exp(-z * z / 2) / math.sqrt(2 * math.pi)


def propose(points, costs, n, seed=0):
    """n new points. Each one is assumed to come out as predicted before the next is chosen, which spreads a batch."""
    rng, points = np.random.default_rng(seed), list(points)
    known = [c for c in costs if c is not None]
    ys = [(max(known) if known else 20.0) + FAILED if c is None else c for c in costs]
    out = []
    while len(out) < n:
        if len(ys) < 4:
            p = sample(rng)
        else:
            top = [points[i] for i in np.argsort(ys)[:3]]
            cand = [sample(rng) for _ in range(1500)] + [sample(rng, top[i % len(top)]) for i in range(1500)]
            cand = [c for c in cand if c not in points]
            gp = GP([encode(q) for q in points], ys)
            mu, sd = gp.predict([encode(c) for c in cand])
            i = int(np.argmax(improvement(mu, sd, min(ys))))
            p = cand[i]
            ys.append(float(mu[i]))
        if len(ys) == len(points):         # random start: no prediction exists yet
            ys.append(float(np.mean(ys)) if ys else 20.0)
        points.append(p)
        out.append(p)
    return out


class Actions:
    """Builds on GitHub Actions, started with the variants as input and found again by their tag."""

    def gh(self, *args, stdin=None):
        """The answer of one request. Reading is repeated after a network or server error, but nothing is started twice."""
        tries = TRIES if stdin is None else 1
        for k in range(tries):
            try:
                r = subprocess.run(["gh", "api", *args], capture_output=True, text=True, input=stdin, timeout=180)
                if not r.returncode:
                    return r.stdout
                why = (r.stderr or r.stdout)[-500:]
            except subprocess.TimeoutExpired:
                why = "no answer in 180 s"
            if re.search(r"HTTP 4(04|10)", why):
                raise Missing(f"gh api {args[0]}: {why}")
            if re.search(r"HTTP 4(?!08|29)\d\d|--allow-escape-sequences", why):     # the same request fails again
                break
            if k < tries - 1:
                time.sleep(PAUSE_S)
        raise RuntimeError(f"gh api {args[0]}: {why}")

    def log(self, job):
        """A job's log, or nothing for one that never ran, as after a cancelled run."""
        path = f"repos/{REPO}/actions/jobs/{job['id']}/logs"
        try:
            return self.gh(path)
        except Missing:
            return ""
        except RuntimeError as e:
            if "--allow-escape-sequences" not in str(e):
                raise
            return self.gh(path, "--allow-escape-sequences")     # newer versions of gh want this for colours, older ones do not know it

    def submit(self, tag, design, variants):
        ref = subprocess.run(["git", "branch", "--show-current"], capture_output=True, text=True, cwd=ROOT).stdout.strip()
        body = dict(ref=ref, inputs=dict(tag=tag, design=design, variants=json.dumps(variants)))
        self.gh(f"repos/{REPO}/actions/workflows/{WORKFLOW}/dispatches", "-X", "POST", "--input", "-", stdin=json.dumps(body))

    def run(self, tag):
        runs = json.loads(self.gh(f"repos/{REPO}/actions/workflows/{WORKFLOW}/runs?event=workflow_dispatch&per_page=50"))
        return next((r for r in runs["workflow_runs"] if r["display_title"] == tag), None)

    def wait(self, tag, poll_s=120, limit_s=21600):
        """{variant name: log}. The builds keep running if this process stops."""
        end = time.time() + limit_s
        while time.time() < end:
            r = self.run(tag)
            if r and r["status"] == "completed":
                jobs = json.loads(self.gh(f"repos/{REPO}/actions/runs/{r['id']}/jobs?per_page=100"))["jobs"]
                return {j["name"].removeprefix("gds "): self.log(j)
                        for j in jobs if j["name"].startswith("gds ") and j["conclusion"] != "skipped"}
            time.sleep(poll_s)
        raise TimeoutError(f"{tag} still running")


class Optimizer:
    def __init__(self, name, backend=None, root=ROOT / "runs"):
        self.name, self.backend, self.path = name, backend or Actions(), Path(root) / name / "optimizer.json"
        self.s = json.loads(self.path.read_text()) if self.path.exists() else None

    def save(self):
        files.replace(self.path, json.dumps(self.s, indent=1) + "\n")

    def start(self, design, batch=6, rounds=4, like=None, min_hold=MIN_HOLD):
        if self.s:
            raise RuntimeError("run exists")
        self.s = dict(design=design, batch=batch, rounds=rounds, round=0, job=None, min_hold=min_hold, like=None, builds=[])
        if like:
            old = json.loads((self.path.parent.parent / like / "optimizer.json").read_text())["builds"]
            self.s["like"] = dict(run=like, builds=[dict(point=b["point"], cost=cost(b["point"], b["metrics"], min_hold)) for b in old])
        self.save()

    def known(self):
        """Points and costs to learn from: this design's builds, then the other design's, shifted to this one's level."""
        own = [(b["point"], b["cost"]) for b in self.s["builds"]]
        old = [(b["point"], b["cost"]) for b in (self.s.get("like") or {"builds": []})["builds"] if b["cost"] is not None]
        d = [c - k for p, c in own for q, k in old if p == q and c is not None]
        shift = float(np.mean(d)) if d else 0.0
        return own + [(q, k + shift) for q, k in old if q not in [p for p, _ in own]]

    def learn(self, point, m, name, round_=None):
        p = {**DEFAULT, **point}
        c = cost(p, m, self.s.get("min_hold", MIN_HOLD))
        row = dict(name=name, round=round_, point=p, cost=c, metrics=m)
        if c is not None:
            row |= dict(reached_ns=round(reached(p, m), 3), problems=problems(m))
        self.s["builds"].append(row)
        self.save()

    def step(self):
        """Collect a finished batch if there is one, then submit the next. Returns a status line."""
        s = self.s
        if s["job"]:
            logs = self.backend.wait(s["job"]["tag"])
            job, s["job"], s["round"] = s["job"], None, s["round"] + 1
            for n, p in job["points"].items():
                self.learn(p, metrics(logs.get(n, "")), n, s["round"] - 1)
        if s["round"] >= s["rounds"]:
            self.save()
            return "finished"
        known, new = self.known(), []
        if s["round"] == 0 and s.get("like"):
            mine = [b["point"] for b in s["builds"]]
            new = [p for p, _ in sorted(known, key=lambda k: 1e9 if k[1] is None else k[1]) if p not in mine][:2]
        new += propose([p for p, _ in known], [c for _, c in known], s["batch"] - len(new), seed=s["round"])
        tag = f"{self.name}-r{s['round']}"
        points = {f"{tag}-{i}": p for i, p in enumerate(new)}
        self.backend.submit(tag, s["design"], [dict(name=n, changes=changes(p)) for n, p in points.items()])
        s["job"] = dict(tag=tag, points=points)
        self.save()
        return f"submitted {tag} with {len(points)} builds"

    def best(self):
        ok = [b for b in self.s["builds"] if b["cost"] is not None and not b["problems"]]
        return min(ok, key=lambda b: b["cost"], default=None)

    def show(self):
        print("round", self.s["round"], "of", self.s["rounds"], "running" if self.s["job"] else "idle")
        for b in sorted(self.s["builds"], key=lambda b: 1e9 if b["cost"] is None else b["cost"]):
            short = ", ".join(f"{k.replace('_RESIZER_SETUP_SLACK', '').lower()} {v}" for k, v in b["point"].items())
            print(f"  {b['name']:22}", "no result" if b["cost"] is None else
                  f"{b['reached_ns']:.2f} ns, hold {b['metrics']['timing__hold__ws']:.2f}, "
                  f"{b['metrics'].get('design__instance__area__stdcell', 0):.0f} um^2 {' '.join(b['problems'])}", "|", short)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("run")
    ap.add_argument("cmd", choices=["start", "learn", "step", "show", "best"])
    ap.add_argument("args", nargs="*")
    ap.add_argument("--design", default="designs/four_lane")
    ap.add_argument("--batch", type=int, default=6)
    ap.add_argument("--rounds", type=int, default=4)
    ap.add_argument("--like", help="finished run on a similar design to learn from")
    ap.add_argument("--min-hold", type=float, default=MIN_HOLD, help="ns; less than this costs 5 ns per ns")
    a = ap.parse_args()
    o = Optimizer(a.run)
    if a.cmd != "start" and not o.s:
        ap.error(f"there is no run named {a.run}")
    if a.cmd == "start":
        o.start(a.design, a.batch, a.rounds, a.like, a.min_hold)
    elif a.cmd == "learn":
        o.learn(json.loads(a.args[0]), metrics(Path(a.args[1]).read_text()), Path(a.args[1]).stem)
    elif a.cmd == "step":
        print(o.step())
    if a.cmd == "best":
        b = o.best()
        print(json.dumps(b and dict(reached_ns=b["reached_ns"], name=b["name"], changes=changes(b["point"])), indent=1))
    else:
        o.show()


if __name__ == "__main__":
    main()
