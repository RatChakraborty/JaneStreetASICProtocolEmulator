"""Measure a processor generated from a design table on the training protocols.

    python -m asicgen.gen.measure TABLE.json [--out DIR]

A program has to pass its checker on the generated chip, so a wrong or slow design cannot score well. The hidden protocols
are not used here. They only judge a finished design.
"""
import argparse
import json
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .. import isa, synth
from ..bench import chipbench
from ..tio.corpus import PROGRAMS
from . import compiler, rtl, table

CLOCK_NS = 16.6


def settle(prog, clocks=600):
    """The checkers here expect idle levels first, then a pause before the first activity."""
    n = next(i for i in range(1, len(prog)) if prog[i][0] not in ("let", "set"))
    return (*prog[:n], ("adv", ("k", clocks)), *prog[n:])


def write(t, out):
    for name, text in rtl.generate(t).items():
        Path(out, name).write_text(text)


def programs(t, progs, which):
    """({task: job}, {task: why it does not compile})."""
    jobs, bad = {}, {}
    for name, ps in progs.items():
        try:
            jobs[name] = compiler.compile(t, ps, chipbench.tasks_of(which)[name]["pins"])
        except compiler.CompileError as e:
            bad[name] = str(e)
    return jobs, bad


def measure(d, workers=4):
    """All numbers for one table. Raises isa.SpecError if the table itself is not valid."""
    t = table.Table(d)
    jobs, bad = programs(t, {n: [settle(p["prog"])] for n, p in PROGRAMS.items()}, "visible")
    with tempfile.TemporaryDirectory() as td, ThreadPoolExecutor(2) as ex:
        write(t, td)
        area = ex.submit(synth.synthesize, Path(td, "lane.sv").read_text(), "lane", CLOCK_NS)
        res = chipbench.run(td, list(jobs), jobs=workers, which="visible", programs=jobs)
        s = area.result()
    bad |= {n: r["reason"][:300] for n, r in res.items() if not r["passed"]}
    words = {n: j["words"] for n, j in jobs.items()}
    return dict(ok=s.ok, passed=len(PROGRAMS) - len(bad), of=len(PROGRAMS), failed=bad, words=words,
                total_words=sum(words.values()), lane_um2=round(s.area_um2), logic_ps=round(s.delay_ps), log=s.log[-800:])


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("table")
    ap.add_argument("--out", help="also write the Verilog here")
    a = ap.parse_args()
    d = json.loads(Path(a.table).read_text())
    try:
        if a.out:
            Path(a.out).mkdir(parents=True, exist_ok=True)
            write(table.Table(d), a.out)
        print(json.dumps(measure(d), indent=1))
    except isa.SpecError as e:
        raise SystemExit(f"invalid table: {e}")
