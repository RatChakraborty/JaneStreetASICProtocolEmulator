"""Shows a training run from any clone of the repository: python -m asicgen.train.watch [RUN]"""
import json
import subprocess
import sys

from ..contract import ROOT
from .report import BRANCH


def _git(*args):
    r = subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True)
    if r.returncode:
        raise SystemExit(f"nothing published yet, or no access: {r.stderr.strip()}")
    return r.stdout


def main():
    _git("fetch", "-q", "origin", BRANCH)
    runs = [x.split("/")[0] for x in _git("ls-tree", "-r", "--name-only", "FETCH_HEAD").split() if
            x.endswith("/status.json") and x.count("/") == 1]
    if len(sys.argv) < 2:
        return print("runs:", ", ".join(runs) or "none")
    s = json.loads(_git("show", f"FETCH_HEAD:{sys.argv[1]}/status.json"))
    for k, v in s.items():
        if k == "log":
            print("log:", *v[-25:], sep="\n  ")
        elif k == "losses":
            print("losses:", v[::max(1, len(v) // 20)])
        elif not k.endswith("_samples"):
            print(f"{k}: {v}")


if __name__ == "__main__":
    main()
