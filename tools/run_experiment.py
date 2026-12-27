"""Run one of the waiting experiments on your own Kaggle account and pack the results.

    python tools/run_experiment.py check                     is this machine ready? Uses no GPU time
    python tools/run_experiment.py run EXPERIMENT NAME       start it, or go on with it after an interruption
    python tools/run_experiment.py run EXPERIMENT NAME --push    also commit every step as you and push it to the branch results-NAME
    python tools/run_experiment.py show EXPERIMENT NAME      where the run is
    python tools/run_experiment.py pack EXPERIMENT NAME      zip what there is so far, also for a run that failed

EXPERIMENT is improve, hidden, tracka, design or architect. NAME is a short word for you, such as your first name. It chooses the random numbers,
so two people with the same experiment get independent results.
"""
import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import time
import zipfile
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))
import contributor  # noqa: E402

# module file that holds the state, and what the finished step says
EXPERIMENTS = {"improve": ("improver.json", "finished"), "design": ("designer.json", "finished"), "architect": ("architect.json", "DONE FAILED"),
               "hidden": ("programmer.json", "finished"), "tracka": ("track.json", "finished")}
LOST = 3                                # jobs that may end without an answer before a person has to look
WAIT = ("session count", "429", "rate limited", "quota", "exceeded", "timed out", "urlopen", "still running", "Connection", "502", "503", "504")


def credentials():
    """Kaggle's name and key from the environment or from kaggle.json. Never printed."""
    f = Path(os.environ.get("KAGGLE_CONFIG_DIR", Path.home() / ".kaggle")) / "kaggle.json"
    if not (os.environ.get("KAGGLE_USERNAME") and os.environ.get("KAGGLE_KEY")) and f.exists():
        d = json.loads(f.read_text())
        os.environ.update(KAGGLE_USERNAME=d["username"], KAGGLE_KEY=d["key"])
    if not (os.environ.get("KAGGLE_USERNAME") and os.environ.get("KAGGLE_KEY")):
        raise SystemExit(f"No Kaggle key. On kaggle.com open Settings, then API, create a legacy API key and save the file as {f}")
    if os.environ["KAGGLE_USERNAME"] != "proxy":         # in a cloud session a proxy adds the key, and the account is looked up
        os.environ.setdefault("KAGGLE_OWNER", os.environ["KAGGLE_USERNAME"])


def sources():
    """One hash over the code that makes and grades the results."""
    h = hashlib.sha256()
    for d in ("asicgen", "designs/four_lane"):
        for f in sorted((ROOT / d).rglob("*")):
            if f.is_file() and "__pycache__" not in f.parts and ".egg-info" not in str(f):
                h.update(f"{f.relative_to(ROOT)}\n".encode() + f.read_bytes())
    return h.hexdigest()


def git(*args):
    return subprocess.run(["git", *args], capture_output=True, text=True, cwd=ROOT).stdout.strip()


def agent(kind, run, backend=None, root=ROOT / "runs"):
    from asicgen.architect import Architect
    from asicgen.gen.designer import Designer
    from asicgen.improver import Improver
    from asicgen.programmer import Programmer
    from track_a import TrackA
    more = dict(backend=backend) if backend else {}
    return dict(improve=Improver, design=Designer, architect=Architect, hidden=Programmer, tracka=TrackA)[kind](run, root=root, **more)


def begin(kind, a, name):
    """A new run with its own random numbers. The architect goes on from the shared run after two of its rounds."""
    if kind == "improve":
        a.start("designs/four_lane")
    elif kind == "design":
        a.start()
    elif kind == "hidden":
        a.start(ROOT / "designs" / "four_lane", "qwen4-35b")
    else:
        shared = json.loads((ROOT / "runs" / "arch-q4" / "architect.json").read_text())
        if shared["job"]:
            raise SystemExit("arch-q4 is being run by its owner right now. Choose another experiment.")
        if kind == "tracka":
            a.start(shared)
        else:
            a.s = shared
    a.s["seed"] = 1000 + zlib.crc32(name.encode()) % 1_000_000
    a.s["made_with"] = dict(commit=git("rev-parse", "HEAD"), sources=sources())
    a.save()


