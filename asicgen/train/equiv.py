"""Compares a design with a reference design."""
import subprocess
import sys
import tempfile
from pathlib import Path

from .. import harness, synth

def same(gold, gate, top, steps=16, timeout=60):
    """True, False, or None if the check could not decide.

    Bounded: registers of both start at 0, and a SAT solver looks for an input sequence of
    up to `steps` steps that makes any output differ. The clock is one of the inputs, so
    a cycle takes two steps and a design on the wrong edge fails. Correct designs with an unusual
    state encoding can be misjudged, so callers first confirm that a known-good answer passes.
    """
    if harness.screen(gate):
        return False
    load = "read_verilog -sv {0}.v; hierarchy -check -top {1}; proc; memory; flatten; opt_clean; rename {1} {0}; design -stash {0}"
    script = "; ".join([
        load.format("gold", top), load.format("gate", top),
        "design -copy-from gold -as gold gold", "design -copy-from gate -as gate gate",
        "miter -equiv -ignore_gold_x -make_outputs -flatten gold gate miter", "hierarchy -top miter",
        "clk2fflogic", "opt -full",
        f"sat -verify -prove trigger 0 -tempinduct -tempinduct-baseonly -maxsteps {steps} -set-init-zero "
        f"-set-def-inputs -timeout {timeout // 2} miter"])
    with tempfile.TemporaryDirectory() as td:
        Path(td, "gold.v").write_text(gold)
        Path(td, "gate.v").write_text(gate)
        try:
            r = subprocess.run([sys.executable, "-c", synth.RUN, "-p", script], cwd=td, capture_output=True,
                               text=True, timeout=timeout)
        except subprocess.TimeoutExpired:
            return None
    text = r.stdout + r.stderr
    if r.returncode == 0:
        return True
    return None if "interrupted by timeout" in text.lower() or "TIMEOUT" in text else False
