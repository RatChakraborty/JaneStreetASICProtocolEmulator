"""Assembles programs and runs them on the RTL: python check.py [--hidden] [NAME ...]"""
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent.parent)]
import asm
from asicgen.bench import chipbench

if __name__ == "__main__":
    hidden = "--hidden" in sys.argv
    where = HERE / ("hidden" if hidden else "programs")
    names = [a for a in sys.argv[1:] if a != "--hidden"] or sorted(p.stem for p in where.glob("*.s"))
    progs = {n: asm.assemble((where / f"{n}.s").read_text()) for n in names}
    res = chipbench.run(HERE, names, which="hidden" if hidden else "visible", programs=progs)
    for n, r in res.items():
        print(f"{n:14} {progs[n]['words']:3} words  {'pass' if r['passed'] else 'FAIL'}  {r['reason'][:400]}")
    sys.exit(any(not r["passed"] for r in res.values()))
