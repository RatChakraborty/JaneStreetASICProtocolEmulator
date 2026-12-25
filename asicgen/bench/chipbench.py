"""Runs a complete design against the unseen protocols.

    python -m asicgen.bench.chipbench DESIGN_DIR [TASK ...]

DESIGN_DIR holds *.sv or *.v files with the top tt_um_protocol_emulator, and programs.json:
{task: {"pins": {name: "uo1"}, "image": [16-bit words], "lanes": [{"channel": 0, "entry": 0}],
"in": channel of the host's values, "out": channel of the answers}}.
"""
import importlib
import json
import os
import re
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .. import harness

HERE = Path(__file__).parent
RESERVED = {("ui", 0), ("ui", 1), ("ui", 2), ("uo", 0)}
ALLOWED = {"out": {"uo", "uio"}, "in": {"ui", "uio"}, "od": {"uio"}}
SRAM = HERE / "sram.v"
LAYOUT = HERE.parent.parent / "layout"
MACRO = [LAYOUT / "sram_macro.v", *sorted((LAYOUT / "vendor").glob("RM_*.v"))]


def tasks_of(which):
    return importlib.import_module(which if "." in which else f"asicgen.bench.{which}").TASKS


def check_program(task, p, which="hidden"):
    """Return the job, or raise ValueError with a message for the programmer."""
    t, pins = tasks_of(which)[task], {}
    if set(p.get("pins", {})) != set(t["pins"]):
        raise ValueError(f"pins must name exactly {', '.join(t['pins'])}")
    for name, chip in p["pins"].items():
        m = re.fullmatch(r"(uio|ui|uo)([0-7])", str(chip))
        if not m or m[1] not in ALLOWED[t["pins"][name]]:
            raise ValueError(f"{name} is {t['pins'][name]} and cannot use {chip}")
        pins[name] = (m[1], int(m[2]))
    if len(set(pins.values())) < len(pins) or RESERVED & set(pins.values()):
        raise ValueError("pins overlap or use the host link")
    image, lanes = p.get("image"), p.get("lanes")
    if not isinstance(image, list) or not image or not all(isinstance(w, int) and 0 <= w < 65536 for w in image):
        raise ValueError("image must be a list of 16-bit words")
    if not isinstance(lanes, list) or not lanes:
        raise ValueError("no lanes started")
    return dict(set=which, task=task, pins=pins, image=image, lanes=lanes, **{"in": p.get("in", 0), "out": p.get("out", 0)})


def build(rtl, out, sram=(SRAM,), defines=()):
    """Compile the design once. sram can be a more exact model of the memory. Returns an error text or None."""
    for f in rtl:
        why = harness.screen(f.read_text())
        if why:
            return f"{f.name}: {why}"
    r = subprocess.run(["iverilog", "-g2012", "-s", "bench_tb", "-o", str(out), *(f"-D{d}" for d in defines),
                        *map(str, [HERE / "tb.v", *sram, *rtl])],
                       capture_output=True, text=True, timeout=120)
    return r.stderr[-3000:] if r.returncode else None


def simulate(vvp, job, timeout=900):
    import find_libpython
    from cocotb_tools import config
    with tempfile.TemporaryDirectory() as td:
        jf, rf = Path(td, "job.json"), Path(td, "result.json")
        jf.write_text(json.dumps(job))
        env = {k: v for k, v in os.environ.items() if k in ("PATH", "HOME", "LANG")}
        env |= dict(BENCH_JOB=str(jf), BENCH_RESULT=str(rf), COCOTB_TEST_MODULES="asicgen.bench.cosim",
                    COCOTB_TOPLEVEL="bench_tb", TOPLEVEL_LANG="verilog", COCOTB_LOG_LEVEL="WARNING",
                    PYGPI_PYTHON_BIN=sys.executable,
                    COCOTB_TRUST_INERTIAL_WRITES="1",
                    GPI_USERS=f"{find_libpython.find_libpython()};{config.pygpi_entry_point()}", PYTHONPATH=str(HERE.parent.parent))
        try:
            r = subprocess.run(["vvp", "-n", "-m", str(config.lib_entry("vpi", "icarus")), str(vvp)], cwd=td, env=env,
                               capture_output=True, text=True, timeout=timeout,
                               stdin=subprocess.DEVNULL)
        except subprocess.TimeoutExpired:
            return dict(passed=False, reason="simulation too slow", host=[])
        if not rf.exists():
            return dict(passed=False, reason="simulator failed: " + (r.stdout + r.stderr)[-1500:], host=[])
        return json.loads(rf.read_text())


def run(design, tasks=None, jobs=4, which="hidden", programs=None, macro=False):
    """{task: result} for the design's programs. A task without a program fails. macro uses the foundry's SRAM model."""
    design, names = Path(design), list(tasks or tasks_of(which))
    programs = programs or json.loads((design / "programs.json").read_text())
    with tempfile.TemporaryDirectory() as td:
        vvp = Path(td, "chip.vvp")
        error = build(sorted([*design.glob("*.sv"), *design.glob("*.v")]), vvp,
                      **(dict(sram=MACRO, defines=("FUNCTIONAL", "SIM")) if macro else {}))
        if error:
            return {t: dict(passed=False, reason=error, host=[]) for t in names}

        def one(t):
            try:
                return simulate(vvp, check_program(t, programs[t], which))
            except KeyError:
                return dict(passed=False, reason="no program", host=[])
            except ValueError as e:
                return dict(passed=False, reason=str(e), host=[])
        with ThreadPoolExecutor(jobs) as ex:
            return dict(zip(names, ex.map(one, names)))


if __name__ == "__main__":
    res = run(sys.argv[1], sys.argv[2:] or None)
    for name, r in res.items():
        print(f"{name:12} {'pass' if r['passed'] else 'FAIL'}  {r['reason'][:300]}")
    print(f"{sum(r['passed'] for r in res.values())} of {len(res)}")
