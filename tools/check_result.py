"""Check a teammate's result by computing it again:

    python tools/check_result.py RESULTS.zip [--save]
    python tools/check_result.py results-NAME            every run on that branch on GitHub

Replies of the model cannot be proven to be genuine, but everything that follows from them is recomputed here: costs of tables and
instruction sets, equivalence proofs, whole-chip area and delay, and the programs on the changed chip. --save keeps a run
that passes under runs/."""
import argparse
import hashlib
import json
import io
import re
import subprocess
import sys
import tarfile
import tempfile
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))
import run_experiment as team  # noqa: E402

LIMIT = 50_000_000


def load(path):
    """(about, state) from the zip. Only the two expected files are read, and nothing is written to disk."""
    with zipfile.ZipFile(path) as z:
        def get(name):
            if z.getinfo(name).file_size > LIMIT:
                raise ValueError(f"{name} is too large")
            return z.read(name).decode()
        about = json.loads(get("about.json"))
        if about["experiment"] not in team.EXPERIMENTS or not re.fullmatch(rf"team-{about['experiment']}-[a-z][a-z0-9]{{1,15}}", about["run"]):
            raise ValueError("unknown experiment or run name")
        text = get(team.EXPERIMENTS[about["experiment"]][0])
    if hashlib.sha256(text.encode()).hexdigest() != about["state_sha256"]:
        raise ValueError("the state does not match its hash")
    return about, json.loads(text)


def improve(s):
    """Replay every rewrite that was used, from the design in this repository."""
    from asicgen import harness, improver
    if s["design"] != "designs/four_lane":
        return ["another design was improved"]
    m, bad = improver.read(ROOT / s["design"]), []
    base = improver.chip(m)
    if s["base"] != base:
        bad.append("the starting numbers differ")
    used = [t for t in s["tried"] if t.get("used")]
    for t in used:                                      # in one round, each used rewrite is of another module
        if t["module"] not in m or (why := harness.screen(t["rtl"])):
            return [*bad, f"a rewrite of {t['module']} is not allowed: {why if t['module'] in m else 'no such module'}"]
    # A later rewrite of the same module starts from the one before it.
    now, pairs = dict(m), []
    for t in used:
        pairs.append((now[t["module"]], t["rtl"], t["module"], "\n".join(x for n, x in now.items() if n != t["module"])))
        now[t["module"]] = t["rtl"]
    with ThreadPoolExecutor(3) as ex:
        proofs = [ex.submit(improver.same, *p) for p in pairs]
        end, failed = ex.submit(improver.chip, now), ex.submit(improver.programs_pass, ROOT / s["design"], now)
        bad += [f"rewrite of {p[2]}: {f.result()}" for p, f in zip(pairs, proofs) if f.result()]
        if now != s["modules"]:
            bad.append("the final modules are not the result of the listed rewrites")
        if {k: v for k, v in end.result().items() if k != "log"} != {k: v for k, v in s["now"].items() if k != "log"}:
            bad.append(f"the final chip measures {end.result()['area']} um^2 and {end.result()['delay']} ps, not {s['now']['area']} and {s['now']['delay']}")
        if failed.result():
            bad.append(f"programs fail on the final chip: {sorted(failed.result())}")
    print(f"{len(s['tried'])} rewrites, {len(used)} used, area {base['area']} -> {end.result()['area']}, delay {base['delay']} -> {end.result()['delay']}")
    return bad


def design(s):
    from asicgen.gen import designer
    rows = [c for c in s["pool"] if c["ok"]]
    with ThreadPoolExecutor(3) as ex:
        again = list(ex.map(lambda c: designer.grade(c["table"]), rows))
    bad = [f"{c['id']}: cost {a['cost']} and {a.get('held_out_cost')}, not {c['cost']} and {c['held_out_cost']}" for c, a in zip(rows, again)
           if (a["cost"], a.get("held_out_cost")) != (c["cost"], c["held_out_cost"])]
    best = min(rows, key=lambda c: c["cost"], default=None)
    print(f"{len(rows)} of {len(s['pool'])} tables valid" + (f", best {best['id']} with cost {best['cost']} and {best['held_out_cost']} on held-out programs" if best else ""))
    return bad


def architect(s):
    from asicgen.architect import Architect
    a, bad = Architect("none", root=ROOT / "nowhere"), []
    a.s = {**s, "stage": "ISA"}
    for stage in ("ISA", "BLOCKS"):
        a.s["stage"] = stage
        rows = [c for c in s["pool"][stage] if c["ok"]]
        for c in rows:
            g = a.grade(f"```json\n{json.dumps(c['spec'])}\n```", c["parent"])
            if not g["ok"] or abs(g["cost"] - c["cost"]) > 1e-6 * abs(c["cost"]):
                bad.append(f"{c['id']}: cost {g['cost']}, not {c['cost']}")
        print(f"{stage}: {len(rows)} of {len(s['pool'][stage])} valid" + (f", best cost {min(c['cost'] for c in rows):.0f}" if rows else ""))
    print("stage", s["stage"])
    return bad


