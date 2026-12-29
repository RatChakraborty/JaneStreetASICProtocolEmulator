"""Random programs against the reference models, for as long as given.

    python tools/stress.py RUN HOURS

Track B: the lane's Verilog and its Python model step through random instruction words, and every register, pin and FIFO signal has to
agree in every clock. Generated chips: random programs in the timed-I/O language are compiled and run on the whole chip through its host
link, and the host has to receive what the language's simulator computes. No program is used twice. runs/RUN/stress.json counts them, updated at the end, and keeps
every difference, and a stopped run goes on where it was."""
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "designs" / "four_lane")]
LANE_BATCH, CHIP_BATCH, FIRST = 1000, 40, 1000      # numbers below 1000 are used by the tests
CHIPS = ("generated_c3", "generated_c1")
TRIES = 3


class Log:
    def __init__(self, path):
        self.path, self.lock = path, threading.Lock()
        self.s = json.loads(path.read_text()) if path.exists() else {}

    def add(self, name, programs, seconds, **more):
        with self.lock:
            r = self.s.setdefault(name, dict(batches=0, programs=0, hours=0, differences=[]))
            r["batches"] += 1
            r["programs"] += programs
            r["hours"] = round(r["hours"] + seconds / 3600, 4)
            for k, v in more.items():
                r[k] = r.get(k, 0 if isinstance(v, int) else []) + v
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.s, indent=1) + "\n")
            os.replace(tmp, self.path)

    def batches(self, name):
        return self.s.get(name, {}).get("batches", 0)


def lanes(log, end):
    name, failed = "four_lane", 0
    while time.time() < end:
        t, seed = time.time(), FIRST + log.batches(name)
        r = subprocess.run([sys.executable, str(ROOT / "designs/four_lane/lockstep.py"), str(LANE_BATCH), str(seed)], capture_output=True, text=True)
        good = r.returncode == 0
        if not good and not r.stdout.startswith("program "):    # it broke before it could compare anything, so try the same seed again
            failed += 1
            if failed == TRIES:
                raise RuntimeError(f"lockstep.py failed {TRIES} times: {(r.stdout + r.stderr)[-600:]}")
            continue
        failed = 0
        n = LANE_BATCH if good else 0
        log.add(name, n, time.time() - t, clocks=n * 400, differences=[] if good else [f"seed {seed}: {(r.stdout + r.stderr)[-600:]}"])


def chips(log, end, jobs=2):
    from asicgen.bench import chipbench
    from asicgen.gen import fuzz, measure, table
    k = 0
    while time.time() < end:
        name = CHIPS[k % len(CHIPS)]
        k += 1
        t, start = time.time(), FIRST + CHIP_BATCH * log.batches(name)
        names = [f"random_{i}" for i in range(start, start + CHIP_BATCH)]
        tab = table.Table(json.loads((ROOT / "designs" / name / "table.json").read_text()))
        made, bad = measure.programs(tab, {n: [fuzz.PROGS[n]] for n in names}, "asicgen.gen.fuzz")
        res = chipbench.run(ROOT / "designs" / name, list(made), jobs=jobs, which="asicgen.gen.fuzz", programs=made)
        log.add(name, len(res), time.time() - t, not_compiled=[f"{n}: {w[:150]}" for n, w in bad.items()],
                differences=[f"{n}: {r['reason'][:400]}" for n, r in res.items() if not r["passed"]])


def main():
    run, end = sys.argv[1], time.time() + float(sys.argv[2]) * 3600
    path = ROOT / "runs" / run / "stress.json"
    live = ROOT / ".cache" / f"{run}.json"             # not in git, which would see a change every few seconds
    for f in (path, live):
        f.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() and not live.exists():
        shutil.copy(path, live)
    log = Log(live)
    broken = []

    def work(f):
        try:
            f(log, end)
        except Exception:                              # a thread would only print it, and the run would still count as finished
            traceback.print_exc()
            broken.append(f.__name__)
    ts = [threading.Thread(target=work, args=(f,)) for f in (lanes, chips)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    shutil.copy(live, path)
    print("stopped early:" if broken else "finished:", {k: (v["programs"], len(v["differences"])) for k, v in log.s.items()})
    if broken:
        sys.exit("these parts failed: " + ", ".join(broken))


if __name__ == "__main__":
    main()