def check():
    """Everything but the GPU: programs, versions, one synthesis, one simulated chip and the Kaggle account."""
    import shutil
    if sys.version_info < (3, 11):
        raise SystemExit("Python 3.11 or newer is needed")
    for p in ("iverilog", "vvp", "prlimit", "kaggle", "git"):
        if not shutil.which(p):
            raise SystemExit(f"{p} is missing. Linux is needed, and on Windows WSL works.")
    from asicgen import improver
    m = improver.read(ROOT / "designs" / "four_lane")
    c = improver.chip(m)
    if (c["ok"], c["area"], c["delay"]) != (True, 251823, 5341):
        raise SystemExit(f"Synthesis gives other numbers here than expected (251823, 5341): {c['area']}, {c['delay']}. {c['log'][-500:]}")
    print("synthesis is right", flush=True)
    failed = improver.programs_pass(ROOT / "designs" / "four_lane", m)
    if failed:
        raise SystemExit(f"Programs fail on the unchanged chip: {failed}")
    print("simulation is right", flush=True)
    credentials()
    r = subprocess.run(["kaggle", "quota"], capture_output=True, text=True, timeout=180)
    if r.returncode or "GPU" not in r.stdout:
        raise SystemExit("Kaggle does not accept the key, or the account has no GPU access: " + (r.stdout + r.stderr)[-500:])
    print(r.stdout.strip() + "\nKaggle accepts the key. Ready.")


def forget_lost_job(a):
    """Kaggle ends a job without an answer when the weekly hours run out or somebody stops it. The same step is then asked again."""
    x = getattr(a, "agent", a)
    x.s["lost"] = x.s.get("lost", 0) + 1
    if x.s["lost"] > LOST or not x.s.get("job"):
        return False
    x.s["job"] = None
    x.save()
    return True


def drive(kind, a, pause=75, steps=20000, tell=lambda said: None):
    """Step until the run ends. A busy or silent Kaggle is waited for, and any other error stops. tell gets every finished step."""
    while steps:
        steps -= 1
        try:
            said = a.step()
        except (RuntimeError, OSError, subprocess.TimeoutExpired) as e:
            text = f"{type(e).__name__}: {e}"
            if "job wrote no replies" in text and forget_lost_job(a):
                print(time.strftime("%X"), "a job ended without an answer and is sent again", flush=True)
                time.sleep(pause)
                continue
            if isinstance(e, RuntimeError) and not any(w in text for w in WAIT):
                raise
            print(time.strftime("%X"), "waiting for Kaggle:", text[-160:].replace("\n", " "), flush=True)
            time.sleep(pause)
            continue
        print(time.strftime("%X"), said, flush=True)
        tell(said)
        if said.split(":")[0] in EXPERIMENTS[kind][1].split():
            return said
    raise SystemExit("stopped after many steps. Run the same command again to go on.")


def folders(kind, run, root=ROOT / "runs"):
    """The run's folder, and for Track A those of its parts."""
    from track_a import PARTS
    return [Path(root) / n for n in (run, *(f"{run}-{p}" for p in PARTS if kind == "tracka")) if (Path(root) / n).exists()]


def summary(kind, a):
    """One line about the results so far."""
    s = a.s
    if kind == "improve":
        return a.show()
    if kind == "hidden":
        done = [n for n in s["tasks"] if a.solved(n)]
        return f"round {s['round']} of {s['rounds']}, {len(done)} of {len(s['tasks'])} protocols solved" + (": " + ", ".join(done) if done else "")
    if kind == "design":
        good = [c["cost"] for c in s["pool"] if c["ok"]]
        return f"round {s['round']} of {s['rounds']}, {len(good)} of {len(s['pool'])} tables valid" + (f", best cost {min(good)}" if good else "")
    if kind == "architect":
        good = [c["cost"] for c in s["pool"]["ISA"] if c["ok"]]
        return f"stage {s['stage']} round {s['round']}" + (f", best instruction set {min(good):.0f}" if good else "")
    if s["part"] == "end":
        return s["why"]
    x = a.agent
    if s["part"] == "arch":
        return "architect " + summary("architect", x)
    states = [m["state"] for m in x.s["modules"].values()]
    return f"{dict(verify='verifier', code='coder')[s['part']]} round {x.s['round']}, " + ", ".join(f"{states.count(k)} {k}" for k in sorted(set(states)))


