"""Assembles programs/*.s and runs them on the RTL against the visible protocols: python check.py [NAME ...]"""
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent.parent)]
import asm
from asicgen.bench import chipbench

if __name__ == "__main__":
    names = sys.argv[1:] or sorted(p.stem for p in (HERE / "programs").glob("*.s"))
    progs = {n: asm.assemble((HERE / "programs" / f"{n}.s").read_text()) for n in names}
    res = chipbench.run(HERE, names, which="visible", programs=progs)
    for n, r in res.items():
        print(f"{n:14} {progs[n]['words']:3} words  {'pass' if r['passed'] else 'FAIL'}  {r['reason'][:400]}")
    sys.exit(any(not r["passed"] for r in res.values()))
