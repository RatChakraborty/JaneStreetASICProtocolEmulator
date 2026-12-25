"""Run a design's own programs on its finished netlist: python -m layout.gates DESIGN NETLIST CELL_MODEL...

The netlist is what the flow placed and routed, so this checks synthesis and every later change to the logic. The
programs and checkers are the ones the RTL has to pass. Delays are left to the flow's timing analysis.
"""
import json
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from asicgen.bench import chipbench

LIMIT_S = 9000


def jobs(design):
    if (design / "jobs.json").exists():               # a generated design comes with its compiled programs
        for name, j in json.loads((design / "jobs.json").read_text()).items():
            yield name, chipbench.check_program(name, j, "visible")
        return
    sys.path.insert(0, str(design))
    import asm
    for which, folder in (("visible", "programs"), ("hidden", "hidden")):
        for p in sorted((design / folder).glob("*.s")):
            yield p.stem, chipbench.check_program(p.stem, asm.assemble(p.read_text()), which)


def main(design, netlist, *cells):
    models = [m for m in chipbench.MACRO if netlist.endswith(".sv") or m.name != "sram_macro.v"]
    with tempfile.TemporaryDirectory() as td:
        vvp = Path(td, "gates.vvp")
        error = chipbench.build([], vvp, sram=[*models, *cells, *netlist.split(",")], defines=("FUNCTIONAL", "SIM"))
        if error:
            sys.exit(error)

        def one(j):
            t = time.time()
            r = chipbench.simulate(vvp, j[1], timeout=LIMIT_S)
            print(f"{j[0]:14} {'pass' if r['passed'] else 'FAIL'} {time.time() - t:6.0f} s  {r['reason'][:300]}", flush=True)
            return r["passed"]
        with ThreadPoolExecutor(4) as ex:
            res = list(ex.map(one, jobs(Path(design).resolve())))
    print(f"{sum(res)} of {len(res)} programs pass on the netlist")
    sys.exit(not all(res))


if __name__ == "__main__":
    main(*sys.argv[1:])