def hidden(s):
    """Run every program that counts as a solution again, on the design in this repository."""
    from asicgen import programmer
    from asicgen.bench import chipbench
    if s["design"] != "designs/four_lane" or s["hash"] != programmer.Programmer.digest(s["design"]):
        return ["the programs were written for another design"]
    right = {n: next((c for c in cs if c["passed"]), None) for n, cs in s["tasks"].items()}
    jobs, bad = {}, []
    if set(right) != set(chipbench.tasks_of("hidden")):
        bad.append("the list of protocols differs")
    for n, c in right.items():
        if c:
            try:
                jobs[n] = programmer.assemble(ROOT / s["design"], c["source"])
            except ValueError as e:
                bad.append(f"{n}: {e}")
    res = chipbench.run(ROOT / s["design"], sorted(jobs), which="hidden", programs=jobs) if jobs else {}
    print(f"{len(jobs)} of {len(right)} protocols solved after {s['round']} rounds: {', '.join(sorted(jobs)) or 'none'}")
    return bad + [f"{n}: {x['reason'][:200]}" for n, x in res.items() if not x["passed"]]


def tracka(s, root, run):
    """The architect's grades, and every module that counts as finished against its frozen tests."""
    from asicgen import score
    from track_a import TrackA
    a = TrackA(run, root)
    bad = architect(a.part("arch").s)
    v, c = a.part("verify"), a.part("code")
    if v.s:
        print("tests:", {n: m["state"] for n, m in v.s["modules"].items()})
    if c.s:
        for n, m in c.s["modules"].items():
            good = [x for x in m["pool"] if x["correctness"] == 1 and x["synth"]]
            if good:
                x = min(good, key=lambda x: x["area_um2"])
                again = score.score(x["rtl"], *c.spec(n))
                if again.correctness != 1 or not again.synth or abs(again.area_um2 - x["area_um2"]) > 0.01:
                    bad.append(f"{n}: {again.feedback[:200] or 'other area'}")
        print("modules:", {n: m["state"] for n, m in c.s["modules"].items()})
    print("now at", s["part"], s.get("why", ""))
    return bad


def branch(name):
    """Check every run on a teammate's branch. Its files go to a temporary folder, and none of its code runs."""
    def git(*args):
        return subprocess.run(["git", *args], capture_output=True, cwd=ROOT, check=True).stdout
    git("fetch", "-q", "origin", name)
    names = [x for x in git("ls-tree", "-r", "--name-only", "FETCH_HEAD", "runs/").decode().split()
             if re.fullmatch(r"runs/team-[a-z0-9-]+/(suites/)?[\w.]+", x)]
    print(git("log", "-5", "--format=%h %an <%ae> %s", "FETCH_HEAD", "--", "runs/").decode().strip())
    wrong = 0
    with tempfile.TemporaryDirectory() as td:
        if names:
            tarfile.open(fileobj=io.BytesIO(git("archive", "FETCH_HEAD", *names))).extractall(td, filter="data")
        for kind, (file, _) in team.EXPERIMENTS.items():
            for f in sorted(Path(td).glob(f"runs/team-{kind}-*/{file}")):
                run, s = f.parent.name, json.loads(f.read_text())
                if not re.fullmatch(rf"team-{kind}-[a-z0-9]+", run):
                    continue
                print(f"\n== {run}")
                if s.get("made_with", {}).get("sources") != team.sources():
                    print("NOTE: it started from other code than this checkout, so numbers may differ for that reason")
                bad = tracka(s, Path(td, "runs"), run) if kind == "tracka" else CHECKS[kind](s)
                print("\n".join("WRONG: " + b for b in bad) or "Everything that can be recomputed agrees.")
                wrong += len(bad)
    return bool(wrong)


CHECKS = dict(improve=improve, design=design, architect=architect, hidden=hidden)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("zip", help="a zip file, or a branch named results-NAME")
    ap.add_argument("--save", action="store_true")
    a = ap.parse_args()
    if re.fullmatch(r"results-[a-z0-9]+", a.zip):
        return branch(a.zip)
    about, s = load(a.zip)
    kind, made = about["experiment"], s.get("made_with", {})
    print(about["run"], "at commit", about["commit"][:9], "with", len(s["jobs"]), "GPU jobs")
    for note, wrong in (("tracked files were changed: " + about["changed"], about["changed"]),
                        ("the code changed between start and end", made.get("sources") != about["sources"]),
                        ("the code differs from this checkout, so numbers may differ for that reason", about["sources"] != team.sources())):
        if wrong:
            print("NOTE:", note)
    bad = CHECKS[kind](s)
    print("\n".join("WRONG: " + b for b in bad) or "Everything that can be recomputed agrees.")
    if a.save and not bad:
        out = ROOT / "runs" / about["run"]
        out.mkdir()                                     # refuses to replace a run
        (out / team.EXPERIMENTS[kind][0]).write_text(json.dumps(s, indent=1) + "\n")
        print("saved in", out.relative_to(ROOT))
    return bool(bad)


if __name__ == "__main__":
    sys.exit(main())
