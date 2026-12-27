"""Run one of the waiting experiments on your own Kaggle account and pack the results.

    python tools/run_experiment.py check                     is this machine ready? Uses no GPU time
    python tools/run_experiment.py run EXPERIMENT NAME       start it, or go on with it after an interruption
    python tools/run_experiment.py pack EXPERIMENT NAME      zip what there is so far, also for a run that failed

EXPERIMENT is improve, design or architect. NAME is a short word for you, such as your first name. It chooses the random numbers,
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

# module file that holds the state, and what the finished step says
EXPERIMENTS = {"improve": ("improver.json", "finished"), "design": ("designer.json", "finished"), "architect": ("architect.json", "DONE FAILED")}
WAIT = ("session count", "429", "rate limited", "quota", "timed out", "urlopen", "still running", "Connection", "502", "503", "504")


def credentials():
    """Kaggle's name and key from the environment or from kaggle.json. Never printed."""
    f = Path(os.environ.get("KAGGLE_CONFIG_DIR", Path.home() / ".kaggle")) / "kaggle.json"
    if not (os.environ.get("KAGGLE_USERNAME") and os.environ.get("KAGGLE_KEY")) and f.exists():
        d = json.loads(f.read_text())
        os.environ.update(KAGGLE_USERNAME=d["username"], KAGGLE_KEY=d["key"])
    if not (os.environ.get("KAGGLE_USERNAME") and os.environ.get("KAGGLE_KEY")):
        raise SystemExit(f"No Kaggle key. On kaggle.com open Settings, then API, create a legacy API key and save the file as {f}")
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
    more = dict(backend=backend) if backend else {}
    return dict(improve=Improver, design=Designer, architect=Architect)[kind](run, root=root, **more)


def begin(kind, a, name):
    """A new run with its own random numbers. The architect goes on from the shared run after two of its rounds."""
    if kind == "improve":
        a.start("designs/four_lane")
    elif kind == "design":
        a.start()
    else:
        a.s = json.loads((ROOT / "runs" / "arch-q4" / "architect.json").read_text())
        if a.s["job"]:
            raise SystemExit("arch-q4 is being run by its owner right now. Choose another experiment.")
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


def drive(kind, a, pause=75, steps=400):
    """Step until the run ends. A busy or silent Kaggle is waited for, and any other error stops."""
    while steps:
        steps -= 1
        try:
            said = a.step()
        except (RuntimeError, OSError, subprocess.TimeoutExpired) as e:
            text = f"{type(e).__name__}: {e}"
            if isinstance(e, RuntimeError) and not any(w in text for w in WAIT):
                raise
            print(time.strftime("%X"), "waiting for Kaggle:", text[-160:].replace("\n", " "), flush=True)
            time.sleep(pause)
            continue
        print(time.strftime("%X"), said, flush=True)
        if said.split(":")[0] in EXPERIMENTS[kind][1].split():
            return said
    raise SystemExit("stopped after many steps. Run the same command again to go on.")


def pack(kind, run, root=ROOT / "runs", out=ROOT):
    """RUN-results.zip with the state and how it was made. The Kaggle account name is taken out."""
    text = (Path(root) / run / EXPERIMENTS[kind][0]).read_text()
    owner = os.environ.get("KAGGLE_OWNER")
    if owner:
        text = re.sub(rf"(?<![\w-]){re.escape(owner)}(?=/)", "OWNER", text)      # as in OWNER/kernel, not inside other words
    about = dict(experiment=kind, run=run, commit=git("rev-parse", "HEAD"), sources=sources(), changed=git("status", "--porcelain", "--untracked-files=no"),
                 state_sha256=hashlib.sha256(text.encode()).hexdigest())
    f = Path(out) / f"{run}-results.zip"
    with zipfile.ZipFile(f, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("about.json", json.dumps(about, indent=1))
        z.writestr(EXPERIMENTS[kind][0], text)
    return f


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("action", choices=["check", "run", "pack"])
    ap.add_argument("experiment", nargs="?", choices=EXPERIMENTS)
    ap.add_argument("name", nargs="?")
    a = ap.parse_args()
    if a.action == "check":
        return check()
    if not a.experiment or not re.fullmatch(r"[a-z][a-z0-9]{1,15}", a.name or ""):
        ap.error("give an experiment and a name of 2 to 16 small letters or digits")
    credentials()
    run = f"team-{a.experiment}-{a.name}"
    if a.action == "run":
        x = agent(a.experiment, run)
        if not x.s:
            begin(a.experiment, x, a.name)
        drive(a.experiment, x)
    print("Send this file back:", pack(a.experiment, run))


if __name__ == "__main__":
    main()
