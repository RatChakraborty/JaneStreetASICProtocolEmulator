"""The host tool on the four-lane RTL."""
import os
import subprocess
import sys

import find_libpython
from cocotb_tools import config

from asicgen.bench import chipbench
from asicgen.contract import ROOT


def test_tool_on_rtl(tmp_path):
    d = ROOT / "designs" / "four_lane"
    assert chipbench.build(sorted(d.glob("*.sv")), tmp_path / "chip.vvp") is None
    env = dict(os.environ, COCOTB_TEST_MODULES="asicgen.bench.tool_check", COCOTB_TOPLEVEL="bench_tb", TOPLEVEL_LANG="verilog",
               PYGPI_PYTHON_BIN=sys.executable, PYTHONPATH=str(ROOT), DESIGN=str(d), COCOTB_TRUST_INERTIAL_WRITES="1",
               COCOTB_RESULTS_FILE=str(tmp_path / "r.xml"),
               GPI_USERS=f"{find_libpython.find_libpython()};{config.pygpi_entry_point()}")
    r = subprocess.run(["vvp", "-n", "-m", str(config.lib_entry("vpi", "icarus")), str(tmp_path / "chip.vvp")], env=env,
                       cwd=tmp_path, capture_output=True, text=True, timeout=100, stdin=subprocess.DEVNULL)
    assert "PASS=1 FAIL=0" in r.stdout, r.stdout[-3000:] + r.stderr[-2000:]