TITLES = dict(improve="Improver on the four-lane chip", hidden="Hidden protocols on the four-lane chip", tracka="Track A with Qwen4",
              design="Second run of the design agent", architect="Architect with Qwen4")


def scrub(text):
    """Take the Kaggle account name out of text like OWNER/kernel."""
    owner = os.environ.get("KAGGLE_OWNER")
    return re.sub(rf"(?<![\w-]){re.escape(owner)}(?=/)", "OWNER", text) if owner else text


def report(kind, a, run, branch, said, root=ROOT):
    """Add a line to the run's progress.md, commit and push."""
    runs, line = Path(root) / "runs", scrub(" ".join(f"{summary(kind, a)}. {said}".split()))[:600]
    f = runs / run / "progress.md"
    old = f.read_text() if f.exists() else f"# {TITLES[kind]}\n\nTimes are UTC. Every line is one step, and each step is a commit.\n\n"
    f.write_text(old + f"- {time.strftime('%Y-%m-%d %H:%M', time.gmtime())}: {line}\n")
    paths = folders(kind, run, runs)
    for d in paths:
        for x in d.rglob("*.json"):
            if (text := x.read_text()) != scrub(text):
                x.write_text(scrub(text))
    print(contributor.publish([str(p.relative_to(root)) for p in paths], f"{TITLES[kind]}: {summary(kind, a)[:150]}", branch, root), flush=True)


def pack(kind, run, root=ROOT / "runs", out=ROOT):
    """RUN-results.zip with the state and how it was made. The Kaggle account name is taken out."""
    text = (Path(root) / run / EXPERIMENTS[kind][0]).read_text()
    text = scrub(text)
    about = dict(experiment=kind, run=run, commit=git("rev-parse", "HEAD"), sources=sources(), changed=git("status", "--porcelain", "--untracked-files=no"),
                 state_sha256=hashlib.sha256(text.encode()).hexdigest())
    f = Path(out) / f"{run}-results.zip"
    with zipfile.ZipFile(f, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("about.json", json.dumps(about, indent=1))
        z.writestr(EXPERIMENTS[kind][0], text)
    return f


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("action", choices=["check", "run", "show", "pack"])
    ap.add_argument("experiment", nargs="?", choices=EXPERIMENTS)
    ap.add_argument("name", nargs="?")
    ap.add_argument("--push", action="store_true", help="commit and push every step under your own GitHub name")
    a = ap.parse_args()
    if a.action == "check":
        return check()
    if not a.experiment or not re.fullmatch(r"[a-z][a-z0-9]{1,15}", a.name or ""):
        ap.error("give an experiment and a name of 2 to 16 small letters or digits")
    run, branch = f"team-{a.experiment}-{a.name}", f"results-{a.name}"
    if a.action == "show":
        x = agent(a.experiment, run)
        return print(summary(a.experiment, x) if x.s else "not started")
    credentials()
    if a.action == "run":
        from asicgen import kaggle
        os.environ["KAGGLE_OWNER"] = kaggle.owner()
        if a.push:
            contributor.who()
            contributor.switch(branch)
        x = agent(a.experiment, run)
        if not x.s:
            begin(a.experiment, x, a.name)
        said = drive(a.experiment, x, tell=(lambda said: report(a.experiment, x, run, branch, said)) if a.push else lambda said: None)
        print("The experiment is over.", said)
        if a.push:
            return None
    if a.experiment == "tracka":
        return print("This run has several folders. Use --push to send it.")
    print("Send this file back:", pack(a.experiment, run))


if __name__ == "__main__":
    main()
